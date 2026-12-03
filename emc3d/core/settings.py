"""Settings model. Everything is plain data so a settings file is self-contained (JSON)."""
from __future__ import annotations

import csv
import json
import math
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import numpy as np

POLARISATIONS = ("H", "V")


@dataclass
class Band:
    """One CISPR frequency band with its own bandwidths."""
    start_hz: float
    stop_hz: float
    rbw_hz: float
    vbw_hz: float
    points: int = 0  # 0 = automatic (RBW/2 step)

    def n_points(self) -> int:
        if self.points > 0:
            return int(self.points)
        n = int(math.ceil((self.stop_hz - self.start_hz) / (self.rbw_hz / 2.0))) + 1
        return max(201, min(100001, n))

    def contains(self, f_hz: float) -> bool:
        return self.start_hz <= f_hz <= self.stop_hz


@dataclass
class Transducer:
    """One correction factor. Several can be active at once; their factors (dB) are summed.

    source "file":       factors from a CSV table, added by this software.
    source "instrument": a transducer stored in the FPL, applied by the analyser itself (any
                         number; an empty name, allowed for a single one, keeps the one already
                         active on the instrument).
    The frequency range limits where a file transducer applies (0 = unlimited), e.g. one antenna
    for 30-200 MHz and another for 200-1000 MHz, plus a cable that applies everywhere.
    """
    name: str = ""
    source: str = "file"
    points: list = field(default_factory=list)   # [[f_hz, factor_db], ...]
    f_start_hz: float = 0.0
    f_stop_hz: float = 0.0
    enabled: bool = True

    def factor(self, f_hz):
        """Factor in dB at f_hz (ndarray or float); 0 outside the frequency range."""
        f = np.asarray(f_hz, dtype=float)
        val = np.asarray(interp_log(f, self.points, col=1, default=0.0), dtype=float)
        lo = self.f_start_hz if self.f_start_hz > 0 else -np.inf
        hi = self.f_stop_hz if self.f_stop_hz > 0 else np.inf
        out = np.where((f >= lo) & (f <= hi), val, 0.0)
        return out if f.ndim else float(out)


def default_bands() -> list[Band]:
    return [Band(30e6, 1e9, 120e3, 300e3)]


