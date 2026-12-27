import json
import os
import shutil
import subprocess

import pytest

from packrat.backend import BackupBackend
from packrat.pages.storage import StoragePage
from packrat.rclone import RcloneRunner
from packrat.restic import ResticRunner, _parse_stats, _summarize_repository_stats
from packrat.settings import Backend, BackendConfig, Settings


def _settings(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings = Settings()
    settings.backend_cfg.backend = Backend.LOCAL
    settings.backend_cfg.local_path = str(tmp_path / "repo")
    settings.folders = [str(tmp_path / "source")]
    return settings


def _raw_stats():
    return {
        "total_size": 500,
        "total_uncompressed_size": 1000,
        "compression_ratio": 2.0,
        "compression_progress": 100,
        "total_blob_count": 4,
        "snapshots_count": 2,
    }


def _restore_stats():
    return {"total_size": 4000, "total_file_count": 8, "snapshots_count": 2}


def test_compression_defaults_persists_and_validates(qapp, monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    assert settings.backend_cfg.compression == "auto"
    settings.backend_cfg.compression = "max"
    settings.save()
    reloaded = Settings()
    assert reloaded.backend_cfg.compression == "max"
    reloaded._settings.setValue("backend_compression", "invalid")
    reloaded._load()
    assert reloaded.backend_cfg.compression == "auto"


def test_restic_backup_args_include_compression(qapp, monkeypatch):
    runner = ResticRunner()
    launches = []
    monkeypatch.setattr(
        runner,
        "_launch",
        lambda repo, password, args, operation, working_dir=None, options=None: launches.append(
            (args, operation)
        ),
    )
    runner.backup("/repo", "pw", ["/data"], [], compression="max")
    runner.backup("/repo", "pw", ["/data"], [], dry_run=True, compression="off")
    assert launches[0][0][:4] == ["backup", "--json", "--compression", "max"]
    assert launches[0][1] == "backup"
    assert launches[1][0][:4] == ["backup", "--json", "--compression", "off"]
    assert "--dry-run" in launches[1][0]
    assert launches[1][1] == "dry-run"


def test_backend_passes_configured_compression(qapp, monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    settings.backend_cfg.compression = "max"
    backend = BackupBackend(settings)
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (True, "{}", ""),
    )
    captured = {}
    monkeypatch.setattr(
        backend.restic,
        "backup",
        lambda *args, **kwargs: captured.update(kwargs),
    )
    backend.run_backup()
    assert captured["compression"] == "max"


def test_parse_stats_json_and_summarize_dedup():
    stdout = "scanning...\n" + json.dumps(_raw_stats()) + "\n"
    raw = _parse_stats(stdout)
    restore = _parse_stats(json.dumps(_restore_stats()))
    assert raw == _raw_stats()
    assert _parse_stats("not json") == {}
    summary = _summarize_repository_stats(raw, restore)
    assert summary["stored_bytes"] == 500
    assert summary["unique_bytes"] == 1000
    assert summary["logical_bytes"] == 4000
    assert summary["dedup_ratio"] == 4.0
    assert summary["compression_ratio"] == 2.0
    assert summary["compression_progress"] == 100.0
    assert summary["snapshots"] == 2
    assert summary["files"] == 8


def test_summarize_empty_repository_has_no_ratios():
    summary = _summarize_repository_stats(
        {"total_size": 0, "snapshots_count": 0},
        {"total_size": 0, "snapshots_count": 0},
    )
    assert summary["stored_bytes"] == 0
    assert summary["dedup_ratio"] is None
    assert summary["compression_ratio"] is None
    assert summary["snapshots"] == 0


def test_restic_stats_rejects_unknown_mode(qapp):
    runner = ResticRunner()
    with pytest.raises(ValueError, match="Unsupported restic stats mode"):
        runner.stats("/repo", "pw", "invalid")


def test_backend_chains_raw_and_restore_stats(qapp, monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    backend = BackupBackend(settings)
    modes = []
    monkeypatch.setattr(
        backend.restic,
        "stats",
        lambda repo, password, mode, options=None: modes.append(mode),
    )
    results = []
    backend.repository_stats_finished.connect(
        lambda ok, stats, message: results.append((ok, stats, message))
    )
    backend.request_repository_stats()
    assert modes == ["raw-data"]
    assert backend._stats_phase == "raw-data"

    backend._on_stats_mode_ready(_raw_stats())
    backend.restic._operation = "stats"
    backend._on_restic_finished(True, "Repository statistics updated")
    assert modes == ["raw-data", "restore-size"]
    assert backend._stats_phase == "restore-size"
    assert results == []

    backend._on_stats_mode_ready(_restore_stats())
    backend.restic._operation = "stats"
    backend._on_restic_finished(True, "Repository statistics updated")
    assert len(results) == 1
    ok, stats, message = results[0]
    assert ok is True
    assert message == ""
    assert stats["dedup_ratio"] == 4.0
    assert stats["stored_bytes"] == 500
    assert backend._stats_phase == ""


def test_backend_stats_failure_is_reported_and_reset(qapp, monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    backend = BackupBackend(settings)
    monkeypatch.setattr(backend.restic, "stats", lambda *args, **kwargs: None)
    results = []
    backend.repository_stats_finished.connect(
        lambda ok, stats, message: results.append((ok, stats, message))
    )
    backend.request_repository_stats()
    backend.restic._operation = "stats"
    backend._on_restic_finished(False, "repository is locked")
    assert results == [(False, {}, "repository is locked")]
    assert backend._stats_phase == ""
    assert backend._stats_raw == {}


def test_backend_rejects_invalid_stats_payload(qapp, monkeypatch, tmp_path):
    settings = _settings(monkeypatch, tmp_path)
    backend = BackupBackend(settings)
    monkeypatch.setattr(backend.restic, "stats", lambda *args, **kwargs: None)
    results = []
    backend.repository_stats_finished.connect(
        lambda ok, stats, message: results.append((ok, stats, message))
    )
    backend.request_repository_stats()
    backend._on_stats_mode_ready({})
    backend.restic._operation = "stats"
    backend._on_restic_finished(True, "Repository statistics updated")
    assert results[0][0] is False
    assert "invalid raw-data statistics" in results[0][2]


@pytest.mark.skipif(shutil.which("restic") is None, reason="restic not installed")
def test_backend_repository_stats_async_real_restic(qapp, monkeypatch, tmp_path):
    from PyQt6.QtCore import QEventLoop, QTimer

    settings = _settings(monkeypatch, tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "file.txt").write_text("packrat stats " * 100)
    env = dict(os.environ, RESTIC_PASSWORD="test-password")
    subprocess.run(
        ["restic", "init", "--repo", settings.backend_cfg.local_path],
        env=env,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["restic", "backup", "--repo", settings.backend_cfg.local_path, str(source)],
        env=env,
        check=True,
        capture_output=True,
    )
    backend = BackupBackend(settings)
    backend.set_password("test-password")
    results = []
    loop = QEventLoop()

    def finished(ok, stats, message):
        results.append((ok, stats, message))
        loop.quit()

    backend.repository_stats_finished.connect(finished)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    timeout.start(30000)
    try:
        backend.request_repository_stats()
        loop.exec()
    finally:
        if backend.restic.is_running():
            backend.restic.stop()
    assert len(results) == 1, "timed out waiting for repository statistics"
    ok, stats, message = results[0]
    assert ok is True, message
    assert stats["snapshots"] == 1
    assert stats["stored_bytes"] > 0
    assert stats["logical_bytes"] > 0
    assert backend._stats_phase == ""


def test_storage_page_compression_roundtrip(qapp):
    page = StoragePage(RcloneRunner())
    page.load(BackendConfig(compression="max"))
    assert page.save()["compression"] == "max"
    page._compression_combo.setCurrentIndex(page._compression_combo.findData("off"))
    assert page.save()["compression"] == "off"


def test_storage_page_stats_states(qapp):
    page = StoragePage(RcloneRunner())
    page.set_stats_loading()
    assert not page._stats_refresh_button.isEnabled()
    assert page._stored_size_value.text() == "—"
    page.set_stats(_summarize_repository_stats(_raw_stats(), _restore_stats()))
    assert page._stats_refresh_button.isEnabled()
    assert page._stored_size_value.text() == "500.0 B"
    assert page._logical_size_value.text() == "3.9 KiB"
    assert page._dedup_ratio_value.text() == "4.0×"
    assert page._compression_ratio_value.text() == "2.0×"
    assert "2 snapshots" in page._stats_status.text()
    assert "8 file entries" in page._stats_status.text()
    page.set_stats_error("boom")
    assert page._stats_refresh_button.isEnabled()
    assert "boom" in page._stats_status.text()
    assert page._stored_size_value.text() == "—"
    page.clear_stats()
    assert "Refresh to calculate" in page._stats_status.text()


def test_storage_page_stats_refresh_signal_and_scrolling(qapp):
    from PyQt6.QtWidgets import QScrollArea

    page = StoragePage(RcloneRunner())
    requested = []
    page.stats_refresh_requested.connect(lambda: requested.append(True))
    page._stats_refresh_button.click()
    assert requested == [True]
    scrolls = page.findChildren(QScrollArea)
    assert len(scrolls) == 1
    assert scrolls[0].widgetResizable()
    assert page.minimumSizeHint().height() <= 640


def test_main_window_refreshes_and_displays_repository_stats(qapp, monkeypatch, tmp_path):
    from packrat.main import MainWindow

    settings = _settings(monkeypatch, tmp_path)
    settings.first_run_done = True
    settings.close_to_tray = False
    window = MainWindow(settings)
    called = []
    monkeypatch.setattr(
        window.backend,
        "request_repository_stats",
        lambda: called.append(True),
    )
    try:
        window.backend.set_password("pw")
        window.refresh_repository_stats()
        assert called == [True]
        assert not window.storage_page._stats_refresh_button.isEnabled()
        summary = _summarize_repository_stats(_raw_stats(), _restore_stats())
        window.backend.repository_stats_finished.emit(True, summary, "")
        assert window.storage_page._stored_size_value.text() == "500.0 B"
        assert window.storage_page._stats_refresh_button.isEnabled()
        window.backend.restic._operation = "stats"
        window._on_progress(-1, "scanning...")
        assert window.overview_page._progress_text.text() == ""
    finally:
        window.tray.hide()
        window.close()
