"""Read-only PS5 kernel log viewer dialog (spec PR-13 R2, port 3232)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from cheatmaker.console.klog import KLOG_PORT, KlogLine, KlogStream
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages


class KernelLogDialog(QDialog):
    _line_sig = Signal(object)  # KlogLine
    _state_sig = Signal(str)

    def __init__(
        self,
        ctl: Controller,
        msgs: ProMessages,
        *,
        stream_factory: Callable[..., KlogStream] = KlogStream,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.ctl = ctl
        self.msgs = msgs
        self.stream_factory = stream_factory
        self._stream: KlogStream | None = None
        self._all: list[KlogLine] = []

        self.setWindowTitle(hints.KLOG_TITLE)
        self.resize(860, 540)

        self.host_edit = QLineEdit(ctl.session.ip or "192.168.1.50")
        self.port_edit = QLineEdit(str(KLOG_PORT))
        self.port_edit.setMaximumWidth(80)
        self.connect_btn = QPushButton(hints.KLOG_CONNECT)
        self.disconnect_btn = QPushButton(hints.KLOG_DISCONNECT)
        self.faults_only = QCheckBox(hints.KLOG_FAULTS_ONLY)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter text...")
        self.clear_btn = QPushButton("Clear")
        self.copy_btn = QPushButton(hints.JOURNAL_COPY)
        self.status = QLabel("Disconnected.")
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(mono())

        top = QHBoxLayout()
        top.addWidget(QLabel("Host:"))
        top.addWidget(self.host_edit, 1)
        top.addWidget(QLabel("Port:"))
        top.addWidget(self.port_edit)
        top.addWidget(self.connect_btn)
        top.addWidget(self.disconnect_btn)

        filters = QHBoxLayout()
        filters.addWidget(self.faults_only)
        filters.addWidget(self.search_edit, 1)
        filters.addWidget(self.clear_btn)
        filters.addWidget(self.copy_btn)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(filters)
        lay.addWidget(self.status)
        lay.addWidget(self.view, 1)

        self._line_sig.connect(self._on_line)
        self._state_sig.connect(self._on_state)
        self.connect_btn.clicked.connect(self.start_stream)
        self.disconnect_btn.clicked.connect(self.stop_stream)
        self.faults_only.toggled.connect(lambda _v: self._rebuild())
        self.search_edit.textChanged.connect(lambda _t: self._rebuild())
        self.clear_btn.clicked.connect(self.clear)
        self.copy_btn.clicked.connect(self.copy_log)
        self._update_buttons()

    def _update_buttons(self) -> None:
        running = self._stream is not None
        self.connect_btn.setEnabled(not running)
        self.disconnect_btn.setEnabled(running)
        self.host_edit.setEnabled(not running)
        self.port_edit.setEnabled(not running)
        self.copy_btn.setEnabled(bool(self._all))

    def start_stream(self) -> None:
        if self._stream is not None:
            return
        host = self.host_edit.text().strip()
        try:
            port = int(self.port_edit.text().strip() or KLOG_PORT)
            if not 1 <= port <= 65535:
                raise ValueError("Port must be 1..65535.")
        except ValueError as exc:
            self.msgs.fail(exc, "pro_klog")
            return
        self.status.setText(hints.KLOG_CONNECTING.format(host=host, port=port))
        stream = self.stream_factory(
            host,
            port,
            on_line=lambda line: self._line_sig.emit(line),
            on_state=lambda state: self._state_sig.emit(state),
        )
        try:
            stream.start()
        except Exception as exc:
            self.status.setText(f"Failed: {exc}")
            self.msgs.fail(exc, "pro_klog")
            self._update_buttons()
            return
        self._stream = stream
        self._update_buttons()

    def stop_stream(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            stream.stop()
        self._update_buttons()

    def _matches(self, item: KlogLine) -> bool:
        if self.faults_only.isChecked() and item.level != "fault":
            return False
        needle = self.search_edit.text().strip().lower()
        return not needle or needle in item.text.lower()

    def _append_formatted(self, item: KlogLine) -> None:
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        if item.level == "fault":
            fmt.setForeground(QColor("#b00000"))
            fmt.setFontWeight(700)
        elif item.level == "warn":
            fmt.setForeground(QColor("#9a6700"))
        else:
            fmt.setForeground(QColor("#1f2328"))
        cursor.setCharFormat(fmt)
        prefix = "\n" if self.view.document().characterCount() > 1 else ""
        cursor.insertText(prefix + item.text)

    def _update_status(self, prefix: str = "") -> None:
        faults = sum(1 for ln in self._all if ln.level == "fault")
        counts = hints.KLOG_FAULTS_BADGE.format(total=len(self._all), faults=faults)
        self.status.setText(f"{prefix} · {counts}" if prefix else counts)

    def _on_line(self, item: KlogLine) -> None:
        self._all.append(item)
        if self._matches(item):
            self._append_formatted(item)
        self._update_status("Connected" if self._stream is not None else "")
        self._update_buttons()

    def _on_state(self, state: str) -> None:
        if state != "connected":
            self._stream = None
        self._update_status(state.capitalize())
        self._update_buttons()

    def _rebuild(self) -> None:
        self.view.clear()
        for item in self._all:
            if self._matches(item):
                self._append_formatted(item)

    def clear(self) -> None:
        self._all.clear()
        self.view.clear()
        self._update_status()
        self._update_buttons()

    def copy_log(self) -> None:
        text = self.view.toPlainText()
        if copying.copy_text(text):
            self.msgs.say(hints.COPIED)
        else:
            self.msgs.say(hints.COPIED_NOTHING)

    def closeEvent(self, event) -> None:
        self.stop_stream()
        super().closeEvent(event)
