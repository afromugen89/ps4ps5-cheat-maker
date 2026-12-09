"""The Pro debugger session (architecture-pro "Console connections and slots").

``DebugSession`` owns everything about one debugger session on PS5Debug-NG:

- **Its own connection** on port 744, opened only by ``attach`` (AC-1.1), so a long
  watch never holds the socket that reads, writes and freezes use.
- **The back channel.** The PS5 dials back to the PC on port 755 and sends one
  0x4A0-byte packet per stop. The listener is bound and already accepting (on its own
  thread) *before* ``DEBUG_ATTACH`` is sent, since NG may dial back before it answers.
  A failed bind is "Port 755 is in use". The attach reply and the dial back must both
  come within ``ATTACH_DEADLINE`` (10 s, AC-1.3); otherwise the session detaches (on a
  fresh connection when its own is stuck) and raises FirewallBlocked naming the port.
  A PS5 that dialled back but never answered the attach is not the firewall: that is a
  plain DebuggerError (``ATTACH_NO_REPLY``). Closing the session wakes the accept at
  once (the listener is shut, and the accept polls every ``ACCEPT_POLL_S``); a dial
  back arriving after that is closed, not kept.
  On Windows the port is bound with ``SO_EXCLUSIVEADDRUSE`` (no second program can
  take it over).
- **Already debugged** (a session cut off earlier): detach, wait 2 s, try once more.
- **Keep-alive.** ``VERSION`` every ``KEEPALIVE_S`` on the debugger socket, only while
  attached, running and idle (never while a thread is stopped or a command is
  pending). A keep-alive that fails leaves the socket out of step, so one miss makes
  the session lost; it never reconnects by itself.
- **Signals.** Only SIGTRAP (a watch firing) is a hit. Any other signal ends the
  session (SIGKILL: the game closed). A status that isn't a stop status (signal 0) is
  taken as a hit: NG's status field is UNVERIFIED (C-P3d).
- **DR6.** Each stop carries the debug registers; bits 0-3 of DR6 say which of the
  four watch slots fired (NG 1.3.2 keeps DR6 intact: console test C-P3d).
- **Detach** clears all four slots, sends ``DEBUG_DETACH`` and closes the listener; it
  is safe to call more than once and runs in ``finally`` on every end path
  (``with DebugSession(...)``).

The command IDs and layouts match ``ps5debug_ng.py`` and ReaperPy's ``ps5_ext.py``
(MIT, credited in NOTICE); the behaviour above follows ReaperPy's debugger. All of it
is UNVERIFIED on the console until tests C-P3a..e pass.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from cheatmaker.console.client import (
    DEBUG_SLOTS,
    MAX_BREAKPOINTS,
    DebugState,
    StopEvent,
    ThreadInfo,
    WatchHit,
    WatchKind,
)
from cheatmaker.console.ps5debug_ng import (
    _DR7_KIND,
    _DR7_LEN,
    ATTACH_TIMEOUT,
    INTERRUPT_PORT,
    INTERRUPT_SIZE,
    REG64_OFFSET,
    REG64_SIZE,
    Cmd,
    Ps5DebugNgClient,
    Status,
    _Wire,
    listen_options,
    pack_struct_reg,
    parse_struct_reg,
)
from cheatmaker.errors import (
    CheatMakerError,
    ConnectionLost,
    DebuggerError,
    DebuggerLost,
    FirewallBlocked,
    PortInUse,
    ProtocolError,
)

log = logging.getLogger(__name__)
_T = TypeVar("_T")

ATTACH_DEADLINE = 10.0
"""Seconds from the start of ``attach`` until both the attach reply and the PS5's dial
back must have come; otherwise the firewall is blamed (AC-1.3: within 10 s)."""
FRESH_DETACH_TIMEOUT = 2.0
KEEPALIVE_S = 2.0
ALREADY_DEBUG_WAIT = 2.0
"""After an "already debugged" answer: detach, wait this long, attach once more."""
POLL_S = 0.5  # the back-channel reader checks for the end this often
ACCEPT_POLL_S = 0.2
"""The accept thread checks this often whether the session is closing (m-D)."""
STOP_LOG_INFO = 20
"""Stops per session logged at INFO (their raw status, C-P3d); later ones at DEBUG."""
FPU_OFFSET = 0xE0
FPU_SIZE = 832
DBREGS_OFFSET = 0x420
DR6_INDEX = 6
SIGTRAP = 5
SIGKILL = 9
SIGSTOP_BSD = 17
SIGSTOP_LINUX = 19
INTERACTIVE_SIGNALS = frozenset({0, SIGTRAP, SIGSTOP_BSD, SIGSTOP_LINUX})
THREAD_INFO_SIZE = 40
STOPPED_STATUS = 0x7F
"""A wait status whose low byte is 0x7F is "stopped"; the signal is the next byte."""

PORT_IN_USE = (
    "Port {port} is in use by another program, so the debugger can't start. Close the "
    "other debugger (e.g. ReaperPy) and try again."
)
FIREWALL = (
    "The PS5 didn't connect back on TCP port {port}. Windows Firewall is probably "
    "blocking it: allow Cheat Maker on private networks (or open TCP port {port}), then "
    "try again."
)
ATTACH_REFUSED = "The PS5 wouldn't attach the debugger to the game ({reason})."
ATTACH_NO_REPLY = (
    "The PS5 connected back on port {port} but never answered the attach. Try again; "
    "if it keeps happening, restart PS5Debug-NG."
)
GAME_CLOSED = "The game closed while the debugger was attached."
SIGNAL_STOP = "The game stopped with signal {signal}, not at a watch."
BACK_CLOSED = "The PS5 closed the debugger's back channel."
KEEPALIVE_LOST = "The debugger's connection stopped answering."
NOT_ATTACHED = "The debugger isn't attached."


def stop_signal(status: int) -> int:
    """The signal of a FreeBSD wait status, 0 when it isn't a stop."""
    return (status >> 8) & 0xFF if status & 0xFF == STOPPED_STATUS else 0


