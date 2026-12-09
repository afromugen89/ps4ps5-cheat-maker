"""Interactive debugger controller (spec PR-11 R3).

Drives breakpoints, hardware watchpoints, halt/continue/step-in/step-over/step-out/run-to,
registers (GPR + XMM), 16-entry stack reading with symbol annotation, thread listing, and
pausing the Freezer while stopped (AC-11.1 to AC-11.3). Pure core logic — no Qt imports.
"""

from __future__ import annotations

import contextlib
import logging
import struct
from dataclasses import dataclass, field

import iced_x86 as ix

from cheatmaker.console.client import (
    DEBUG_SLOTS,
    TEMP_BP_SLOTS,
    Debugger,
    DebugState,
    MemMap,
    ThreadInfo,
    WatchKind,
    open_debugger,
)
from cheatmaker.console.ps5debug_ng import _GP_ORDER, _TAIL_ORDER, parse_xmm
from cheatmaker.core.freezer import Freezer
from cheatmaker.core.pro.asm import insn_text
from cheatmaker.core.session import DEBUGGER_IN_USE, GameInfo, Session
from cheatmaker.errors import CheatMakerError, DebuggerError, DebuggerInUse, DebuggerLost

log = logging.getLogger(__name__)

STACK_ENTRIES = 16
USER_BP_SLOTS = TEMP_BP_SLOTS[0]
_STEP_OVER_SLOT, _STEP_OUT_SLOT = TEMP_BP_SLOTS
EDITABLE_REGS = frozenset((*_GP_ORDER, *_TAIL_ORDER))
_MAX_INSN = 15


def format_xmm(data: bytes) -> str:
    """Format a 16-byte XMM vector as qwords + 4 float32 lanes."""
    if len(data) < 16:
        return data.hex(" ")
    q0, q1 = struct.unpack("<QQ", data[:16])
    f0, f1, f2, f3 = struct.unpack("<4f", data[:16])
    return f"{q1:016x} {q0:016x}  ({f0:.4g}, {f1:.4g}, {f2:.4g}, {f3:.4g})"


@dataclass(frozen=True)
class BreakpointInfo:
    slot: int
    address: int
    enabled: bool = True


@dataclass(frozen=True)
class StackEntry:
    index: int
    address: int
    value: int
    symbol: str = ""


@dataclass(frozen=True)
class StopSnapshot:
    lwpid: int
    thread: str
    rip: int
    rsp: int
    signal: int
    regs: dict[str, int]
    xmm: dict[str, bytes]
    stack: list[StackEntry] = field(default_factory=list)
    threads: list[ThreadInfo] = field(default_factory=list)
    slot: int | None = None
    frozen_paused: bool = False


