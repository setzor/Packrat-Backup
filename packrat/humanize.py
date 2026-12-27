"""Human-friendly time and status strings for the UI."""

from __future__ import annotations

import datetime as _dt
import re
from typing import Optional


def describe_past(when: Optional[_dt.datetime], now: Optional[_dt.datetime] = None) -> str:
    """'just now', '5 minutes ago', '3 hours ago', '2 days ago', …"""
    if when is None:
        return "never"
    now = now or _dt.datetime.now()
    seconds = (now - when).total_seconds()
    if seconds < 0:
        seconds = 0
    if seconds < 45:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    if days < 7:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 30:
        weeks = days // 7
        return f"{weeks} week{'s' if weeks != 1 else ''} ago"
    if days < 365:
        months = days // 30
        return f"{months} month{'s' if months != 1 else ''} ago"
    years = days // 365
    return f"{years} year{'s' if years != 1 else ''} ago"


def describe_future(when: Optional[_dt.datetime], now: Optional[_dt.datetime] = None) -> str:
    """'in 5 minutes', 'tomorrow at 09:00', 'on Monday at 12:00', 'on 3 Jan at 02:00'."""
    if when is None:
        return "not scheduled"
    now = now or _dt.datetime.now()
    seconds = (when - now).total_seconds()
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        return "any moment now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"in {minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    if hours < 24 and when.date() == now.date():
        return f"today at {when.strftime('%H:%M')}"
    tomorrow = (now + _dt.timedelta(days=1)).date()
    if when.date() == tomorrow:
        return f"tomorrow at {when.strftime('%H:%M')}"
    within_a_week = seconds < 7 * 24 * 3600
    if within_a_week:
        return f"on {when.strftime('%A')} at {when.strftime('%H:%M')}"
    return f"on {when.strftime('%-d %b')} at {when.strftime('%H:%M')}"


def _parse_snapshot_time(value: str) -> Optional[_dt.datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    match = re.match(r"^(.*?\.\d{6})\d*(Z|[+-]\d{2}:?\d{2})?$", text)
    if match:
        text = match.group(1) + (match.group(2) or "")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return _dt.datetime.fromisoformat(text)
    except ValueError:
        return None


def snapshot_timestamp(value: str) -> float:
    """Numeric chronological sort key for a restic snapshot timestamp."""
    parsed = _parse_snapshot_time(value)
    if parsed is None:
        return float("-inf")
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return float("-inf")


def format_snapshot_time(value: str) -> str:
    """'2026-09-28T12:34:56.123456+02:00' -> '28 Sep 2026, 12:34'."""
    if not value:
        return "unknown date"
    parsed = _parse_snapshot_time(value)
    if parsed is None:
        return value
    return parsed.strftime("%-d %b %Y, %H:%M")


def backup_status(
    last_backup: Optional[_dt.datetime],
    scheduled_next: Optional[_dt.datetime],
    paused: bool = False,
    now: Optional[_dt.datetime] = None,
    cfg=None,
) -> dict:
    """Derive badge state for the overview page.

    Returns {state, label} where state is one of ok / warn / error / info.

    With a schedule configured (``cfg``), "missed" means the most recent
    scheduled slot is newer than the last completed backup — i.e. the same
    rule as :meth:`Scheduler.missed_backup`. A fixed "older than 24h" window
    would false-alarm mid-week on a weekly schedule (e.g. Sunday 01:00 slot
    shown as "missed" on Saturday).
    """
    from .scheduler import previous_run_time
    from .settings import ScheduleMode

    now = now or _dt.datetime.now()
    if paused:
        return {"state": "info", "label": "Backups paused"}
    if last_backup is None:
        return {"state": "warn", "label": "Not backed up yet"}
    if cfg is not None and cfg.mode is not ScheduleMode.OFF:
        due = previous_run_time(cfg, now)
        if due is not None:
            if last_backup >= due:
                return {"state": "ok", "label": "Backups are up to date"}
            earlier_due = previous_run_time(cfg, due - _dt.timedelta(seconds=1))
            if earlier_due is not None and last_backup < earlier_due:
                return {"state": "error", "label": "Backup overdue"}
            return {"state": "warn", "label": "Missed a scheduled backup"}
    age_hours = (now - last_backup).total_seconds() / 3600
    if scheduled_next is None:
        # No schedule: judge freshness on a 3-day window
        if age_hours <= 72:
            return {"state": "ok", "label": "Backups are up to date"}
        if age_hours <= 24 * 14:
            return {"state": "warn", "label": "Last backup is getting old"}
        return {"state": "error", "label": "Backup overdue"}
    # With a schedule: green until shortly after the next run is due
    if age_hours <= 24:
        return {"state": "ok", "label": "Backups are up to date"}
    if age_hours <= 24 * 7:
        return {"state": "warn", "label": "Missed a scheduled backup"}
    return {"state": "error", "label": "Backup overdue"}


def schedule_summary(mode, time_text: str, weekdays, interval_hours: int = 0) -> str:
    """Short human sentence for the schedule, e.g. 'Daily at 12:00'."""
    from .settings import ScheduleMode

    if mode is ScheduleMode.OFF:
        return "Manual backups only"
    if mode is ScheduleMode.HOURLY:
        return "Hourly"
    if mode is ScheduleMode.INTERVAL:
        try:
            hours = max(1, int(interval_hours or 6))
        except (TypeError, ValueError):
            hours = 6
        if hours % 24 == 0:
            return f"Every {hours // 24} day(s)"
        return f"Every {hours} hours"
    if mode is ScheduleMode.DAILY:
        return f"Daily at {time_text}"
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    picked = ", ".join(names[d] for d in sorted(set(weekdays or [])) if 0 <= d <= 6)
    if picked:
        return f"Weekly on {picked} at {time_text}"
    return f"Weekly at {time_text}"
