"""The cave editor (spec PR-8): source, bytes side by side, first error, cave budget, and
PR-10 R2 templates/snippets.

Typing changes a draft, never the cheat: the draft becomes the entry's source only when
Build succeeds (so nothing, e.g. a variable edit, ever uses unbuilt text). Typing
restarts a ``DEBOUNCE_MS`` timer; then the draft is assembled on the worker (AC-8.1:
bytes or the first error within 0.5 s). A result for older text is dropped.
The budget (free room for the cave) reads the console, so it is worked out when an
entry is opened and after a build, not on every key.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRegularExpression, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.pro import compare as pc_compare
from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro import sites, templates
from cheatmaker.core.pro.asm import AsmResult, Assembler
from cheatmaker.core.pro.model import ProCheat, ProEntry
from cheatmaker.core.values import ValueType
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.tab import ProMessages
from cheatmaker.ui.tasks import TaskRunner

DEBOUNCE_MS = 300
_WORDS = r"\b(?:original|return|hook)\b"


def hex_lines(code: bytes, width: int = 8) -> str:
    """Bytes as hex, ``width`` a line (shown next to the source)."""
    return "\n".join(code[i : i + width].hex(" ").upper() for i in range(0, len(code), width))


def mono() -> QFont:
    font = QFont("Consolas")
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


class AsmHighlighter(QSyntaxHighlighter):
    """Comments, labels, numbers and the app's own names (``hook``, ``return``,
    ``original``)."""

    def __init__(self, doc) -> None:
        super().__init__(doc)

        def fmt(color: str, bold: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            return f

        self.rules = [
            (QRegularExpression(r"\b(?:0x[0-9a-fA-F]+|[0-9][0-9a-fA-F]*h?)\b"), fmt("#a0522d")),
            (QRegularExpression(_WORDS), fmt("#00008b", True)),
            (QRegularExpression(r"^\s*[A-Za-z_.][\w.]*:"), fmt("#006400", True)),
            (QRegularExpression(r";.*$"), fmt("#808080")),
        ]

    def highlightBlock(self, text: str) -> None:
        for rx, f in self.rules:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)


class CaveEditor(QWidget):
    def __init__(self, ctl: Controller, tasks: TaskRunner, msgs: ProMessages) -> None:
        super().__init__()
        self.ctl = ctl
        self.tasks = tasks
        self.msgs = msgs
        self.assembler: Assembler | None = None
        self.pc: ProCheat | None = None
        self.entry: ProEntry | None = None
        self.others: Callable[[], list[sites.Range]] = list  # rooms other caves keep
        # Build: (entry, the draft text) -> the tab builds it; the draft becomes the
        # entry's source only when the build succeeds (``built``).
        self.on_build: Callable[[ProEntry, str], None] = lambda e, text: None
        self._drafts: dict[int, tuple[ProEntry, str]] = {}  # id(entry) -> unbuilt text
        self.room: int | None = None
        self.size: int | None = None
        self._gen = 0
        self._shown = b""  # the built bytes the bytes view was last filled from
        self._read_only = True
        self._busy = False  # a build of this cheat runs: nothing is typed meanwhile

        self.title = QLabel("")
        self.template_btn = QPushButton(hints.CAVE_TEMPLATES_BTN)
        self.template_menu = QMenu(self)
        added_sep = False
        for tpl in templates.TEMPLATES:
            if not tpl.full_cave and not added_sep:
                self.template_menu.addSeparator()
                added_sep = True
            act = self.template_menu.addAction(tpl.name)
            act.setToolTip(tpl.description)
            act.triggered.connect(lambda _c=False, tid=tpl.id: self.insert_template(tid))
        self.template_btn.setMenu(self.template_menu)
        self.copy_source_btn = QPushButton(hints.COPY_SOURCE)
        self.copy_bytes_btn = QPushButton(hints.COPY_BYTES)

        self.source = QPlainTextEdit()
        self.source.setFont(mono())
        self.source.setTabStopDistance(32)
        self.highlighter = AsmHighlighter(self.source.document())
        self.bytes_view = QPlainTextEdit()
        self.bytes_view.setReadOnly(True)
        self.bytes_view.setFont(mono())
        self.bytes_view.setMaximumWidth(260)
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b00000;")
        self.budget = QLabel("")
        self.build_btn = QPushButton("Build")
        self.build_btn.setToolTip(
            "Assemble, place the cave and keep the new bytes (Ctrl+S / Ctrl+B)."
        )

        header = QHBoxLayout()
        header.addWidget(self.title, 1)
        header.addWidget(self.template_btn)
        header.addWidget(self.copy_source_btn)
        header.addWidget(self.copy_bytes_btn)
        side = QHBoxLayout()
        side.addWidget(self.source, 3)
        side.addWidget(self.bytes_view, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.budget, 1)
        bottom.addWidget(self.build_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(header)
        lay.addLayout(side, 1)
        lay.addWidget(self.error)
        lay.addLayout(bottom)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(DEBOUNCE_MS)
        self.timer.timeout.connect(self.assemble_now)
        self.source.textChanged.connect(self._typed)
        self.build_btn.clicked.connect(self._build_clicked)
        self.copy_source_btn.clicked.connect(self.copy_source)
        self.copy_bytes_btn.clicked.connect(self.copy_bytes)

        self.save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self.save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.save_shortcut.activated.connect(self._build_shortcut)
        self.build_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        self.build_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.build_shortcut.activated.connect(self._build_shortcut)

        self.set_entry(None, None)

    # -- entry ---------------------------------------------------------------------
    def set_entry(self, pc: ProCheat | None, entry: ProEntry | None, read_only=False) -> None:
        """Show ``entry``. The same entry shown again (the list was refreshed) keeps the
        text, the cursor and a pending assemble; only read-only and Build follow."""
        cave = entry if entry is not None and entry.kind == "cave" else None
        if cave is not None and cave is self.entry and pc is self.pc:
            self._read_only = read_only
            if cave.cave_bytes != self._shown:  # built again, or a variable patched in
                self._bytes_changed(cave)
            self._lock()
            self._set_title()
            return
        self.pc, self.entry = pc, cave
        self._read_only = read_only
        self.timer.stop()
        self._gen += 1
        self.room = self.size = None
        cave = self.entry
        self.source.blockSignals(True)
        self.source.setPlainText(self.draft_of(cave) if cave else "")
        self.source.blockSignals(False)
        self._shown = cave.cave_bytes if cave else b""
        self.bytes_view.setPlainText(hex_lines(self._shown))
        self.error.setText("")
        self.budget.setText("")
        self._set_title()
        self._lock()
        if self.entry is not None and self.assembler is None:
            self.error.setText(hints.ASSEMBLER_MISSING)
        if cave is not None:
            self.refresh_budget()

    def _bytes_changed(self, cave: ProEntry) -> None:
        """The same entry's built bytes changed (QA BUG-15): show them, unless a draft is
        being edited; its bytes are assembled again (variables live in the cave)."""
        self._shown = cave.cave_bytes
        if self.has_draft(cave):
            self._gen += 1
            self.timer.start()
            return
        self.bytes_view.setPlainText(hex_lines(cave.cave_bytes))
        self.copy_bytes_btn.setEnabled(bool(self.bytes_view.toPlainText().strip()))
        self.size = len(cave.cave_bytes)
        self._show_budget()

    def _set_title(self) -> None:
        cave = self.entry
        self.title.setText(
            f"Cave hooked at +{cave.offset:#x}"
            + ("" if cave.cave is None else f", at +{cave.cave:#x}")
            if cave
            else "Pick a cave entry to see its assembly."
        )

    def set_busy(self, busy: bool) -> None:
        """A build (or other change) of this cheat runs: lock the text and Build."""
        self._busy = busy
        self._lock()

    def _lock(self) -> None:
        locked = self.entry is None or self._read_only or self._busy
        self.source.setReadOnly(locked)
        self.build_btn.setEnabled(not locked and self.assembler is not None)
        self.template_btn.setEnabled(not locked)
        self.copy_source_btn.setEnabled(self.entry is not None)
        self.copy_bytes_btn.setEnabled(bool(self.bytes_view.toPlainText().strip()))

    def draft_of(self, entry: ProEntry) -> str:
        """The text being edited for ``entry``: an unbuilt draft, else its source."""
        kept = self._drafts.get(id(entry))
        return kept[1] if kept is not None and kept[0] is entry else entry.source

    def has_draft(self, entry: ProEntry) -> bool:
        return self.draft_of(entry) != entry.source

    def built(self, entry: ProEntry, text: str) -> None:
        """``entry`` was built from ``text`` (now its source). A draft typed since then
        stays a draft."""
        kept = self._drafts.get(id(entry))
        if kept is not None and kept[0] is entry and kept[1] == text:
            del self._drafts[id(entry)]

    def _typed(self) -> None:
        """Typing changes only the draft; the cheat keeps its built source until Build."""
        if self.entry is None or self.source.isReadOnly():
            return
        self._drafts[id(self.entry)] = (self.entry, self.source.toPlainText())
        self._gen += 1
        self.timer.start()

    def _build_clicked(self) -> None:
        if self.entry is not None:
            self.on_build(self.entry, self.draft_of(self.entry))

    def _build_shortcut(self) -> None:
        if self.build_btn.isEnabled():
            self._build_clicked()

    # -- templates, snippets, and clipboard -------------------------------------------------
    def insert_template(self, template_id: str) -> None:
        """Render ``template_id`` for the open cave entry and insert it into the editor."""
        if self.entry is None or self.source.isReadOnly():
            return
        pc = self.pc
        var_name = pc.variables[0].name if (pc is not None and pc.variables) else None
        float_var = (
            next((v.name for v in pc.variables if v.vtype == ValueType.FLOAT), None)
            if pc is not None
            else None
        )
        tpl = templates.template_by_id(template_id)
        code = templates.render_template(
            template_id,
            self.entry.off,
            self.entry.offset,
            var_name=var_name,
            float_var_name=float_var,
        )
        self.insert_snippet(code, replace_default=tpl.full_cave)
        self.msgs.say(hints.CAVE_TEMPLATE_INSERTED.format(name=tpl.name))

    def insert_snippet(self, text: str, *, replace_default: bool = True) -> None:
        """Insert ``text`` at cursor (or replace untouched default source) in one undo step."""
        if self.entry is None or self.source.isReadOnly():
            return
        cursor = self.source.textCursor()
        cursor.beginEditBlock()
        try:
            current = self.source.toPlainText().strip()
            if replace_default and current in ("", pc_compile.DEFAULT_SOURCE.strip()):
                cursor.select(QTextCursor.SelectionType.Document)
            elif not cursor.atBlockStart():
                cursor.insertText("\n")
            cursor.insertText(text)
        finally:
            cursor.endEditBlock()
        self.source.setTextCursor(cursor)
        self.source.setFocus()

    def insert_condition(self, base_reg: str, offset: int, value: int) -> None:
        """Wrap or populate the cave source with a player-only check."""
        if self.entry is None or self.source.isReadOnly():
            return
        wrapped = pc_compare.wrap_with_condition(self.source.toPlainText(), base_reg, offset, value)
        cursor = self.source.textCursor()
        cursor.beginEditBlock()
        try:
            cursor.select(QTextCursor.SelectionType.Document)
            cursor.insertText(wrapped)
        finally:
            cursor.endEditBlock()
        self.source.setTextCursor(cursor)
        self.source.setFocus()

    def copy_source(self) -> None:
        if copying.copy_text(self.source.toPlainText()):
            self.msgs.say(hints.COPIED)
        else:
            self.msgs.say(hints.COPIED_NOTHING)

    def copy_bytes(self) -> None:
        if copying.copy_text(self.bytes_view.toPlainText()):
            self.msgs.say(hints.COPIED)
        else:
            self.msgs.say(hints.COPIED_NOTHING)

    # -- assemble on the worker (AC-8.1) ---------------------------------------------------
    def assemble_now(self) -> None:
        pc, entry, asm = self.pc, self.entry, self.assembler
        if pc is None or entry is None or asm is None:
            return
        gen = self._gen
        text = self.draft_of(entry)
        org = entry.cave if entry.cave is not None else entry.offset + pc_compile.FAR
        try:  # what the draft is assembled with, worked out here (UI thread)
            ctx = pc_compile.context(
                pc, entry, org, pc_compile.module_size(self.ctl.session), preview=True
            )
        except Exception as exc:
            self.msgs.fail(exc, "pro_assemble")
            return
        variables = tuple(pc_compile.const_variables(pc)) if entry is pc_compile.home(pc) else ()

        def work() -> AsmResult:
            return asm.assemble(text, ctx, variables)

        self.tasks.run(work, lambda r: self._assembled(gen, r), lambda e: self._failed(gen, e))

    def _assembled(self, gen: int, result: AsmResult) -> None:
        if gen != self._gen:
            return  # the source changed meanwhile
        if not result.ok:
            line, message = result.error  # type: ignore[misc]
            self.error.setText(hints.ASM_ERROR.format(line=line, message=message))
            return
        self.size = len(result.code)
        self.bytes_view.setPlainText(hex_lines(result.code))
        self.copy_bytes_btn.setEnabled(bool(result.code))
        self.error.setText("")
        self._show_budget()

    def _failed(self, gen: int, exc: BaseException) -> None:
        if gen == self._gen:
            self.msgs.fail(exc, "pro_assemble")

    # -- cave budget (AC-8.2) ---------------------------------------------------------------
    def refresh_budget(self) -> None:
        entry, session = self.entry, self.ctl.session
        if entry is None or session.game is None:
            return
        reserved = [r for r in self.others() if entry.cave is None or r[0] != entry.cave]

        def work() -> int:
            if entry.cave is None:
                return sites.free_room(session, reserved)
            return sites.room_at(session, entry.cave, len(entry.cave_bytes), reserved)

        def done(room: int) -> None:
            if entry is self.entry:
                self.room = room
                if self.size is None:
                    self.size = len(entry.cave_bytes)
                self._show_budget()

        self.tasks.run(work, done, lambda e: self.msgs.fail(e, "pro_budget"))

    def _show_budget(self) -> None:
        if self.size is None:
            return
        if self.room is None:
            self.budget.setText(hints.CAVE_SIZE_UNKNOWN.format(size=self.size))
            return
        self.budget.setText(hints.CAVE_SIZE.format(size=self.size, room=self.room))
        if self.size > self.room:
            self.error.setText(hints.CAVE_TOO_BIG.format(size=self.size, room=self.room))
