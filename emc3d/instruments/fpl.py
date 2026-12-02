"""Driver for the Rohde & Schwarz FPL1003 spectrum analyser (SCPI over a raw socket).

All instrument-specific SCPI lives in this file. Levels returned are the raw analyser
readings in dBuV; transducer factors are applied by the caller (software side).

NOTE: written from the FPL1000 user manual from memory and verified only against the
built-in simulator. Check on real hardware, especially the QPEak detector (it may need an
EMI option on the instrument) and CISPR bandwidths.
"""
from __future__ import annotations

import numpy as np
from pyvisa.errors import VisaIOError

from ..core.settings import Band, Settings
from .link import InstrumentError, open_socket


# Conversion of the analyser's level unit to dBuV (50 ohm).
_UNIT_TO_DBUV = {"DBUV": 0.0, "DBM": 107.0, "DBMV": 60.0}


class FPL:
    def __init__(self):
        self.inst = None
        self.idn = ""
        self.level_offset_db = 0.0   # add to readings to get dBuV
        self.unit_note = ""
        self.active_transducer = ""
        self._settings: Settings | None = None

    @property
    def connected(self) -> bool:
        return self.inst is not None

    # ---------- connection ----------
    def connect(self, ip: str, port: int = 5025) -> str:
        self.close()
        self.inst = open_socket(ip, port, timeout_ms=5000)
        try:
            self.idn = self.query("*IDN?")
        except Exception:
            self.close()
            raise
        return self.idn

    def close(self) -> None:
        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
        self.inst = None

    def write(self, cmd: str) -> None:
        if self.inst is None:
            raise InstrumentError("FPL is not connected.")
        try:
            self.inst.write(cmd)
        except VisaIOError as exc:
            raise InstrumentError(f"FPL write failed ({cmd}): {exc}") from exc

    def query(self, cmd: str, timeout_s: float | None = None) -> str:
        if self.inst is None:
            raise InstrumentError("FPL is not connected.")
        if timeout_s is not None:
            self.inst.timeout = int(timeout_s * 1000)
        try:
            return self.inst.query(cmd).strip()
        except VisaIOError as exc:
            raise InstrumentError(f"FPL query failed ({cmd}): {exc}") from exc

    def errors(self) -> list[str]:
        out = []
        for _ in range(20):
            r = self.query("SYST:ERR?", 5)
            if r.startswith("0"):
                break
            out.append(r)
        return out

    def check(self, context: str) -> None:
        errs = self.errors()
        if errs:
            raise InstrumentError(f"FPL reported errors after {context}: {'; '.join(errs)}")

    # ---------- configuration ----------
    def configure(self, settings: Settings) -> None:
        self._settings = settings
        self.write("*CLS")
        self.write("INIT:CONT OFF")
        self.write("FORM ASC")
        self.unit_note = ""
        if settings.transducer_source == "instrument":
            self._use_instrument_transducer(settings.instrument_transducer)
        else:
            # The software applies (or omits) the transducer, so the instrument's own must be off,
            # otherwise it would be counted twice.
            self.write("CORR:TRAN:STAT OFF")
            self.errors()
            self.active_transducer = ""
            self._set_unit()
        self.write(f"INP:ATT {settings.attenuation_db:g}")
        self.write(f"DISP:TRAC:Y:RLEV {settings.ref_level_dbuv - self.level_offset_db:g}")
        self.check("configuration")

    def transducer_catalog(self) -> list[str]:
        """Names of the transducer factors stored in the instrument."""
        resp = self.query("CORR:TRAN:CAT?", 10)
        names = [p.strip().strip("'\"").strip() for p in resp.split(",")]
        self.check("transducer catalogue")
        return [n for n in names if n]

    def _use_instrument_transducer(self, name: str) -> None:
        """Let the FPL apply its own transducer; it then reports dBuV/m, so the level unit is not
        touched (the instrument refuses a unit change while a transducer is active)."""
        self.level_offset_db = 0.0
        if name:
            self.write(f"CORR:TRAN:SEL '{name}'")
            self.write("CORR:TRAN:STAT ON")
            errs = self.errors()
            if errs:
                raise InstrumentError(f"Could not activate the transducer '{name}' in the FPL: "
                                      f"{'; '.join(errs)}")
        if self.query("CORR:TRAN:STAT?", 5).strip() not in ("1", "ON"):
            raise InstrumentError("No transducer is active in the FPL. Activate one on the instrument "
                                  "or enter its name in Edit settings.")
        try:
            self.active_transducer = self.query("CORR:TRAN:SEL?", 5).strip().strip("'\"")
        except InstrumentError:
            self.active_transducer = name
        self.unit_note = f"Using transducer '{self.active_transducer}' stored in the FPL."

    def _set_unit(self) -> None:
        """Select dBuV. If the instrument refuses (e.g. an active transducer with another unit, or
        a unit that needs an option), fall back to converting the unit it is using to dBuV."""
        self.level_offset_db = 0.0
        self.write("CALC:UNIT:POW DBUV")
        errs = self.errors()
        if not errs:
            return
        unit = self.query("CALC:UNIT:POW?", 5).strip().upper()
        offset = _UNIT_TO_DBUV.get(unit)
        if offset is None:
            raise InstrumentError(
                f"The FPL did not accept the unit dBuV ({'; '.join(errs)}) and is set to '{unit}', "
                "which EMC-3D cannot convert. Switch the analyser to dBuV or dBm, and make sure no "
                "transducer with another unit is active on the instrument.")
        self.level_offset_db = offset
        self.unit_note = (f"The FPL did not accept dBuV ({'; '.join(errs)}); using '{unit}' and "
                          f"converting by {offset:+g} dB.")

    def _bandwidths(self, band: Band) -> None:
        self.write(f"BAND {band.rbw_hz:g}")
        self.write(f"BAND:VID {band.vbw_hz:g}")

    def _run_sweep(self, extra_s: float = 0.0) -> None:
        sweep_t = float(self.query("SWE:TIME?", 5))
        self.query("INIT:IMM;*OPC?", timeout_s=2 * sweep_t + extra_s + 10)

    def _trace(self, n: int) -> np.ndarray:
        txt = self.query(f"TRAC:DATA? TRACE{n}", 30)
        return np.array(txt.split(","), dtype=np.float64)

    # ---------- measurements ----------
    def sweep(self, band: Band) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """One sweep of a band. Returns (freq_hz, peak_dbuv, average_dbuv)."""
        n = band.n_points()
        self.write("DISP:TRAC1:MODE WRIT")
        self.write("DISP:TRAC2:MODE WRIT")
        self.write("DET1 POS")
        self.write("DET2 AVER")
        self.write(f"FREQ:STAR {band.start_hz:.0f}")
        self.write(f"FREQ:STOP {band.stop_hz:.0f}")
        self._bandwidths(band)
        self.write(f"SWE:POIN {n}")
        self.write("SWE:TIME:AUTO ON")
        self._run_sweep()
        peak = self._trace(1) + self.level_offset_db
        avg = self._trace(2) + self.level_offset_db
        self.check("sweep")
        freq = np.linspace(band.start_hz, band.stop_hz, len(peak))
        return freq, peak, avg

    def _zero_span(self, f_hz: float, band: Band, detector: str, time_s: float) -> float:
        self.write("DISP:TRAC1:MODE WRIT")
        self.write(f"DET1 {detector}")
        self.write(f"FREQ:CENT {f_hz:.0f}")
        self.write("FREQ:SPAN 0")
        self._bandwidths(band)
        self.write("SWE:POIN 1001")
        self.write(f"SWE:TIME {time_s:g}")
        self._run_sweep(extra_s=time_s)
        trace = self._trace(1)
        self.check(f"zero-span {detector}")
        return float(np.nanmax(trace)) + self.level_offset_db

    def peak_level(self, f_hz: float, band: Band, time_s: float) -> float:
        """Fast positive-peak level at a fixed frequency (used for the +/-N degree search)."""
        return self._zero_span(f_hz, band, "POS", time_s)

    def qp_level(self, f_hz: float, band: Band, dwell_s: float) -> float:
        """Quasi-peak level at a fixed frequency over the dwell time."""
        return self._zero_span(f_hz, band, "QPE", dwell_s)

    def abort(self) -> None:
        try:
            self.write("ABOR")
        except Exception:
            pass
