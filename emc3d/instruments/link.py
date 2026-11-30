"""Raw-socket line link via pyvisa-py (TCPIP::host::port::SOCKET)."""
from __future__ import annotations

import pyvisa
from pyvisa.constants import StatusCode
from pyvisa.errors import VisaIOError


class InstrumentError(RuntimeError):
    pass


_rm = None


def resource_manager():
    global _rm
    if _rm is None:
        _rm = pyvisa.ResourceManager("@py")
    return _rm


def open_socket(ip: str, port: int, timeout_ms: int = 5000):
    rm = resource_manager()
    try:
        inst = rm.open_resource(f"TCPIP::{ip}::{int(port)}::SOCKET",
                                read_termination="\n", write_termination="\n",
                                open_timeout=timeout_ms)
    except VisaIOError as exc:
        raise InstrumentError(f"Cannot connect to {ip}:{port} ({exc})") from exc
    inst.timeout = timeout_ms
    inst.chunk_size = 1 << 20
    return inst


class LineLink:
    """Line-oriented socket link. Lines are written with a trailing newline."""

    def __init__(self, ip: str, port: int, timeout_ms: int = 5000):
        self.inst = open_socket(ip, port, timeout_ms)

    def write_line(self, text: str) -> None:
        self.inst.write(text)

    def read_line(self, timeout_s: float) -> str | None:
        """Next line without terminator, or None on timeout."""
        self.inst.timeout = max(1, int(timeout_s * 1000))
        try:
            return self.inst.read_raw().decode("ascii", errors="replace").strip("\r\n")
        except VisaIOError as exc:
            if exc.error_code == StatusCode.error_timeout:
                return None
            raise InstrumentError(str(exc)) from exc

    def close(self) -> None:
        try:
            self.inst.close()
        except Exception:
            pass