def parse_stop(packet: bytes) -> StopEvent:
    """One 0x4A0-byte back-channel packet: lwpid and status at 0, the thread name at
    [8:48], ``struct reg`` at 0x30, savefpu at 0xE0, and ``dbregs`` (16 x u64) at 0x420
    with DR6 at index 6."""
    if len(packet) != INTERRUPT_SIZE:
        raise ProtocolError(f"stop packet is {len(packet)} bytes, expected {INTERRUPT_SIZE}")
    lwpid, status = struct.unpack_from("<II", packet, 0)
    name = packet[8:REG64_OFFSET].split(b"\x00", 1)[0].decode("utf-8", "replace")
    regs = parse_struct_reg(packet[REG64_OFFSET : REG64_OFFSET + REG64_SIZE])
    dbregs = struct.unpack_from("<16Q", packet, DBREGS_OFFSET)
    return StopEvent(
        lwpid,
        name,
        WatchHit(regs["rip"], regs, raw=bytes(packet)),
        fpu=bytes(packet[FPU_OFFSET : FPU_OFFSET + FPU_SIZE]),
        dr6=dbregs[DR6_INDEX],
        signal=stop_signal(status),
    )


def watch_body(slot: int, addr: int, size: int, kind: WatchKind) -> bytes:
    """``DEBUG_SET_WATCHPOINT``'s 24-byte body (index, enabled, length code, breaktype,
    address). ValueError for a slot, size or kind x86 can't watch."""
    if not 0 <= slot < DEBUG_SLOTS:
        raise ValueError(f"watch slot {slot} isn't 0-{DEBUG_SLOTS - 1}")
    if size not in _DR7_LEN:
        raise ValueError(f"can't watch {size} bytes")
    if kind not in _DR7_KIND:
        raise ValueError(f"unknown watch kind {kind!r}")
    if kind == "execute" and size != 1:
        raise ValueError("an execute breakpoint covers 1 byte")
    return struct.pack("<IIIIQ", slot, 1, _DR7_LEN[size], _DR7_KIND[kind], addr)


def breakpoint_body(slot: int, addr: int, enabled: bool = True) -> bytes:
    """``DEBUG_SET_BREAKPOINT``'s 16-byte body (index, enabled, address)."""
    if not 0 <= slot < MAX_BREAKPOINTS:
        raise ValueError(f"breakpoint slot {slot} isn't 0-{MAX_BREAKPOINTS - 1}")
    if enabled and addr < 0:
        raise ValueError("breakpoint address can't be negative")
    return struct.pack("<IIQ", slot, 1 if enabled else 0, addr if enabled else 0)


