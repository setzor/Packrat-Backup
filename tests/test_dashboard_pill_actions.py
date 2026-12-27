import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMessageBox

from packrat.main import MainWindow
from packrat.pages.overview import OverviewPage
from packrat.settings import ScheduleMode, Settings
from packrat.widgets import StatusBadge


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings = Settings()
    settings.first_run_done = True
    settings.close_to_tray = True
    settings.folders = [str(tmp_path)]
    settings.backend_cfg.local_path = str(tmp_path / "repo")
    settings.last_backup_time = "2026-12-01T12:00:00"
    settings.change_alert_pending = False
    settings.last_change_status = ""
    settings.schedule_paused = False
    monkeypatch.setattr(QTimer, "singleShot", staticmethod(lambda *args, **kwargs: None))
    win = MainWindow(settings)
    win.backend.set_password("test-password")
    yield win
    win.tray.hide()
    win.close()


def _capture_information(monkeypatch):
    messages = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, _title, text: messages.append(text)),
    )
    return messages


def test_status_badge_emits_click_and_shows_pointer(qapp):
    badge = StatusBadge("Backup overdue", "error")
    clicks = []
    badge.clicked.connect(lambda: clicks.append(True))
    QTest.mouseClick(badge, Qt.MouseButton.LeftButton)
    assert clicks == [True]
    assert badge.cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert "Click" in badge.toolTip()


def test_overview_badge_emits_current_label_including_running(qapp):
    page = OverviewPage()
    labels = []
    page.badge_clicked.connect(labels.append)
    page.set_state("last", "next", "destination", False, badge_label="Backup overdue")
    QTest.mouseClick(page._badge, Qt.MouseButton.LeftButton)
    page.set_state("last", "next", "destination", True, badge_label="Backup overdue")
    QTest.mouseClick(page._badge, Qt.MouseButton.LeftButton)
    assert labels == ["Backup overdue", "Running"]
    assert "Running" in page._badge.toolTip()


def test_up_to_date_pill_shows_all_good_details(window, monkeypatch):
    messages = _capture_information(monkeypatch)
    window.settings.schedule.mode = ScheduleMode.DAILY
    window.overview_page.badge_clicked.emit("Backups are up to date")
    assert len(messages) == 1
    assert "All good" in messages[0]
    assert "Last backup: 2026-12-01 12:00" in messages[0]
    assert "Next backup:" in messages[0]


def test_running_pill_shows_current_progress_without_starting_backup(window, monkeypatch):
    messages = _capture_information(monkeypatch)
    starts = []
    monkeypatch.setattr(window, "start_backup", lambda: starts.append(True))
    window._backup_progress_percent = 42
    window._backup_progress_message = "halfway through the files"
    window.overview_page.badge_clicked.emit("Running")
    assert starts == []
    assert "42%" in messages[0]
    assert "halfway through the files" in messages[0]


def test_paused_pill_cancel_and_resume(window, monkeypatch):
    answers = iter([False, True])
    confirmations = []
    resumes = []
    monkeypatch.setattr(
        window,
        "_confirm_action",
        lambda title, text, action: confirmations.append((title, text, action)) or next(answers),
    )
    monkeypatch.setattr(window, "_on_tray_pause", lambda paused: resumes.append(paused))
    window.overview_page.badge_clicked.emit("Backups paused")
    window.overview_page.badge_clicked.emit("Backups paused")
    assert resumes == [False]
    assert [call[2] for call in confirmations] == ["Resume", "Resume"]


def test_paused_resume_updates_settings_scheduler_and_tray(window, monkeypatch):
    window.settings.schedule_paused = True
    window.scheduler.set_paused(True)
    window.tray._pause_action.setChecked(True)
    monkeypatch.setattr(window, "_confirm_action", lambda title, text, action: True)
    window.overview_page.badge_clicked.emit("Backups paused")
    assert window.settings.schedule_paused is False
    assert window.scheduler.is_paused() is False
    assert window.tray._pause_action.isChecked() is False


def test_not_backed_up_pill_opens_wizard_when_setup_is_incomplete(window, monkeypatch):
    wizard = []
    confirmations = []
    window.settings.first_run_done = False
    monkeypatch.setattr(window, "_run_first_run_wizard", lambda: wizard.append(True))
    monkeypatch.setattr(window, "_confirm_backup_now", lambda reason: confirmations.append(reason))
    window.overview_page.badge_clicked.emit("Not backed up yet")
    assert wizard == [True]
    assert confirmations == []


