"""Application-wide settings stored in an INI file under ~/.config."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List

from PyQt6.QtCore import QSettings

from .paths import config_dir


class ScheduleMode(Enum):
    OFF = "off"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    INTERVAL = "interval"


class Backend(Enum):
    LOCAL = "local"
    RCLONE = "rclone"


@dataclass
class BackendConfig:
    """Where backups are stored."""

    backend: Backend = Backend.LOCAL
    local_path: str = os.path.expanduser("~/.local/share/packrat/backups")
    rclone_remote: str = ""
    rclone_path: str = "packrat-backups"
    compression: str = "auto"


@dataclass
class ScheduleConfig:
    mode: ScheduleMode = ScheduleMode.OFF
    time: str = "12:00"
    weekdays: List[int] = field(default_factory=lambda: [1])
    interval_hours: int = 6
    interval_start: str = "12:00"


KEEP_WITHIN_UNITS = ("y", "m", "w", "d")


def parse_keep_within(value: str) -> tuple:
    """Split a restic duration like '1m' into (count, restic suffix)."""
    text = str(value or "").strip()
    if not text:
        return 0, "m"
    for unit in KEEP_WITHIN_UNITS:
        if text.endswith(unit) and text[: -len(unit)].isdigit():
            return int(text[: -len(unit)]), unit
    return 0, "m"


def format_keep_within(count: int, suffix: str) -> str:
    """Build a restic duration; empty string disables --keep-within."""
    count = int(count or 0)
    if count <= 0:
        return ""
    return f"{count}{suffix}"


class Settings:
    """Load/save of all Packrat options via QSettings.

    Sensible defaults are exposed as attributes so the UI and the
    backend can rely on always-populated values.
    """

    _KEYS = (
        "first_run_done",
        "folders",
        "exclude_patterns",
        "ignored_folders",
        "backend_kind",
        "local_path",
        "rclone_remote",
        "rclone_path",
        "backend_compression",
        "schedule_mode",
        "schedule_time",
        "schedule_weekdays",
        "schedule_interval_hours",
        "schedule_interval_start",
        "last_backup_time",
        "next_backup_time",
        "keep_hourly",
        "keep_daily",
        "keep_weekly",
        "keep_monthly",
        "keep_yearly",
        "keep_within",
        "schedule_paused",
        "skip_on_battery",
        "skip_on_metered",
        "auto_prune",
        "restore_refresh_minutes",
        "verify_after_backup",
        "auto_prune_interval_days",
        "cloud_connections",
        "cloud_pack_size",
        "precache_snapshots",
        "last_prune_time",
        "last_verified_time",
        "last_verified_ok",
        "last_verified_snapshot_id",
        "change_detection",
        "changed_files_threshold",
        "last_change_status",
        "change_alert_pending",
        "last_known_good_snapshot",
        "pause_on_change_alert",
    )

    def __init__(self) -> None:
        self._settings = QSettings("Packrat", "Packrat Backup")
        self.first_run_done: bool = False
        self.close_to_tray: bool = True
        self.run_at_startup: bool = True
        self.folders: List[str] = []
        self.ignored_folders: List[str] = []
        self.exclude_patterns: List[str] = [
            "~/.cache",
            "~/.local/share/Trash",
            "**/*.tmp",
        ]
        self.backend_cfg = BackendConfig()
        self.schedule = ScheduleConfig()
        self.last_backup_time: str = ""
        self.next_backup_time: str = ""
        self.keep_hourly: int = 0
        self.keep_daily: int = 7
        self.keep_weekly: int = 5
        self.keep_monthly: int = 12
        self.keep_yearly: int = 3
        self.keep_within: str = "1m"
        self.schedule_paused: bool = False
        self.skip_on_battery: bool = False
        self.skip_on_metered: bool = False
        self.auto_prune: bool = True
        self.restore_refresh_minutes: int = 60
        self.verify_after_backup: str = "sample"
        self.auto_prune_interval_days: int = 7
        self.cloud_connections: int = 8
        self.cloud_pack_size: int = 64
        self.precache_snapshots: bool = True
        self.last_prune_time: str = ""
        self.last_verified_time: str = ""
        self.last_verified_ok: bool = False
        self.last_verified_snapshot_id: str = ""
        self.change_detection: bool = True
        self.changed_files_threshold: int = 35
        self.last_change_status: str = ""
        self.change_alert_pending: bool = False
        self.last_known_good_snapshot: str = ""
        self.pause_on_change_alert: bool = True
        self._load()

    def _expand(self, path: str) -> str:
        return os.path.expanduser(path) if path else path

    def _load_interval(self, raw) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 1
        if value <= 0:
            return 1
        return value

    def _bounded_int(self, raw, default: int, low: int, high: int) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, value))

    def _load(self) -> None:
        s = self._settings
        self.first_run_done = to_bool(s.value("first_run_done", False, type=bool))
        self.close_to_tray = to_bool(s.value("close_to_tray", True, type=bool))
        self.run_at_startup = to_bool(s.value("run_at_startup", True, type=bool))
        self.folders = _decode_str_list(s.value("folders", ""))
        self.ignored_folders = _decode_str_list(s.value("ignored_folders", ""))
        raw_excludes = s.value("exclude_patterns", "", type=str)
        if raw_excludes:
            self.exclude_patterns = _decode_str_list(raw_excludes)
        else:
            self.exclude_patterns = [
                "~/.cache",
                "~/.local/share/Trash",
                "**/*.tmp",
            ]
        kind = s.value("backend_kind", Backend.LOCAL.value, type=str)
        try:
            self.backend_cfg.backend = Backend(kind)
        except ValueError:
            self.backend_cfg.backend = Backend.LOCAL
        self.backend_cfg.local_path = s.value("local_path", self.backend_cfg.local_path, type=str)
        self.backend_cfg.rclone_remote = s.value("rclone_remote", "", type=str)
        self.backend_cfg.rclone_path = s.value("rclone_path", "packrat-backups", type=str)
        compression = s.value("backend_compression", "auto", type=str)
        self.backend_cfg.compression = (
            compression if compression in ("auto", "max", "off") else "auto"
        )
        mode = s.value("schedule_mode", ScheduleMode.OFF.value, type=str)
        try:
            self.schedule.mode = ScheduleMode(mode)
        except ValueError:
            self.schedule.mode = ScheduleMode.OFF
        self.schedule.time = s.value("schedule_time", "12:00", type=str)
        self.schedule.weekdays = _decode_int_list(s.value("schedule_weekdays", "1"))
        self.schedule.interval_hours = self._load_interval(
            s.value("schedule_interval_hours", 6, type=int)
        )
        if self.schedule.interval_hours > 24 * 30:
            self.schedule.interval_hours = 24 * 30
        self.schedule.interval_start = s.value("schedule_interval_start", "12:00", type=str)
        self.last_backup_time = s.value("last_backup_time", "", type=str)
        self.next_backup_time = s.value("next_backup_time", "", type=str)
        self.keep_hourly = s.value("keep_hourly", 0, type=int)
        self.keep_daily = s.value("keep_daily", 7, type=int)
        self.keep_weekly = s.value("keep_weekly", 5, type=int)
        self.keep_monthly = s.value("keep_monthly", 12, type=int)
        self.keep_yearly = s.value("keep_yearly", 3, type=int)
        self.keep_within = s.value("keep_within", "1m", type=str)
        self.schedule_paused = to_bool(s.value("schedule_paused", False, type=bool))
        self.skip_on_battery = to_bool(s.value("skip_on_battery", False, type=bool))
        self.skip_on_metered = to_bool(s.value("skip_on_metered", False, type=bool))
        self.auto_prune = to_bool(s.value("auto_prune", True, type=bool))
        self.auto_prune_interval_days = self._load_interval(
            s.value("auto_prune_interval_days", 7, type=int)
        )
        self.restore_refresh_minutes = max(0, s.value("restore_refresh_minutes", 60, type=int))
        verify = str(s.value("verify_after_backup", "sample", type=str))
        self.verify_after_backup = verify if verify in ("off", "sample", "full") else "sample"
        self.cloud_connections = self._bounded_int(
            s.value("cloud_connections", 8, type=int), default=8, low=1, high=16
        )
        self.cloud_pack_size = self._bounded_int(
            s.value("cloud_pack_size", 64, type=int), default=64, low=16, high=128
        )
        self.precache_snapshots = to_bool(s.value("precache_snapshots", True, type=bool))
        self.last_prune_time = s.value("last_prune_time", "", type=str)
        self.last_verified_time = s.value("last_verified_time", "", type=str)
        self.last_verified_ok = to_bool(s.value("last_verified_ok", False, type=bool))
        self.last_verified_snapshot_id = s.value("last_verified_snapshot_id", "", type=str)
        self.change_detection = to_bool(s.value("change_detection", True, type=bool))
        self.changed_files_threshold = s.value("changed_files_threshold", 35, type=int)
        self.last_change_status = s.value("last_change_status", "", type=str)
        self.change_alert_pending = to_bool(s.value("change_alert_pending", False, type=bool))
        self.last_known_good_snapshot = s.value("last_known_good_snapshot", "", type=str)
        self.pause_on_change_alert = to_bool(s.value("pause_on_change_alert", True, type=bool))

    def save(self) -> None:
        s = self._settings
        s.setValue("first_run_done", self.first_run_done)
        s.setValue("close_to_tray", self.close_to_tray)
        s.setValue("run_at_startup", self.run_at_startup)
        s.setValue("folders", _encode_list(self.folders))
        s.setValue("ignored_folders", _encode_list(self.ignored_folders))
        s.setValue("exclude_patterns", _encode_list(self.exclude_patterns))
        s.setValue("backend_kind", self.backend_cfg.backend.value)
        s.setValue("local_path", self.backend_cfg.local_path)
        s.setValue("rclone_remote", self.backend_cfg.rclone_remote)
        s.setValue("rclone_path", self.backend_cfg.rclone_path)
        s.setValue("backend_compression", self.backend_cfg.compression)
        s.setValue("schedule_mode", self.schedule.mode.value)
        s.setValue("schedule_time", self.schedule.time)
        s.setValue("schedule_weekdays", _encode_list(self.schedule.weekdays))
        s.setValue("schedule_interval_hours", self.schedule.interval_hours)
        s.setValue("schedule_interval_start", self.schedule.interval_start)
        s.setValue("last_backup_time", self.last_backup_time)
        s.setValue("next_backup_time", self.next_backup_time)
        s.setValue("keep_hourly", self.keep_hourly)
        s.setValue("keep_daily", self.keep_daily)
        s.setValue("keep_weekly", self.keep_weekly)
        s.setValue("keep_monthly", self.keep_monthly)
        s.setValue("keep_yearly", self.keep_yearly)
        s.setValue("keep_within", self.keep_within)
        s.setValue("schedule_paused", self.schedule_paused)
        s.setValue("skip_on_battery", self.skip_on_battery)
        s.setValue("skip_on_metered", self.skip_on_metered)
        s.setValue("auto_prune", self.auto_prune)
        s.setValue("auto_prune_interval_days", self.auto_prune_interval_days)
        s.setValue("restore_refresh_minutes", self.restore_refresh_minutes)
        s.setValue("verify_after_backup", self.verify_after_backup)
        s.setValue("cloud_connections", self.cloud_connections)
        s.setValue("cloud_pack_size", self.cloud_pack_size)
        s.setValue("precache_snapshots", self.precache_snapshots)
        s.setValue("last_prune_time", self.last_prune_time)
        s.setValue("last_verified_time", self.last_verified_time)
        s.setValue("last_verified_ok", self.last_verified_ok)
        s.setValue("last_verified_snapshot_id", self.last_verified_snapshot_id)
        s.setValue("change_detection", self.change_detection)
        s.setValue("changed_files_threshold", self.changed_files_threshold)
        s.setValue("last_change_status", self.last_change_status)
        s.setValue("change_alert_pending", self.change_alert_pending)
        s.setValue("last_known_good_snapshot", self.last_known_good_snapshot)
        s.setValue("pause_on_change_alert", self.pause_on_change_alert)
        s.sync()

    def add_folder(self, path: str) -> None:
        expanded = self._expand(path)
        if expanded and expanded not in self.folders:
            self.folders.append(expanded)

    def remove_folder(self, path: str) -> None:
        self.folders = [f for f in self.folders if f != path]

    def backend_summary(self) -> str:
        if self.backend_cfg.backend is Backend.LOCAL:
            return self._expand(self.backend_cfg.local_path)
        remote = self.backend_cfg.rclone_remote
        sub = self.backend_cfg.rclone_path.strip("/")
        return f"{remote}:{sub}" if remote else "not configured"

    def is_backend_configured(self) -> bool:
        if self.backend_cfg.backend is Backend.LOCAL:
            return bool(self._expand(self.backend_cfg.local_path))
        return bool(self.backend_cfg.rclone_remote)


def to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("1", "true", "yes")


def _to_str_list(raw) -> List[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item).strip()]
    return [item.strip() for item in str(raw).split(",") if item.strip()]


def _encode_list(values) -> str:
    """Encode a list as a JSON array so entries may contain commas."""
    import json

    return json.dumps([str(item) for item in values or []])


def _decode_str_list(raw) -> List[str]:
    """Decode a JSON-encoded list, migrating legacy comma-joined values."""
    import json

    if isinstance(raw, list):
        return [str(item) for item in raw if str(item).strip()]
    text = str(raw or "").strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            return _to_str_list(text)
        if isinstance(parsed, list):
            return [str(item) for item in parsed if str(item).strip()]
        return []
    return _to_str_list(text)


def _decode_int_list(raw) -> List[int]:
    """Decode a JSON-encoded int list, migrating legacy comma-joined values."""
    import json

    if isinstance(raw, list):
        return _to_int_list(raw)
    text = str(raw or "").strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            return _to_int_list(text)
        if isinstance(parsed, list):
            return _to_int_list(parsed)
        return []
    return _to_int_list(text)


def _to_int_list(raw) -> List[int]:
    if isinstance(raw, list):
        values = raw
    else:
        values = str(raw).split(",")
    result: List[int] = []
    for item in values:
        try:
            result.append(int(str(item)))
        except ValueError:
            continue
    return result


def default_config_path() -> Path:
    return config_dir() / "packrat.conf"


def _autostart_exec() -> str:
    """Best-effort command line for the autostart entry."""
    import shutil
    import sys

    exe = shutil.which("packrat")
    if exe:
        return f"{exe} --tray"
    python = sys.executable or "python3"
    return f"{python} -m packrat --tray"


def update_autostart(run_at_startup: bool) -> bool:
    """Install or remove the autostart .desktop entry for the tray agent."""
    autostart = (
        Path(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))) / "autostart"
    )
    target = autostart / "io.github.setzor.PackratBackup.desktop"
    try:
        if not run_at_startup:
            if target.exists():
                target.unlink()
            return True
        autostart.mkdir(parents=True, exist_ok=True)
        entry = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Packrat Backup\n"
            f"Exec={_autostart_exec()}\n"
            "Icon=io.github.setzor.PackratBackup\n"
            "Terminal=false\n"
            "X-KDE-autostart-after=panel\n"
            "Categories=System;FileTools;Archiving;Backup;\n"
        )
        if not target.exists() or target.read_text() != entry:
            target.write_text(entry)
        return True
    except OSError:
        return False
