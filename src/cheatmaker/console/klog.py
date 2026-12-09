"""PS5 Kernel log TCP reader (spec PR-13 R2, port 3232).

Reads UTF-8 lines asynchronously from the PS5 klog socket (TCP port 3232) and
classifies crash / page-fault lines so the UI can highlight and filter them safely.
This keeps its own connection separate from port 744 and contains no Qt code.
"""

from __future__ import annotations

import contextlib
import logging
import re
import socket
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

log = logging.getLogger(__name__)

KLOG_PORT = 3232
CONNECT_TIMEOUT = 4.0
POLL_S = 0.25
MAX_LINES = 5000

KlogLevel = Literal["normal", "warn", "fault"]

_FAULT_RE = re.compile(
    r"(?:page\s+fault|fatal\s+trap|double\s+fault|general\s+protection|kernel\s+(?:trap|panic)|"
    r"\bpanic\b|\bsigsegv\b|\bsigbus\b|\bsigabrt\b|\bsigill\b|\bcrash(?:ed)?\b|"
    r"unhandled\s+exception|\babort(?:ed)?\b)",
    re.IGNORECASE,
)
_WARN_RE = re.compile(r"(?:\berror\b|\bwarn(?:ing)?\b|\bfailed\b|\bkilled\b|\btimeout\b)", re.I)


class KlogSocket(Protocol):
    def settimeout(self, value: float | None) -> None: ...
    def recv(self, bufsize: int) -> bytes: ...
    def close(self) -> None: ...


SocketOpener = Callable[[str, int, float], KlogSocket]


def classify_line(line: str) -> KlogLevel:
    """Classify one kernel log line as ``fault``, ``warn``, or ``normal``."""
    if _FAULT_RE.search(line):
        return "fault"
    if _WARN_RE.search(line):
        return "warn"
    return "normal"


@dataclass(frozen=True)
class KlogLine:
    seq: int
    text: str
    level: KlogLevel


def _default_open(host: str, port: int, timeout: float) -> KlogSocket:
    return socket.create_connection((host, port), timeout=timeout)


class KlogStream:
    """Background TCP reader for port 3232 kernel logs."""

    def __init__(
        self,
        host: str,
        port: int = KLOG_PORT,
        *,
        on_line: Callable[[KlogLine], None] | None = None,
        on_state: Callable[[str], None] | None = None,
        opener: SocketOpener | None = None,
        timeout: float = CONNECT_TIMEOUT,
        max_lines: int = MAX_LINES,
    ) -> None:
        self.host = host.strip()
        self.port = port
        self.on_line = on_line
        self.on_state = on_state
        self.opener = opener or _default_open
        self.timeout = timeout
        self.lines: deque[KlogLine] = deque(maxlen=max_lines)
        self.fault_count = 0
        self.total_count = 0
        self._seq = 0
        self._sock: KlogSocket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        if self.active:
            return
        if not self.host:
            raise ValueError("Type the PS5's IP address first.")
        self._stop.clear()
        sock = self.opener(self.host, self.port, self.timeout)
        sock.settimeout(POLL_S)
        self._sock = sock
        log.info("action=pro_klog_connect host=%s port=%d", self.host, self.port)
        if self.on_state is not None:
            self.on_state("connected")
        self._thread = threading.Thread(target=self._run, name="klog-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            shut = getattr(sock, "shutdown", None)
            if callable(shut):
                with contextlib.suppress(OSError):
                    shut(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        t = self._thread
        self._thread = None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _emit_line(self, raw_line: str) -> None:
        text = raw_line.rstrip("\r")
        if not text:
            return
        self._seq += 1
        level = classify_line(text)
        item = KlogLine(self._seq, text, level)
        self.lines.append(item)
        self.total_count += 1
        if level == "fault":
            self.fault_count += 1
        if self.on_line is not None:
            self.on_line(item)

    def _run(self) -> None:
        sock = self._sock
        if sock is None:
            return
        buf = bytearray()
        why = "disconnected"
        try:
            while not self._stop.is_set():
                try:
                    chunk = sock.recv(4096)
                except TimeoutError:
                    continue
                except OSError as exc:
                    if not self._stop.is_set():
                        why = f"error: {exc}"
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(buf[:nl]).decode("utf-8", errors="replace")
                    del buf[: nl + 1]
                    self._emit_line(line)
            if buf:
                self._emit_line(bytes(buf).decode("utf-8", errors="replace"))
        finally:
            self._stop.set()
            with contextlib.suppress(OSError):
                sock.close()
            self._sock = None
            log.info(
                "action=pro_klog_close state=%s lines=%d faults=%d",
                why,
                self.total_count,
                self.fault_count,
            )
            if self.on_state is not None:
                self.on_state(why)


__all__ = [
    "CONNECT_TIMEOUT",
    "KLOG_PORT",
    "MAX_LINES",
    "KlogLevel",
    "KlogLine",
    "KlogSocket",
    "KlogStream",
    "classify_line",
]