@dataclass
class Settings:
    # --- measurement ---
    bands: list[Band] = field(default_factory=default_bands)
    transducers: list[Transducer] = field(default_factory=list)
    limit_name: str = ""
    limit: list[list[float]] = field(default_factory=list)  # [[f_hz, qp, avg or NaN], ...] dBuV/m
    y_min: float = 0.0   # dBuV/m, plot axis
    y_max: float = 80.0
    ref_level_dbuv: float = 80.0
    attenuation_db: float = 10.0
    scans_per_position: int = 1
    settling_time_s: float = 0.5
    qp_dwell_s: float = 1.0
    search_range_deg: float = 10.0   # +/- N degrees before QP
    search_step_deg: float = 2.5
    search_dwell_s: float = 0.1
    # --- rotation ---
    angle_start_deg: float = 0.0
    angle_stop_deg: float = 355.0
    angle_step_deg: float = 5.0
    direction: int = 1  # 1 = increasing angle, -1 = decreasing
    polarisations: list[str] = field(default_factory=lambda: ["H", "V"])
    heights_m: list[float] = field(default_factory=lambda: [1.0, 2.0, 3.0, 4.0])
    # --- stepper motor (angles are degrees of table) ---
    speed_deg_s: float = 10.0
    accel_deg_s2: float = 20.0
    decel_deg_s2: float = 20.0
    vstart_deg_s: float = 0.5
    dir_invert: int = 0
    vref_mv: int = 800
    pulses_per_motor_turn: int = 6400
    gear_motor: float = 12.0
    gear_table: float = 90.0
    # --- connections ---
    fpl_ip: str = "192.168.0.10"
    fpl_port: int = 5025
    rpi_ip: str = "192.168.0.20"
    rpi_port: int = 5555

    # ----- derived -----
    @property
    def steps_per_deg(self) -> float:
        return self.pulses_per_motor_turn * self.gear_table / self.gear_motor / 360.0

    def angles(self) -> list[float]:
        step = abs(self.angle_step_deg) or 1.0
        a0, a1 = sorted((self.angle_start_deg, self.angle_stop_deg))
        n = int(math.floor((a1 - a0) / step + 1e-9)) + 1
        out = [round(a0 + i * step, 6) for i in range(n)]
        return out if self.direction >= 0 else out[::-1]

    def transducer_factor(self, f_hz):
        """Total factor (dB) this software must add to the analyser reading: the sum of all enabled
        file transducers. The instrument's own transducer is not included."""
        total = 0.0
        for t in self.transducers:
            if t.enabled and t.source == "file":
                total = total + t.factor(f_hz)
        if np.ndim(f_hz) and np.ndim(total) == 0:
            total = np.zeros(np.shape(f_hz))
        return total

    def instrument_transducers(self) -> list[Transducer]:
        """The enabled transducers that the FPL itself applies (any number)."""
        return [t for t in self.transducers if t.enabled and t.source == "instrument"]

    def transducer_names(self, active_instrument: str = "") -> str:
        names = [(t.name or active_instrument or "instrument") if t.source == "instrument" else t.name
                 for t in self.transducers if t.enabled]
        return ", ".join(names) if names else "none"

    def frequency_range(self) -> tuple[float, float]:
        return min(b.start_hz for b in self.bands), max(b.stop_hz for b in self.bands)

    def band_for(self, f_hz: float) -> Band:
        for b in self.bands:
            if b.contains(f_hz):
                return b
        return min(self.bands, key=lambda b: min(abs(f_hz - b.start_hz), abs(f_hz - b.stop_hz)))

    def antenna_positions(self) -> list[tuple[float, str]]:
        """(height, polarisation) in measurement order: height first, then polarisation."""
        return [(h, p) for h in sorted(self.heights_m) for p in self.polarisations]

    def validate(self) -> list[str]:
        errs = []
        if not self.bands:
            errs.append("At least one frequency band is required.")
        for b in self.bands:
            if b.stop_hz <= b.start_hz or b.rbw_hz <= 0 or b.vbw_hz <= 0:
                errs.append(f"Invalid band {b.start_hz}-{b.stop_hz} Hz.")
        if self.angle_step_deg <= 0:
            errs.append("Angle step must be > 0.")
        if self.speed_deg_s <= 0 or self.accel_deg_s2 <= 0 or self.decel_deg_s2 <= 0:
            errs.append("Speed and acceleration must be > 0.")
        if not self.polarisations or not self.heights_m:
            errs.append("Select at least one polarisation and one antenna height.")
        if self.scans_per_position < 1:
            errs.append("Number of scans per position must be >= 1.")
        inst = self.instrument_transducers()
        if len(inst) > 1 and any(not t.name for t in inst):
            errs.append("When several transducers stored in the FPL are used, each one needs a name.")
        for t in self.transducers:
            if t.enabled and t.source == "file" and not t.points:
                errs.append(f"Transducer '{t.name}' has no data. Import a CSV file or disable it.")
            if t.f_start_hz and t.f_stop_hz and t.f_stop_hz <= t.f_start_hz:
                errs.append(f"Transducer '{t.name}': the stop frequency must be above the start frequency.")
        return errs

    # ----- serialisation -----
    def to_dict(self) -> dict:
        d = asdict(self)
        d["limit"] = [[f, q, None if math.isnan(a) else a] for f, q, a in self.limit]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        d = dict(d)
        legacy = {k: d.pop(k) for k in ("transducer_source", "instrument_transducer",
                                        "transducer_name", "transducer") if k in d}
        if legacy and "transducers" not in d:   # files from before the transducer list existed
            d["transducers"] = _legacy_transducers(legacy)
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in known}
        s = cls(**kw)
        s.bands = [b if isinstance(b, Band) else Band(**b) for b in kw.get("bands", default_bands())]
        s.limit = [[float(f), float(q), float("nan") if a is None else float(a)] for f, q, a in s.limit]
        s.transducers = [t if isinstance(t, Transducer) else Transducer(**t) for t in s.transducers]
        for t in s.transducers:
            t.points = [[float(f), float(x)] for f, x in t.points]
        return s

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _legacy_transducers(legacy: dict) -> list[dict]:
    src = legacy.get("transducer_source", "file")
    if src == "instrument":
        return [{"name": legacy.get("instrument_transducer", ""), "source": "instrument"}]
    if src == "file" and legacy.get("transducer"):
        return [{"name": legacy.get("transducer_name") or "Transducer", "source": "file",
                 "points": legacy["transducer"]}]
    return []


