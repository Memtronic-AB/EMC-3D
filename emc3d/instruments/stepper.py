"""Driver for the StepperBoard (CRC32-framed text protocol, see StepperBoard docs/protokoll.md).

The board is reached through the RPi TCP-to-serial bridge, which forwards the framed lines
unchanged. All public angles are degrees of table; steps are an internal detail.
"""
from __future__ import annotations

import queue
import threading
import time
import zlib

from ..core.settings import Settings
from .link import InstrumentError, LineLink


def frame(payload: str) -> str:
    return f"{payload}*{zlib.crc32(payload.encode()):08X}"


def unframe(line: str) -> tuple[str, bool]:
    payload, sep, crc = line.strip().rpartition("*")
    if not sep or len(crc) != 8:
        return line, False
    try:
        return payload, int(crc, 16) == zlib.crc32(payload.encode())
    except ValueError:
        return payload, False


class StepperError(InstrumentError):
    pass


class StepperBoard:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.link: LineLink | None = None
        self._lock = threading.Lock()
        self._replies: queue.Queue[str] = queue.Queue()
        self._events: queue.Queue[tuple[str, int | None]] = queue.Queue()
        self._pos_steps = 0
        self._stop = threading.Event()
        self._moving = False
        self._threads: list[threading.Thread] = []
        self.crc_errors = 0
        self.fault = False
        self.version = ""

    # ---------- conversion ----------
    @property
    def steps_per_deg(self) -> float:
        return self.settings.steps_per_deg

    def deg_to_steps(self, deg: float) -> int:
        return int(round(deg * self.steps_per_deg))

    @property
    def angle_deg(self) -> float:
        return self._pos_steps / self.steps_per_deg

    @property
    def connected(self) -> bool:
        return self.link is not None and not self._stop.is_set()

    # ---------- connection ----------
    def connect(self, ip: str, port: int) -> str:
        self.close()
        self.link = LineLink(ip, port, timeout_ms=3000)
        self._stop.clear()
        self.fault = False
        t = threading.Thread(target=self._reader, name="stepper-reader", daemon=True)
        t.start()
        self._threads = [t]
        try:
            self.command("PING")
            self.version = self.command("VER").removeprefix("OK VER").strip()
            self.apply_parameters()
            self.command("EN 1")
            self._pos_steps = int(self.command("POS").split()[-1])
        except Exception:
            self.close()
            raise
        p = threading.Thread(target=self._poller, name="stepper-poller", daemon=True)
        p.start()
        self._threads.append(p)
        return self.version

    def close(self) -> None:
        self._stop.set()
        link, self.link = self.link, None
        if link is not None:
            try:
                link.write_line(frame("EN 0"))
            except Exception:
                pass
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads = []
        if link is not None:
            link.close()

    # ---------- low level ----------
    def _reader(self) -> None:
        while not self._stop.is_set():
            link = self.link
            if link is None:
                return
            try:
                line = link.read_line(0.2)
            except Exception:
                self._stop.set()
                self._events.put(("LINKLOST", None))
                return
            if not line:
                continue
            payload, ok = unframe(line)
            if not ok:
                self.crc_errors += 1
                continue
            head = payload.split(None, 1)[0] if payload.strip() else ""
            if head == "EVT":
                self._handle_event(payload)
            elif head in ("OK", "ERR"):
                self._replies.put(payload)

    def _handle_event(self, payload: str) -> None:
        parts = payload.split()
        name = parts[1] if len(parts) > 1 else ""
        pos = None
        for p in parts[2:]:
            if p.startswith("POS="):
                try:
                    pos = int(p[4:])
                    self._pos_steps = pos
                except ValueError:
                    pass
        if name == "FAULT":
            self.fault = True
        self._events.put((name, pos))

    def _poller(self) -> None:
        while not self._stop.wait(0.25):
            if self._moving:
                try:
                    self._pos_steps = int(self.command("POS", timeout=1.0).split()[-1])
                except Exception:
                    pass

    def command(self, cmd: str, timeout: float = 3.0) -> str:
        """Send a command and return the OK reply line. Raises StepperError on ERR/timeout."""
        if self.link is None:
            raise StepperError("Stepper board is not connected.")
        with self._lock:
            while not self._replies.empty():
                self._replies.get_nowait()
            self.link.write_line(frame(cmd))
            name = cmd.split()[0].upper()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    reply = self._replies.get(timeout=max(0.01, deadline - time.monotonic()))
                except queue.Empty:
                    raise StepperError(f"Timeout waiting for reply to '{cmd}'") from None
                if reply.startswith("ERR"):
                    raise StepperError(f"{reply} (command: {cmd})")
                if name in reply.split():
                    return reply

    # ---------- parameters ----------
    def apply_parameters(self) -> None:
        s = self.settings
        spd = self.steps_per_deg

        def steps(v):
            return max(1, int(round(v * spd)))

        self.command(f"SET SPEED {steps(s.speed_deg_s)}")
        self.command(f"SET ACCEL {steps(s.accel_deg_s2)}")
        self.command(f"SET DECEL {steps(s.decel_deg_s2)}")
        self.command(f"SET VSTART {steps(s.vstart_deg_s)}")
        self.command(f"SET DIRINV {1 if s.dir_invert else 0}")
        self.command(f"SET VREF {int(s.vref_mv)}")

    # ---------- motion ----------
    def _wait_done(self, timeout: float, abort_event: threading.Event | None) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if abort_event is not None and abort_event.is_set():
                self.abort()
                raise StepperError("Aborted by operator.")
            try:
                name, _pos = self._events.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() > deadline:
                    self.abort()
                    raise StepperError("Timeout waiting for the table to reach its position.")
                continue
            if name in ("DONE", "STOPPED"):
                return
            if name == "ABORTED":
                raise StepperError("Movement aborted.")
            if name == "FAULT":
                raise StepperError("Motor driver fault (nFAULT).")
            if name == "LINKLOST":
                raise StepperError("Connection to the stepper board was lost.")

    def move_to_deg(self, deg: float, abort_event: threading.Event | None = None) -> None:
        """Move to an absolute table angle and wait for EVT DONE."""
        target = self.deg_to_steps(deg)
        if target == self._pos_steps:
            return
        s = self.settings
        dist = abs(target - self._pos_steps) / self.steps_per_deg
        timeout = dist / s.speed_deg_s + 2 * s.speed_deg_s / min(s.accel_deg_s2, s.decel_deg_s2) + 10
        while not self._events.empty():
            self._events.get_nowait()
        self._moving = True
        try:
            self.command(f"MOVETO {target}")
            self._wait_done(timeout, abort_event)
            self._pos_steps = int(self.command("POS").split()[-1])
        finally:
            self._moving = False

    def stop(self) -> None:
        if self.link:
            self.command("STOP")

    def abort(self) -> None:
        if self.link:
            try:
                self.link.write_line(frame("ABORT"))
            except Exception:
                pass

    def zero(self) -> None:
        """Declare the current position to be 0 degrees (table must be at rest)."""
        self.command("SETPOS 0")
        self._pos_steps = 0

    def status(self) -> dict:
        reply = self.command("STATUS")
        return dict(p.split("=", 1) for p in reply.split() if "=" in p)
