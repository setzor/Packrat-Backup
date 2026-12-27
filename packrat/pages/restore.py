"""Restore page: pick a snapshot and a target folder."""

from __future__ import annotations

import os
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..humanize import format_snapshot_time, snapshot_timestamp
from ..restic import _human_size


def _size_text(snapshot: dict) -> str:
    """Human size of a snapshot's contents, if restic recorded it."""
    size = _size_bytes(snapshot)
    if size < 0:
        return "unknown"
    return _human_size(size)


def _size_bytes(snapshot: dict) -> int:
    """Raw snapshot size in bytes, or -1 when restic did not record it."""
    summary = snapshot.get("summary") or {}
    try:
        return int(summary.get("total_bytes_processed"))
    except (TypeError, ValueError):
        return -1


class _SortableItem(QTableWidgetItem):
    """Table item that sorts by a numeric UserRole value when present (#99)."""

    def __lt__(self, other) -> bool:
        mine = self.data(Qt.ItemDataRole.UserRole)
        theirs = other.data(Qt.ItemDataRole.UserRole)
        if mine is not None and theirs is not None:
            return mine < theirs
        return super().__lt__(other)


def _folders_text(snapshot: dict) -> str:
    """Human summary of what a snapshot contains."""
    paths = snapshot.get("paths") or []
    if not paths:
        return "unknown"
    home = os.path.expanduser("~")
    shortened = []
    for path in paths[:4]:
        if path == home:
            shortened.append("~")
        elif path.startswith(home + "/"):
            shortened.append("~" + path[len(home) :])
        else:
            shortened.append(path)
    text = ", ".join(shortened)
    if len(paths) > 4:
        text += f" (+{len(paths) - 4} more)"
    return text


