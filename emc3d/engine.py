"""Measurement engines. Pure Python (no Qt) so they can be tested with the simulators.

The GUI runs them in a worker thread and supplies callbacks:
  on_progress(text)               status text
  on_trace(set, angle, freq, peak, avg)   latest sweep (for the live plot)
  ask_operator(message) -> bool   blocks until the operator confirms (False = abort)
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .core.models import Marker, Measurement, ScanSet, sort_markers_for_qp
from .core.settings import Settings, interp_log
from .instruments.fpl import FPL
from .instruments.stepper import StepperBoard


class Aborted(Exception):
    pass


@dataclass
class Callbacks:
    on_progress: Callable[[str], None] = lambda text: None
    on_trace: Callable[..., None] = lambda *a: None
    on_marker: Callable[[Marker], None] = lambda m: None
    ask_operator: Callable[[str], bool] = lambda message: True


class _Base:
    def __init__(self, settings: Settings, fpl: FPL, board: StepperBoard, cb: Callbacks,
                 abort: threading.Event | None = None):
        self.s = settings
        self.fpl = fpl
        self.board = board
        self.cb = cb
        self.abort = abort or threading.Event()

    def _check(self) -> None:
        if self.abort.is_set():
            raise Aborted()

    def _move(self, angle: float) -> None:
        self._check()
        self.board.move_to_deg(angle, self.abort)
        self._settle()

    def _settle(self) -> None:
        end = time.monotonic() + self.s.settling_time_s
        while time.monotonic() < end:
            self._check()
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    def _prompt_antenna(self, pol: str, height: float) -> None:
        name = {"H": "horizontal", "V": "vertical"}.get(pol, pol)
        if not self.cb.ask_operator(f"Set the antenna to {name} polarisation ({pol}) at "
                                    f"{height:g} m height, then press OK to continue."):
            raise Aborted()

    def _correct(self, f_hz, level_dbuv):
        return level_dbuv + self.s.transducer_factor(f_hz)


class PreScan(_Base):
    """Step-and-sweep over all antenna positions and table angles."""

    def run(self, measurement: Measurement | None = None) -> Measurement:
        s = self.s
        errs = s.validate()
        if errs:
            raise ValueError("; ".join(errs))
        m = measurement or Measurement(settings=s)
        m.settings = s
        if self.fpl.idn:
            m.info["idn"] = self.fpl.idn
        self.fpl.configure(s)
        m.info["transducer"] = s.transducer_names(self.fpl.active_transducer)
        angles = s.angles()
        positions = s.antenna_positions()
        total = len(positions) * len(angles)
        done = 0
        try:
            for height, pol in positions:
                self._check()
                self._prompt_antenna(pol, height)
                aset = ScanSet(pol, height, np.empty(0))
                m.sets = [x for x in m.sets if not (x.pol == pol and abs(x.height_m - height) < 1e-6)]
                m.sets.append(aset)
                for angle in angles:
                    self._move(angle)
                    freq, peak, avg = self._sweep_all(f"{pol} {height:g} m, {angle:g}°  "
                                                      f"({done + 1}/{total})")
                    if aset.freq_hz.size == 0:
                        aset.freq_hz = freq
                    aset.add(angle, peak, avg)
                    self.cb.on_trace(aset, angle, freq, peak, avg)
                    done += 1
            self.cb.on_progress("Pre-scan finished.")
        finally:
            # Leave the table at the start angle (avoids leaving cables wound up).
            try:
                self.board.move_to_deg(angles[0], None)
            except Exception:
                pass
        return m

    def _sweep_all(self, label: str):
        """All bands, max-held over the number of scans per position, transducer applied."""
        freqs, peaks, avgs = [], [], []
        for band in self.s.bands:
            pk = av = None
            for i in range(self.s.scans_per_position):
                self._check()
                info = ""
                if len(self.fpl.last_sweep) == 3:
                    st, wall, xfer = self.fpl.last_sweep
                    info = f"  [last: FPL sweep time {st:.2f} s, sweep took {wall:.1f} s, trace transfer {xfer:.1f} s]"
                self.cb.on_progress(f"{label}  band {band.start_hz / 1e6:g}-{band.stop_hz / 1e6:g} MHz,"
                                    f" {band.n_points()} points, scan {i + 1}/{self.s.scans_per_position}{info}")
                f, p, a = self.fpl.sweep(band)
                pk = p if pk is None else np.maximum(pk, p)
                av = a if av is None else np.maximum(av, a)
            freqs.append(f)
            peaks.append(self._correct(f, pk))
            avgs.append(self._correct(f, av))
        return np.concatenate(freqs), np.concatenate(peaks), np.concatenate(avgs)


class FinalMeasurement(_Base):
    """Quasi-peak measurement on the markers, with a +/-N degree peak search before each."""

    def run(self, m: Measurement, selected: list[Marker] | None = None) -> Measurement:
        s = self.s
        todo = sort_markers_for_qp(selected if selected is not None else m.markers)
        if not todo:
            raise ValueError("There are no markers to measure.")
        self.fpl.configure(s)
        current = None
        try:
            for i, mk in enumerate(todo, 1):
                self._check()
                if current != (mk.height_m, mk.pol):
                    self._prompt_antenna(mk.pol, mk.height_m)
                    current = (mk.height_m, mk.pol)
                self.cb.on_progress(f"QP {i}/{len(todo)}: {mk.freq_hz / 1e6:.3f} MHz "
                                    f"at {mk.angle_deg:g}°")
                self._measure_marker(mk)
                self.cb.on_marker(mk)
            self.cb.on_progress("Final measurement finished.")
        finally:
            try:
                self.board.move_to_deg(s.angles()[0], None)
            except Exception:
                pass
        return m

    def _measure_marker(self, mk: Marker) -> None:
        s = self.s
        band = s.band_for(mk.freq_hz)
        best_angle = mk.angle_deg
        if s.search_range_deg > 0:
            step = max(s.search_step_deg, 0.01)
            n = int(math.floor(s.search_range_deg / step + 1e-9))
            candidates = [mk.angle_deg + k * step for k in range(-n, n + 1)]
            best = -math.inf
            for a in candidates:
                self._move(a)
                lvl = self.fpl.peak_level(mk.freq_hz, band, s.search_dwell_s)
                if lvl > best:
                    best, best_angle = lvl, a
        self._move(best_angle)
        raw = self.fpl.qp_level(mk.freq_hz, band, s.qp_dwell_s)
        mk.qp_dbuvm = float(self._correct(mk.freq_hz, raw))
        mk.qp_angle_deg = best_angle
