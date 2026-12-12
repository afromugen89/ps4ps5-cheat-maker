"""FakeConsole: a stand-in PS5 that serves recorded memory (AC-10.1).

Tests build one in code (``add_region``) or load a recorded dump directory
(``from_dump``): ``manifest.json`` + one ``.bin`` file per region. Use
``tools/record_dump.py`` on a real console to record new dumps.
"""

from __future__ import annotations

import contextlib
import json
import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from cheatmaker.console.client import (
    DEBUG_SLOTS,
    DebugState,
    ForegroundApp,
    MemMap,
    ProcInfo,
    ProgressFn,
    ScanHit,
    StopEvent,
    ThreadInfo,
    WatchHit,
    WatchKind,
    WatchUntil,
)
from cheatmaker.console.local_scan import (
    LocalScanSession,
    MultiScan,
    check_ways,
    drop_empty,
    one_way_each,
    restrict,
    way_parts,
)
from cheatmaker.console.ps5debug_ng import _GP_ORDER, _TAIL_ORDER
from cheatmaker.core.values import Compare, Scale, ValueType, part_value
from cheatmaker.errors import (
    ConnectionLost,
    DebuggerError,
    DebuggerLost,
    FirewallBlocked,
    PortInUse,
    ReadFailed,
    ScanNotSupported,
    WriteFailed,
)

PROT_R, PROT_W, PROT_X = 1, 2, 4


@dataclass
class _Region:
    map: MemMap
    data: bytearray


@dataclass
class FakeProcess:
    info: ProcInfo
    title: str = ""
    version: str = "01.000"
    regions: list[_Region] = field(default_factory=list)