class RestorePage(QWidget):
    refresh_requested = pyqtSignal()
    restore_requested = pyqtSignal(str, str)
    browse_requested = pyqtSignal(str, str)
    cleanup_requested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Restore files")
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        root.addWidget(title)

        hint = QLabel(
            "Each snapshot is a full copy of your files at that moment — "
            "pick one and choose where to put it."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #666;")
        root.addWidget(hint)

        snapshots_box = QGroupBox("Available snapshots")
        snapshots_layout = QVBoxLayout(snapshots_box)
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["When", "Folders backed up", "Size", "ID"])
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        self._header_sized = False
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setWordWrap(False)
        snapshots_layout.addWidget(self._table)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.clicked.connect(self.refresh_requested.emit)

        self._loading_label = QLabel("Loading snapshots…")
        self._loading_label.setStyleSheet("color: #666; font-style: italic;")
        self._loading_label.setVisible(False)
        self._loading_bar = QProgressBar()
        self._loading_bar.setRange(0, 0)
        self._loading_bar.setTextVisible(False)
        self._loading_bar.setVisible(False)
        self._loading_bar.setFixedHeight(6)

        refresh_row = QHBoxLayout()
        refresh_row.addWidget(self._refresh_button)
        refresh_row.addWidget(self._loading_label)
        refresh_row.addWidget(self._loading_bar, 1)
        snapshots_layout.addLayout(refresh_row)

        self._notice_label = QLabel("")
        self._notice_label.setWordWrap(True)
        self._notice_label.setStyleSheet("color: #666;")
        self._notice_label.setVisible(False)
        snapshots_layout.addWidget(self._notice_label)

        browse_row = QHBoxLayout()
        self._browse_button = QPushButton("Browse Contents…")
        self._browse_button.clicked.connect(self._on_browse)
        self._browse_hint = QLabel(
            "Open the selected snapshot to see exactly which files it contains."
        )
        self._browse_hint.setStyleSheet("color: #666;")
        browse_row.addWidget(self._browse_button)
        browse_row.addWidget(self._browse_hint, 1)
        snapshots_layout.addLayout(browse_row)

        self._restore_progress_bar = QProgressBar()
        self._restore_progress_bar.setRange(0, 100)
        self._restore_progress_bar.setVisible(False)
        self._restore_progress_label = QLabel("")
        self._restore_progress_label.setStyleSheet("color: #666;")
        self._restore_progress_label.setVisible(False)
        restore_progress_row = QHBoxLayout()
        restore_progress_row.addWidget(self._restore_progress_bar, 1)
        restore_progress_row.addWidget(self._restore_progress_label)
        snapshots_layout.addLayout(restore_progress_row)
        root.addWidget(snapshots_box)

        target_box = QGroupBox("Restore into folder")
        target_layout = QHBoxLayout(target_box)
        self._target_edit = QLineEdit()
        self._target_edit.setText(os.path.expanduser("~/restored"))
        self._browse_button = QPushButton("Browse…")
        self._browse_button.clicked.connect(self._on_browse)
        target_layout.addWidget(self._target_edit, 1)
        target_layout.addWidget(self._browse_button)
        root.addWidget(target_box)

        self._restore_button = QPushButton("Restore Selected Snapshot")
        self._restore_button.setMinimumHeight(44)
        self._restore_button.clicked.connect(self._on_restore)
        root.addWidget(self._restore_button)
        cleanup_box = QGroupBox("Repository maintenance")
        cleanup_layout = QHBoxLayout(cleanup_box)
        self._cleanup_button = QPushButton("Clean Up Incomplete Backups")
        self._cleanup_button.setToolTip(
            "Interrupted or failed backups can leave partial data in the "
            "repository that no snapshot uses. This removes it and frees "
            "the space it was taking up. Safe to run at any time."
        )
        self._cleanup_button.clicked.connect(self.cleanup_requested.emit)
        self._cleanup_label = QLabel("")
        self._cleanup_label.setStyleSheet("color: #555;")
        self._cleanup_label.setWordWrap(True)
        cleanup_layout.addWidget(self._cleanup_button)
        cleanup_layout.addWidget(self._cleanup_label, 1)
        root.addWidget(cleanup_box)
        root.addStretch(1)

    def _on_browse(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self,
            "Choose a restore destination",
            self._target_edit.text() or os.path.expanduser("~"),
        )
        if directory:
            self._target_edit.setText(directory)

    def _on_browse(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            return
        item = self._table.item(row, 3)
        time_item = self._table.item(row, 0)
        if item is None:
            return
        self.browse_requested.emit(item.text(), time_item.text() if time_item else "")

    def _on_restore(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            return
        item = self._table.item(row, 3)
        if item is None:
            return
        self.restore_requested.emit(item.text(), self._target_edit.text().strip())

    # ------------------------------------------------------------------ state
    def set_notice(self, message: str) -> None:
        """Show a friendly inline notice, e.g. no backups at the destination yet."""
        self._notice_label.setText(message)
        self._notice_label.setVisible(bool(message))

    def clear_notice(self) -> None:
        self.set_notice("")

    def set_snapshots(self, snapshots) -> None:
        self.clear_notice()
        self._table.setSortingEnabled(False)
        self._table.setRowCount(0)
        for snapshot in snapshots:
            if not isinstance(snapshot, dict):
                continue
            row = self._table.rowCount()
            self._table.insertRow(row)
            raw_when = str(snapshot.get("time", ""))
            when_item = _SortableItem(format_snapshot_time(raw_when))
            when_item.setData(Qt.ItemDataRole.UserRole, snapshot_timestamp(raw_when))
            self._table.setItem(row, 0, when_item)
            self._table.setItem(row, 1, QTableWidgetItem(_folders_text(snapshot)))
            size_item = _SortableItem(_size_text(snapshot))
            size_item.setData(Qt.ItemDataRole.UserRole, _size_bytes(snapshot))
            self._table.setItem(row, 2, size_item)
            self._table.setItem(row, 3, QTableWidgetItem(str(snapshot.get("short_id", ""))))
        self._table.setSortingEnabled(True)
        if not self._header_sized:
            header = self._table.horizontalHeader()
            header.resizeSections(QHeaderView.ResizeMode.ResizeToContents)
            self._header_sized = True

    def set_enabled_state(self, running: bool) -> None:
        self._restore_button.setEnabled(not running)
        self._refresh_button.setEnabled(not running)
        self._browse_button.setEnabled(not running)

    def set_cleaning_up(self, cleaning: bool) -> None:
        self._cleanup_button.setText("Cleaning up…" if cleaning else "Clean Up Incomplete Backups")
        self._cleanup_button.setEnabled(not cleaning)
        if cleaning:
            self._cleanup_label.setText("")

    def set_cleanup_result(self, blobs: int, size_bytes: int) -> None:
        from ..restic import _human_size

        if not blobs and not size_bytes:
            self._cleanup_label.setText("Nothing to clean up — the repository is tidy.")
            return
        files_text = f"{blobs} files" if blobs else "leftover data"
        self._cleanup_label.setText(
            f"Cleaned up {files_text} worth {_human_size(size_bytes)} of unused space."
        )

    def set_loading(self, loading: bool) -> None:
        if loading:
            self.clear_notice()
        self._loading_label.setVisible(loading)
        self._loading_bar.setVisible(loading)
        self._refresh_button.setEnabled(not loading)
        self._browse_button.setEnabled(not loading)

    def set_restore_progress(self, percent: int, message: str) -> None:
        visible = percent >= 0 or bool(message)
        self._restore_progress_bar.setVisible(visible)
        self._restore_progress_label.setVisible(visible)
        if percent >= 0:
            self._restore_progress_bar.setRange(0, 100)
            self._restore_progress_bar.setValue(percent)
            self._restore_progress_label.setText(
                f"Restoring… {percent}%" + (f" — {message}" if message else "")
            )
        else:
            self._restore_progress_bar.setRange(0, 0)
            self._restore_progress_label.setText(message or "Restoring…")

    def clear_restore_progress(self) -> None:
        self._restore_progress_bar.setVisible(False)
        self._restore_progress_label.setVisible(False)
