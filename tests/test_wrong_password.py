"""Recovery when the stored password does not match the repository (exit 12).

restic's "Fatal: wrong password or no key found" used to surface as a raw
JSON blob on every scheduled backup, with no way out — re-running the
wizard stores a new password but cannot re-encrypt an existing repository.
Now the message is human-readable and the app offers a guided recovery.
"""

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QInputDialog, QMessageBox

from packrat.backend import BackupBackend
from packrat.main import MainWindow
from packrat.passwords import load_password
from packrat.restic import _result_message, is_wrong_password
from packrat.settings import Backend, Settings

EXIT12_STDERR = (
    '{"message_type":"exit_error","code":12,"message":"Fatal: wrong password or no key found"}\n'
)


# ------------------------------------------------------------- restic layer
def test_is_wrong_password_matches_raw_and_json():
    assert is_wrong_password("Fatal: wrong password or no key found")
    assert is_wrong_password(EXIT12_STDERR)
    assert is_wrong_password("Backup failed (exit 12): Fatal: wrong password or no key found")


def test_is_wrong_password_ignores_other_errors():
    assert not is_wrong_password("Fatal: repository does not exist")
    assert not is_wrong_password("repository is already locked")
    assert not is_wrong_password("")


def test_result_message_exit12_is_human_readable():
    msg = _result_message("backup", False, 12, EXIT12_STDERR, repo="rclone:x:y")
    assert msg == "Backup failed (exit 12): Fatal: wrong password or no key found"
    assert "{" not in msg
    assert "exit_error" not in msg


def test_result_message_failure_labels_not_nonsensical():
    assert _result_message("backup", False, 1, "boom").startswith("Backup failed (exit 1)")
    assert _result_message("prune", False, 11, "").startswith("Cleanup failed (exit 11)")
    assert _result_message("snapshots", False, 1, "boom").startswith(
        "Snapshot listing failed (exit 1)"
    )


# ------------------------------------------------------------- backend layer
@pytest.fixture()
def backend(qapp):
    settings = Settings()
    settings.backend_cfg.backend = Backend.RCLONE
    settings.backend_cfg.rclone_remote = "google-drive"
    settings.backend_cfg.rclone_path = "packrat-backups"
    return BackupBackend(settings)


def test_verify_password_ok(backend, monkeypatch):
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (True, "{}", ""),
    )
    ok, detail = backend.verify_password("correct-horse")
    assert ok is True
    assert detail == ""


def test_verify_password_wrong(backend, monkeypatch):
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (
            False,
            "",
            "Fatal: wrong password or no key found",
        ),
    )
    ok, detail = backend.verify_password("nope-nope")
    assert ok is False
    assert is_wrong_password(detail)


def test_set_password_invalidates_repo_probe(backend):
    backend.set_password("same")
    backend._repo_probe = ("rclone:google-drive:packrat-backups", True)
    backend.set_password("same")
    assert backend._repo_probe is not None
    backend.set_password("different-password")
    assert backend._repo_probe is None


# ------------------------------------------------------------- UI layer
@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings = Settings()
    settings.first_run_done = True
    settings.folders = [str(tmp_path)]
    settings.backend_cfg.backend = Backend.LOCAL
    settings.backend_cfg.local_path = str(tmp_path / "backups")
    win = MainWindow(settings)
    win.backend.set_password("stale-password")
    yield win
    win.tray.hide()
    win.close()


def _questions(monkeypatch, answers):
    calls = []

    def fake_question(*args, **kwargs):
        calls.append(str(args[2]) if len(args) > 2 else "")
        return answers[len(calls) - 1] if len(calls) <= len(answers) else answers[-1]

    monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))
    return calls


def test_job_finished_wrong_password_offers_recovery(window, monkeypatch):
    handled = []
    monkeypatch.setattr(
        window, "_handle_wrong_password", lambda msg, retry=None: handled.append(msg)
    )
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    window.job.last_operation = "backup"
    window._on_job_finished(False, "Backup failed (exit 12): Fatal: wrong password or no key found")
    assert len(handled) == 1

    window.job.last_operation = "backup"
    window._on_job_finished(False, "Backup failed (exit 1): boom")
    assert len(handled) == 1


def test_recovery_stores_verified_password_and_retries(window, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _questions(monkeypatch, [QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(
        QInputDialog, "getText", staticmethod(lambda *a, **k: ("original-password", True))
    )
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (True, "{}", ""),
    )
    retried = []

    window._handle_wrong_password(
        "Backup failed (exit 12): Fatal: wrong password or no key found",
        retry=lambda: retried.append(True),
    )

    assert window.backend._password == "original-password"
    assert load_password() == "original-password"
    assert retried == [True]


def test_recovery_rejected_password_asks_again(window, monkeypatch):
    _questions(monkeypatch, [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No])
    monkeypatch.setattr(
        QInputDialog, "getText", staticmethod(lambda *a, **k: ("wrong-again-1", True))
    )
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (
            False,
            "",
            "Fatal: wrong password or no key found",
        ),
    )
    retried = []

    window._handle_wrong_password(
        "Backup failed (exit 12): Fatal: wrong password or no key found",
        retry=lambda: retried.append(True),
    )

    assert retried == []
    assert window.backend._password == "stale-password"


def test_wizard_warns_when_password_cannot_open_existing_repo(window, monkeypatch):
    questions = _questions(monkeypatch, [QMessageBox.StandardButton.No])
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (
            False,
            "",
            "Fatal: wrong password or no key found",
        ),
    )
    window._warn_if_wizard_password_mismatch("brand-new-password")
    assert len(questions) == 1
    assert "different password" in questions[0]


def test_wizard_quiet_when_password_matches_or_repo_missing(window, monkeypatch):
    questions = _questions(monkeypatch, [])
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (True, "{}", ""),
    )
    window._warn_if_wizard_password_mismatch("same-password")
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (
            False,
            "",
            "Fatal: repository does not exist",
        ),
    )
    window._warn_if_wizard_password_mismatch("any-password")
    assert questions == []


def test_operation_finished_routes_wrong_password_to_recovery(window, monkeypatch):
    handled = []
    monkeypatch.setattr(
        window, "_handle_wrong_password", lambda msg, retry=None: handled.append((msg, retry))
    )
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    msg = "Snapshot listing failed (exit 12): Fatal: wrong password or no key found"
    dry = "Backup preview failed (exit 12): Fatal: wrong password or no key found"
    ls = "Snapshot contents listing failed (exit 12): Fatal: wrong password or no key found"

    window._on_operation_finished("snapshots", False, msg)
    window._on_operation_finished("dry-run", False, dry)
    window._on_operation_finished("ls", False, ls)

    assert [h[0] for h in handled] == [msg, dry, ls]
    assert all(h[1] is not None for h in handled)

    window._on_operation_finished("snapshots", False, "Snapshot listing failed (exit 1): boom")
    assert len(handled) == 3


def test_handle_wrong_password_runs_retry_after_accepted_password(window, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _questions(monkeypatch, [QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(
        QInputDialog, "getText", staticmethod(lambda *a, **k: ("original-password", True))
    )
    monkeypatch.setattr(
        "packrat.backend.Restic.run",
        lambda args, timeout=300, password="", options=None: (True, "{}", ""),
    )
    retried = []
    window._handle_wrong_password(
        "Backup failed (exit 12): Fatal: wrong password or no key found",
        retry=lambda: retried.append(True),
    )
    assert window.backend._password == "original-password"
    assert retried == [True]