def test_not_backed_up_pill_offers_backup_when_setup_is_complete(window, monkeypatch):
    confirmations = []
    monkeypatch.setattr(window, "_confirm_backup_now", lambda reason: confirmations.append(reason))
    window.overview_page.badge_clicked.emit("Not backed up yet")
    assert confirmations == ["No completed backup was found."]


@pytest.mark.parametrize(
    ("label", "mode", "expected"),
    [
        ("Missed a scheduled backup", ScheduleMode.OFF, "scheduled backup slot was missed"),
        ("Last backup is getting old", ScheduleMode.OFF, "more than 3 days old"),
        ("Backup overdue", ScheduleMode.OFF, "over 14 days"),
        ("Backup overdue", ScheduleMode.DAILY, "At least two scheduled backup slots"),
    ],
)
def test_warning_pills_offer_backup_with_context(window, monkeypatch, label, mode, expected):
    confirmations = []
    window.settings.schedule.mode = mode
    monkeypatch.setattr(window, "_confirm_backup_now", lambda reason: confirmations.append(reason))
    window.overview_page.badge_clicked.emit(label)
    assert len(confirmations) == 1
    assert expected in confirmations[0]


def test_backup_confirmation_cancel_and_accept(window, monkeypatch):
    answers = iter([False, True])
    confirmations = []
    starts = []
    monkeypatch.setattr(
        window,
        "_confirm_action",
        lambda title, text, action: confirmations.append((title, text, action)) or next(answers),
    )
    monkeypatch.setattr(window, "start_backup", lambda: starts.append(True))
    window._confirm_backup_now("Backup overdue.")
    window._confirm_backup_now("Backup overdue.")
    assert starts == [True]
    assert confirmations[0][2] == "Back Up Now"
    assert "Last backup: 2026-12-01 12:00" in confirmations[0][1]


def test_unusual_changes_pill_cancel_shows_details_without_backup(window, monkeypatch):
    confirmations = []
    starts = []
    window.settings.change_alert_pending = True
    window.settings.last_change_status = "suspicious"
    window.settings.last_known_good_snapshot = "abc123def456"
    monkeypatch.setattr(
        "packrat.change_detect.latest_result",
        lambda: {"reason": "80% of files changed"},
    )
    monkeypatch.setattr(
        window,
        "_confirm_action",
        lambda title, text, action: confirmations.append((title, text, action)) or False,
    )
    monkeypatch.setattr(window, "start_backup", lambda: starts.append(True))
    window.overview_page.badge_clicked.emit("Unusual changes detected!")
    assert window.settings.change_alert_pending is True
    assert starts == []
    assert confirmations[0][2] == "Acknowledge"
    assert "80% of files changed" in confirmations[0][1]
    assert "abc123def456" in confirmations[0][1]


def test_unusual_changes_pill_acknowledge_clears_alert(window, monkeypatch):
    recomputes = []
    window.settings.change_alert_pending = True
    window.settings.last_change_status = "suspicious"
    monkeypatch.setattr("packrat.change_detect.latest_result", lambda: {"reason": "mass change"})
    monkeypatch.setattr(window, "_confirm_action", lambda title, text, action: True)
    monkeypatch.setattr(window.scheduler, "recompute", lambda: recomputes.append(True))
    monkeypatch.setattr(window, "_refresh_overview", lambda: None)
    monkeypatch.setattr(window, "_refresh_history", lambda: None)
    monkeypatch.setattr(window.tray, "show_message", lambda *args: None)
    window.overview_page.badge_clicked.emit("Unusual changes detected!")
    assert window.settings.change_alert_pending is False
    assert window.settings.last_change_status == ""
    assert recomputes == [True]


def test_action_dialog_defaults_to_cancel(window, monkeypatch):
    seen = {}

    def normalized(button):
        return button.text().replace("&", "")

    def fake_exec(box):
        seen["default"] = normalized(box.defaultButton())
        seen["buttons"] = [normalized(button) for button in box.buttons()]
        return 0

    def fake_clicked_button(box):
        return next(button for button in box.buttons() if normalized(button) == "Cancel")

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", fake_clicked_button)
    assert window._confirm_action("Title", "Text", "Back Up Now") is False
    assert seen["default"] == "Cancel"
    assert "Back Up Now" in seen["buttons"]
    assert "Cancel" in seen["buttons"]
