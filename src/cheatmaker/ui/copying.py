"""Clipboard, context-menu, and plain-text formatting helpers for the UI."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QMenu, QWidget


def copy_text(text: str) -> bool:
    """Copy ``text`` to the system clipboard. Returns True when non-empty text was copied."""
    if not text:
        return False
    clip = QGuiApplication.clipboard()
    if clip is None:
        return False
    clip.setText(text)
    return True


def install_copy_shortcut(widget: QWidget, callback: Callable[[], None]) -> QShortcut:
    """Bind ``Ctrl+C`` (Copy standard key) on ``widget`` and its children."""
    shortcut = QShortcut(QKeySequence.StandardKey.Copy, widget)
    shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    shortcut.activated.connect(callback)
    return shortcut


def bind_context_menu(widget: QWidget, populate: Callable[[QMenu], None]) -> None:
    """Attach a right-click context menu populated by ``populate`` to ``widget``."""
    widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    anchor: QWidget = widget.viewport() if hasattr(widget, "viewport") else widget

    def show(pos: QPoint) -> None:
        menu = QMenu(widget)
        populate(menu)
        if not menu.isEmpty():
            menu.exec(anchor.mapToGlobal(pos))

    widget.customContextMenuRequested.connect(show)


def format_disassembly(rows: Sequence[tuple[str, str, str]]) -> str:
    """Format ``(place, bytes_hex, instruction)`` rows for Notepad and plain-text logs."""
    if not rows:
        return ""
    place_w = max((len(p) for p, _, _ in rows), default=0)
    bytes_w = max((len(b) for _, b, _ in rows), default=0)
    lines: list[str] = []
    for place, bytes_hex, insn in rows:
        if bytes_w:
            lines.append(f"{place:<{place_w}}  {bytes_hex:<{bytes_w}}  {insn}".rstrip())
        else:
            lines.append(f"{place:<{place_w}}  {insn}".rstrip())
    return "\n".join(lines)


def format_instructions(instructions: Sequence[str]) -> str:
    """Join instruction mnemonics one per line, skipping blanks."""
    return "\n".join(line for line in instructions if line)


def format_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Format a header row plus data rows as space-aligned columns for Notepad / chat."""
    if not rows:
        return ""
    ncols = max(len(headers), *(len(r) for r in rows))
    grid = [list(headers) + [""] * (ncols - len(headers))]
    grid += [list(r) + [""] * (ncols - len(r)) for r in rows]
    widths = [max(len(line[c]) for line in grid) for c in range(ncols)]
    out = [
        "  ".join(cell.ljust(widths[c]) for c, cell in enumerate(line)).rstrip() for line in grid
    ]
    out.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(out)


def format_registers_block(registers: dict[str, int] | Sequence[tuple[str, int]]) -> str:
    """Format named 64-bit register values into a readable plain-text block."""
    items = list(registers.items()) if isinstance(registers, dict) else list(registers)
    if not items:
        return ""
    name_w = max((len(name) for name, _ in items), default=0)
    return "\n".join(f"{name:<{name_w}} = 0x{val:016X}" for name, val in items)
