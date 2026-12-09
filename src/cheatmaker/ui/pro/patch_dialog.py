"""Inline instruction patch dialog (Tier 2): NASM / Hex editing, branch helpers,
live safety feedback, and non-destructive Test live with auto-restore."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.locker import Read
from cheatmaker.core.pro import code_page as cp
from cheatmaker.core.pro import patch
from cheatmaker.core.pro.addresses import place_text
from cheatmaker.core.pro.asm import Assembler
from cheatmaker.core.pro.compile import ProWriter
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono

log = logging.getLogger(__name__)

_SAFETY_COLORS = {
    "safe": "#1b5e20",
    "risky": "#9a6700",
    "dangerous": "#b00000",
}


class PatchDialog(QDialog):
    def __init__(
        self,
        ctl: Controller,
        assembler: Assembler | None,
        offset: int,
        off_bytes: bytes,
        *,
        initial_on: bytes | None = None,
        read: Read | None = None,
        branch_targets: Iterable[int] = (),
        writer: ProWriter | None = None,
        sites_fn: Callable[[], list[cp.Site]] | None = None,
        confirm_unsafe: Callable[[str], bool] | None = None,
        accept_label: str = hints.PATCH_KEEP_CHEAT,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(hints.PATCH_TITLE)
        self.resize(620, 460)
        self.ctl = ctl
        self.assembler = assembler
        self.offset = offset
        self.off_bytes = bytes(off_bytes)
        self._read = read
        self._branch_targets = frozenset(branch_targets)
        self._writer = writer or ProWriter(ctl.session)
        self._sites_fn = sites_fn or (lambda: [])
        self.confirm_unsafe = confirm_unsafe or self._confirm_unsafe
        self.result_bytes: bytes | None = None
        self.testing = False
        self._test_entry_id: int | None = None
        self._compiled: bytes | None = None
        self._report: patch.SafetyReport | None = None

        game = self.ctl.session.game
        self._ip = game.module_base + offset if game is not None else offset
        self._module_size = game.module_end - game.module_base if game is not None else None
        place = place_text(self._ip, game)
        orig_text = "; ".join(patch.disassemble_bytes(self.off_bytes, self._ip))

        self.header_label = QLabel(hints.PATCH_AT.format(place=place, n=len(self.off_bytes)))
        self.orig_label = QLabel(
            hints.PATCH_ORIG.format(text=orig_text, raw=self.off_bytes.hex(" ").upper())
        )
        self.orig_label.setFont(mono())
        self.orig_label.setWordWrap(True)

        self.asm_radio = QRadioButton(hints.PATCH_MODE_ASM)
        self.hex_radio = QRadioButton(hints.PATCH_MODE_HEX)
        self._mode_group = QButtonGroup(self)
        self._mode_group.addButton(self.asm_radio)
        self._mode_group.addButton(self.hex_radio)
        self.asm_radio.setEnabled(assembler is not None)

        self.fill_nop_btn = QPushButton(hints.PATCH_FILL_NOPS)
        self.invert_btn = QPushButton(hints.PATCH_INVERT_BRANCH)
        self.force_jmp_btn = QPushButton(hints.PATCH_FORCE_JUMP)
        self._inverted = patch.invert_branch(self.off_bytes, self._ip)
        self._forced = patch.force_jump(self.off_bytes, self._ip)
        self.invert_btn.setEnabled(self._inverted is not None)
        self.force_jmp_btn.setEnabled(self._forced is not None)

        self.input = QPlainTextEdit()
        self.input.setFont(mono())
        if initial_on is not None:
            self.hex_radio.setChecked(True)
            self.input.setPlainText(initial_on.hex(" ").upper())
        elif assembler is not None:
            self.asm_radio.setChecked(True)
            self.input.setPlainText("\n".join(patch.disassemble_bytes(self.off_bytes, offset)))
        else:
            self.hex_radio.setChecked(True)
            self.input.setPlainText(self.off_bytes.hex(" ").upper())

        self.preview_label = QLabel("")
        self.preview_label.setFont(mono())
        self.preview_label.setWordWrap(True)
        self.safety_label = QLabel("")
        self.safety_label.setWordWrap(True)
        self.live_label = QLabel("")
        self.live_label.setWordWrap(True)

        self.test_btn = QPushButton(hints.PATCH_TEST_LIVE)
        self.ok_btn = QPushButton(accept_label)
        self.cancel_btn = QPushButton("Cancel")

        mode_row = QHBoxLayout()
        mode_row.addWidget(self.asm_radio)
        mode_row.addWidget(self.hex_radio)
        mode_row.addStretch(1)
        mode_row.addWidget(self.fill_nop_btn)
        mode_row.addWidget(self.invert_btn)
        mode_row.addWidget(self.force_jmp_btn)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.test_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(self.cancel_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.header_label)
        lay.addWidget(self.orig_label)
        lay.addLayout(mode_row)
        lay.addWidget(self.input, 1)
        lay.addWidget(self.preview_label)
        lay.addWidget(self.safety_label)
        lay.addWidget(self.live_label)
        lay.addLayout(btn_row)

        self.input.textChanged.connect(self.update_preview)
        self.asm_radio.toggled.connect(lambda _on: self.update_preview())
        self.fill_nop_btn.clicked.connect(self.do_fill_nops)
        self.invert_btn.clicked.connect(self.do_invert_branch)
        self.force_jmp_btn.clicked.connect(self.do_force_jump)
        self.test_btn.clicked.connect(self.do_test)
        self.ok_btn.clicked.connect(self.accept)
        self.cancel_btn.clicked.connect(self.reject)

        self.update_preview()

    def _confirm_unsafe(self, detail: str) -> bool:
        ans = QMessageBox.question(
            self,
            hints.UNSAFE_NOP_TITLE,
            detail,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    def _set_hex(self, data: bytes) -> None:
        self.hex_radio.setChecked(True)
        self.input.setPlainText(data.hex(" ").upper())

    def do_fill_nops(self) -> None:
        self._set_hex(b"\x90" * len(self.off_bytes))

    def do_invert_branch(self) -> None:
        if self._inverted is not None:
            self._set_hex(self._inverted[0])

    def do_force_jump(self) -> None:
        if self._forced is not None:
            self._set_hex(self._forced[0])

    def update_preview(self) -> None:
        text = self.input.toPlainText()
        try:
            if self.asm_radio.isChecked() and self.assembler is not None:
                padded, insns, pad = patch.assemble_inline_patch(
                    self.assembler,
                    text,
                    self.offset,
                    self.off_bytes,
                    module_size=self._module_size,
                )
            else:
                padded, insns, pad = patch.parse_hex_patch(
                    text, len(self.off_bytes), offset=self.offset
                )
        except ValueError as exc:
            self._compiled = None
            self._report = None
            self.preview_label.setText(str(exc))
            self.preview_label.setStyleSheet("color: #b00000;")
            self.safety_label.setText("")
            self.ok_btn.setEnabled(False)
            self.test_btn.setEnabled(self.testing)
            return

        self._compiled = padded
        self._report = patch.assess_patch(
            self._ip,
            self.off_bytes,
            padded,
            read=self._read,
            branch_targets=self._branch_targets,
        )
        summary = hints.PATCH_PREVIEW_OK.format(n=len(padded), pad=pad, text="; ".join(insns))
        self.preview_label.setText(f"{summary}\n{padded.hex(' ').upper()}")
        self.preview_label.setStyleSheet("")
        color = _SAFETY_COLORS.get(self._report.level, "")
        self.safety_label.setText(f"{self._report.badge}: {self._report.detail}")
        self.safety_label.setStyleSheet(f"color: {color};" if color else "")
        running = self.ctl.session.connected and self.ctl.session.game is not None
        self.ok_btn.setEnabled(True)
        self.test_btn.setEnabled(self.testing or running)

    def _overlaps_active_site(self) -> bool:
        end = self._ip + len(self.off_bytes)
        return any(s.on and self._ip < s.end and s.start < end for s in self._sites_fn())

    def do_test(self) -> None:
        if self.testing:
            self._restore_live()
            return
        if self._compiled is None:
            return
        game = self.ctl.session.game
        if not self.ctl.session.connected or game is None:
            return
        if self._overlaps_active_site():
            self.live_label.setText(
                hints.PATCH_LIVE_OVERLAP.format(place=place_text(self._ip, game))
            )
            self.live_label.setStyleSheet("color: #b00000;")
            return
        if self._report is not None and not self._report.safe:
            msg = hints.UNSAFE_NOP_BODY.format(
                detail=self._report.detail, question=hints.UNSAFE_PATCH_ASK
            )
            if not self.confirm_unsafe(msg):
                return
        journal = self._writer.journal
        before_len = len(journal.entries) if journal is not None else 0
        try:
            self._writer.write_checked(
                self._ip, self._compiled, "live test patch", old=self.off_bytes
            )
        except Exception as exc:
            self.live_label.setText(str(exc))
            self.live_label.setStyleSheet("color: #b00000;")
            return
        self._test_entry_id = (
            journal.entries[-1].id
            if journal is not None and len(journal.entries) > before_len
            else None
        )
        self.testing = True
        self.test_btn.setText(hints.PATCH_RESTORE_LIVE)
        self.live_label.setText(hints.PATCH_LIVE_ON.format(place=place_text(self._ip, game)))
        self.live_label.setStyleSheet("")

    def _restore_live(self) -> None:
        if not self.testing:
            return
        game = self.ctl.session.game
        journal = self._writer.journal
        entry_id = self._test_entry_id
        try:
            if self.ctl.session.connected and game is not None:
                if journal is not None and entry_id is not None:
                    entry = next((e for e in journal.entries if e.id == entry_id), None)
                    if entry is not None and not entry.undone:
                        journal.undo_one(
                            self.ctl.session, entry_id, writer=self._writer, force=True
                        )
                else:
                    self._writer.write_checked(
                        self._ip, self.off_bytes, "restore live test", record=False
                    )
        except Exception as exc:
            log.warning("action=pro_patch_restore_failed addr=%#x reason=%s", self._ip, exc)
            self.live_label.setText(str(exc))
            self.live_label.setStyleSheet("color: #b00000;")
        else:
            self.live_label.setText(hints.PATCH_LIVE_OFF.format(place=place_text(self._ip, game)))
            self.live_label.setStyleSheet("")
        finally:
            self.testing = False
            self._test_entry_id = None
            self.test_btn.setText(hints.PATCH_TEST_LIVE)
            self.test_btn.setEnabled(
                self._compiled is not None
                and self.ctl.session.connected
                and self.ctl.session.game is not None
            )

    def accept(self) -> None:
        if self._compiled is None:
            return
        if self._report is not None and not self._report.safe:
            msg = hints.UNSAFE_NOP_BODY.format(
                detail=self._report.detail, question=hints.UNSAFE_PATCH_ASK
            )
            if not self.confirm_unsafe(msg):
                return
        self._restore_live()
        self.result_bytes = self._compiled
        super().accept()

    def reject(self) -> None:
        self._restore_live()
        super().reject()

    def closeEvent(self, event) -> None:
        self._restore_live()
        super().closeEvent(event)