def _clear_body(slot: int) -> bytes:
    return struct.pack("<IIIIQ", slot, 0, 0, 0, 0)


class DebugSession:
    """See the module docstring. Thread use: one worker drives it (attach, watches,
    ``next_stop``, ``resume``, detach); the session's own threads read the back channel
    and send the keep-alive."""

    def __init__(
        self,
        host: str,
        port: int,
        pid: int,
        *,
        listen_port: int = INTERRUPT_PORT,
        timeout: float = 8.0,
        deadline: float = ATTACH_DEADLINE,
        keepalive_s: float = KEEPALIVE_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.host, self.port, self.pid = host, port, pid
        self.listen_port = listen_port  # tests use 0: any free port
        self.listen_bound = 0  # the port really listened on
        self.timeout = timeout
        self.deadline = deadline
        self.keepalive_s = keepalive_s
        self.sleep = sleep
        self.state: DebugState = "detached"
        self._w: _Wire | None = None
        self._listener: socket.socket | None = None
        self._back: socket.socket | None = None
        self._attached = False
        self._maybe_attached = False  # ATTACH was sent but its answer never came
        self._accepted = threading.Event()  # the accept thread finished
        self._back_lock = threading.Lock()  # the accept thread hands _back over vs _close
        self._dead = False  # the debugger socket failed: nothing more is sent on it
        self._cmd = threading.Lock()  # one command at a time on the debugger socket
        self._stops: queue.Queue[StopEvent | DebuggerLost] = queue.Queue()
        self._waiting = 0  # stops reported and not resumed yet
        self._count = threading.Lock()  # guards _waiting and state (reader vs worker)
        self._end = threading.Event()
        self._threads: list[threading.Thread] = []
        self._lost_why = KEEPALIVE_LOST
        self._stops_seen = 0  # stops this session (the first STOP_LOG_INFO at INFO)
        self.slots: dict[int, tuple[int, int, WatchKind]] = {}
        self.breakpoints: dict[int, int] = {}

    # -- context manager: detach in finally ------------------------------------------
    def __enter__(self) -> DebugSession:
        self.attach()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.detach()

    # -- attach ----------------------------------------------------------------------------
    def attach(self) -> None:
        if self.state != "detached":
            raise DebuggerError("The debugger is already attached.")
        started = time.monotonic()
        deadline = started + self.deadline
        self._end.clear()  # set again by _close: the accept thread watches it
        try:
            self._listen()
            self._start_accept(deadline)
            self._w = _Wire(Ps5DebugNgClient._open(self.host, self.port, self.timeout))
            self._attach_command(deadline)
            self._wait_back(deadline)
        except BaseException:
            # the error is decided: a fresh detach mustn't hold it past the deadline
            # (AC-1.3: the firewall message within 10 s), so it goes on a thread (BUG-02)
            self._close(fresh_in_background=True)
            raise
        self._stops = queue.Queue()
        self._stops_seen = 0
        self._lost_why = KEEPALIVE_LOST
        self.state = "running"
        for target in (self._read_back, self._keep_alive):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        log.info(
            "action=pro_debug_attach pid=%d port=%d took_ms=%d",
            self.pid,
            self.listen_bound,
            (time.monotonic() - started) * 1000,
        )

    def _listen(self) -> None:
        """Bind the back-channel port before attaching (the PS5 dials in at once)."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listen_options(listener)
            listener.bind(("0.0.0.0", self.listen_port))
            listener.listen(1)
        except OSError as exc:
            listener.close()
            log.warning("action=pro_debug_listen port=%d reason=%s", self.listen_port, exc)
            raise PortInUse(PORT_IN_USE.format(port=self.listen_port)) from exc
        self._listener = listener
        self.listen_bound = listener.getsockname()[1]

    def _start_accept(self, deadline: float) -> None:
        """Accept the PS5's dial back on a thread, from before ``DEBUG_ATTACH`` on."""
        listener = self._listener
        assert listener is not None
        self._accepted.clear()
        peer_ip = _console_ip(self.host)

        def accept() -> None:
            try:
                taken = _accept_until(listener, deadline, self._end, peer_ip)
                if taken is not None:
                    self._take_back(*taken)
            finally:
                self._accepted.set()

        t = threading.Thread(target=accept, daemon=True)
        t.start()
        self._threads.append(t)

    def _take_back(self, conn: socket.socket, peer: tuple) -> None:
        """Keep the dial back, unless the session is closing already: then nobody
        would close it (m-A). ``_back`` is set before ``_accepted``."""
        conn.settimeout(POLL_S)
        with self._back_lock:
            if self._end.is_set():
                log.info("action=pro_debug_back_channel peer=%s result=too_late", peer[0])
                with contextlib.suppress(OSError):
                    conn.close()
                return
            self._back = conn
        log.info("action=pro_debug_back_channel peer=%s", peer[0])

    def _firewall(self, why: str) -> FirewallBlocked:
        log.warning(
            "action=pro_debug_attach result=no_back_channel port=%d reason=%s",
            self.listen_bound,
            why,
        )
        return FirewallBlocked(FIREWALL.format(port=self.listen_port))

    def _attach_command(self, deadline: float) -> None:
        for attempt in (1, 2):
            left = min(ATTACH_TIMEOUT, deadline - time.monotonic())
            if left <= 0:
                raise self._firewall("no time left to attach")
            self._maybe_attached = True
            try:
                status = self._request(Cmd.DEBUG_ATTACH, struct.pack("<I", self.pid), left)
            except DebuggerLost as exc:
                if not _timed_out(exc):
                    raise
                if self._back is not None:  # it dialled back: not the firewall
                    log.warning("action=pro_debug_attach result=no_reply back_channel=1")
                    raise DebuggerError(ATTACH_NO_REPLY.format(port=self.listen_port)) from exc
                # NG may wait for its dial back before it answers
                raise self._firewall("no attach reply") from exc
            if status == Status.SUCCESS:
                self._attached = True
                return
            self._maybe_attached = False
            if status == Status.ALREADY_DEBUG and attempt == 1:
                log.info("action=pro_debug_attach result=already_debugged retry=1")
                self._request(Cmd.DEBUG_DETACH)
                self.sleep(ALREADY_DEBUG_WAIT)
                continue
            raise DebuggerError(ATTACH_REFUSED.format(reason=_status_name(status)))

    def _wait_back(self, deadline: float) -> None:
        self._accepted.wait(max(0.0, deadline - time.monotonic()))
        if self._back is None:
            raise self._firewall("no dial back")

    # -- commands ------------------------------------------------------------------------
    def _request(self, cmd: int, body: bytes = b"", timeout: float | None = None) -> int:
        """Send one command and return its status. A dropped socket is DebuggerLost
        (never ConnectionLost: the main connection is fine)."""
        w = self._w
        if w is None or self._dead:
            raise DebuggerError(NOT_ATTACHED)
        with self._cmd:
            try:
                old = w.sock.gettimeout()
                if timeout is not None:
                    w.sock.settimeout(timeout)
                try:
                    w.request(cmd, body)
                    return w.status()
                finally:
                    with contextlib.suppress(OSError):
                        w.sock.settimeout(old)
            except (ConnectionLost, OSError) as exc:
                self._dead = True
                self._lose(KEEPALIVE_LOST)
                raise DebuggerLost(f"{KEEPALIVE_LOST} ({exc})") from exc

    def _check_live(self) -> _Wire:
        if self.state == "detached":
            raise DebuggerError(NOT_ATTACHED)
        if self.state == "lost":
            raise DebuggerLost(self._lost_why)
        w = self._w
        if w is None or self._dead:
            raise DebuggerError(NOT_ATTACHED)
        return w

    def _request_reply(
        self, cmd: int, body: bytes, read_fn: Callable[[_Wire], _T], what: str
    ) -> _T:
        w = self._check_live()
        with self._cmd:
            try:
                w.request(cmd, body)
                status = w.status()
                if status != Status.SUCCESS:
                    raise DebuggerError(f"{what}: the PS5 answered {_status_name(status)}")
                return read_fn(w)
            except (ConnectionLost, OSError) as exc:
                self._dead = True
                self._lose(KEEPALIVE_LOST)
                raise DebuggerLost(f"{KEEPALIVE_LOST} ({exc})") from exc

    def _command(self, cmd: int, body: bytes, what: str) -> None:
        self._check_live()
        status = self._request(cmd, body)
        if status != Status.SUCCESS:
            raise DebuggerError(f"{what}: the PS5 answered {_status_name(status)}")

    def set_watch(self, slot: int, addr: int, size: int, kind: WatchKind) -> None:
        body = watch_body(slot, addr, size, kind)
        self._command(Cmd.DEBUG_SET_WATCHPOINT, body, "set watch")
        self.slots[slot] = (addr, size, kind)
        log.info("action=pro_debug_watch slot=%d addr=%#x size=%d kind=%s", slot, addr, size, kind)

    def clear_watch(self, slot: int) -> None:
        if not 0 <= slot < DEBUG_SLOTS:
            raise ValueError(f"watch slot {slot} isn't 0-{DEBUG_SLOTS - 1}")
        self._command(Cmd.DEBUG_SET_WATCHPOINT, _clear_body(slot), "clear watch")
        self.slots.pop(slot, None)

    def set_breakpoint(self, slot: int, addr: int) -> None:
        body = breakpoint_body(slot, addr, True)
        self._command(Cmd.DEBUG_SET_BREAKPOINT, body, "set breakpoint")
        self.breakpoints[slot] = addr
        log.info("action=pro_debug_bp slot=%d addr=%#x", slot, addr)

    def clear_breakpoint(self, slot: int) -> None:
        body = breakpoint_body(slot, 0, False)
        self._command(Cmd.DEBUG_SET_BREAKPOINT, body, "clear breakpoint")
        self.breakpoints.pop(slot, None)
        log.info("action=pro_debug_bp_clear slot=%d", slot)

    def halt(self) -> None:
        self._command(Cmd.DEBUG_CONTINUE, struct.pack("<I", 1), "halt")
        log.info("action=pro_debug_halt pid=%d", self.pid)

    def step(self, lwpid: int | None = None) -> None:
        if lwpid is None:
            self._command(Cmd.DEBUG_STEP, b"", "step")
        else:
            self._command(Cmd.DEBUG_STEP_THREAD, struct.pack("<I", lwpid), "step thread")
        with self._count:
            self._waiting = max(0, self._waiting - 1)
            if self._waiting == 0 and self.state == "stopped":
                self.state = "running"

    def threads(self) -> list[ThreadInfo]:
        def read_list(w: _Wire) -> list[int]:
            count = w.u32()
            return list(struct.unpack(f"<{count}I", w.recv(count * 4))) if count else []

        def read_info(w: _Wire) -> tuple[int, int, str]:
            rec = w.recv(THREAD_INFO_SIZE)
            tid, prio = struct.unpack_from("<II", rec, 0)
            name = rec[8:THREAD_INFO_SIZE].split(b"\x00", 1)[0].decode("utf-8", "replace")
            return tid, prio, name

        lwpids = self._request_reply(Cmd.DEBUG_GET_THREAD_LIST, b"", read_list, "thread list")
        out: list[ThreadInfo] = []
        for lwpid in lwpids:
            try:
                _tid, prio, name = self._request_reply(
                    Cmd.DEBUG_THREAD_INFO, struct.pack("<I", lwpid), read_info, "thread info"
                )
            except DebuggerError:
                prio, name = 0, ""
            out.append(ThreadInfo(lwpid, prio, name))
        return out

    def suspend_thread(self, lwpid: int) -> None:
        self._command(Cmd.DEBUG_SUSPEND_THREAD, struct.pack("<I", lwpid), "suspend thread")

    def resume_thread(self, lwpid: int) -> None:
        self._command(Cmd.DEBUG_RESUME_THREAD, struct.pack("<I", lwpid), "resume thread")

    def get_regs(self, lwpid: int) -> dict[str, int]:
        blob = self._request_reply(
            Cmd.DEBUG_GETREGS,
            struct.pack("<I", lwpid),
            lambda w: w.recv(REG64_SIZE),
            "get registers",
        )
        return parse_struct_reg(blob)

    def set_regs(self, lwpid: int, regs: dict[str, int], *, base: bytes | None = None) -> None:
        base_blob = (
            self._request_reply(
                Cmd.DEBUG_GETREGS,
                struct.pack("<I", lwpid),
                lambda w: w.recv(REG64_SIZE),
                "get registers",
            )
            if base is None
            else base
        )
        blob = pack_struct_reg(regs, base_blob)
        self._command(
            Cmd.DEBUG_SETREGS, struct.pack("<II", lwpid, REG64_SIZE) + blob, "set registers"
        )

    def resume(self) -> None:
        self._command(Cmd.DEBUG_CONTINUE, struct.pack("<I", 0), "continue")
        with self._count:
            self._waiting = max(0, self._waiting - 1)
            if self._waiting == 0 and self.state == "stopped":
                self.state = "running"

    # -- stops -----------------------------------------------------------------------------
    def next_stop(self, timeout: float, *, allow_stop: bool = False) -> StopEvent | None:
        if self.state == "detached":
            raise DebuggerError(NOT_ATTACHED)
        try:
            item = self._stops.get(timeout=max(0.0, timeout))
        except queue.Empty:
            return None
        if isinstance(item, DebuggerLost):
            self._stops.put(item)  # every later call says the same
            raise item
        if item.signal == SIGKILL:
            self._lose(GAME_CLOSED)
            raise DebuggerLost(GAME_CLOSED)
        allowed = INTERACTIVE_SIGNALS if allow_stop else (SIGTRAP, 0)
        if item.signal not in allowed:
            why = SIGNAL_STOP.format(signal=item.signal)
            self._lose(why)
            raise DebuggerLost(why)
        return item

    def _read_back(self) -> None:
        conn = self._back
        if conn is None:
            return
        buf = b""
        while not self._end.is_set():
            try:
                chunk = conn.recv(INTERRUPT_SIZE - len(buf))
            except TimeoutError:
                continue
            except OSError as exc:
                if not self._end.is_set():
                    log.warning("action=pro_debug_back_channel result=lost reason=%s", exc)
                    self._lose(BACK_CLOSED)
                return
            if not chunk:
                if not self._end.is_set():
                    self._lose(BACK_CLOSED)
                return
            buf += chunk
            if len(buf) < INTERRUPT_SIZE:
                continue
            try:
                stop = parse_stop(buf)
            except CheatMakerError as exc:  # never kill the reader on one bad packet
                log.warning("action=pro_debug_stop result=bad_packet reason=%s", exc)
            else:
                # the raw wait status, for console test C-P3d (what NG really sends)
                self._stops_seen += 1
                log.log(
                    logging.INFO if self._stops_seen <= STOP_LOG_INFO else logging.DEBUG,
                    "action=pro_debug_stop lwpid=%d status=%#x signal=%d dr6=%#x",
                    stop.lwpid,
                    struct.unpack_from("<I", buf, 4)[0],
                    stop.signal,
                    stop.dr6,
                )
                with self._count:
                    self._waiting += 1
                    if self.state == "running":
                        self.state = "stopped"
                self._stops.put(stop)
            buf = b""

    def _lose(self, why: str) -> None:
        with self._count:
            if self.state in ("lost", "detached"):
                return
            self.state = "lost"
            self._lost_why = why
        log.warning("action=pro_debug_lost pid=%d reason=%s", self.pid, why)
        self._stops.put(DebuggerLost(why))

    # -- keep-alive ---------------------------------------------------------------------------
    def _keep_alive(self) -> None:
        while not self._end.wait(self.keepalive_s):
            if self.state != "running" or self._waiting:
                continue  # never while a thread is stopped (AC-11.2)
            if not self._cmd.acquire(blocking=False):
                continue  # a command is on its way: that proves the link too
            try:
                ok = self._ping()
            finally:
                self._cmd.release()
            if not ok:
                self._lose(KEEPALIVE_LOST)
                return

    def _ping(self) -> bool:
        w = self._w
        if w is None:
            return False
        try:
            w.request(Cmd.VERSION)
            w.recv(w.u32())
        except (ConnectionLost, OSError) as exc:  # a late answer would put it out of step
            self._dead = True
            log.info("action=pro_debug_keepalive result=miss reason=%s", exc)
            return False
        return True

    # -- detach --------------------------------------------------------------------------------
    def detach(self) -> None:
        """Clear active breakpoints and all four watch slots, ``DEBUG_DETACH``, close
        the listener. Best effort and safe to repeat: whatever fails is logged, the
        sockets are always closed."""
        if self.state == "detached" and self._w is None:
            return
        self._end.set()
        try:
            if self._attached and not self._dead:
                for slot in list(self.breakpoints):
                    self._quiet(Cmd.DEBUG_SET_BREAKPOINT, breakpoint_body(slot, 0, False))
                for slot in range(DEBUG_SLOTS):
                    self._quiet(Cmd.DEBUG_SET_WATCHPOINT, _clear_body(slot))
        finally:
            self._close()
        log.info("action=pro_debug_detach pid=%d", self.pid)

    def _quiet(self, cmd: int, body: bytes = b"") -> None:
        try:
            self._request(cmd, body)
        except CheatMakerError as exc:
            log.warning("action=pro_debug_detach step=%s reason=%s", Cmd(cmd).name, exc)

    def _detach_fresh(self) -> None:
        """``DEBUG_DETACH`` on a new connection: ours is stuck or gone, but the game may
        still be attached (an attach whose answer never came)."""
        try:
            w = _Wire(Ps5DebugNgClient._open(self.host, self.port, FRESH_DETACH_TIMEOUT))
        except CheatMakerError as exc:
            log.warning("action=pro_debug_detach fresh=1 reason=%s", exc)
            return
        try:
            w.request(Cmd.DEBUG_DETACH)
            log.info("action=pro_debug_detach fresh=1 status=%s", _status_name(w.status()))
        except CheatMakerError as exc:
            log.warning("action=pro_debug_detach fresh=1 reason=%s", exc)
        finally:
            w.close()

    def _close(self, *, fresh_in_background: bool = False) -> None:
        """Detach if attached (also after a firewall timeout), then close everything.
        ``fresh_in_background``: a detach that needs a fresh connection runs on a daemon
        thread (a failed attach raises at once; the detach is still always tried)."""
        self._end.set()
        if self._attached or self._maybe_attached:
            if self._w is not None and not self._dead:
                with contextlib.suppress(CheatMakerError, OSError):
                    self._request(Cmd.DEBUG_DETACH)
            elif fresh_in_background:
                threading.Thread(target=self._detach_fresh, daemon=True).start()
            else:
                self._detach_fresh()
        self._attached = self._maybe_attached = False
        if self._listener is not None:  # wakes a pending accept at once (m-D)
            with contextlib.suppress(OSError):
                self._listener.shutdown(socket.SHUT_RDWR)
        with self._back_lock:  # a dial back after this is closed by the accept thread
            back = self._back
        for sock in (back, self._listener):
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
        if self._w is not None:
            self._w.close()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=2)
        self._back = self._listener = self._w = None
        self._threads = []
        self.slots.clear()
        self.breakpoints.clear()
        self._waiting = 0
        self._dead = False
        self.state = "detached"


