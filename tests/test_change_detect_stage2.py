"""Tests for issue #29 stage 2: known-good tagging + pause-until-acknowledged."""

import datetime as _dt

from packrat.settings import ScheduleMode


def _summary(files=1000, new=10, changed=10, total_bytes=10**9):
    return {
        "total_files_processed": files,
        "files_new": new,
        "files_changed": changed,
        "files_unmodified": files - new - changed,
        "total_bytes_processed": total_bytes,
        "bytes_new": 10**6,
        "bytes_changed": 10**6,
    }


def _job(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.jobs import BackupJob
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.change_detection = True
    s.change_alert_pending = False
    s.last_change_status = ""
    s.last_known_good_snapshot = ""
    backend = BackupBackend(s)
    return BackupJob(s, backend), s, backend


# ------------------------------------------------------------------ settings


def test_new_settings_defaults(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    from packrat.settings import Settings

    s = Settings()
    assert s.change_alert_pending is False
    assert s.last_known_good_snapshot == ""
    assert s.pause_on_change_alert is True


def test_new_settings_persist(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    from packrat.settings import Settings

    s = Settings()
    s.change_alert_pending = True
    s.last_known_good_snapshot = "abc123def456"
    s.pause_on_change_alert = False
    s.save()
    reloaded = Settings()
    assert reloaded.change_alert_pending is True
    assert reloaded.last_known_good_snapshot == "abc123def456"
    assert reloaded.pause_on_change_alert is False


# ------------------------------------------------------------------ jobs


def test_suspicious_sets_alert_pending(qapp, monkeypatch, tmp_path):
    job, settings, _backend = _job(qapp, monkeypatch, tmp_path)
    monkeypatch.setattr("packrat.jobs.notify_error", lambda *a, **k: None)
    job.backend.restic.last_backup_summary = _summary(new=0, changed=1000)
    job.backend.restic.last_snapshot_id = "suspect1"
    job._analyze_changes()
    assert settings.change_alert_pending is True
    assert settings.last_change_status == "suspicious"


def test_ok_backup_tags_known_good(qapp, monkeypatch, tmp_path):
    job, settings, backend = _job(qapp, monkeypatch, tmp_path)
    tagged = []
    monkeypatch.setattr(backend, "tag_known_good", lambda sid: tagged.append(sid))
    job.backend.restic.last_backup_summary = _summary(new=10, changed=10)
    job.backend.restic.last_snapshot_id = "good1234"
    job._analyze_changes()
    assert settings.change_alert_pending is False
    assert tagged == ["good1234"]


def test_skipped_backup_does_not_tag(qapp, monkeypatch, tmp_path):
    job, settings, backend = _job(qapp, monkeypatch, tmp_path)
    tagged = []
    monkeypatch.setattr(backend, "tag_known_good", lambda sid: tagged.append(sid))
    job.backend.restic.last_backup_summary = _summary(files=50)
    job.backend.restic.last_snapshot_id = "skip1"
    job._analyze_changes()
    assert tagged == []
    assert settings.change_alert_pending is False


def test_suspicious_does_not_tag(qapp, monkeypatch, tmp_path):
    job, settings, backend = _job(qapp, monkeypatch, tmp_path)
    tagged = []
    monkeypatch.setattr(backend, "tag_known_good", lambda sid: tagged.append(sid))
    monkeypatch.setattr("packrat.jobs.notify_error", lambda *a, **k: None)
    job.backend.restic.last_backup_summary = _summary(new=0, changed=1000)
    job.backend.restic.last_snapshot_id = "bad1"
    job._analyze_changes()
    assert tagged == []


def test_change_detection_disabled_no_side_effects(qapp, monkeypatch, tmp_path):
    job, settings, backend = _job(qapp, monkeypatch, tmp_path)
    settings.change_detection = False
    tagged = []
    monkeypatch.setattr(backend, "tag_known_good", lambda sid: tagged.append(sid))
    job.backend.restic.last_backup_summary = _summary(new=0, changed=1000)
    job._analyze_changes()
    assert tagged == []
    assert settings.change_alert_pending is False


def test_success_notification_suppressed_when_suspicious(qapp, monkeypatch, tmp_path):
    job, settings, _backend = _job(qapp, monkeypatch, tmp_path)
    notifications = []
    monkeypatch.setattr("packrat.jobs.notify", lambda *a, **k: notifications.append(a))
    monkeypatch.setattr("packrat.jobs.notify_error", lambda *a, **k: None)
    job.backend.restic.last_backup_summary = _summary(new=0, changed=1000)
    job._analyze_changes()
    settings.save()
    # Simulate the success path in _on_operation_finished
    if settings.last_change_status != "suspicious":
        from packrat.jobs import notify

        notify("Packrat Backup", "Backup finished successfully.")
    assert notifications == []


# ------------------------------------------------------------------ scheduler


def test_scheduler_holds_due_slot_while_alert_pending(qapp):
    from packrat.scheduler import Scheduler
    from packrat.settings import ScheduleConfig

    cfg = ScheduleConfig(mode=ScheduleMode.HOURLY)
    sched = Scheduler(cfg)
    fired = []
    sched.backup_due.connect(lambda: fired.append(True))
    sched.set_alert_check(lambda: True)
    # Force the next run into the past so the tick would normally fire
    sched._next_run = _dt.datetime.now() - _dt.timedelta(minutes=5)
    sched._on_tick()
    assert fired == []
    assert sched.is_deferred() is True


def test_scheduler_fires_after_alert_acknowledged(qapp):
    from packrat.scheduler import Scheduler
    from packrat.settings import ScheduleConfig

    cfg = ScheduleConfig(mode=ScheduleMode.HOURLY)
    sched = Scheduler(cfg)
    fired = []
    sched.backup_due.connect(lambda: fired.append(True))
    alert = {"pending": True}
    sched.set_alert_check(lambda: alert["pending"])
    sched._next_run = _dt.datetime.now() - _dt.timedelta(minutes=5)
    sched._on_tick()
    assert fired == []
    alert["pending"] = False
    sched._next_run = _dt.datetime.now() - _dt.timedelta(minutes=5)
    sched._on_tick()
    assert fired == [True]


def test_scheduler_no_alert_check_fires_normally(qapp):
    from packrat.scheduler import Scheduler
    from packrat.settings import ScheduleConfig

    cfg = ScheduleConfig(mode=ScheduleMode.HOURLY)
    sched = Scheduler(cfg)
    fired = []
    sched.backup_due.connect(lambda: fired.append(True))
    sched._next_run = _dt.datetime.now() - _dt.timedelta(minutes=5)
    sched._on_tick()
    assert fired == [True]


# ------------------------------------------------------------------ backend tagging


def test_tag_known_good_noop_without_snapshot(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.last_known_good_snapshot = ""
    backend = BackupBackend(s)
    # Should not raise and should not launch anything
    backend.tag_known_good("")
    assert backend._tag_phase == ""


def test_tag_known_good_skips_when_same_snapshot(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.last_known_good_snapshot = "same123"
    backend = BackupBackend(s)
    backend.tag_known_good("same123")
    assert backend._tag_phase == ""


def test_tag_completion_updates_settings(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.last_known_good_snapshot = ""
    s.change_alert_pending = False
    backend = BackupBackend(s)
    backend._tag_new_snapshot = "newsnapshot123"
    backend._tag_old_snapshot = ""
    backend._tag_phase = "add"
    results = []
    backend.known_good_tagged.connect(lambda sid, ok: results.append((sid, ok)))
    backend._on_tag_finished(True, "Snapshot tagged")
    assert s.last_known_good_snapshot == "newsnapshot123"
    assert results == [("newsnapshot123", True)]
    assert backend._tag_phase == ""


def test_tag_add_then_remove_old(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.last_known_good_snapshot = ""
    backend = BackupBackend(s)
    backend._tag_new_snapshot = "new123"
    backend._tag_old_snapshot = "old456"
    backend._tag_phase = "add"

    launched = []

    def fake_tag(repo, password, snapshot_id, tag, add=True, options=None):
        launched.append((snapshot_id, tag, add))

    monkeypatch.setattr(backend.restic, "tag", fake_tag)
    monkeypatch.setattr(backend, "repo_location", lambda: "/tmp/repo")

    # Phase 1: add completes -> should launch remove for old snapshot
    backend._on_tag_finished(True, "ok")
    assert launched == [("old456", "known-good", False)]
    assert backend._tag_phase == "remove"

    # Phase 2: remove completes -> settings updated, signal emitted
    results = []
    backend.known_good_tagged.connect(lambda sid, ok: results.append((sid, ok)))
    backend._on_tag_finished(True, "ok")
    assert s.last_known_good_snapshot == "new123"
    assert results == [("new123", True)]


def test_tag_failure_emits_false(qapp, monkeypatch, tmp_path):
    from packrat.backend import BackupBackend
    from packrat.settings import Backend, Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    s = Settings()
    s.backend_cfg.backend = Backend.LOCAL
    s.backend_cfg.local_path = str(tmp_path / "backups")
    s.last_known_good_snapshot = ""
    backend = BackupBackend(s)
    backend._tag_new_snapshot = "new123"
    backend._tag_old_snapshot = ""
    backend._tag_phase = "add"
    results = []
    backend.known_good_tagged.connect(lambda sid, ok: results.append((sid, ok)))
    backend._on_tag_finished(False, "some error")
    assert results == [("new123", False)]
    assert s.last_known_good_snapshot == ""


# ------------------------------------------------------------------ overview UI


def test_overview_alert_banner_hidden_by_default(qapp):
    from packrat.pages.overview import OverviewPage

    page = OverviewPage()
    assert page._alert_banner.isHidden() is True


def test_overview_alert_banner_shown_when_pending(qapp):
    from packrat.pages.overview import OverviewPage

    page = OverviewPage()
    page.set_alert(True, reason="80% of files changed", known_good="abc123def456")
    assert page._alert_banner.isHidden() is False
    text = page._alert_label.text()
    assert "80% of files changed" in text
    assert "paused" in text
    assert "abc123def456" in text


def test_overview_alert_banner_hidden_after_acknowledge(qapp):
    from packrat.pages.overview import OverviewPage

    page = OverviewPage()
    page.set_alert(True, reason="mass change")
    assert page._alert_banner.isHidden() is False
    page.set_alert(False)
    assert page._alert_banner.isHidden() is True


def test_overview_acknowledge_button_emits_signal(qapp):
    from packrat.pages.overview import OverviewPage

    page = OverviewPage()
    received = []
    page.acknowledge_requested.connect(lambda: received.append(True))
    page._acknowledge_button.click()
    assert received == [True]


# ------------------------------------------------------------------ restic tag args


def test_restic_tag_add_args(qapp, monkeypatch):
    from packrat.restic import ResticRunner

    runner = ResticRunner()
    launched = {}

    def fake_launch(repo, password, args, operation, working_dir=None, options=None):
        launched["args"] = args
        launched["operation"] = operation

    monkeypatch.setattr(runner, "_launch", fake_launch)
    runner.tag("/repo", "pw", "snap123", "known-good", add=True)
    assert launched["args"] == ["tag", "--add", "known-good", "snap123"]
    assert launched["operation"] == "tag"


def test_restic_tag_remove_args(qapp, monkeypatch):
    from packrat.restic import ResticRunner

    runner = ResticRunner()
    launched = {}

    def fake_launch(repo, password, args, operation, working_dir=None, options=None):
        launched["args"] = args
        launched["operation"] = operation

    monkeypatch.setattr(runner, "_launch", fake_launch)
    runner.tag("/repo", "pw", "snap123", "known-good", add=False)
    assert launched["args"] == ["tag", "--remove", "known-good", "snap123"]
