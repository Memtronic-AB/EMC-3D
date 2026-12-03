"""Simulated FPL1003 (SCPI over TCP) and StepperBoard (CRC-framed protocol over TCP).

They are real TCP servers, so the production drivers are exercised unchanged. Used by the
test-suite and by "Use simulators" in the Connect dialog.

    python -m emc3d.sim            # run both on 5025 / 5555 for manual testing
"""
from __future__ import annotations

import math
import socket
import socketserver
import threading
import time
import zlib

import numpy as np

from .core.settings import Settings


class SimWorld:
    """Shared state: the table angle drives the simulated emissions."""

    def __init__(self, steps_per_deg: float):
        self.steps_per_deg = steps_per_deg
        self.pos_steps = 0
        # (frequency Hz, level dBuV at the worst angle, worst-case angle deg)
        self.emitters = [(45e6, 38.0, 40.0), (150e6, 31.0, 130.0),
                         (433.92e6, 34.0, 250.0), (800e6, 27.0, 330.0)]
        self.rng = np.random.default_rng(1)

    @property
    def angle(self) -> float:
        return self.pos_steps / self.steps_per_deg

    def level_at(self, freq: np.ndarray, rbw: float) -> np.ndarray:
        out = self.rng.normal(2.0, 1.0, size=freq.shape)  # noise floor, dBuV
        for f0, lvl, a0 in self.emitters:
            d = abs((self.angle - a0 + 180.0) % 360.0 - 180.0)
            lv = lvl - 0.3 * d
            out = np.where(np.abs(freq - f0) <= rbw / 2.0, np.maximum(out, lv), out)
        return out


# ------------------------------------------------------------------ stepper board
def _frame(p: str) -> bytes:
    return f"{p}*{zlib.crc32(p.encode()):08X}\r\n".encode()


class SimBoard:
    def __init__(self, world: SimWorld, time_scale: float = 0.02, bad_crc_every: int = 0):
        self.world = world
        self.time_scale = time_scale  # simulated motion takes real_time * time_scale
        self.params = {"SPEED": 1000, "ACCEL": 1000, "DECEL": 1000, "VSTART": 50, "HSPEED": 200,
                       "HDIR": -1, "HMAX": 100000, "DIRINV": 0, "VREF": 0, "MODE": 0, "TOFF": 0}
        self.en = 0
        self.moving = False
        self.abort_flag = threading.Event()
        self.send = None
        self.log: list[str] = []

    def handle(self, line: str, send) -> None:
        self.send = send
        payload, sep, crc = line.strip().rpartition("*")
        if not sep or len(crc) != 8 or int(crc, 16) != zlib.crc32(payload.encode()):
            send("ERR CRC")
            return
        self.log.append(payload)
        parts = payload.split()
        if not parts:
            return
        cmd, args = parts[0].upper(), parts[1:]
        w = self.world
        try:
            if cmd == "PING":
                send("OK PING")
            elif cmd == "VER":
                send("OK VER SimBoard 1.0")
            elif cmd == "EN":
                self.en = int(args[0])
                if not self.en:
                    self.abort_flag.set()
                send(f"OK EN {self.en}")
            elif cmd == "POS":
                send(f"OK POS {w.pos_steps}")
            elif cmd == "SETPOS":
                if self.moving:
                    send("ERR BUSY SETPOS")
                else:
                    w.pos_steps = int(args[0])
                    send(f"OK SETPOS {w.pos_steps}")
            elif cmd == "SET":
                name = args[0].upper()
                if name not in self.params:
                    send(f"ERR PARAM SET {name}")
                else:
                    self.params[name] = int(args[1])
                    send(f"OK SET {name} {args[1]}")
            elif cmd == "GET":
                send(f"OK GET {args[0].upper()} {self.params[args[0].upper()]}")
            elif cmd == "STATUS":
                send(f"OK STATUS STATE={'MOVING' if self.moving else 'IDLE'} POS={w.pos_steps} "
                     f"SPEED=0 EN={self.en} FAULT=0 ENDSTOP=1 NHOME=1")
            elif cmd in ("MOVE", "MOVETO"):
                if not self.en:
                    send(f"ERR DISABLED {cmd}")
                elif self.moving:
                    send(f"ERR BUSY {cmd}")
                else:
                    n = int(args[0])
                    target = n if cmd == "MOVETO" else w.pos_steps + n
                    send(f"OK {cmd} {n}")
                    threading.Thread(target=self._move, args=(target,), daemon=True).start()
            elif cmd == "STOP":
                self.abort_flag.set()
                send("OK STOP")
            elif cmd == "ABORT":
                self.abort_flag.set()
                send("OK ABORT")
            elif cmd == "HOME":
                w.pos_steps = 0
                send("OK HOME")
                send(f"EVT HOMED POS=0")
            else:
                send(f"ERR UNKNOWN {cmd}")
        except (IndexError, ValueError):
            send(f"ERR ARGS {cmd}")

    def _move(self, target: int) -> None:
        w = self.world
        self.moving = True
        self.abort_flag.clear()
        start = w.pos_steps
        speed = max(1, self.params["SPEED"])
        duration = abs(target - start) / speed * self.time_scale
        t0 = time.monotonic()
        while True:
            frac = 1.0 if duration <= 0 else min(1.0, (time.monotonic() - t0) / duration)
            w.pos_steps = int(round(start + (target - start) * frac))
            if self.abort_flag.is_set():
                self.moving = False
                self.send(f"EVT ABORTED POS={w.pos_steps}")
                return
            if frac >= 1.0:
                break
            time.sleep(0.005)
        self.moving = False
        self.send(f"EVT DONE POS={w.pos_steps}")


