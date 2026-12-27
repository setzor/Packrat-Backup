"""Unified backup backend: local folders or rclone remotes.

Translates the user's settings into a restic repository location and
exposes high-level operations used by the UI and the scheduler.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
from subprocess import SubprocessError
from typing import Optional, Tuple

from PyQt6.QtCore import QObject, pyqtSignal

from .rclone import RcloneRunner, config_locked_message, is_config_locked
from .restic import (
    Restic,
    ResticProcessError,
    ResticRunner,
    _clean_stderr,
    _summarize_repository_stats,
    keep_args_from_settings,
)
from .settings import Backend, Settings

log = logging.getLogger(__name__)


class BackendError(RuntimeError):
    pass


class BackupBackend(QObject):
    """Facade over restic + (optionally) rclone."""

    operation_finished = pyqtSignal(str, bool, str)  # operation, success, message
    progress = pyqtSignal(int, str)
    snapshots_ready = pyqtSignal(list)
    remotes_ready = pyqtSignal(list)
    files_ready = pyqtSignal(list)
    check_finished = pyqtSignal(bool, str)
    verify_finished = pyqtSignal(bool, str)
    dry_run_ready = pyqtSignal(dict)
    known_good_tagged = pyqtSignal(str, bool)  # snapshot_id, success
    repository_stats_finished = pyqtSignal(bool, dict, str)

    def __init__(self, settings: Settings, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.restic = ResticRunner(self)
        self.rclone = RcloneRunner(self)
        self._password = ""
        self._initing_for_backup = False
        self._initing_for_preview = False
        self._repo_probe: Optional[tuple] = None
        self._snapshot_count: Optional[int] = None
        self._tag_new_snapshot: str = ""
        self._tag_old_snapshot: str = ""
        self._tag_phase: str = ""
        self._stats_phase: str = ""
        self._stats_raw: dict = {}
        self._stats_restore: dict = {}
        self.restic.finished.connect(self._on_restic_finished)
        self.restic.progress.connect(self.progress)
        self.restic.snapshots_listed.connect(self._on_snapshots)
        self.restic.files_listed.connect(self._on_files)
        self.rclone.remotes_listed.connect(self._on_remotes)
        self.restic.dry_run_ready.connect(self._on_dry_run_ready)
        self.restic.stats_ready.connect(self._on_stats_mode_ready)

    def _backup_excludes(self) -> list:
        excludes = list(self.settings.exclude_patterns)
        excludes.extend(os.path.expanduser(f) for f in self.settings.ignored_folders)
        return excludes

    # ------------------------------------------------------------------ helpers
    def set_password(self, password: str) -> None:
        if password != self._password:
            # A changed password must re-probe the repository: the cached
            # probe was made with the previous password.
            self._repo_probe = None
        self._password = password

    def has_password(self) -> bool:
        return bool(self._password)

    def repo_location(self) -> str:
        cfg = self.settings.backend_cfg
        if cfg.backend is Backend.LOCAL:
            return os.path.expanduser(cfg.local_path)
        remote = cfg.rclone_remote
        if not remote:
            raise BackendError("No rclone remote configured")
        sub = cfg.rclone_path.strip("/")
        if not sub:
            raise BackendError("No rclone repository folder configured for this remote")
        return f"rclone:{remote}:{sub}"

    def is_configured(self) -> bool:
        try:
            return bool(self.repo_location())
        except BackendError:
            return False

    def prepare(self) -> None:
        """Ensure the destination directory/repository exists."""
        cfg = self.settings.backend_cfg
        if cfg.backend is Backend.LOCAL:
            path = os.path.expanduser(cfg.local_path)
            os.makedirs(path, exist_ok=True)

    def cloud_options(self) -> dict:
        """Tuning applied to restic invocations on rclone repositories (#64)."""
        if self.settings.backend_cfg.backend is not Backend.RCLONE:
            return {}
        return {
            "connections": self.settings.cloud_connections,
            "transfers": self.settings.cloud_connections,
            "pack_size": self.settings.cloud_pack_size,
        }

    def init_repository(self) -> None:
        self.prepare()

    def _terminate_orphan_rclone_serves(self) -> None:
        """Kill leftover ``rclone serve restic --stdio`` processes.

        When a backup is hard-killed, restic dies but its rclone child can
        keep flushing buffered uploads for several seconds — recreating the
        very files a repository reset just purged. Best effort only.
        """
        import subprocess

        from .tools import rclone_path

        binary = rclone_path()
        if not binary:
            return
        me = str(os.getpid())
        try:
            result = subprocess.run(
                ["pgrep", "-f", "serve restic --stdio"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            pids = []
            for pid in result.stdout.split():
                if not pid.isdigit() or pid == me:
                    continue
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as fh:
                        cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
                except OSError:
                    continue
                if "rclone" not in cmdline or "pgrep" in cmdline or "sh -c" in cmdline:
                    continue
                pids.append(pid)
            for pid in pids:
                try:
                    subprocess.run(["kill", "-TERM", pid], timeout=5, check=False)
                except subprocess.SubprocessError:
                    continue
            if pids:
                import time

                time.sleep(3)
        except (OSError, subprocess.SubprocessError):
            return

    def reset_repository_sync(self) -> Tuple[bool, str]:
        """Nuclear reset when there are provably zero snapshots.

        Purge the whole repository folder on the remote (or remove it
        locally) and re-run ``restic init``. Unlike prune, this cannot be
        defeated by orphaned indexes, unindexed packs or leftover tmp
        files — nothing survives. Only call after confirming the
        repository has no snapshots. Returns (ok, detail).
        """
        import shutil
        import subprocess

        from .tools import rclone_path

        cfg = self.settings.backend_cfg
        if cfg.backend is Backend.RCLONE:
            self._terminate_orphan_rclone_serves()
            binary = rclone_path()
            binary = rclone_path()
            if not binary:
                return False, "rclone binary not found"
            target = f"{cfg.rclone_remote}:{cfg.rclone_path.strip('/')}"
            try:
                result = subprocess.run(
                    [binary, "--ask-password=false", "purge", target, "-v"],
                    capture_output=True,
                    text=True,
                    timeout=3600,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return False, str(exc)
            if is_config_locked(result.stderr or ""):
                return False, config_locked_message()
            probe = subprocess.run(
                [binary, "--ask-password=false", "lsd", target],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            if probe.returncode == 0:
                return False, _clean_stderr(result.stderr or "purge left the directory behind")
        else:
            path = os.path.expanduser(cfg.local_path)
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
        ok, _, stderr = Restic.run(
            ["--repo", self.repo_location(), "init", "--repository-version", "2"],
            timeout=300,
            password=self._password,
            options=self.cloud_options(),
        )
        if not ok:
            return False, _clean_stderr(stderr)
        self._repo_probe = None
        return True, ""

    def delete_interrupted_tmp_files(self) -> Tuple[bool, str]:
        """Delete abandoned ``-tmp-`` pack files left by killed backups.

        restic writes packs under a temporary ``<id>-tmp-<n>`` name and
        renames them only after a complete upload. No restic command
        (prune, check) removes files that were mid-upload when the process
        was killed, so they linger in ``data/`` forever; this removes them.
        """
        import subprocess

        from .tools import rclone_path

        cfg = self.settings.backend_cfg
        if cfg.backend is Backend.RCLONE:
            binary = rclone_path()
            if not binary:
                return False, "rclone binary not found"
            target = f"{cfg.rclone_remote}:{cfg.rclone_path.strip('/')}/data"
            try:
                result = subprocess.run(
                    [
                        binary,
                        "--ask-password=false",
                        "delete",
                        target,
                        "--include",
                        "*-tmp-*",
                        "-v",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return False, str(exc)
            if result.returncode != 0:
                stderr = result.stderr or ""
                if is_config_locked(stderr):
                    return False, config_locked_message()
                return False, _clean_stderr(stderr)
            return True, ""
        path = os.path.join(os.path.expanduser(cfg.local_path), "data")
        if not os.path.isdir(path):
            return True, ""
        import glob

        pattern = os.path.join(path, "*", "*-tmp-*")
        for entry in glob.glob(pattern):
            try:
                os.remove(entry)
            except OSError:
                continue
        return True, ""

    def remove_stale_lock(self) -> Tuple[bool, str]:
        """Run `restic unlock` synchronously to remove stale locks.

        Stale locks are left behind when a backup is killed mid-run; every
        later restic operation then fails with exit 11. Returns (ok, detail).
        """
        repo = self.repo_location()
        ok, _, stderr = Restic.run(
            ["--repo", repo, "unlock", "--remove-all"],
            timeout=120,
            password=self._password,
            options=self.cloud_options(),
        )
        detail = _clean_stderr(stderr)
        return ok, detail
        self.restic.init(self.repo_location(), self._password, options=self.cloud_options())

    def _start_backup_run(self, dry_run: bool = False) -> None:
        self.restic.backup(
            self.repo_location(),
            self._password,
            self.settings.folders,
            self._backup_excludes(),
            dry_run=dry_run,
            options=self.cloud_options(),
            compression=self.settings.backend_cfg.compression,
        )

    def run_backup(self) -> None:
        if not self.settings.folders:
            raise BackendError("No folders selected to back up")
        self.prepare()
        if not self._repo_exists():
            self.restic.init(self.repo_location(), self._password, options=self.cloud_options())
            self._initing_for_backup = True
            return
        self._start_backup_run()

    def preview_backup(self) -> None:
        """Dry-run the next backup and report what would be uploaded (#19).

        A missing repository is created first (like a real backup does), so
        the estimate works on the very first run instead of dying on restic
        exit 10; the dry-run then reports everything as new data.
        """
        if not self.settings.folders:
            raise BackendError("No folders selected to back up")
        self.prepare()
        if not self._repo_exists():
            self.restic.init(self.repo_location(), self._password, options=self.cloud_options())
            self._initing_for_preview = True
            return
        self._start_backup_run(dry_run=True)

    def _repo_exists(self) -> bool:
        """True when the configured restic repository exists.

        ``restic cat config`` is authoritative for every backend (local and
        rclone alike): exit code 10 means "repository does not exist" on
        restic >= 0.17. On older restic the exit code is a generic 1, so the
        stderr is scanned for the same wording restic uses there. Any
        password failure means the repository exists but cannot be opened.
        """
        try:
            repo = self.repo_location()
        except BackendError:
            return False
        if self._repo_probe is not None and self._repo_probe[0] == repo:
            return self._repo_probe[1]
        try:
            ok, _, stderr = Restic.run(
                ["--repo", repo, "cat", "config"],
                timeout=60,
                password=self._password,
                options=dict(self.cloud_options(), pack_size=None),
            )
        except (OSError, SubprocessError):
            ok, stderr = False, ""
        if ok:
            self._repo_probe = (repo, True)
            return True
        lowered = stderr.lower()
        if "repository does not exist" in lowered:
            self._repo_probe = (repo, False)
            return False
        if "no such file or directory" in lowered:
            self._repo_probe = (repo, False)
            return False
        if "is there a repository at the following location" in lowered:
            self._repo_probe = (repo, False)
            return False
        if "wrong password" in lowered or "password" in lowered:
            self._repo_probe = (repo, True)
            return True
        if self.settings.backend_cfg.backend is Backend.LOCAL:
            path = os.path.expanduser(self.settings.backend_cfg.local_path)
            return os.path.isdir(os.path.join(path, "keys"))
        return False

    def verify_password(self, password: str) -> Tuple[bool, str]:
        """Check a candidate password against the repository without caching.

        Runs ``restic cat config`` with the given password. Returns
        (ok, detail); detail is the cleaned stderr on failure, so callers can
        tell a wrong password apart from a missing repository.
        """
        try:
            repo = self.repo_location()
        except BackendError as exc:
            return False, str(exc)
        try:
            ok, _, stderr = Restic.run(
                ["--repo", repo, "cat", "config"],
                timeout=60,
                password=password,
                options=dict(self.cloud_options(), pack_size=None),
            )
        except (OSError, SubprocessError) as exc:
            return False, str(exc)
        return ok, _clean_stderr(stderr)

    def list_snapshots(self) -> None:
        self.restic.snapshots(self.repo_location(), self._password, options=self.cloud_options())

    def request_repository_stats(self) -> None:
        self._stats_raw = {}
        self._stats_restore = {}
        self._start_repository_stats_mode("raw-data")

    def _start_repository_stats_mode(self, mode: str) -> None:
        self._stats_phase = mode
        try:
            self.restic.stats(
                self.repo_location(),
                self._password,
                mode,
                options=self.cloud_options(),
            )
        except (BackendError, ResticProcessError):
            self._clear_repository_stats_request()
            raise

    def _on_stats_mode_ready(self, stats: dict) -> None:
        if self._stats_phase == "raw-data":
            self._stats_raw = stats
        elif self._stats_phase == "restore-size":
            self._stats_restore = stats

    def _clear_repository_stats_request(self) -> None:
        self._stats_phase = ""
        self._stats_raw = {}
        self._stats_restore = {}

    def list_snapshot_files(self, snapshot_id: str) -> None:
        self.restic.list_files(
            self.repo_location(), self._password, snapshot_id, options=self.cloud_options()
        )

    def restore_snapshot(self, snapshot_id: str, target: str, includes=None) -> None:
        os.makedirs(os.path.expanduser(target), exist_ok=True)
        self.restic.restore(
            self.repo_location(),
            self._password,
            snapshot_id,
            target,
            includes,
            options=self.cloud_options(),
        )

    def forget(self) -> None:
        self.restic.forget(
            self.repo_location(),
            self._password,
            keep_args_from_settings(self.settings),
            options=self.cloud_options(),
        )

    def prune(self) -> None:
        self.restic.prune(
            self.repo_location(),
            self._password,
            keep_args_from_settings(self.settings),
            options=self.cloud_options(),
        )

    def prune_orphans(self) -> None:
        """Remove unreferenced data left by interrupted backups.

        ``forget --prune`` only repacks data still referenced by kept
        snapshots; orphaned packs from interrupted backups (no snapshot
        references them) are only removed by a raw ``prune``, which is what
        this runs.
        """
        self.restic.prune_orphans(
            self.repo_location(),
            self._password,
            options=self.cloud_options(),
        )

    def has_snapshots(self) -> bool:
        """True when the last snapshot listing saw at least one snapshot.

        Unknown (never listed) counts as having snapshots so retention
        cleanup keeps its normal ``forget --prune`` behaviour.
        """
        return self._snapshot_count is None or self._snapshot_count > 0

    def prune_due(self) -> bool:
        """True when the scheduled auto-prune interval has elapsed (#64)."""
        last = str(self.settings.last_prune_time or "").strip()
        if not last:
            return True
        try:
            last_dt = _dt.datetime.fromisoformat(last)
        except ValueError:
            return True
        interval = _dt.timedelta(days=max(1, int(self.settings.auto_prune_interval_days)))
        return _dt.datetime.now() - last_dt >= interval

    def check(self) -> None:
        self.restic.check(self.repo_location(), self._password, options=self.cloud_options())

    def verify_backup(self) -> None:
        """Prove the latest backup restorable (#28) using the configured mode."""
        mode = self.settings.verify_after_backup
        if mode == "off":
            return
        self.restic.verify(self.repo_location(), self._password, mode, options=self.cloud_options())

    def tag_known_good(self, snapshot_id: str) -> None:
        """Mark a snapshot as the last-known-good restore point (#29 stage 2).

        Adds the ``known-good`` tag to the given snapshot, then removes it
        from the previously tagged one so exactly one snapshot carries the
        marker at any time. Runs as two chained async restic calls.
        """
        if not snapshot_id or self.is_busy():
            return
        old_id = str(self.settings.last_known_good_snapshot or "")
        if old_id == snapshot_id:
            return
        self._tag_new_snapshot = snapshot_id
        self._tag_old_snapshot = old_id
        self._tag_phase = "add"
        try:
            self.restic.tag(
                self.repo_location(),
                self._password,
                snapshot_id,
                "known-good",
                add=True,
                options=self.cloud_options(),
            )
        except (BackendError, ResticProcessError) as exc:
            log.warning("Could not tag known-good snapshot: %s", exc)
            self._tag_phase = ""
            self.known_good_tagged.emit(snapshot_id, False)

    def is_busy(self) -> bool:
        return self.restic.is_running() or self.rclone.is_running()

    @property
    def last_snapshot_id(self) -> str:
        """Snapshot ID of the most recent backup, for activity logging."""
        return self.restic.last_snapshot_id

    # ------------------------------------------------------------------ signals
    def _on_restic_finished(self, success: bool, message: str) -> None:
        if self.restic._operation == "init":
            self._repo_probe = None
        if self.restic._operation == "init" and (
            self._initing_for_backup or self._initing_for_preview
        ):
            pending = "dry-run" if self._initing_for_preview else "backup"
            self._initing_for_backup = False
            self._initing_for_preview = False
            if not success:
                self.operation_finished.emit(pending, False, message)
                return
            try:
                self._start_backup_run(dry_run=pending == "dry-run")
                return
            except Exception as exc:
                self.operation_finished.emit(pending, False, str(exc))
                return
        operation = self.restic._operation
        if operation == "stats" and self._stats_phase:
            self._on_repository_stats_finished(success, message)
            return
        if operation == "tag" and self._tag_phase:
            self._on_tag_finished(success, message)
            return
        if operation == "check":
            self.check_finished.emit(success, message)
        elif operation == "verify":
            self.verify_finished.emit(success, message)
        else:
            self.operation_finished.emit(operation, success, message)

    def _on_repository_stats_finished(self, success: bool, message: str) -> None:
        phase = self._stats_phase
        if not success:
            self._clear_repository_stats_request()
            self.repository_stats_finished.emit(False, {}, message)
            return
        if phase == "raw-data":
            if "total_size" not in self._stats_raw:
                self._clear_repository_stats_request()
                self.repository_stats_finished.emit(
                    False, {}, "restic returned invalid raw-data statistics."
                )
                return
            try:
                self._start_repository_stats_mode("restore-size")
            except (BackendError, ResticProcessError) as exc:
                self.repository_stats_finished.emit(False, {}, str(exc))
            return
        raw = self._stats_raw
        restore = self._stats_restore
        self._clear_repository_stats_request()
        if "total_size" not in raw or "total_size" not in restore:
            self.repository_stats_finished.emit(False, {}, "restic returned invalid statistics.")
            return
        try:
            summary = _summarize_repository_stats(raw, restore)
        except (TypeError, ValueError) as exc:
            self.repository_stats_finished.emit(False, {}, str(exc))
            return
        self.repository_stats_finished.emit(True, summary, "")

    def _on_tag_finished(self, success: bool, message: str) -> None:
        """Chain the known-good tag sequence: add new, then remove old (#29)."""
        new_id = self._tag_new_snapshot
        old_id = self._tag_old_snapshot
        phase = self._tag_phase
        if not success:
            log.warning("Known-good tag %s failed: %s", phase, message)
            self._tag_phase = ""
            self._tag_new_snapshot = ""
            self._tag_old_snapshot = ""
            self.known_good_tagged.emit(new_id, False)
            return
        if phase == "add" and old_id and old_id != new_id:
            self._tag_phase = "remove"
            try:
                self.restic.tag(
                    self.repo_location(),
                    self._password,
                    old_id,
                    "known-good",
                    add=False,
                    options=self.cloud_options(),
                )
                return
            except (BackendError, ResticProcessError) as exc:
                log.warning("Could not remove old known-good tag: %s", exc)
        self._tag_phase = ""
        self._tag_new_snapshot = ""
        self._tag_old_snapshot = ""
        self.settings.last_known_good_snapshot = new_id
        self.settings.save()
        log.info("Tagged snapshot %s as known-good", new_id[:12])
        self.known_good_tagged.emit(new_id, True)

    def _on_snapshots(self, snapshots: list) -> None:
        self._snapshot_count = len(snapshots)
        self.snapshots_ready.emit(snapshots)

    def _on_files(self, nodes: list) -> None:
        self.files_ready.emit(nodes)

    def _on_remotes(self, remotes: list) -> None:
        self.remotes_ready.emit(remotes)

    def _on_dry_run_ready(self, summary: dict) -> None:
        self.dry_run_ready.emit(summary)
