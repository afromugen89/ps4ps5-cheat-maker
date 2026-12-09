"""Watch and sampler filter expressions (spec PR-4 R2).

Supports three condition forms in Pro's Watch and Access panels:

- **Register compare:** ``r12 == 0x20000100``, ``rax != 0``, ``rcx < 100``
- **Memory dereference compare:** ``[r12+0x8] == 0x40048``, ``dword [rax-0x4] > 0``,
  ``qword [rbx] == 0x405100``, ``byte [rsi+0x10] == 1``
- **Address membership:** ``in 0x400100, eboot.bin+0x200`` (checks RIP),
  ``r12 in 0x20000100, 0x20000800``, or ``r12 not in ...``
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from cheatmaker.console.client import StopEvent, WatchHit
from cheatmaker.core import cave as cv
from cheatmaker.core.pro.addresses import parse_place
from cheatmaker.core.session import GameInfo
from cheatmaker.errors import CheatMakerError, ConnectionLost, ConsoleBusy

FilterKind = Literal["reg", "mem", "addr_list"]
FilterOp = Literal["==", "!=", "<", "<=", ">", ">=", "in", "not in"]
ReadFn = Callable[[int, int], bytes]

_VALID_REGS = frozenset(
    {
        "rax",
        "rbx",
        "rcx",
        "rdx",
        "rsi",
        "rdi",
        "rbp",
        "rsp",
        "r8",
        "r9",
        "r10",
        "r11",
        "r12",
        "r13",
        "r14",
        "r15",
        "rip",
        "rflags",
    }
)
_SIZE_WORDS = {"byte": 1, "word": 2, "dword": 4, "qword": 8}
_SIZE_UNPACK = {1: ("<B", "<b"), 2: ("<H", "<h"), 4: ("<I", "<i"), 8: ("<Q", "<q")}

_MEM_RE = re.compile(
    r"^\s*(?:(?P<size>byte|word|dword|qword)\s+)?\[\s*(?P<reg>[A-Za-z0-9]+)"
    r"(?:\s*(?P<sign>[+-])\s*(?P<off>(?:0x)?[0-9a-f]+h?))?\s*\]\s*"
    r"(?P<op>==|!=|<=|>=|<|>)\s*(?P<val>.+?)\s*$",
    re.IGNORECASE,
)
_ADDR_LIST_RE = re.compile(
    r"^\s*(?:(?P<reg>[A-Za-z0-9]+)\s+)?(?P<op>not\s+in|in)\s+(?P<items>.+?)\s*$",
    re.IGNORECASE,
)
_REG_RE = re.compile(
    r"^\s*(?P<reg>[A-Za-z0-9]+)\s*(?P<op>==|!=|<=|>=|<|>)\s*(?P<val>.+?)\s*$",
    re.IGNORECASE,
)
_HEX_SUFFIX = re.compile(r"^-?[0-9a-f]+h$", re.IGNORECASE)

BAD_FILTER = (
    "Type a filter like [r12+0x8] == 0x40048, r12 == 0x20000100, or r12 in 0x20000100, 0x20000800."
)


def _parse_int_literal(text: str) -> int:
    s = text.strip().replace("_", "")
    if _HEX_SUFFIX.match(s):
        return int(s[:-1], 16)
    return int(s, 0)


def _parse_value_or_place(text: str, game: GameInfo | None) -> int:
    s = text.strip()
    if "+" in s or "eboot" in s.lower():
        if game is None:
            raise ValueError(f"Connect to a running game before using module offsets in “{s}”.")
        return parse_place(s, game)
    try:
        return _parse_int_literal(s)
    except ValueError:
        raise ValueError(f"“{s}” isn't a number or hex value.") from None


def _parse_addr_item(text: str, game: GameInfo | None) -> int:
    s = text.strip()
    if not s:
        raise ValueError("Empty address in filter list.")
    if "+" in s or "eboot" in s.lower():
        if game is None:
            raise ValueError(f"Connect to a running game before using module offsets in “{s}”.")
        return parse_place(s, game)
    if s.lower().startswith("0x") or _HEX_SUFFIX.match(s):
        try:
            return _parse_int_literal(s)
        except ValueError:
            raise ValueError(f"“{s}” isn't a valid address.") from None
    try:
        return int(s, 16)
    except ValueError:
        raise ValueError(f"“{s}” isn't a valid hex address.") from None


def _compare(op: FilterOp, lhs: int, rhs: int) -> bool:
    if op == "==":
        return lhs == rhs
    if op == "!=":
        return lhs != rhs
    if op == "<":
        return lhs < rhs
    if op == "<=":
        return lhs <= rhs
    if op == ">":
        return lhs > rhs
    if op == ">=":
        return lhs >= rhs
    return False


@dataclass(frozen=True)
class WatchFilter:
    """A parsed filter for ``WatchSession`` (PC-side) or ``access_sampler`` (cave-side)."""

    kind: FilterKind
    reg: str = ""
    offset: int = 0
    size: int = 4
    op: FilterOp = "=="
    value: int = 0
    addresses: tuple[int, ...] = ()
    raw: str = ""

    def matches_hit(self, hit: WatchHit, read: ReadFn | None = None) -> bool:
        if self.kind == "reg":
            val = hit.reg(self.reg)
            if val is None:
                return False
            return _compare(self.op, val, self.value)
        if self.kind == "addr_list":
            val = hit.reg(self.reg) if self.reg else hit.rip
            if val is None:
                return False
            contained = val in self.addresses
            return not contained if self.op == "not in" else contained
        base = hit.reg(self.reg)
        if base is None or read is None:
            return False
        addr = (base + self.offset) & 0xFFFF_FFFF_FFFF_FFFF
        try:
            data = read(addr, self.size)
        except (ConsoleBusy, ConnectionLost):
            raise
        except CheatMakerError:
            return False
        if len(data) < self.size:
            return False
        ufmt, sfmt = _SIZE_UNPACK[self.size]
        fmt = sfmt if self.value < 0 else ufmt
        (loaded,) = struct.unpack_from(fmt, data, 0)
        return _compare(self.op, loaded, self.value)

    def matches(self, stop: StopEvent, read: ReadFn | None = None) -> bool:
        return self.matches_hit(stop.hit, read)

    def to_cave_filter(self, base_reg: str | None = None) -> cv.Filter:
        """Convert to a ``cave.Filter`` for ``sampler_code``, or raise ValueError."""
        if self.kind != "mem" or self.op != "==":
            raise ValueError(
                "Sampler-side filter must be a memory equality check like "
                "[r12+0x8] == 0x40048 or qword [r12] == 0x405100."
            )
        if base_reg is not None and self.reg != base_reg.lower():
            raise ValueError(
                f"Filter checks [{self.reg}...], but this instruction accesses through {base_reg}."
            )
        if self.size == 4:
            return cv.Filter("field", field=self.offset, field_value=self.value & 0xFFFF_FFFF)
        if self.size == 8 and self.offset == 0:
            return cv.Filter("vtable", vtable=self.value)
        raise ValueError(
            "Sampler-side filter only supports 4-byte [reg+off] == val or "
            "8-byte qword [reg] == vtable."
        )


def parse_filter(text: str, game: GameInfo | None = None) -> WatchFilter | None:
    """Parse ``text`` into a ``WatchFilter``, or None when blank. Raises ValueError."""
    s = text.strip()
    if not s:
        return None
    if m := _MEM_RE.match(s):
        reg = m.group("reg").lower()
        if reg not in _VALID_REGS or reg == "rflags":
            raise ValueError(f"Unknown register “{m.group('reg')}” in memory filter.")
        size = _SIZE_WORDS[(m.group("size") or "dword").lower()]
        off = 0
        if m.group("off") is not None:
            try:
                off = _parse_int_literal(m.group("off"))
            except ValueError:
                raise ValueError(f"Bad offset “{m.group('off')}” in memory filter.") from None
            if m.group("sign") == "-":
                off = -off
        op: FilterOp = m.group("op")  # type: ignore[assignment]
        val = _parse_value_or_place(m.group("val"), game)
        return WatchFilter(
            kind="mem",
            reg=reg,
            offset=off,
            size=size,
            op=op,
            value=val,
            raw=s,
        )
    if m := _ADDR_LIST_RE.match(s):
        reg = (m.group("reg") or "").lower()
        if reg and reg not in _VALID_REGS:
            raise ValueError(f"Unknown register “{m.group('reg')}” in address-list filter.")
        raw_op = "not in" if "not" in m.group("op").lower() else "in"
        op_list: FilterOp = raw_op  # type: ignore[assignment]
        tokens = [tok for part in m.group("items").split(",") for tok in part.split() if tok]
        if not tokens:
            raise ValueError("Type one or more addresses after 'in'.")
        addrs = tuple(_parse_addr_item(tok, game) for tok in tokens)
        return WatchFilter(
            kind="addr_list",
            reg=reg,
            op=op_list,
            addresses=addrs,
            raw=s,
        )
    if m := _REG_RE.match(s):
        reg = m.group("reg").lower()
        if reg not in _VALID_REGS:
            raise ValueError(f"Unknown register “{m.group('reg')}”.")
        op_reg: FilterOp = m.group("op")  # type: ignore[assignment]
        val = _parse_value_or_place(m.group("val"), game)
        return WatchFilter(kind="reg", reg=reg, op=op_reg, value=val, raw=s)
    raise ValueError(BAD_FILTER)


__all__ = [
    "BAD_FILTER",
    "FilterKind",
    "FilterOp",
    "WatchFilter",
    "parse_filter",
]