# ----- CSV helpers -----

def _rows(path: str | Path) -> list[list[str]]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        # lines starting with '#' are comments
        lines = [ln for ln in fh.read().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    try:
        dialect = csv.Sniffer().sniff(lines[0], delimiters=",;\t")
    except (csv.Error, IndexError):
        dialect = csv.excel
    return [r for r in csv.reader(lines, dialect) if r and any(c.strip() for c in r)]


def _num(s: str) -> float:
    return float(s.strip().replace(",", ".")) if s.strip() else float("nan")


_UNITS = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}


def _unit_from_header(h: str) -> float:
    h = h.lower()
    for u in ("ghz", "mhz", "khz", "hz"):
        if u in h:
            return _UNITS[u]
    return 1.0


def import_bands_csv(path: str | Path) -> list[Band]:
    """Columns: start, stop, rbw, vbw [, points]. Header units (Hz/kHz/MHz/GHz) are honoured;
    without a header, values are Hz."""
    rows = _rows(path)
    scale = [1.0] * 4
    if rows and not _is_number(rows[0][0]):
        hdr = rows.pop(0)
        scale = [_unit_from_header(h) for h in hdr[:4]] + [1.0] * (4 - len(hdr[:4]))
    bands = []
    for r in rows:
        v = [_num(c) for c in r]
        if len(v) < 4:
            raise ValueError(f"Band row needs start, stop, rbw, vbw: {r}")
        bands.append(Band(v[0] * scale[0], v[1] * scale[1], v[2] * scale[2], v[3] * scale[3],
                          int(v[4]) if len(v) > 4 and not math.isnan(v[4]) else 0))
    return bands


def export_bands_csv(bands: list[Band], path: str | Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["start_hz", "stop_hz", "rbw_hz", "vbw_hz", "points"])
        for b in bands:
            w.writerow([b.start_hz, b.stop_hz, b.rbw_hz, b.vbw_hz, b.points])


def _is_number(s: str) -> bool:
    try:
        _num(s)
        return True
    except ValueError:
        return False


def import_limit_csv(path: str | Path) -> list[list[float]]:
    """Columns: frequency, QP limit [, average limit] in dBuV/m. Header units honoured."""
    rows = _rows(path)
    scale = 1.0
    if rows and not _is_number(rows[0][0]):
        scale = _unit_from_header(rows.pop(0)[0])
    out = []
    for r in rows:
        v = [_num(c) for c in r]
        if len(v) < 2:
            raise ValueError(f"Limit row needs frequency and QP limit: {r}")
        out.append([v[0] * scale, v[1], v[2] if len(v) > 2 else float("nan")])
    out.sort(key=lambda x: x[0])
    return out


def import_transducer_csv(path: str | Path) -> list[list[float]]:
    """Columns: frequency, factor in dB (antenna factor + cable loss - preamp gain)."""
    rows = _rows(path)
    scale = 1.0
    if rows and not _is_number(rows[0][0]):
        scale = _unit_from_header(rows.pop(0)[0])
    out = [[_num(r[0]) * scale, _num(r[1])] for r in rows]
    out.sort(key=lambda x: x[0])
    return out


def interp_log(f_hz, points: list[list[float]], col: int = 1, default: float = float("nan")):
    """Interpolate a table column linearly on a log-frequency axis. Outside the table the edge
    values are held. Returns ndarray (or float for scalar input)."""
    f = np.asarray(f_hz, dtype=float)
    if not points:
        return np.full(f.shape, default) if f.ndim else default
    xs = np.log10([p[0] for p in points])
    ys = np.array([p[col] for p in points], dtype=float)
    ok = ~np.isnan(ys)
    if not ok.any():
        return np.full(f.shape, default) if f.ndim else default
    out = np.interp(np.log10(np.maximum(f, 1.0)), xs[ok], ys[ok])
    return out if f.ndim else float(out)
