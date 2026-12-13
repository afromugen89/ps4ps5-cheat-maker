"""The Pro Code view (spec PR-6): 256 instructions a page in NASM syntax, follow and
back/forward, cheat sites marked, "show original", copy AOB/disassembly, static
safety assessment, quick NOP test, inline patch, and NOP/cave entry creation."""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.locker import NOP
from cheatmaker.core.pro import code_page as cp
from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro import patch
from cheatmaker.core.pro.addresses import parse_place, place_text
from cheatmaker.core.pro.asm import Assembler
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.patch_dialog import PatchDialog
from cheatmaker.ui.pro.tab import ProMessages, ProTab
from cheatmaker.ui.tasks import TaskRunner

COL_ADDR, COL_BYTES, COL_TEXT, COL_CHEAT, COL_SAFETY = range(5)
_MARKED = QColor("#fff2cc")
_SAFETY_COLORS = {
    "safe": QColor("#1b5e20"),
    "risky": QColor("#9a6700"),
    "dangerous": QColor("#b00000"),
}


class CodeTab(ProTab):
    def __init__(
        self,
        ctl: Controller,
        tasks: TaskRunner,
        msgs: ProMessages | None = None,
        assembler: Assembler | None = None,
        journal: WriteJournal | None = None,
    ) -> None:
        super().__init__(ctl, tasks, msgs)
        self.assembler = assembler
        self.journal = journal
        self.writer = pc_compile.ProWriter(ctl.session, warn=self.msgs.say, journal=journal)
        # (kind, module offset) -> the Cheats tab adds the entry (set by the window)
        self.make_entry: Callable[[str, int], None] = lambda kind, offset: None
        self.make_nop_span: Callable[[int, int], None] = lambda offset, length: None
        self.make_bytes: Callable[[int, bytes, bytes], None] = lambda offset, off, on: None
        self.show_memory: Callable[[int], None] = lambda addr: None
        # "What does it access?": the Watch tab samples the instruction (set by the window)
        self.sample: Callable[[int], None] = lambda addr: None
        self.debug_at: Callable[[int], None] = lambda addr: None
        self.confirm_unsafe: Callable[[str], bool] = self._confirm_unsafe
        self.exec_dialog: Callable[[object], object] = lambda d: d.exec()
        self.page: cp.Page | None = None
        self.rows: list[cp.Line] = []
        self.reports: list[patch.SafetyReport] = []
        self.back: list[int] = []
        self.forward: list[int] = []
        self._gen = 0  # page requests: only the last one asked for is shown
        self._active_test: tuple[int, bytes, int] | None = None  # (ip, orig_bytes, count)
        self._active_test_entry_id: int | None = None

        self.place = QLineEdit()
        self.place.setPlaceholderText("eboot.bin+0x1234")
        self.go_btn = QPushButton("Go")
        self.back_btn = QPushButton("Back")
        self.forward_btn = QPushButton("Forward")
        self.original = QCheckBox(hints.SHOW_ORIGINAL)
        self.original.setToolTip(hints.SHOW_ORIGINAL_TIP)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Address", "Bytes", "Instruction", "Cheat", "Safety"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setFont(mono())
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(COL_TEXT, QHeaderView.ResizeMode.Stretch)
        self.copy_btn = QPushButton("Copy")
        self.aob_btn = QPushButton("Copy AOB")
        self.patch_btn = QPushButton(hints.CODE_PATCH)
        self.test_nop_btn = QPushButton(hints.CODE_TEST_NOP)
        self.restore_test_btn = QPushButton(hints.CODE_RESTORE_TEST)
        self.keep_test_btn = QPushButton(hints.CODE_KEEP_TEST)
        self.nop_btn = QPushButton(hints.CODE_MAKE_NOP)
        self.cave_btn = QPushButton(hints.CODE_MAKE_CAVE)
        for b in (self.nop_btn, self.cave_btn):
            b.setToolTip(hints.MAKE_ENTRY_TIP)
        self.access_btn = QPushButton(hints.ACCESS_BUTTON)
        self.hint = QLabel(hints.CODE)
        self.hint.setWordWrap(True)
        self.safety_label = QLabel("")
        self.safety_label.setWordWrap(True)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText(hints.FIND_PLACEHOLDER)
        self.find_edit.setToolTip(hints.FIND_TIP)
        self.find_edit.setClearButtonEnabled(True)
        self.find_prev_btn = QPushButton(hints.FIND_PREV)
        self.find_next_btn = QPushButton(hints.FIND_NEXT)
        self.find_count = QLabel("")
        self.find_close_btn = QPushButton("✕")
        self.find_close_btn.setFlat(True)
        self.find_close_btn.setMaximumWidth(28)
        self.find_bar = QWidget()
        self.matches: list[int] = []
        self._match_pos = -1

        top = QHBoxLayout()
        for w in (self.back_btn, self.forward_btn):
            top.addWidget(w)
        top.addWidget(self.place, 1)
        top.addWidget(self.go_btn)
        top.addWidget(self.original)
        edit_actions = QHBoxLayout()
        for w in (
            self.patch_btn,
            self.nop_btn,
            self.cave_btn,
            self.test_nop_btn,
            self.restore_test_btn,
            self.keep_test_btn,
        ):
            edit_actions.addWidget(w)
        edit_actions.addStretch(1)
        misc_actions = QHBoxLayout()
        for w in (self.copy_btn, self.aob_btn, self.access_btn):
            misc_actions.addWidget(w)
        misc_actions.addStretch(1)
        lay = QVBoxLayout(self.body)
        lay.addWidget(self.hint)
        lay.addLayout(top)
        find_lay = QHBoxLayout(self.find_bar)
        find_lay.setContentsMargins(0, 0, 0, 0)
        find_lay.addWidget(self.find_edit, 1)
        for w in (self.find_count, self.find_prev_btn, self.find_next_btn, self.find_close_btn):
            find_lay.addWidget(w)
        self.find_bar.setVisible(False)
        lay.addWidget(self.find_bar)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.safety_label)
        lay.addLayout(edit_actions)
        lay.addLayout(misc_actions)

        self.go_btn.clicked.connect(self.do_go)
        self.place.returnPressed.connect(self.do_go)
        self.back_btn.clicked.connect(self.do_back)
        self.forward_btn.clicked.connect(self.do_forward)
        self.original.toggled.connect(lambda _on: self._show())
        self.table.cellDoubleClicked.connect(lambda row, _col: self.follow(row))
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.copy_btn.clicked.connect(self.copy_disassembly)
        self.aob_btn.clicked.connect(self.copy_aob)
        self.patch_btn.clicked.connect(self.do_patch)
        self.test_nop_btn.clicked.connect(self.do_test_nop)
        self.restore_test_btn.clicked.connect(self.do_restore_test)
        self.keep_test_btn.clicked.connect(self.do_keep_test)
        self.nop_btn.clicked.connect(lambda: self._make("nop"))
        self.cave_btn.clicked.connect(lambda: self._make("cave"))
        self.access_btn.clicked.connect(self._sample)
        copying.install_copy_shortcut(self.table, self.copy_disassembly)
        copying.bind_context_menu(self.table, self._build_menu)
        self.find_edit.textChanged.connect(lambda _t: self._refind(keep_position=False))
        self.find_edit.returnPressed.connect(self.find_next)
        self.find_next_btn.clicked.connect(self.find_next)
        self.find_prev_btn.clicked.connect(self.find_prev)
        self.find_close_btn.clicked.connect(self.close_find)
        for seq, slot in (
            (QKeySequence.StandardKey.Find, self.open_find),
            (QKeySequence.StandardKey.FindNext, self.find_next),
            (QKeySequence.StandardKey.FindPrevious, self.find_prev),
        ):
            sc = QShortcut(seq, self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.find_bar)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self.close_find)
        ctl.cheats_changed.connect(self.reload)
        self._update_buttons()

    def _confirm_unsafe(self, detail: str) -> bool:
        ans = QMessageBox.question(
            self,
            hints.UNSAFE_NOP_TITLE,
            detail,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    # -- navigation ------------------------------------------------------------------------
    def do_go(self) -> None:
        try:
            addr = parse_place(self.place.text(), self.ctl.session.require_game())
        except Exception as exc:
            self.msgs.fail(exc, "pro_code")
            return
        self.go(addr)

    def go(self, addr: int, remember: bool = True) -> None:
        """Load the page at ``addr`` and select its instruction (AC-6.1). ``remember``:
        the page shown now goes on Back once the new one has loaded."""
        self._gen += 1
        gen, session = self._gen, self.ctl.session
        came_from = self.page.target if remember and self.page is not None else None
        self.tasks.run(
            lambda: cp.read_page(session, addr),
            lambda page: self._loaded(gen, page, came_from),
            lambda exc: self._load_failed(gen, exc),
        )

    def reload(self) -> None:
        """Read the page again (a cheat was turned on or off: the game's bytes changed)."""
        if self.page is not None and self.running:
            self.go(self.page.target, remember=False)

    def _loaded(self, gen: int, page: cp.Page, came_from: int | None) -> None:
        if gen != self._gen:
            return  # a newer page was asked for
        if came_from is not None:
            self.back.append(came_from)
            self.forward.clear()
        self.page = page
        self.place.setText(place_text(page.target, self.game))
        self._show()

    def _load_failed(self, gen: int, exc: BaseException) -> None:
        if gen != self._gen:
            return
        self.msgs.fail(exc, "pro_code")
        self._update_buttons()

    def do_back(self) -> None:
        if self.back and self.page is not None:
            self.forward.append(self.page.target)
            self.go(self.back.pop(), remember=False)

    def do_forward(self) -> None:
        if self.forward and self.page is not None:
            self.back.append(self.page.target)
            self.go(self.forward.pop(), remember=False)

    def follow(self, row: int) -> None:
        if 0 <= row < len(self.rows) and self.rows[row].target is not None:
            self.go(self.rows[row].target)

    # -- find (Ctrl+F) -------------------------------------------------------------------------
    def open_find(self) -> None:
        self.find_bar.setVisible(True)
        self.find_edit.setFocus()
        self.find_edit.selectAll()
        self._refind(keep_position=True)

    def close_find(self) -> None:
        self.find_bar.setVisible(False)
        self.table.setFocus()

    def _haystacks(self) -> list[str]:
        game = self.game
        return [
            f"{place_text(ln.ip, game)} {ln.ip:#x} {ln.raw.hex(' ')} {ln.text}" for ln in self.rows
        ]

    def _refind(self, keep_position: bool) -> None:
        self.matches = cp.find_matches(self._haystacks(), self.find_edit.text())
        picked = self._selected_indices()
        current = picked[0] if picked else -1
        if keep_position or not self.matches:
            self._match_pos = self.matches.index(current) if current in self.matches else -1
        else:
            # typing: jump to the first match at or after the selected row
            after = [i for i, row in enumerate(self.matches) if row >= max(current, 0)]
            self._goto_match(after[0] if after else 0)
            return
        self._update_find_label()

    def _goto_match(self, pos: int) -> None:
        if not self.matches:
            self._match_pos = -1
            self._update_find_label()
            return
        self._match_pos = pos % len(self.matches)
        row = self.matches[self._match_pos]
        self.table.selectRow(row)
        self.table.scrollToItem(
            self.table.item(row, COL_TEXT), QAbstractItemView.ScrollHint.PositionAtCenter
        )
        self._update_find_label()

    def find_next(self) -> None:
        if self.find_bar.isHidden():
            self.open_find()
        if not self.matches:
            self._refind(keep_position=True)
            if not self.matches:
                return
        picked = self._selected_indices()
        current = picked[0] if picked else -1
        nxt = [i for i, row in enumerate(self.matches) if row > current]
        self._goto_match(nxt[0] if nxt else 0)

    def find_prev(self) -> None:
        if self.find_bar.isHidden():
            self.open_find()
        if not self.matches:
            self._refind(keep_position=True)
            if not self.matches:
                return
        picked = self._selected_indices()
        current = picked[0] if picked else len(self.rows)
        prev = [i for i, row in enumerate(self.matches) if row < current]
        self._goto_match(prev[-1] if prev else len(self.matches) - 1)

    def _update_find_label(self) -> None:
        n = len(self.matches)
        has_query = bool(self.find_edit.text().strip())
        self.find_next_btn.setEnabled(n > 0)
        self.find_prev_btn.setEnabled(n > 0)
        if not has_query:
            self.find_count.setText("")
            self.find_count.setStyleSheet("")
        elif n == 0:
            self.find_count.setText(hints.FIND_NONE)
            self.find_count.setStyleSheet("color: #b00000;")
        else:
            i = self._match_pos + 1 if self._match_pos >= 0 else 0
            self.find_count.setText(hints.FIND_COUNT.format(i=i if i else "-", n=n))
            self.find_count.setStyleSheet("")

    # -- the page ------------------------------------------------------------------------------
    def sites(self) -> list[cp.Site]:
        cf, game = self.ctl.cheat_file, self.game
        if cf is None or game is None:
            return []
        return cp.cheat_sites(cf.cheats, game.module_base)

    def _show(self) -> None:
        if self.page is None:
            return
        self.rows = cp.lines(self.page, self.sites(), self.original.isChecked())
        read = patch.page_reader(self.page)
        targets = patch.branch_targets_of(self.rows)
        self.reports = [
            patch.assess_nop(ln.raw, ln.ip, read=read, branch_targets=targets) for ln in self.rows
        ]
        game = self.game
        self.table.setRowCount(len(self.rows))
        selected = 0
        for k, (ln, report) in enumerate(zip(self.rows, self.reports, strict=True)):
            cells = (place_text(ln.ip, game), ln.raw.hex(" ").upper(), ln.text, ln.mark)
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if ln.mark:
                    item.setBackground(_MARKED)
                self.table.setItem(k, col, item)
            s_item = QTableWidgetItem(report.badge)
            s_item.setToolTip(report.detail)
            if report.level in _SAFETY_COLORS:
                s_item.setForeground(_SAFETY_COLORS[report.level])
            if ln.mark:
                s_item.setBackground(_MARKED)
            self.table.setItem(k, COL_SAFETY, s_item)
            if ln.ip == self.page.target:
                selected = k
        if self.rows:
            self.table.selectRow(selected)
            self.table.scrollToItem(
                self.table.item(selected, 0), QAbstractItemView.ScrollHint.PositionAtCenter
            )
        if not self.find_bar.isHidden():
            self._refind(keep_position=True)
        self._update_buttons()

    def _selected_indices(self) -> list[int]:
        picked = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [k for k in picked if k < len(self.rows)]

    def selected_lines(self) -> list[cp.Line]:
        return [self.rows[k] for k in self._selected_indices()]

    def selected_line(self) -> cp.Line | None:
        picked = self._selected_indices()
        return self.rows[picked[0]] if picked else None

    def _selected_span(self) -> tuple[int, bytes, patch.SafetyReport, int] | None:
        picked = self._selected_indices()
        if not picked or self.page is None:
            return None
        for a, b in pairwise(picked):
            if b != a + 1 or self.rows[a].ip + len(self.rows[a].raw) != self.rows[b].ip:
                return None
        ip = self.rows[picked[0]].ip
        raw = b"".join(self.rows[k].raw for k in picked)
        if len(picked) == 1 and picked[0] < len(self.reports):
            report = self.reports[picked[0]]
        else:
            report = patch.assess_nop(
                raw,
                ip,
                read=patch.page_reader(self.page),
                branch_targets=patch.branch_targets_of(self.rows),
            )
        return ip, raw, report, len(picked)

    def _update_buttons(self) -> None:
        picked = self._selected_indices()
        ln, game = self.selected_line(), self.game
        in_module = (
            ln is not None and game is not None and game.module_base <= ln.ip < game.module_end
        )
        one_in_module = in_module and len(picked) == 1
        span = self._selected_span()
        span_in_module = (
            span is not None
            and game is not None
            and game.module_base <= span[0]
            and span[0] + len(span[1]) <= game.module_end
        )
        testing = self._active_test is not None
        self.copy_btn.setEnabled(bool(picked))
        self.aob_btn.setEnabled(ln is not None)
        self.patch_btn.setEnabled(span_in_module and self.running)
        self.nop_btn.setEnabled(span_in_module)
        self.cave_btn.setEnabled(one_in_module)
        self.access_btn.setEnabled(one_in_module)
        self.test_nop_btn.setEnabled(span_in_module and self.running)
        self.restore_test_btn.setEnabled(testing and self.running)
        self.keep_test_btn.setEnabled(testing and game is not None)
        self.back_btn.setEnabled(bool(self.back))
        self.forward_btn.setEnabled(bool(self.forward))

        if span is not None:
            _ip, _raw, report, _count = span
            self.safety_label.setText(f"{report.badge}: {report.summary}")
            color = _SAFETY_COLORS.get(report.level)
            self.safety_label.setStyleSheet(f"color: {color.name()};" if color else "")
        elif picked:
            self.safety_label.setText(hints.CODE_TEST_NOT_CONTIGUOUS)
            self.safety_label.setStyleSheet("color: #9a6700;")
        else:
            self.safety_label.setText("")
            self.safety_label.setStyleSheet("")

    def game_state_changed(self, new_game: bool) -> None:
        if new_game:
            self._active_test = None
            self._active_test_entry_id = None
            self.writer = pc_compile.ProWriter(
                self.ctl.session, warn=self.msgs.say, journal=self.journal
            )
        self._update_buttons()

    def closing(self) -> None:
        if self._active_test is not None and self.running:
            self.do_restore_test()

    # -- clipboard & menu actions --------------------------------------------------------------
    def copy_disassembly(self) -> None:
        lines = self.selected_lines()
        if not lines:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        game = self.game
        text = copying.format_disassembly(
            [(place_text(ln.ip, game), ln.raw.hex(" ").upper(), ln.text) for ln in lines]
        )
        if copying.copy_text(text):
            msg = hints.COPIED if len(lines) == 1 else hints.COPIED_LINES.format(n=len(lines))
            self.msgs.say(msg)

    def copy_instructions(self) -> None:
        lines = self.selected_lines()
        if not lines:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        if copying.copy_text(copying.format_instructions([ln.text for ln in lines])):
            msg = hints.COPIED if len(lines) == 1 else hints.COPIED_LINES.format(n=len(lines))
            self.msgs.say(msg)

    def copy_addresses(self) -> None:
        lines = self.selected_lines()
        if not lines:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        game = self.game
        if copying.copy_text("\n".join(place_text(ln.ip, game) for ln in lines)):
            msg = hints.COPIED if len(lines) == 1 else hints.COPIED_LINES.format(n=len(lines))
            self.msgs.say(msg)

    def copy_bytes(self) -> None:
        lines = self.selected_lines()
        if not lines:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        raw = b"".join(ln.raw for ln in lines)
        if copying.copy_text(raw.hex(" ").upper()):
            self.msgs.say(hints.COPIED)

    def copy_aob(self) -> str | None:
        ln = self.selected_line()
        if ln is None or self.page is None:
            return None
        try:
            text = cp.aob(self.page, ln.ip, self.original.isChecked(), self.sites())
        except ValueError as exc:
            self.msgs.fail(exc, "pro_aob")
            return None
        QGuiApplication.clipboard().setText(text)
        self.msgs.say(hints.AOB_COPIED.format(aob=text))
        return text

    def _show_memory(self) -> None:
        ln = self.selected_line()
        if ln is not None:
            self.show_memory(ln.ip)

    def _build_menu(self, menu: QMenu) -> None:
        lines = self.selected_lines()
        if not lines:
            return
        one = len(lines) == 1
        span = self._selected_span()
        game = self.game
        in_mod = (
            span is not None
            and game is not None
            and game.module_base <= span[0]
            and span[0] + len(span[1]) <= game.module_end
        )
        menu.addAction(hints.COPY_DISASSEMBLY, self.copy_disassembly)
        menu.addAction(hints.COPY_INSTRUCTIONS, self.copy_instructions)
        menu.addAction(hints.COPY_ADDRESS if one else hints.COPY_ADDRESSES, self.copy_addresses)
        menu.addAction(hints.COPY_BYTES, self.copy_bytes)
        act_aob = menu.addAction("Copy AOB", self.copy_aob)
        act_aob.setEnabled(one)
        menu.addSeparator()
        act_mem = menu.addAction(hints.SHOW_MEMORY, self._show_memory)
        act_mem.setEnabled(one)
        act_patch = menu.addAction(hints.CODE_PATCH, self.do_patch)
        act_patch.setEnabled(in_mod and self.running)
        act_test = menu.addAction(hints.CODE_TEST_NOP, self.do_test_nop)
        act_test.setEnabled(in_mod and self.running)
        act_nop = menu.addAction(hints.CODE_MAKE_NOP, lambda: self._make("nop"))
        act_nop.setEnabled(in_mod)
        act_cave = menu.addAction(hints.CODE_MAKE_CAVE, lambda: self._make("cave"))
        act_cave.setEnabled(one and in_mod)
        act_acc = menu.addAction(hints.ACCESS_BUTTON, self._sample)
        act_acc.setEnabled(one and in_mod)
        act_dbg = menu.addAction(hints.DEBUG_MENU_HERE, self._debug_here)
        act_dbg.setEnabled(one and self.running)

    # -- patching & entries --------------------------------------------------------------------
    def _sample(self) -> None:
        ln = self.selected_line()
        if ln is not None:
            self.sample(ln.ip)

    def _debug_here(self) -> None:
        ln = self.selected_line()
        if ln is not None:
            self.debug_at(ln.ip)

    def _make(self, kind: str) -> None:
        game = self.game
        if game is None:
            return
        if kind == "cave":
            ln = self.selected_line()
            if ln is not None:
                self.make_entry(kind, ln.ip - game.module_base)
            return
        span = self._selected_span()
        if span is None:
            if self._selected_indices():
                self.msgs.say(hints.CODE_TEST_NOT_CONTIGUOUS)
            else:
                self.msgs.say(hints.CODE_PICK_BYTES)
            return
        ip, raw, report, count = span
        if not report.safe:
            msg = hints.UNSAFE_NOP_BODY.format(detail=report.detail, question=hints.UNSAFE_NOP_ADD)
            if not self.confirm_unsafe(msg):
                return
        offset = ip - game.module_base
        if count == 1:
            self.make_entry("nop", offset)
        else:
            self.make_nop_span(offset, len(raw))

    def do_patch(self) -> None:
        game = self.game
        if game is None or self.page is None:
            return
        span = self._selected_span()
        if span is None:
            msg = (
                hints.CODE_TEST_NOT_CONTIGUOUS
                if self._selected_indices()
                else hints.CODE_PICK_BYTES
            )
            self.msgs.say(msg)
            return
        if self._active_test is not None:
            self.do_restore_test()
            if self._active_test is not None:
                return
        ip, raw, _report, _count = span
        offset = ip - game.module_base
        dlg = PatchDialog(
            self.ctl,
            self.assembler,
            offset,
            raw,
            read=patch.page_reader(self.page),
            branch_targets=patch.branch_targets_of(self.rows),
            writer=self.writer,
            sites_fn=self.sites,
            confirm_unsafe=self.confirm_unsafe,
            parent=self,
        )
        if self.exec_dialog(dlg) and dlg.result_bytes is not None:
            self.make_bytes(offset, raw, dlg.result_bytes)
            self.msgs.say(hints.CODE_PATCH_ADDED.format(place=place_text(ip, game)))

    def do_test_nop(self) -> None:
        game = self.game
        if game is None or not self.running:
            return
        if self._active_test is not None:
            self.do_restore_test()
            if self._active_test is not None:
                return
        span = self._selected_span()
        if span is None:
            msg = (
                hints.CODE_TEST_NOT_CONTIGUOUS
                if self._selected_indices()
                else hints.CODE_PICK_BYTES
            )
            self.msgs.say(msg)
            return
        ip, raw, report, count = span
        end = ip + len(raw)
        if any(s.on and ip < s.end and s.start < end for s in self.sites()):
            self.msgs.say(hints.PATCH_LIVE_OVERLAP.format(place=place_text(ip, game)))
            return
        if not report.safe:
            msg = hints.UNSAFE_NOP_BODY.format(detail=report.detail, question=hints.UNSAFE_NOP_TEST)
            if not self.confirm_unsafe(msg):
                return
        journal = self.writer.journal
        before_len = len(journal.entries) if journal is not None else 0
        try:
            self.writer.write_checked(ip, bytes([NOP]) * len(raw), "quick test NOP", old=raw)
        except Exception as exc:
            self.msgs.fail(exc, "pro_write")
            return
        self._active_test = (ip, raw, count)
        self._active_test_entry_id = (
            journal.entries[-1].id
            if journal is not None and len(journal.entries) > before_len
            else None
        )
        self.msgs.say(hints.CODE_TEST_ACTIVE.format(place=place_text(ip, game), n=len(raw)))
        self.reload()
        self._update_buttons()

    def do_restore_test(self) -> None:
        if self._active_test is None:
            return
        ip, orig, _count = self._active_test
        journal = self.writer.journal
        entry_id = self._active_test_entry_id
        try:
            if journal is not None and entry_id is not None:
                entry = next((e for e in journal.entries if e.id == entry_id), None)
                if entry is not None and not entry.undone:
                    journal.undo_one(self.ctl.session, entry_id, writer=self.writer, force=True)
            else:
                self.writer.write_checked(ip, orig, "restore quick test", record=False)
        except Exception as exc:
            self.msgs.fail(exc, "pro_write")
            return
        self._active_test = None
        self._active_test_entry_id = None
        self.msgs.say(hints.CODE_TEST_RESTORED.format(place=place_text(ip, self.game)))
        self.reload()
        self._update_buttons()

    def do_keep_test(self) -> None:
        game = self.game
        if self._active_test is None or game is None:
            return
        ip, orig, count = self._active_test
        offset = ip - game.module_base
        self.do_restore_test()
        if self._active_test is not None:
            return
        if count == 1:
            self.make_entry("nop", offset)
        else:
            self.make_nop_span(offset, len(orig))