class FakeClock:
    """Time that only moves when told: the FakeDebugger moves it while it "waits"."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


@dataclass
class FakeStop:
    """A scripted stop: watch ``slot`` or breakpoint ``slot`` fired with ``hit``, or
    an interactive ``stop`` signal."""

    slot: int
    hit: WatchHit
    dr6: int | None = None
    signal: int = 5  # SIGTRAP: a watch/bp fired; 17=SIGSTOP (BSD)
    lwpid: int = 100
    thread: str = "main"
    fpu: bytes = field(default=b"", repr=False)
    kind: Literal["watch", "bp", "stop"] = "watch"


class FakeDebugger:
    """A stand-in ``DebugSession`` (architecture-pro "FakeConsole extensions").

    Scripted stops come in ``stops`` order; a watch stop is delivered while its watch
    slot is set, a bp stop while its breakpoint slot is set, and a halt/stop when
    ``allow_stop=True``.
    """

    def __init__(self, console: FakeConsole) -> None:
        self.console = console
        self.pid: int | None = None
        self.state: DebugState = "detached"
        self.stops: list[FakeStop] = []
        self.calls: list[tuple] = []
        self.slots: dict[int, tuple[int, int, str]] = {}
        self.breakpoints: dict[int, int] = {}
        self.thread_list: list[ThreadInfo] = [ThreadInfo(100, 700, "main")]
        self.thread_regs: dict[int, dict[str, int]] = {}
        self.suspended_threads: set[int] = set()
        self.step_stops: list[FakeStop] = []
        self.clock = FakeClock()
        self.gap = 0.05
        self.port_in_use = False
        self.back_channel = True
        self.already_debugged_once = False
        self.game_exits_after: int | None = None
        self.lost_after: int | None = None
        self.never_reply = False
        self.dial_before_reply = False
        self.dead = False  # the debugger's own connection failed
        self.served = 0
        self.sessions = 0  # attaches that worked

    def flood(self, n: int, slot: int, hit: WatchHit) -> None:
        """Script ``n`` stops of the same instruction (the hit limit)."""
        self.stops.extend(FakeStop(slot, hit) for _ in range(n))

    def open(self, pid: int) -> FakeDebugger:
        self.pid = pid
        return self

    def attach(self) -> None:
        if self.state != "detached":
            raise DebuggerError("The debugger is already attached.")
        self.console._alive()
        if self.port_in_use:
            raise PortInUse("Port 755 is in use by another program.")
        if self.already_debugged_once:
            self.already_debugged_once = False
            self.calls += [("attach", self.pid), ("already_debugged",), ("detach",)]
        self.calls.append(("attach", self.pid))
        self.dead = False
        if self.never_reply:
            self.calls.append(("fresh_detach",))
            raise FirewallBlocked("The PS5 didn't connect back on TCP port 755.")
        if self.dial_before_reply:
            self.calls.append(("dialled_first",))
        if not self.back_channel:
            self.calls.append(("detach",))
            raise FirewallBlocked("The PS5 didn't connect back on TCP port 755.")
        self.state = "running"
        self.sessions += 1

    def _live(self) -> None:
        if self.state == "detached":
            raise DebuggerError("The debugger isn't attached.")
        if self.state == "lost":
            raise DebuggerLost("The debugger's connection stopped answering.")

    def _default_regs(self, lwpid: int) -> dict[str, int]:
        base = dict.fromkeys((*_GP_ORDER, *_TAIL_ORDER), 0)
        if lwpid in self.thread_regs:
            base.update(self.thread_regs[lwpid])
        else:
            proc = self.console._procs.get(self.pid or -1)
            if proc is not None and proc.regions:
                code = next((r.map.start for r in proc.regions if r.map.executable), 0)
                stack = next(
                    (r.map.start + len(r.data) // 2 for r in proc.regions if r.map.writable), 0
                )
                base["rip"] = code
                base["rsp"] = stack
        return base

    def set_watch(self, slot: int, addr: int, size: int, kind: str) -> None:
        from cheatmaker.console.debugger import watch_body  # validates like the real one

        watch_body(slot, addr, size, kind)  # type: ignore[arg-type]
        self._live()
        self.calls.append(("set", slot, addr, size, kind))
        self.slots[slot] = (addr, size, kind)

    def clear_watch(self, slot: int) -> None:
        self._live()
        self.calls.append(("clear", slot))
        self.slots.pop(slot, None)

    def set_breakpoint(self, slot: int, addr: int) -> None:
        from cheatmaker.console.debugger import breakpoint_body

        breakpoint_body(slot, addr, True)
        self._live()
        self.calls.append(("set_bp", slot, addr))
        self.breakpoints[slot] = addr

    def clear_breakpoint(self, slot: int) -> None:
        from cheatmaker.console.debugger import breakpoint_body

        breakpoint_body(slot, 0, False)
        self._live()
        self.calls.append(("clear_bp", slot))
        self.breakpoints.pop(slot, None)

    def halt(self) -> None:
        self._live()
        self.calls.append(("halt",))
        if not any(st.kind == "stop" for st in self.stops):
            tid = self.thread_list[0].lwpid if self.thread_list else 100
            tname = self.thread_list[0].name if self.thread_list else "main"
            regs = self._default_regs(tid)
            self.stops.append(
                FakeStop(
                    -1,
                    WatchHit(regs.get("rip", 0), regs),
                    dr6=0,
                    signal=17,
                    lwpid=tid,
                    thread=tname,
                    kind="stop",
                )
            )

    def step(self, lwpid: int | None = None) -> None:
        self._live()
        self.calls.append(("step", lwpid))
        self.state = "running"
        if self.step_stops:
            self.stops.append(self.step_stops.pop(0))

    def threads(self) -> list[ThreadInfo]:
        self._live()
        self.calls.append(("threads",))
        return list(self.thread_list)

    def suspend_thread(self, lwpid: int) -> None:
        self._live()
        self.calls.append(("suspend_thread", lwpid))
        self.suspended_threads.add(lwpid)

    def resume_thread(self, lwpid: int) -> None:
        self._live()
        self.calls.append(("resume_thread", lwpid))
        self.suspended_threads.discard(lwpid)

    def get_regs(self, lwpid: int) -> dict[str, int]:
        self._live()
        self.calls.append(("get_regs", lwpid))
        return self._default_regs(lwpid)

    def set_regs(self, lwpid: int, regs: dict[str, int], *, base: bytes | None = None) -> None:
        del base
        self._live()
        merged = self._default_regs(lwpid)
        merged.update({k.lower(): v for k, v in regs.items()})
        self.thread_regs[lwpid] = merged
        self.calls.append(("set_regs", lwpid, dict(regs)))

    def next_stop(self, timeout: float, *, allow_stop: bool = False) -> StopEvent | None:
        self._live()
        if self.game_exits_after is not None and self.served >= self.game_exits_after:
            self.state = "lost"
            raise DebuggerLost("The game closed while the debugger was attached.")
        if self.lost_after is not None and self.served >= self.lost_after:
            self.state, self.dead = "lost", True
            raise DebuggerLost("The debugger's connection stopped answering.")

        def runnable(st: FakeStop) -> bool:
            if st.kind == "watch":
                return st.slot in self.slots
            if st.kind == "bp":
                return st.slot in self.breakpoints
            return allow_stop

        k = next((k for k, st in enumerate(self.stops) if runnable(st)), None)
        if k is None:
            self.clock.advance(timeout)
            return None
        st = self.stops.pop(k)
        self.served += 1
        self.clock.advance(min(self.gap, timeout))
        allowed = (0, 5, 17, 19) if allow_stop else (0, 5)
        if st.signal not in allowed:  # as DebugSession
            self.state = "lost"
            why = (
                "The game closed while the debugger was attached."
                if st.signal == 9
                else f"The game stopped with signal {st.signal}, not at a watch."
            )
            raise DebuggerLost(why)
        self.state = "stopped"
        dr6 = (1 << st.slot if st.kind == "watch" else 0) if st.dr6 is None else st.dr6
        merged = self._default_regs(st.lwpid)
        merged.update({k.lower(): v for k, v in st.hit.regs.items()})
        merged["rip"] = st.hit.rip
        self.thread_regs[st.lwpid] = merged
        return StopEvent(st.lwpid, st.thread, st.hit, fpu=st.fpu, dr6=dr6, signal=st.signal)

    def resume(self) -> None:
        self._live()
        self.calls.append(("resume",))
        self.state = "running"

    def detach(self) -> None:
        if self.state == "detached":
            return
        if self.dead:  # as DebugSession: nothing on a dead wire, DETACH on a fresh one
            self.calls.append(("fresh_detach",))
        else:
            self.calls += [("clear_bp", k) for k in list(self.breakpoints)]
            self.calls += [("clear", k) for k in range(DEBUG_SLOTS)]
            self.calls.append(("detach",))
        self.breakpoints.clear()
        self.slots.clear()
        self.state = "detached"


class FakeConsole:
    def __init__(self, server_version: str = "1.3") -> None:
        self.server_version = server_version
        self._procs: dict[int, FakeProcess] = {}
        self.foreground_pid: int | None = None
        self.connected = True
        self._app_closed = False  # the app closed the link (it can open a new one)
        self.fail_writes = False
        # Writes to code are acknowledged but change nothing (seen on some consoles;
        # locker.patch_landed is there to notice).
        self.drop_code_writes = False
        self.supports_unknown_scan = True
        # addr -> RIPs that "write" it while watched (set by tests / dumps)
        self.writers: dict[int, list[int]] = {}
        # addr -> hits with registers. write_hits override ``writers`` for that addr;
        # an "access" watch sees read_hits plus the write hits (like DR7 RW=11).
        self.write_hits: dict[int, list[WatchHit]] = {}
        self.read_hits: dict[int, list[WatchHit]] = {}
        # instruction address -> hits of an "execute" breakpoint there (regs before it)
        self.exec_hits: dict[int, list[WatchHit]] = {}
        self.watched: list[tuple[int, int, str, float]] = []  # (addr, size, kind, timeout)
        self.until_answers: list[bool] = []  # what each watch's ``until`` said
        # Called before every read: lets a test "run the game" between requests
        # (e.g. tests/fakegame.py runs installed capture routines).
        self.game_ticks: list[Callable[[], None]] = []
        self.debugger = FakeDebugger(self)  # what open_debugger hands out
        self.pointer_passes: list[tuple[int, int]] = []
        self.writes: list[tuple[int, int, bytes]] = []
        self._lock = threading.RLock()
        self._scan: LocalScanSession | MultiScan | None = None
        self._scan_pid: int | None = None

    # -- building ----------------------------------------------------------
    def add_process(
        self,
        pid: int,
        name: str = "eboot.bin",
        title_id: str = "",
        title: str = "",
        version: str = "01.000",
        foreground: bool = True,
    ) -> FakeProcess:
        p = FakeProcess(ProcInfo(pid, name, title_id, ""), title, version)
        self._procs[pid] = p
        if foreground:
            self.foreground_pid = pid
        return p

    def remove_process(self, pid: int) -> None:
        self._procs.pop(pid, None)
        if self.foreground_pid == pid:
            self.foreground_pid = None

    def add_region(
        self, pid: int, name: str, start: int, data: bytes | int, prot: int = PROT_R | PROT_W
    ) -> MemMap:
        buf = bytearray(data)  # bytes, or an int size for zero-filled memory
        m = MemMap(name, start, start + len(buf), prot)
        self._procs[pid].regions.append(_Region(m, buf))
        return m

    def poke(self, pid: int, addr: int, data: bytes) -> None:
        """Change memory the way the game would (no write log, ignores fail_writes)."""
        r, off = self._locate(pid, addr, len(data))
        r.data[off : off + len(data)] = data

    def peek(self, pid: int, addr: int, size: int) -> bytes:
        r, off = self._locate(pid, addr, size)
        return bytes(r.data[off : off + size])

    def disconnect(self) -> None:
        """The link drops (Wi-Fi, PS5 off): a new connection fails too."""
        self.connected = False
        self._app_closed = False

    @classmethod
    def from_dump(cls, folder: str | Path) -> FakeConsole:
        folder = Path(folder)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        fake = cls(manifest.get("server_version", "1.3"))
        g = manifest["game"]
        pid = int(g["pid"])
        fake.add_process(
            pid,
            g.get("process", "eboot.bin"),
            g["title_id"],
            g.get("title", ""),
            g.get("version", "01.000"),
        )
        for r in manifest["regions"]:
            data = (folder / r["file"]).read_bytes()
            fake.add_region(pid, r["name"], int(r["start"], 16), data, int(r["prot"]))
        for addr, rips in manifest.get("writers", {}).items():
            fake.writers[int(addr, 16)] = [int(x, 16) for x in rips]
        return fake

    # -- helpers -------------------------------------------------------------
    def _alive(self) -> None:
        if not self.connected:
            raise ConnectionLost("fake console disconnected")

    def _proc(self, pid: int) -> FakeProcess:
        try:
            return self._procs[pid]
        except KeyError:
            raise ReadFailed(f"no process {pid}") from None

    def _locate(self, pid: int, addr: int, size: int) -> tuple[_Region, int]:
        for r in self._proc(pid).regions:
            if r.map.start <= addr and addr + size <= r.map.end:
                return r, addr - r.map.start
        raise ReadFailed(f"address {addr:#x}+{size} is not mapped in pid {pid}")

    # -- ConsoleClient -------------------------------------------------------
    def version(self) -> str:
        # version() is the first request on a new connection: after the app closed
        # its link (Connect again, a lost-link reset), a factory that hands back this
        # same console gets a working one, like a new socket would.
        if not self.connected and self._app_closed:
            self.connected, self._app_closed = True, False
        self._alive()
        return self.server_version

    def processes(self) -> list[ProcInfo]:
        self._alive()
        return [p.info for p in self._procs.values()]

    def foreground_app(self) -> ForegroundApp | None:
        self._alive()
        if self.foreground_pid is None or self.foreground_pid not in self._procs:
            return None
        p = self._procs[self.foreground_pid]
        return ForegroundApp(p.info.pid, p.info.title_id, p.title, p.version)

    def maps(self, pid: int) -> list[MemMap]:
        self._alive()
        return [r.map for r in self._proc(pid).regions]

    def read(self, pid: int, addr: int, size: int) -> bytes:
        self._alive()
        with self._lock:
            for tick in list(self.game_ticks):
                tick()
            return self.peek(pid, addr, size)

    def batch(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()  # no shared socket to hold

    def write(self, pid: int, addr: int, data: bytes) -> None:
        self._alive()
        if self.fail_writes:
            raise WriteFailed("the console refused the write (fake)")
        with self._lock:
            try:
                region, _off = self._locate(pid, addr, len(data))
                if not (self.drop_code_writes and region.map.executable):
                    self.poke(pid, addr, data)
            except ReadFailed as exc:
                raise WriteFailed(str(exc)) from None
            self.writes.append((pid, addr, bytes(data)))

    def scan_start(
        self,
        pid: int,
        regions: list[MemMap],
        vtype: ValueType,
        cmp: Compare,
        value: float | int | None,
        progress: ProgressFn | None = None,
        cancel: threading.Event | None = None,
        ways: tuple[Scale, ...] = (),
        *,
        keep_first: bool = False,
        keep_previous: bool = False,
    ) -> int:
        self._alive()
        if cmp is Compare.UNKNOWN and not self.supports_unknown_scan:
            raise ScanNotSupported("unknown-value scan not available")
        self._scan_pid = pid
        if ways:
            check_ways(cmp, value)
            parts = way_parts(vtype, ways)
            sessions = []
            for i, (vt, way) in enumerate(parts):
                v = part_value(vt, way, cmp, value)
                if v is not None:
                    s = self._session(pid)
                    s.first(regions, vt, cmp, v, None, cancel)
                    s.way = way
                    sessions.append(s)
                if progress:
                    progress((i + 1) / len(parts))
            if not sessions:
                raise ValueError("no number type can hold that percent")
            one_way_each(sessions)
            drop_empty(sessions, lambda s: len(s.hits))
            self._scan = MultiScan(sessions)
            return len(self._scan.hits)
        if isinstance(vtype, tuple):
            if cmp is not Compare.UNKNOWN or value is not None:
                raise ValueError("several number types at once is for unknown searches only")
            sessions = []
            for i, vt in enumerate(vtype):
                s = self._session(pid)
                s.first(regions, vt, cmp, value, None, cancel)
                sessions.append(s)
                if progress:
                    progress((i + 1) / len(vtype))
            self._scan = MultiScan(sessions)
            return len(self._scan.hits)
        self._scan = self._session(pid)
        return self._scan.first(regions, vtype, cmp, value, progress, cancel)

    def _session(self, pid: int) -> LocalScanSession:
        return LocalScanSession(lambda a, n: self.read(pid, a, n))

    def scan_next(
        self,
        cmp: Compare,
        value: float | int | None,
        progress: ProgressFn | None = None,
        cancel: threading.Event | None = None,
    ) -> int:
        self._alive()
        if self._scan is None:
            raise ValueError("no scan to narrow down; start a new search")
        return self._scan.next(cmp, value, progress, cancel)

    def scan_results(self, limit: int, offset: int = 0) -> list[ScanHit]:
        self._alive()
        return [] if self._scan is None else self._scan.results(limit, offset)

    def scan_counts(self) -> dict[ValueType, int]:
        if self._scan is None:
            return {}
        if isinstance(self._scan, MultiScan):
            return self._scan.counts()
        return {} if self._scan.vtype is None else {self._scan.vtype: len(self._scan.hits)}

    def scan_way_counts(self) -> dict[tuple[ValueType, Scale | None], int]:
        if isinstance(self._scan, MultiScan):
            return self._scan.way_counts()
        if self._scan is None or self._scan.vtype is None:
            return {}
        return {(self._scan.vtype, self._scan.way): len(self._scan.hits)}

    def scan_restrict(self, hits: list[ScanHit]) -> int:
        self._alive()
        if self._scan_pid is None:
            raise ValueError("no search to narrow down; start a new search")
        pid = self._scan_pid
        fallback = next(iter(self.scan_counts()), None)
        self._scan = restrict(hits, lambda: self._session(pid), fallback)
        return len(self._scan.hits)

    def scan_rebase(
        self,
        progress: ProgressFn | None = None,
        cancel: threading.Event | None = None,
    ) -> int:
        self._alive()
        if self._scan is None:
            raise ValueError("no scan to narrow down; start a new search")
        if isinstance(self._scan, MultiScan):
            return self._scan.rebase(progress, cancel)
        self._scan.hits = self._scan.rebased(progress, cancel)
        return len(self._scan.hits)

    def scan_cancel(self) -> None:
        self._scan = None
        self._scan_pid = None

    def find_pointers(
        self,
        pid: int,
        regions: list[MemMap],
        low: int,
        high: int,
        keep,
        progress: ProgressFn | None = None,
        cancel: threading.Event | None = None,
    ) -> list[tuple[int, int]]:
        self._alive()
        self.pointer_passes.append((low, high))
        out = []
        for r in regions:
            data = self.read(pid, r.start, r.size)
            for off in range(0, len(data) - 7, 8):
                (v,) = struct.unpack_from("<Q", data, off)
                if low <= v <= high and keep(v):
                    out.append((r.start + off, v))
        if progress:
            progress(1.0)
        return out

    def watch(
        self,
        pid: int,
        addr: int,
        size: int,
        kind: WatchKind,
        timeout_s: float,
        *,
        until: WatchUntil | None = None,
    ) -> list[WatchHit]:
        """All the recorded hits at once. ``until`` is asked once, with them all and
        no time passed (the fake doesn't wait)."""
        self._alive()
        self._proc(pid)
        if kind not in ("write", "access", "execute"):
            raise ValueError(f"unknown watch kind {kind!r}")
        if kind == "execute" and size != 1:
            raise ValueError("an execute breakpoint covers 1 byte")
        self.watched.append((addr, size, kind, timeout_s))
        writes = self.write_hits.get(addr)
        if writes is None:
            writes = [WatchHit(r) for r in self.writers.get(addr, [])]
        if kind == "execute":
            hits = list(self.exec_hits.get(addr, []))
        elif kind == "write":
            hits = list(writes)
        else:
            hits = [*self.read_hits.get(addr, []), *writes]
        hits = hits[:16]
        if until is not None:
            self.until_answers.append(bool(until(list(hits), 0.0)))
        return hits

    def open_debugger(self, pid: int) -> FakeDebugger:
        self._alive()
        self._proc(pid)
        return self.debugger.open(pid)

    def watch_writes(
        self,
        pid: int,
        addr: int,
        size: int,
        timeout_s: float,
        *,
        until: WatchUntil | None = None,
    ) -> list[int]:
        return [h.rip for h in self.watch(pid, addr, size, "write", timeout_s, until=until)]

    def close(self) -> None:
        if self.connected:
            self._app_closed = True
        self.connected = False
