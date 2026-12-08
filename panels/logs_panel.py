"""Read-only viewer for system logs available to the current user."""
from __future__ import annotations

import os
import shutil
from collections import deque

from PySide6.QtCore import QProcess, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QComboBox,
    QVBoxLayout,
    QWidget,
)

from core import runittools
from core.translations import tr


_FALLBACK_LOGS = (
    "/var/log/messages",
    "/var/log/socklog/everything/current",
    "/var/log/kern.log",
    "/var/log/syslog",
)
_MAX_FILE_LINES = 1000
_PROCESS_TIMEOUT_MS = 12000


class LogsPanel(QWidget):
    """Show, filter, and export logs readable without elevated privileges."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._process: QProcess | None = None
        self._timed_out = False
        self._lines: list[str] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(12, 12, 12, 12)

        notice = QLabel(tr("Log privacy note"))
        notice.setWordWrap(True)
        layout.addWidget(notice)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel(tr("Log source")))
        self.source_combo = QComboBox()
        self.source_combo.setToolTip(tr("Only sources readable by your account are listed"))
        source_row.addWidget(self.source_combo, 1)
        self.service_label = QLabel(tr("Service"))
        source_row.addWidget(self.service_label)
        self.service_combo = QComboBox()
        source_row.addWidget(self.service_combo, 1)
        layout.addLayout(source_row)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel(tr("Filter")))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr("Filter log lines"))
        self.filter_edit.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.filter_edit, 1)
        layout.addLayout(filter_row)

        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setPlaceholderText(tr("No logs loaded"))
        layout.addWidget(self.viewer, 1)

        button_row = QHBoxLayout()
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        button_row.addWidget(self.status_label, 1)
        self.refresh_button = QPushButton(tr("Refresh"))
        self.refresh_button.clicked.connect(self.load_logs)
        button_row.addWidget(self.refresh_button)
        self.export_button = QPushButton(tr("Export…"))
        self.export_button.clicked.connect(self.export_logs)
        button_row.addWidget(self.export_button)
        layout.addLayout(button_row)

        self._timeout_timer = QTimer(self)
        self._timeout_timer.setSingleShot(True)
        self._timeout_timer.timeout.connect(self._on_process_timeout)

        self._populate_sources()
        self._sync_service_widgets()
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.service_combo.currentIndexChanged.connect(self._on_service_changed)
        self._apply_filter()
        if self.source_combo.count():
            self.load_logs()
        else:
            self.status_label.setText(tr("No readable log sources found"))
            self.refresh_button.setEnabled(False)

    def _populate_sources(self) -> None:
        """List runitctl and journalctl when installed and readable fallback files."""
        services = runittools.list_services()
        if services:
            for name, enabled in sorted(services.items()):
                if enabled:
                    self.service_combo.addItem(name, name)
            if self.service_combo.count():
                self.source_combo.addItem(
                    tr("Runit service logs"), ("runitctl", runittools.path()))

        journalctl = shutil.which("journalctl")
        if journalctl:
            self.source_combo.addItem(
                tr("System journal (current boot, last 300 entries)"),
                ("journal", journalctl),
            )

        for path in _FALLBACK_LOGS:
            if os.path.isfile(path) and os.access(path, os.R_OK):
                self.source_combo.addItem(path, ("file", path))

    def _sync_service_widgets(self) -> None:
        source = self.source_combo.currentData()
        show = bool(source) and source[0] == "runitctl"
        self.service_label.setVisible(show)
        self.service_combo.setVisible(show)

    def _on_source_changed(self, _index: int) -> None:
        self._sync_service_widgets()
        self.load_logs()

    def _on_service_changed(self, _index: int) -> None:
        source = self.source_combo.currentData()
        if source and source[0] == "runitctl":
            self.load_logs()

    def load_logs(self) -> None:
        """Load the selected source; journalctl runs asynchronously with a timeout."""
        if self._process is not None:
            return
        source = self.source_combo.currentData()
        if not source:
            self.status_label.setText(tr("No readable log sources found"))
            return

        self.refresh_button.setEnabled(False)
        self.status_label.setText(tr("Loading logs…"))
        kind, path = source
        if kind == "journal":
            self._run_journalctl(path)
        elif kind == "runitctl":
            service = self.service_combo.currentData()
            if not service:
                self.refresh_button.setEnabled(True)
                return
            exe, args = runittools.logs_command(service, 300)
            self._start_process(exe, args)
        else:
            self._read_file(path)

    def _run_journalctl(self, executable: str) -> None:
        self._start_process(
            executable, ["-b", "-n", "300", "--no-pager", "-o", "short-iso"])

    def _start_process(self, executable: str, arguments: list[str]) -> None:
        process = QProcess(self)
        self._process = process
        self._timed_out = False
        process.setProgram(executable)
        process.setArguments(arguments)
        process.finished.connect(
            lambda exit_code, exit_status, proc=process:
                self._on_process_finished(proc, exit_code, exit_status)
        )
        process.errorOccurred.connect(
            lambda error, proc=process: self._on_process_error(proc, error)
        )
        self._timeout_timer.start(_PROCESS_TIMEOUT_MS)
        process.start()

    def _on_process_timeout(self) -> None:
        process = self._process
        if process is None:
            return
        self._timed_out = True
        process.kill()
        self._process = None
        process.deleteLater()
        self.refresh_button.setEnabled(True)
        self.status_label.setText(tr("Reading logs timed out"))

    def _on_process_error(self, process: QProcess, error: QProcess.ProcessError) -> None:
        if process is not self._process:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._timeout_timer.stop()
            self._process = None
            message = process.errorString() or tr("Could not start journalctl")
            process.deleteLater()
            self._lines = []
            self._apply_filter()
            self.refresh_button.setEnabled(True)
            self.status_label.setText(tr("Could not read logs: {error}").format(error=message))

    def _on_process_finished(
        self,
        process: QProcess,
        exit_code: int,
        exit_status: QProcess.ExitStatus,
    ) -> None:
        if process is not self._process:
            return
        self._timeout_timer.stop()
        self._process = None
        stdout = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace")
        stderr = bytes(process.readAllStandardError()).decode("utf-8", errors="replace").strip()
        process.deleteLater()
        self.refresh_button.setEnabled(True)

        if exit_status != QProcess.ExitStatus.NormalExit or exit_code != 0:
            self._lines = []
            self._apply_filter()
            detail = stderr or tr("journalctl exited with status {status}").format(status=exit_code)
            self.status_label.setText(tr("Could not read logs: {error}").format(error=detail))
            return

        self._lines = stdout.splitlines()
        self._apply_filter()
        self.status_label.setText(
            tr("Loaded {count} log lines").format(count=len(self._lines))
        )

    def _read_file(self, path: str) -> None:
        try:
            # deque bounds memory use even if a source file is unexpectedly large.
            with open(path, "r", encoding="utf-8", errors="replace") as log_file:
                self._lines = list(deque(log_file, maxlen=_MAX_FILE_LINES))
            self._lines = [line.rstrip("\r\n") for line in self._lines]
            self._apply_filter()
            self.status_label.setText(
                tr("Loaded last {count} lines from {path}").format(
                    count=len(self._lines), path=path
                )
            )
        except (OSError, UnicodeError) as error:
            self._lines = []
            self._apply_filter()
            self.status_label.setText(
                tr("Could not read logs: {error}").format(error=str(error))
            )
        finally:
            self.refresh_button.setEnabled(True)

    def _apply_filter(self, _text: str | None = None) -> None:
        query = self.filter_edit.text().casefold() if hasattr(self, "filter_edit") else ""
        visible = [line for line in self._lines if query in line.casefold()]
        self.viewer.setPlainText("\n".join(visible))

    def export_logs(self) -> None:
        """Export the currently displayed (and therefore filtered) log lines."""
        if not self.viewer.toPlainText():
            QMessageBox.information(self, tr("Export logs"), tr("There are no log lines to export"))
            return
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            tr("Export logs"),
            "logs.txt",
            tr("Text files (*.txt);;All files (*)"),
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as output:
                output.write(self.viewer.toPlainText())
                output.write("\n")
        except OSError as error:
            QMessageBox.warning(
                self,
                tr("Export logs"),
                tr("Could not export logs: {error}").format(error=str(error)),
            )
            return
        self.status_label.setText(tr("Logs exported to {path}").format(path=path))
