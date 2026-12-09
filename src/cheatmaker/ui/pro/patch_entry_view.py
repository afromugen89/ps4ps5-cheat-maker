"""Viewer widget for non-cave (NOP / inline bytes) entries inside CheatsTab."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.pro import patch
from cheatmaker.core.pro.addresses import place_text
from cheatmaker.core.pro.model import ProEntry
from cheatmaker.core.session import GameInfo
from cheatmaker.ui import copying
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages

_SAFETY_COLORS = {
    "safe": "#1b5e20",
    "risky": "#9a6700",
    "dangerous": "#b00000",
}


class PatchEntryView(QWidget):
    def __init__(self, msgs: ProMessages, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.msgs = msgs
        self.entry: ProEntry | None = None
        self._game: GameInfo | None = None
        self.on_show_code: Callable[[int], None] = lambda offset: None
        self.on_edit: Callable[[ProEntry], None] = lambda entry: None

        self.title = QLabel("")
        self.safety = QLabel("")
        self.safety.setWordWrap(True)

        self.original_box = QPlainTextEdit()
        self.original_box.setReadOnly(True)
        self.original_box.setFont(mono())
        self.patched_box = QPlainTextEdit()
        self.patched_box.setReadOnly(True)
        self.patched_box.setFont(mono())

        self.show_code_btn = QPushButton(hints.SHOW_CODE)
        self.edit_btn = QPushButton(hints.PATCH_ENTRY_EDIT)
        self.copy_btn = QPushButton(hints.PATCH_ENTRY_COPY)

        btn_row = QHBoxLayout()
        for w in (self.show_code_btn, self.edit_btn, self.copy_btn):
            btn_row.addWidget(w)
        btn_row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addWidget(self.title)
        lay.addWidget(self.safety)
        lay.addWidget(QLabel(hints.PATCH_ENTRY_ORIGINAL))
        lay.addWidget(self.original_box, 1)
        lay.addWidget(QLabel(hints.PATCH_ENTRY_PATCHED))
        lay.addWidget(self.patched_box, 1)
        lay.addLayout(btn_row)

        self.show_code_btn.clicked.connect(self._show_code)
        self.edit_btn.clicked.connect(self._edit)
        self.copy_btn.clicked.connect(self.copy_patch)
        self.set_entry(None, None, read_only=True)

    def _format_block(self, raw: bytes, ip: int) -> str:
        if not raw:
            return ""
        insns = patch.disassemble_bytes(raw, ip)
        return "\n".join(insns) + f"\n\n[{raw.hex(' ').upper()}]"

    def set_entry(
        self,
        entry: ProEntry | None,
        game: GameInfo | None,
        *,
        read_only: bool,
    ) -> None:
        self.entry = entry
        self._game = game
        if entry is None:
            self.title.setText("")
            self.safety.setText("")
            self.safety.setStyleSheet("")
            self.original_box.setPlainText("")
            self.patched_box.setPlainText("")
            self.show_code_btn.setEnabled(False)
            self.edit_btn.setEnabled(False)
            self.copy_btn.setEnabled(False)
            return

        ip = game.module_base + entry.offset if game is not None else entry.offset
        place = place_text(ip, game)
        kind = entry.kind.upper() if entry.kind == "nop" else "Patch"
        self.title.setText(hints.PATCH_ENTRY_TITLE.format(kind=kind, place=place))
        report = patch.assess_patch(ip, entry.off, entry.on)
        color = _SAFETY_COLORS.get(report.level, "")
        self.safety.setText(f"{report.badge}: {report.detail}")
        self.safety.setStyleSheet(f"color: {color};" if color else "")
        self.original_box.setPlainText(self._format_block(entry.off, entry.offset))
        self.patched_box.setPlainText(self._format_block(entry.on, entry.offset))
        self.show_code_btn.setEnabled(game is not None)
        self.edit_btn.setEnabled(not read_only)
        self.copy_btn.setEnabled(True)

    def _show_code(self) -> None:
        if self.entry is not None:
            self.on_show_code(self.entry.offset)

    def _edit(self) -> None:
        if self.entry is not None:
            self.on_edit(self.entry)

    def copy_patch(self) -> None:
        if self.entry is None:
            return
        ip = (
            self._game.module_base + self.entry.offset
            if self._game is not None
            else self.entry.offset
        )
        place = place_text(ip, self._game)
        text = (
            f"{self.title.text()} ({place})\n\n"
            f"Original:\n{self.original_box.toPlainText()}\n\n"
            f"Patched:\n{self.patched_box.toPlainText()}"
        )
        if copying.copy_text(text):
            self.msgs.say(hints.COPIED)