class _LineHandler(socketserver.StreamRequestHandler):
    def handle(self):
        lock = threading.Lock()

        def send(p: str):
            with lock:
                try:
                    self.wfile.write(_frame(p))
                    self.wfile.flush()
                except OSError:
                    pass

        while True:
            try:
                raw = self.rfile.readline()
            except OSError:
                return
            if not raw:
                return
            self.server.device.handle(raw.decode(errors="replace"), send)


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ------------------------------------------------------------------ FPL
class SimFPL:
    @property
    def trans_on(self) -> bool:
        return bool(self.trans_active)

    @trans_on.setter
    def trans_on(self, on: bool) -> None:
        self.trans_active = {self.trans_name} if on else set()

    IDN = "Rohde&Schwarz,FPL1003,SIMULATED,1.00"

    def __init__(self, world: SimWorld, sweep_delay: float = 0.005):
        self.world = world
        self.sweep_delay = sweep_delay
        self.s = {"start": 30e6, "stop": 1e9, "cent": 100e6, "span": 970e6, "rbw": 120e3,
                  "vbw": 300e3, "points": 1001, "time": 0.01, "det1": "POS", "det2": "AVER"}
        self.reject_dbuv = False   # simulate an instrument that refuses UNIT:POW DBUV (reports dBm)
        self.unit = "DBUV"
        self.transducers = {"AF_TEST": 10.0, "CABLE_X": 3.0}   # name -> factor (dB)
        self.esr = 0
        self.trans_name = "AF_TEST"          # the selected one
        self.trans_active: set[str] = set()  # the active ones; their factors add up
        self.single_transducer = False       # True: activating one switches the others off
        self.errors: list[str] = []
        self.log: list[str] = []
        self.traces: dict[int, np.ndarray] = {1: np.zeros(1), 2: np.zeros(1)}

    def handle(self, line: str) -> list[str]:
        replies = []
        for cmd in line.strip().split(";"):
            cmd = cmd.strip()
            if cmd:
                self.log.append(cmd)
                r = self._one(cmd)
                if r is not None:
                    replies.append(r)
        return replies

    def _one(self, cmd: str) -> str | None:
        head, _, arg = cmd.partition(" ")
        head, arg = head.upper(), arg.strip()
        s = self.s
        try:
            if head == "*IDN?":
                return self.IDN
            if head == "*OPC?":
                return "1"
            if head == "*OPC":
                self.esr |= 1
                return None
            if head == "*ESR?":
                v, self.esr = self.esr, 0
                return str(v)
            if head == "*CLS":
                self.esr = 0
                return None
            if head == "SYST:ERR?":
                return self.errors.pop(0) if self.errors else '0,"No error"'
            if head == "CORR:TRAN:CAT?":
                return ",".join(f"'{n}'" for n in self.transducers)
            if head == "CORR:TRAN:SEL":
                name = arg.strip("'\"")
                if name not in self.transducers:
                    self.errors.append(f'-200,"Execution error;{cmd}"')
                else:
                    self.trans_name = name
                return None
            if head == "CORR:TRAN:SEL?":
                return f"'{self.trans_name}'"
            if head == "CORR:TRAN:STAT":
                if arg.upper() in ("ON", "1"):
                    if self.single_transducer:
                        self.trans_active.clear()
                    self.trans_active.add(self.trans_name)
                else:
                    self.trans_active.discard(self.trans_name)
                return None
            if head == "CORR:TRAN:STAT?":
                return "1" if self.trans_name in self.trans_active else "0"
            if head in ("CALC:UNIT:POW", "UNIT:POW"):
                if arg.upper() == "DBUV" and (self.reject_dbuv or self.trans_on):
                    self.errors.append(f'-222,"Data out of range;{cmd}"')
                else:
                    self.unit = arg.upper()
                return None
            if head in ("CALC:UNIT:POW?", "UNIT:POW?"):
                return self.unit
            if head in ("*CLS", "*RST", "INIT:CONT", "FORM", "INP:ATT", "ABOR",
                        "DISP:TRAC:Y:RLEV", "SWE:COUN", "DISP:TRAC1:MODE", "DISP:TRAC2:MODE", "SWE:TIME:AUTO"):
                return None
            num = {"FREQ:STAR": "start", "FREQ:STOP": "stop", "FREQ:CENT": "cent",
                   "FREQ:SPAN": "span", "BAND": "rbw", "BAND:VID": "vbw", "SWE:POIN": "points",
                   "SWE:TIME": "time"}
            if head in num:
                s[num[head]] = float(arg)
                if head in ("FREQ:STAR", "FREQ:STOP"):
                    s["span"] = s["stop"] - s["start"]
                return None
            if head == "DET1":
                s["det1"] = arg.upper()
                return None
            if head == "DET2":
                s["det2"] = arg.upper()
                return None
            if head == "SWE:TIME?":
                return f"{s['time']:g}"
            if head == "INIT:IMM":
                self._sweep()
                return None
            if head == "TRAC:DATA?":
                n = int(arg.upper().replace("TRACE", ""))
                return ",".join(f"{v:.3f}" for v in self.traces[n])
        except ValueError:
            self.errors.append('-102,"Syntax error"')
            return None
        self.errors.append(f'-113,"Undefined header;{cmd}"')
        return None

    def _sweep(self) -> None:
        time.sleep(self.sweep_delay)
        self._sweep_dbuv()
        if self.unit == "DBM":
            self.traces = {k: v - 107.0 for k, v in self.traces.items()}
        if self.trans_on:   # the instrument adds its factor and then reports dBuV/m
            f = sum(self.transducers[n] for n in self.trans_active)
            self.traces = {k: v + f for k, v in self.traces.items()}

    def _sweep_dbuv(self) -> None:
        s, w = self.s, self.world
        n = int(s["points"])
        if s["span"] == 0:
            # Simulated emitters are given a minimum width so that markers placed on a coarse
            # sweep grid still hit them in zero span.
            lvl = w.level_at(np.full(n, s["cent"]), max(s["rbw"], 600e3))
            if s["det1"] == "QPE":
                lvl = lvl - 3.0
            self.traces = {1: lvl, 2: lvl - 8.0}
            return
        freq = np.linspace(s["start"], s["stop"], n)
        peak = w.level_at(freq, max(s["rbw"], (s["stop"] - s["start"]) / max(1, n - 1)))
        self.traces = {1: peak, 2: peak - 8.0 + w.rng.normal(0, 0.3, n)}