def _console_ip(host: str) -> str | None:
    """The console's IP address, which the dial back must come from. None when the
    name doesn't resolve (then any caller is taken, as before)."""
    try:
        return socket.gethostbyname(host)
    except OSError as exc:
        log.warning("action=pro_debug_listen host=%s resolve_failed=%s", host, exc)
        return None


def _accept_until(
    listener: socket.socket,
    deadline: float,
    end: threading.Event,
    peer_ip: str | None = None,
) -> tuple[socket.socket, tuple] | None:
    """Accept the dial back before ``deadline``; None at the deadline, when ``end`` is
    set or the listener is shut. A short timeout loop, so a closing session never waits
    for the deadline (a closed listener doesn't wake ``accept`` on every OS). With
    ``peer_ip``, a connection from anywhere else (another machine on the network) is
    closed and the wait goes on: only the console's stop packets are trusted."""
    while not end.is_set():
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            listener.settimeout(min(ACCEPT_POLL_S, left))
            conn, peer = listener.accept()
        except TimeoutError:
            continue
        except OSError:  # shut or closed by _close
            return None
        if peer_ip is not None and peer[0] != peer_ip:
            log.warning("action=pro_debug_back_channel peer=%s result=not_the_console", peer[0])
            with contextlib.suppress(OSError):
                conn.close()
            continue
        return conn, peer
    return None


def _status_name(status: int) -> str:
    return Status(status).name if status in Status._value2member_map_ else f"{status:#010x}"


def _timed_out(exc: BaseException) -> bool:
    """Did ``exc`` (or what caused it) come from a socket timeout?"""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, TimeoutError):
            return True
        seen = seen.__cause__
    return False
