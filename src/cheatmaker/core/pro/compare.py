"""Object memory comparator and NASM player-check condition builder (spec PR-5 R2).

Compares up to ``COMPARE_BYTES`` (0x200) bytes across objects captured by the Watch /
Access panel, highlights fields that uniquely distinguish the player object (reusing
``core/cave.py:guess_fields``), and builds red-zone-safe NASM condition snippets for the
Cave editor.
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Sequence
from dataclasses import dataclass

from cheatmaker.core import cave as cv
from cheatmaker.core.pro.compile import DEFAULT_SOURCE
from cheatmaker.core.session import Session
from cheatmaker.errors import ConnectionLost, ConsoleBusy, LockFailed, ReadFailed

COMPARE_BYTES = cv.COMPARE_BYTES
_REG_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
_LABEL_DEF = re.compile(r"^\s*([A-Za-z_.$?@#][\w.$?@#]*):", re.MULTILINE)


def normalize_reg(base_reg: str) -> str:
    reg = base_reg.strip().lower()
    if not _REG_NAME.match(reg):
        raise ValueError(f"“{base_reg.strip()}” isn't a valid register name (for example: r12).")
    return reg


def mem_expr(base_reg: str, offset: int) -> str:
    reg = normalize_reg(base_reg)
    if offset == 0:
        return f"[{reg}]"
    if offset > 0:
        return f"[{reg}+{offset:#x}]"
    return f"[{reg}-{abs(offset):#x}]"


@dataclass(frozen=True)
class FieldRow:
    """One 4-byte aligned field compared across the player object and the other objects."""

    offset: int
    player_u32: int
    player_f32: float
    others_u32: tuple[int, ...]
    unique_to_player: bool
    all_equal: bool
    distinct_others: int

    @property
    def player_i32(self) -> int:
        return (
            self.player_u32 - 0x1_0000_0000 if self.player_u32 >= 0x8000_0000 else self.player_u32
        )

    @property
    def player_hex(self) -> str:
        return f"{self.player_u32:#x}"

    @property
    def player_float_text(self) -> str:
        f = self.player_f32
        if not math.isfinite(f) or abs(f) < 1e-4 or abs(f) > 1e7:
            return ""
        return f"{f:.4g}"

    @property
    def player_detail(self) -> str:
        ft = self.player_float_text
        if ft:
            return f"{self.player_i32} ({ft}f)"
        return str(self.player_i32)


@dataclass(frozen=True)
class ObjectComparison:
    """Side-by-side comparison of one player object against other sampled objects."""

    player: int
    others: tuple[int, ...]
    base_reg: str
    field_disp: int | None
    rows: tuple[FieldRow, ...]
    guesses: tuple[cv.FieldGuess, ...]
    skipped: tuple[int, ...] = ()

    def filtered(self, *, unique_only: bool = True, hide_same: bool = True) -> list[FieldRow]:
        out = list(self.rows)
        if unique_only:
            return [r for r in out if r.unique_to_player]
        if hide_same:
            return [r for r in out if not r.all_equal]
        return out


def compare_snapshots(
    player_addr: int,
    player_bytes: bytes,
    other_addrs: Sequence[int],
    other_bytes: Sequence[bytes],
    *,
    base_reg: str = "rax",
    field_disp: int | None = None,
    skipped: Sequence[int] = (),
) -> ObjectComparison:
    """Compare raw byte snapshots across objects, prioritizing unique player fields."""
    if len(other_addrs) != len(other_bytes):
        raise ValueError("other_addrs and other_bytes must match in length")
    if not other_addrs:
        raise LockFailed("Need at least one other object to compare against.")
    reg = normalize_reg(base_reg)
    guesses = tuple(
        cv.guess_fields(player_bytes, list(other_bytes), limit=max(1, len(player_bytes) // 4))
    )
    rows: list[FieldRow] = []
    for off in range(0, len(player_bytes) - 3, 4):
        (pv,) = struct.unpack_from("<I", player_bytes, off)
        (pf,) = struct.unpack_from("<f", player_bytes, off)
        ov = tuple(
            struct.unpack_from("<I", buf, off)[0] for buf in other_bytes if len(buf) >= off + 4
        )
        if not ov or (pv == 0 and all(v == 0 for v in ov)):
            continue
        unique = pv != 0 and pv not in ov
        all_eq = all(v == pv for v in ov)
        distinct = len(set(ov))
        rows.append(FieldRow(off, pv, pf, ov, unique, all_eq, distinct))
    rows.sort(
        key=lambda r: (
            0 if r.unique_to_player else (1 if not r.all_equal else 2),
            r.distinct_others if r.unique_to_player else 0,
            r.offset,
        )
    )
    return ObjectComparison(
        player=player_addr,
        others=tuple(other_addrs),
        base_reg=reg,
        field_disp=field_disp,
        rows=tuple(rows),
        guesses=guesses,
        skipped=tuple(skipped),
    )


def compare_objects(
    session: Session,
    player_obj: int,
    objects: Sequence[int],
    *,
    base_reg: str = "rax",
    field_disp: int | None = None,
    size: int = COMPARE_BYTES,
) -> ObjectComparison:
    """Read ``size`` bytes from ``player_obj`` and each other object, then compare them."""
    game = session.require_game()
    client = session.require_client()
    player_bytes = client.read(game.pid, player_obj, size)
    other_addrs: list[int] = []
    other_bytes: list[bytes] = []
    skipped: list[int] = []
    seen: set[int] = {player_obj, 0}
    for obj in objects:
        if obj in seen:
            continue
        seen.add(obj)
        try:
            other_bytes.append(client.read(game.pid, obj, size))
            other_addrs.append(obj)
        except (ConsoleBusy, ConnectionLost):
            raise
        except (ReadFailed, OSError):
            skipped.append(obj)
    if not other_addrs:
        raise LockFailed(
            "Only one readable object was seen. Collect or fight more objects first, "
            "then try again."
        )
    return compare_snapshots(
        player_obj,
        player_bytes,
        other_addrs,
        other_bytes,
        base_reg=base_reg,
        field_disp=field_disp,
        skipped=skipped,
    )


def unique_label(source: str, base: str = "not_player") -> str:
    """Return a NASM label name derived from ``base`` that doesn't collide with ``source``."""
    taken = {m.group(1) for m in _LABEL_DEF.finditer(source)}
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def condition_snippet(
    base_reg: str,
    field_offset: int,
    player_value: int,
    *,
    label: str = "not_player",
) -> str:
    """Red-zone-safe player-only NASM skeleton checking ``dword [base_reg+offset]``."""
    expr = mem_expr(base_reg, field_offset)
    val = player_value & 0xFFFF_FFFF
    return (
        f"; Player-only check: dword {expr} == {val:#x}\n"
        f"    pushfq\n"
        f"    cmp dword {expr}, {val:#x}\n"
        f"    jne {label}\n"
        f"    popfq\n"
        f"    ; --- player-only code ---\n"
        f"    original\n"
        f"    jmp return\n"
        f"{label}:\n"
        f"    popfq\n"
        f"    original\n"
        f"    jmp return\n"
    )


def wrap_with_condition(
    source: str,
    base_reg: str,
    field_offset: int,
    player_value: int,
) -> str:
    """Wrap an existing cave source with a player-only check, or build the full skeleton
    when ``source`` is empty or still the default template."""
    stripped = source.strip()
    if not stripped or stripped == DEFAULT_SOURCE.strip():
        return condition_snippet(base_reg, field_offset, player_value)
    label = unique_label(source, "not_player")
    expr = mem_expr(base_reg, field_offset)
    val = player_value & 0xFFFF_FFFF
    head = (
        f"; Player-only check: dword {expr} == {val:#x}\n"
        f"    pushfq\n"
        f"    cmp dword {expr}, {val:#x}\n"
        f"    jne {label}\n"
        f"    popfq\n"
    )
    tail = f"{label}:\n    popfq\n    original\n    jmp return\n"
    body = source if source.endswith("\n") else source + "\n"
    return f"{head}{body}{tail}"


__all__ = [
    "COMPARE_BYTES",
    "FieldRow",
    "ObjectComparison",
    "compare_objects",
    "compare_snapshots",
    "condition_snippet",
    "mem_expr",
    "normalize_reg",
    "unique_label",
    "wrap_with_condition",
]