class _FplHandler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            try:
                raw = self.rfile.readline()
            except OSError:
                return
            if not raw:
                return
            for r in self.server.device.handle(raw.decode(errors="replace")):
                try:
                    self.wfile.write((r + "\n").encode())
                    self.wfile.flush()
                except OSError:
                    return


# ------------------------------------------------------------------ lab
class SimulatedLab:
    """Starts a simulated FPL and StepperBoard on free local ports."""

    def __init__(self, settings: Settings | None = None, fpl_port: int = 0, board_port: int = 0,
                 host: str = "127.0.0.1", time_scale: float = 0.02):
        settings = settings or Settings()
        self.world = SimWorld(settings.steps_per_deg)
        self.board = SimBoard(self.world, time_scale)
        self.fpl = SimFPL(self.world)
        self._fpl_srv = _Server((host, fpl_port), _FplHandler)
        self._fpl_srv.device = self.fpl
        self._board_srv = _Server((host, board_port), _LineHandler)
        self._board_srv.device = self.board
        self.host = host
        self.fpl_port = self._fpl_srv.server_address[1]
        self.board_port = self._board_srv.server_address[1]
        for srv in (self._fpl_srv, self._board_srv):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        for srv in (self._fpl_srv, self._board_srv):
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    lab = SimulatedLab(fpl_port=5025, board_port=5555)
    print(f"Simulated FPL on {lab.host}:{lab.fpl_port}, StepperBoard on {lab.host}:{lab.board_port}. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        lab.close()
