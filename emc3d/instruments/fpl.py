"""Driver for the Rohde & Schwarz FPL1003 spectrum analyser (SCPI over a raw socket).

All instrument-specific SCPI lives in this file. Levels returned are the raw analyser
readings in dBuV; transducer factors are applied by the caller (software side).

NOTE: written from the FPL1000 user manual from memory and verified only against the
built-in simulator. Check on real hardware, especially the QPEak detector (it may need an
EMI option on the instrument) and CISPR bandwidths.
"""
from __future__ import annotations

import time

import numpy as np
from pyvisa.errors import VisaIOError

from ..core.settings import Band, Settings
from .link import InstrumentError, open_socket


# Conversion of the analyser's level unit to dBuV (50 ohm).
# DBUV/M: the unit a transducer in dBuV/m leaves behind; with no transducer on, the reading is the
# receiver level in dBuV under that label.
_UNIT_TO_DBUV = {"DBUV": 0.0, "DBM": 107.0, "DBMV": 60.0, "DBUV/M": 0.0}


def _plain_name(name: str) -> str:
    """The FPL lists transducers as files ('X.TDF') but selects them by name without the extension
    (selecting 'X.TDF' is silently ignored and the transducer then cannot be switched on)."""
    name = name.strip()
    return name[:-4] if name.upper().endswith(".TDF") else name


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
    last_sweep: tuple[float, float] = (0.0, 0.0)   # (sweep time reported by the FPL, wall-clock s)

    def configure(self, settings: Settings) -> None:
        self._settings = settings
        self.write("*CLS")
        self.write("INIT:CONT OFF")
        self.write("SWE:COUN 1")        # one sweep per INIT (the scan count is done by the software)
        self.write("FORM ASC")
        self.unit_note = ""
        inst = settings.instrument_transducers()
        if inst:
            self._use_instrument_transducers([x.name for x in inst])
        else:
            # Only the software applies transducers, so the instrument's own must be off,
            # otherwise it would be counted twice.
            self._instrument_transducers_off()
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
        # The FPL answers like a file listing: used bytes, free bytes, then 'name','size' pairs.
        return [_plain_name(n) for n in names if n and not n.isdigit()]

    def _switch_on(self, name: str) -> list[str]:
        """Switch the selected transducer on, trying a few variants that instruments accept.
        Returns a description of every failed attempt if none of them worked."""
        base = name.rsplit(".", 1)[0] if "." in name else name
        variants = [(name, "CORR:TRAN:STAT ON", False), (name, "CORR:TRAN ON", False),
                    (name, "CORR:TRAN:STAT ON", True)]
        if base != name:
            variants += [(base, "CORR:TRAN:STAT ON", False), (base, "CORR:TRAN:STAT ON", True)]
        log: list[str] = []
        for sel, cmd, unit_first in variants:
            if unit_first:
                self.write("CALC:UNIT:POW DBUV")
                self.errors()
            self.write(f"CORR:TRAN:SEL '{sel}'")
            errs = self.errors()
            if not errs:
                self.write(cmd)
                errs = self.errors()
            if not errs:
                return []
            log.append(f"[SEL '{sel}'{' after unit dBuV' if unit_first else ''}; {cmd}] {errs[0]}")
        try:
            sel_back = self.query("CORR:TRAN:SEL?", 5)
        except InstrumentError:
            sel_back = "?"
        self.errors()
        return log + [f"selected on the FPL: {sel_back}"]

    def _transducer_on(self) -> bool | None:
        """State of the selected transducer; None if the instrument does not answer the query
        (the FPL may not know CORR:TRAN:STAT?, and an unanswered query would only time out)."""
        for q in ("CORR:TRAN:STAT?", "CORR:TRAN?"):
            try:
                return self.query(q, 2).strip().strip("'\"").upper() in ("1", "ON")
            except InstrumentError:
                try:
                    self.errors()
                except InstrumentError:
                    pass
        return None

    def _catalog_text(self) -> str:
        try:
            return ", ".join(f"'{n}'" for n in self.transducer_catalog()) or "(none)"
        except InstrumentError:
            return "(could not be read)"

    def _instrument_transducers_off(self) -> None:
        """Switch off every transducer stored in the FPL (not only the selected one)."""
        try:
            names = self.transducer_catalog()
        except InstrumentError:
            names = []
            self.errors()
        for n in names:
            self.write(f"CORR:TRAN:SEL '{n}'")
            self.write("CORR:TRAN:STAT OFF")
        if not names:
            self.write("CORR:TRAN:STAT OFF")
        self.errors()

    def _use_instrument_transducers(self, names: list[str]) -> None:
        """Let the FPL apply one or more of its own transducers; it then reports dBuV/m, so the level
        unit is not touched (the instrument refuses a unit change while a transducer is active).
        An empty name (single transducer only) keeps the one that is already active."""
        self.level_offset_db = 0.0
        named = [_plain_name(n) for n in names if n]
        if named and self._settings is not None and self._settings.bands:
            # Some instruments refuse a transducer whose range does not cover the current span.
            bands = self._settings.bands
            self.write(f"FREQ:STAR {min(b.start_hz for b in bands):.0f}")
            self.write(f"FREQ:STOP {max(b.stop_hz for b in bands):.0f}")
            self.errors()
        for n in named:
            self.write(f"CORR:TRAN:SEL '{n}'")
            errs = self.errors()
            if errs:
                raise InstrumentError(
                    f"The FPL does not accept the transducer name '{n}' ({'; '.join(errs)}). "
                    f"Names in the FPL: {self._catalog_text()}. Use the name exactly as listed "
                    "(Choose from the FPL list in the transducer editor).")
            errs = self._switch_on(n)
            if errs:
                raise InstrumentError(
                    f"The transducer '{n}' was found but the FPL would not switch it on: "
                    f"{'; '.join(errs)}. Check on the instrument that it can be activated "
                    "(its frequency range must cover the measured span, and the level unit must "
                    "be compatible).")
        # Activating one must not have switched off an earlier one: check each of them.
        for n in named:
            self.write(f"CORR:TRAN:SEL '{n}'")
            if self._transducer_on() is False:
                raise InstrumentError(
                    f"The FPL did not keep the transducer '{n}' active together with the others "
                    f"({', '.join(named)}). The instrument may only allow one active transducer at a "
                    "time; combine them into one transducer, or use a file transducer for the rest.")
        if not named:
            if self._transducer_on() is False:
                raise InstrumentError("No transducer is active in the FPL. Activate one on the instrument "
                                      "or enter its name in Edit settings.")
            try:
                self.active_transducer = self.query("CORR:TRAN:SEL?", 5).strip().strip("'\"")
            except InstrumentError:
                self.active_transducer = ""
        else:
            self.active_transducer = ", ".join(named)
        self.unit_note = f"Using transducer(s) '{self.active_transducer}' stored in the FPL."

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
        t0 = time.monotonic()
        self.write("INIT:CONT OFF")
        self.write("*CLS")
        self.write("INIT:IMM;*OPC")
        # Poll the operation-complete bit instead of blocking in one long read: a read that
        # times out would leave the socket in an unknown state, and we can report what the
        # instrument is doing.
        limit = max(60.0, 5 * sweep_t + 2 * extra_s + 30.0)
        deadline = time.monotonic() + limit
        while True:
            try:
                if int(float(self.query("*ESR?", 5))) & 1:
                    self.last_sweep = (sweep_t, time.monotonic() - t0)
                    return
            except ValueError:
                pass
            if time.monotonic() > deadline:
                break
            time.sleep(min(0.2, max(0.02, sweep_t / 20)))
        errs = []
        try:
            errs = self.errors()
        except InstrumentError:
            pass
        raise InstrumentError(
            f"The FPL did not finish the sweep within {limit:.0f} s (reported sweep time "
            f"{sweep_t:g} s). Instrument errors: {'; '.join(errs) or 'none'}. Check that the sweep "
            "is not waiting for a trigger (set trigger source to free run), that the RBW/point "
            "count give a sensible sweep time, and that no other remote session holds the FPL.")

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
        t1 = time.monotonic()
        peak = self._trace(1) + self.level_offset_db
        avg = self._trace(2) + self.level_offset_db
        self.last_sweep = (*self.last_sweep, time.monotonic() - t1)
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