class DebugController:
    """Session-backed interactive debugger for Pro mode (AC-11.1..11.3)."""

    def __init__(
        self,
        session: Session,
        freezer: Freezer | None = None,
        owner: str = "Pro debugger",
    ) -> None:
        self.session = session
        self.freezer = freezer
        self.owner = owner
        self._dbg: Debugger | None = None
        self._bp_by_addr: dict[int, BreakpointInfo] = {}
        self._user_slots: dict[int, BreakpointInfo] = {}
        self._temp_slots: set[int] = set()
        self._last_stop: StopSnapshot | None = None
        self._paused_freezer = False

    @property
    def state(self) -> DebugState:
        return self._dbg.state if self._dbg is not None else "detached"

    @property
    def attached(self) -> bool:
        return self._dbg is not None and self._dbg.state in ("running", "stopped")

    @property
    def stopped(self) -> bool:
        return self._dbg is not None and self._dbg.state == "stopped"

    @property
    def breakpoints(self) -> list[BreakpointInfo]:
        return sorted(self._bp_by_addr.values(), key=lambda b: b.slot)

    @property
    def watches(self) -> dict[int, tuple[int, int, WatchKind]]:
        if self._dbg is None:
            return {}
        return dict(getattr(self._dbg, "slots", {}))

    @property
    def last_stop(self) -> StopSnapshot | None:
        return self._last_stop

    # -- lifecycle ----------------------------------------------------------------------
    def attach(self) -> None:
        """Open a debug session exclusively for ``self.owner`` and attach to the game."""
        if self.attached:
            return
        game = self.session.require_game()
        client = self.session.require_client()
        with self.session._debug_lock:
            if self.session.debug_owner is not None:
                raise DebuggerInUse(DEBUGGER_IN_USE.format(owner=self.session.debug_owner))
            self.session.debug_owner = self.owner
        try:
            dbg = open_debugger(client, game.pid)
            dbg.attach()
        except BaseException:
            self._release_owner()
            raise
        self._dbg = dbg
        self._bp_by_addr.clear()
        self._user_slots.clear()
        self._temp_slots.clear()
        self._last_stop = None
        log.info("action=pro_debug_session state=attached pid=%d", game.pid)

    def detach(self) -> None:
        """Clear all breakpoints and watchpoints, detach, resume freezer, release owner."""
        dbg = self._dbg
        try:
            self._clear_temp_bps()
            if dbg is not None:
                with contextlib.suppress(CheatMakerError):
                    dbg.detach()
        finally:
            self._dbg = None
            self._bp_by_addr.clear()
            self._user_slots.clear()
            self._temp_slots.clear()
            self._last_stop = None
            self._resume_freezer()
            self._release_owner()
            log.info("action=pro_debug_session state=detached")

    def _release_owner(self) -> None:
        with self.session._debug_lock:
            if self.session.debug_owner == self.owner:
                self.session.debug_owner = None

    def _require_dbg(self):
        if self._dbg is None:
            raise DebuggerError("Attach the debugger first.")
        if self._dbg.state == "lost":
            self._resume_freezer()
            raise DebuggerLost("The debugger connection was lost.")
        return self._dbg

    def _require_stopped(self) -> tuple[object, StopSnapshot]:
        dbg = self._require_dbg()
        if dbg.state != "stopped" or self._last_stop is None:
            raise DebuggerError("Halt or hit a breakpoint first.")
        return dbg, self._last_stop

    def _pause_freezer(self) -> None:
        if self.freezer is not None and not self._paused_freezer:
            self.freezer.pause_all()
            self._paused_freezer = True

    def _resume_freezer(self) -> None:
        if self.freezer is not None and self._paused_freezer:
            self.freezer.resume_all()
            self._paused_freezer = False

    def _clear_temp_bps(self) -> None:
        dbg = self._dbg
        for slot in list(self._temp_slots):
            if dbg is not None and slot in getattr(dbg, "breakpoints", {}):
                with contextlib.suppress(CheatMakerError):
                    dbg.clear_breakpoint(slot)
            self._temp_slots.discard(slot)

    # -- breakpoints & watches ---------------------------------------------------------
    def add_breakpoint(self, addr: int) -> BreakpointInfo:
        dbg = self._require_dbg()
        existing = self._bp_by_addr.get(addr)
        if existing is not None:
            if existing.enabled:
                return existing
            dbg.set_breakpoint(existing.slot, addr)
            updated = BreakpointInfo(existing.slot, addr, True)
            self._bp_by_addr[addr] = updated
            self._user_slots[existing.slot] = updated
            return updated
        slot = next((s for s in range(USER_BP_SLOTS) if s not in self._user_slots), None)
        if slot is None:
            raise DebuggerError(f"All {USER_BP_SLOTS} breakpoint slots are in use.")
        dbg.set_breakpoint(slot, addr)
        bp = BreakpointInfo(slot, addr, True)
        self._bp_by_addr[addr] = bp
        self._user_slots[slot] = bp
        return bp

    def remove_breakpoint(self, slot: int) -> None:
        dbg = self._require_dbg()
        bp = self._user_slots.pop(slot, None)
        if bp is not None:
            self._bp_by_addr.pop(bp.address, None)
        dbg.clear_breakpoint(slot)

    def toggle_breakpoint(self, addr: int) -> BreakpointInfo:
        dbg = self._require_dbg()
        existing = self._bp_by_addr.get(addr)
        if existing is None:
            return self.add_breakpoint(addr)
        if existing.enabled:
            dbg.clear_breakpoint(existing.slot)
            updated = BreakpointInfo(existing.slot, addr, False)
        else:
            dbg.set_breakpoint(existing.slot, addr)
            updated = BreakpointInfo(existing.slot, addr, True)
        self._bp_by_addr[addr] = updated
        self._user_slots[existing.slot] = updated
        return updated

    def add_watch(self, addr: int, size: int, kind: WatchKind = "write") -> int:
        dbg = self._require_dbg()
        used = getattr(dbg, "slots", {})
        slot = next((s for s in range(DEBUG_SLOTS) if s not in used), None)
        if slot is None:
            raise DebuggerError(f"All {DEBUG_SLOTS} watchpoint slots are in use.")
        dbg.set_watch(slot, addr, size, kind)
        return slot

    def remove_watch(self, slot: int) -> None:
        self._require_dbg().clear_watch(slot)

    # -- execution control -------------------------------------------------------------
    def halt(self) -> None:
        self._require_dbg().halt()

    def continue_run(self) -> None:
        dbg = self._require_dbg()
        self._resume_freezer()
        dbg.resume()

    def step_in(self) -> None:
        dbg = self._require_dbg()
        lwpid = self._last_stop.lwpid if self._last_stop is not None else None
        self._resume_freezer()
        dbg.step(lwpid)

    def step_over(self) -> None:
        dbg, stop = self._require_stopped()
        insn = self._decode_one(stop.rip)
        if insn is not None and insn.flow_control == ix.FlowControl.CALL:
            self._set_temp_and_go(_STEP_OVER_SLOT, insn.next_ip, dbg)
            return
        self.step_in()

    def step_out(self) -> None:
        dbg, stop = self._require_stopped()
        game = self.session.require_game()
        client = self.session.require_client()
        raw = client.read(game.pid, stop.rsp, 8)
        if len(raw) < 8:
            raise DebuggerError("Couldn't read the return address from the stack.")
        (ret_addr,) = struct.unpack("<Q", raw)
        if ret_addr == 0:
            raise DebuggerError("Return address at [RSP] is 0.")
        self._set_temp_and_go(_STEP_OUT_SLOT, ret_addr, dbg)

    def run_to(self, addr: int) -> None:
        dbg = self._require_dbg()
        if addr < 0:
            raise ValueError("Target address can't be negative.")
        self._set_temp_and_go(_STEP_OVER_SLOT, addr, dbg, resume_always=False)

    def _set_temp_and_go(self, slot: int, addr: int, dbg, *, resume_always: bool = True) -> None:
        dbg.set_breakpoint(slot, addr)
        self._temp_slots.add(slot)
        self._resume_freezer()
        if resume_always or dbg.state == "stopped":
            dbg.resume()

    def _decode_one(self, rip: int) -> ix.Instruction | None:
        if rip <= 0:
            return None
        game = self.session.require_game()
        client = self.session.require_client()
        try:
            raw = client.read(game.pid, rip, _MAX_INSN)
        except CheatMakerError:
            return None
        if not raw:
            return None
        insn = ix.Decoder(64, raw, ip=rip).decode()
        return None if insn.code == ix.Code.INVALID or insn.len <= 0 else insn

    # -- stop snapshot & state ---------------------------------------------------------
    def poll_stop(self, timeout: float = 0.0) -> StopSnapshot | None:
        dbg = self._require_dbg()
        try:
            ev = dbg.next_stop(timeout, allow_stop=True)
        except DebuggerLost:
            self._resume_freezer()
            raise
        if ev is None:
            return None
        self._clear_temp_bps()
        self._pause_freezer()
        regs = dict(ev.hit.regs)
        with contextlib.suppress(DebuggerError):
            fetched = dbg.get_regs(ev.lwpid)
            if fetched:
                regs = fetched
        rip = regs.get("rip", ev.hit.rip)
        rsp = regs.get("rsp", 0)
        xmm = parse_xmm(ev.fpu)
        stack = self._read_stack(rsp)
        try:
            thread_list = dbg.threads()
        except DebuggerError:
            thread_list = [ThreadInfo(ev.lwpid, 0, ev.thread)]
        snap = StopSnapshot(
            lwpid=ev.lwpid,
            thread=ev.thread,
            rip=rip,
            rsp=rsp,
            signal=ev.signal,
            regs=regs,
            xmm=xmm,
            stack=stack,
            threads=thread_list,
            slot=ev.slot,
            frozen_paused=self.freezer.held if self.freezer is not None else False,
        )
        self._last_stop = snap
        return snap

    def _read_stack(self, rsp: int) -> list[StackEntry]:
        if rsp <= 0:
            return []
        game = self.session.require_game()
        client = self.session.require_client()
        try:
            raw = client.read(game.pid, rsp, STACK_ENTRIES * 8)
        except CheatMakerError:
            return []
        try:
            maps = client.maps(game.pid)
        except CheatMakerError:
            maps = []
        entries: list[StackEntry] = []
        count = min(STACK_ENTRIES, len(raw) // 8)
        for i in range(count):
            (val,) = struct.unpack_from("<Q", raw, i * 8)
            sym = _symbol_for(val, game, maps)
            entries.append(StackEntry(i, rsp + i * 8, val, sym))
        return entries

    def set_register(self, name: str, value: int) -> StopSnapshot:
        dbg, stop = self._require_stopped()
        reg = name.strip().lower()
        if reg not in EDITABLE_REGS:
            raise ValueError(f"Unknown or read-only register {name!r}.")
        val = value & 0xFFFF_FFFF_FFFF_FFFF
        dbg.set_regs(stop.lwpid, {reg: val})
        regs = dict(stop.regs)
        regs[reg] = val
        rip = regs.get("rip", stop.rip)
        rsp = regs.get("rsp", stop.rsp)
        stack = self._read_stack(rsp) if reg == "rsp" else stop.stack
        updated = StopSnapshot(
            lwpid=stop.lwpid,
            thread=stop.thread,
            rip=rip,
            rsp=rsp,
            signal=stop.signal,
            regs=regs,
            xmm=stop.xmm,
            stack=stack,
            threads=stop.threads,
            slot=stop.slot,
            frozen_paused=stop.frozen_paused,
        )
        self._last_stop = updated
        return updated

    def threads(self) -> list[ThreadInfo]:
        return self._require_dbg().threads()

    def disassemble_around(self, addr: int, count: int = 32) -> list[tuple[int, bytes, str]]:
        """Decode instructions around ``addr`` for the debugger disassembly view."""
        if addr <= 0:
            return []
        game = self.session.require_game()
        client = self.session.require_client()
        m = next((m for m in client.maps(game.pid) if m.contains(addr)), None)
        if m is None or not m.readable:
            return []
        before = max(m.start, addr - 32)
        size = min(m.end - before, count * 15 + 32)
        code = client.read(game.pid, before, size)
        at = addr - before
        start = at
        for cand in range(0, at):
            dec = list(ix.Decoder(64, code[cand:], ip=before + cand))
            if any(i.ip == addr and i.code != ix.Code.INVALID for i in dec):
                start = cand
                break
        rows: list[tuple[int, bytes, str]] = []
        for insn in ix.Decoder(64, code[start:], ip=before + start):
            if insn.code == ix.Code.INVALID:
                rows.append((insn.ip, code[insn.ip - before : insn.ip - before + 1], "db ??"))
                break
            off = insn.ip - before
            rows.append((insn.ip, code[off : off + insn.len], insn_text(insn)))
            if len(rows) >= count and insn.ip >= addr:
                break
        return rows


def _symbol_for(addr: int, game: GameInfo, maps: list[MemMap]) -> str:
    if game.module_base <= addr < game.module_end:
        return f"{game.process}+{addr - game.module_base:#x}"
    for m in maps:
        if m.executable and m.contains(addr):
            return f"{m.name}+{addr - m.start:#x}"
    return ""


__all__ = [
    "EDITABLE_REGS",
    "STACK_ENTRIES",
    "USER_BP_SLOTS",
    "BreakpointInfo",
    "DebugController",
    "StackEntry",
    "StopSnapshot",
    "format_xmm",
]
