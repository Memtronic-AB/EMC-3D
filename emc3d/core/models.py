"""Measurement data model and file format (.emc3d = numpy .npz with a JSON header)."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from .. import __version__
from .settings import Settings, interp_log

FORMAT_VERSION = 1
NAN = float("nan")


@dataclass
class ScanSet:
    """All sweeps for one antenna position (polarisation, height) over all table angles."""
    pol: str
    height_m: float
    freq_hz: np.ndarray                                  # (F,)
    angles: list[float] = field(default_factory=list)    # (A,) in measurement order
    peak: list[np.ndarray] = field(default_factory=list)  # A arrays of (F,) dBuV/m
    avg: list[np.ndarray] = field(default_factory=list)
    _env: tuple | None = field(default=None, repr=False, compare=False)
    _env_n: int = field(default=0, repr=False, compare=False)

    @property
    def label(self) -> str:
        return f"{self.pol} {self.height_m:g} m"

    def add(self, angle: float, peak: np.ndarray, avg: np.ndarray) -> None:
        self.angles.append(float(angle))
        self.peak.append(np.asarray(peak, dtype=np.float32))
        self.avg.append(np.asarray(avg, dtype=np.float32))

    def peak_matrix(self) -> np.ndarray:
        return np.vstack(self.peak) if self.peak else np.empty((0, len(self.freq_hz)), np.float32)

    def avg_matrix(self) -> np.ndarray:
        return np.vstack(self.avg) if self.avg else np.empty((0, len(self.freq_hz)), np.float32)

    def envelope(self) -> tuple[np.ndarray, np.ndarray] | None:
        """Peak-hold over all angles: (peak envelope, average envelope). Incremental, so it is
        cheap to call after every new sweep. None while the set has no data."""
        n = min(len(self.peak), len(self.avg))
        if n == 0:
            return None
        if self._env is None or self._env_n > n:
            self._env, self._env_n = None, 0
        ep, ea = self._env if self._env else (None, None)
        for i in range(self._env_n, n):
            ep = self.peak[i].copy() if ep is None else np.maximum(ep, self.peak[i])
            ea = self.avg[i].copy() if ea is None else np.maximum(ea, self.avg[i])
        self._env, self._env_n = (ep, ea), n
        return self._env


@dataclass
class Marker:
    freq_hz: float
    pol: str
    height_m: float
    angle_deg: float              # worst-case angle from the pre-scan
    peak_dbuvm: float
    qp_dbuvm: float = NAN
    qp_angle_deg: float = NAN     # angle used for the QP measurement (after +/-N search)

    @property
    def rotation_deg(self) -> float:
        return self.angle_deg if math.isnan(self.qp_angle_deg) else self.qp_angle_deg

    @property
    def has_qp(self) -> bool:
        return not math.isnan(self.qp_dbuvm)

    def to_dict(self) -> dict:
        return {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, d: dict) -> "Marker":
        return cls(**{k: (NAN if v is None else v) for k, v in d.items()})


def sort_markers_for_qp(markers: list[Marker]) -> list[Marker]:
    """Order for an all-in-one QP run: 1) antenna height, 2) polarisation, 3) angle."""
    return sorted(markers, key=lambda m: (m.height_m, m.pol, m.angle_deg))


@dataclass
class Measurement:
    settings: Settings
    sets: list[ScanSet] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    info: dict = field(default_factory=dict)   # idn, operator, dut, notes, created ...

    def __post_init__(self):
        self.info.setdefault("created", datetime.now().isoformat(timespec="seconds"))
        self.info.setdefault("software", f"EMC-3D {__version__}")

    # ----- queries -----
    def find_set(self, pol: str, height_m: float) -> ScanSet | None:
        for s in self.sets:
            if s.pol == pol and abs(s.height_m - height_m) < 1e-6:
                return s
        return None

    def angles(self) -> list[float]:
        return sorted({a for s in self.sets for a in s.angles})

    def worst_case(self, f_lo: float, f_hi: float, only: ScanSet | None = None,
                   y_range: tuple[float, float] | None = None):
        """Highest peak-hold value within [f_lo, f_hi] (and optionally within y_range, dBuV/m).
        Returns (set, angle_index, freq_index) of the worst case, or None."""
        best, best_v = None, -np.inf
        for s in ([only] if only else self.sets):
            env = s.envelope()
            if env is None:
                continue
            idx = np.nonzero((s.freq_hz >= f_lo) & (s.freq_hz <= f_hi))[0]
            if idx.size == 0:
                continue
            vals = env[0][idx]
            if y_range is not None:
                vals = np.where((vals >= y_range[0]) & (vals <= y_range[1]), vals, -np.inf)
            j = int(np.argmax(vals))
            if vals[j] > best_v:
                fi = int(idx[j])
                ai = int(np.argmax([row[fi] for row in s.peak]))
                best_v, best = float(vals[j]), (s, ai, fi)
        return best

    def marker_at(self, f_lo: float, f_hi: float, only: ScanSet | None = None,
                  y_range: tuple[float, float] | None = None) -> Marker | None:
        return self._marker_from(self.worst_case(f_lo, f_hi, only, y_range))

    def marker_at_index(self, s: ScanSet, fi: int, restrict_set: bool = True) -> Marker:
        """Marker at a given frequency bin; the worst-case set/angle for that bin is searched."""
        f = float(s.freq_hz[fi])
        w = self.worst_case(f, f, s if restrict_set else None) or (s, 0, fi)
        return self._marker_from(w)

    def _marker_from(self, w) -> Marker | None:
        if w is None:
            return None
        s, ai, fi = w
        return Marker(freq_hz=float(s.freq_hz[fi]), pol=s.pol, height_m=s.height_m,
                      angle_deg=s.angles[ai], peak_dbuvm=float(s.peak[ai][fi]))

    def limit_qp_at(self, f_hz):
        return interp_log(f_hz, self.settings.limit, col=1)

    def margin_db(self, m: Marker) -> float:
        """Margin to the QP limit line (positive = below the limit)."""
        if not m.has_qp:
            return NAN
        return self.limit_qp_at(m.freq_hz) - m.qp_dbuvm

    # ----- file I/O -----
    def save(self, path: str | Path) -> None:
        meta = {
            "format_version": FORMAT_VERSION,
            "info": self.info,
            "settings": self.settings.to_dict(),
            "markers": [m.to_dict() for m in self.markers],
            "sets": [{"pol": s.pol, "height_m": s.height_m, "angles": s.angles} for s in self.sets],
        }
        arrays = {"meta": np.array(json.dumps(meta))}
        for i, s in enumerate(self.sets):
            arrays[f"s{i}_freq"] = np.asarray(s.freq_hz, dtype=np.float64)
            arrays[f"s{i}_peak"] = s.peak_matrix()
            arrays[f"s{i}_avg"] = s.avg_matrix()
        with open(path, "wb") as fh:
            np.savez_compressed(fh, **arrays)

    @classmethod
    def load(cls, path: str | Path) -> "Measurement":
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(str(z["meta"]))
            if meta.get("format_version", 0) > FORMAT_VERSION:
                raise ValueError("Measurement file was written by a newer version of EMC-3D.")
            sets = []
            for i, sm in enumerate(meta["sets"]):
                s = ScanSet(sm["pol"], sm["height_m"], z[f"s{i}_freq"], list(sm["angles"]))
                s.peak = list(z[f"s{i}_peak"])
                s.avg = list(z[f"s{i}_avg"])
                sets.append(s)
        return cls(Settings.from_dict(meta["settings"]), sets,
                   [Marker.from_dict(m) for m in meta["markers"]], meta["info"])
