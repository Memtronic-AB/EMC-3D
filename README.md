# EMC-3D

PC application which communicates with an FPL1003 spectrum analyser and a stepper drive board to
take 3D emission measurements (radiated EMI with a stepper-driven turntable).
See [specification.md](specification.md) for the requirements.

## Install and run (Windows)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m emc3d
```

No hardware? **Test → Connect to instrument → Use simulators** starts a simulated FPL and
StepperBoard on localhost (four emitters at 45, 150, 433.92 and 800 MHz, each with its own
worst-case angle). The same simulators run standalone with `python -m emc3d.sim`.

## Typical workflow

1. **Settings → Edit settings**: bands (RBW per CISPR band, CSV import), limit line and
   transducer (CSV import), angles, antenna polarisations and heights, motor parameters.
   Save the settings to a file; they reload automatically next time.
2. **Test → Connect to instrument**: IP of the FPL and IP/port of the Raspberry Pi, send `*IDN?`
   or `PING`/`VER`. Connecting to the board sends speed, acceleration, VREF etc. and `EN 1`.
3. **Test → Run pre-scan** (F5): step-and-sweep over all angles. The software asks you to set
   the antenna polarisation and height for every position.
4. **Markers**: draw a square round a peak (Marker mode); the highest peak inside is selected,
   together with the polarisation, height and angle where it was worst. Click a marker to select
   it, drag or use ←/→ (Shift = 10 bins) to move it, Del to delete.
5. **Test → Run final measurement** (F6): all markers (sorted by height, polarisation, angle) or
   the selected one. For each marker the table is moved to the worst-case angle, a ±N° peak search
   refines it, and the quasi-peak level is measured. QP values appear as stars and in the *Markers*
   tab with the margin to the limit line (positive = below the limit).
6. **File**: save/load measurements (`.emc3d`), export the marker table and traces (CSV), the plot
   (PNG) and a PDF report. **Analyze** shows the angle slider, envelope, frequency × angle heat map
   and polar plot. Saved measurements can be analysed without any instrument connected.

Markers can also be removed in the *Markers* tab (select a row, then the button, the Delete key or
right-click); the plot follows. In the **Polar plot** choose the frequency with the slider (logarithmic),
the spin box or *Jump to marker*; the mouse wheel zooms the radial scale at the pointer, or set
centre/edge levels directly (*Fit to data*, *Reset scale*). Hovering over the **Heat map** shows
frequency, angle and level. In the frequency plots the wheel (and right-button drag) zooms both axes;
hold **Shift** to zoom frequency only and **Ctrl** to zoom level only. The frequency axis gets finer
grid lines the more you zoom (…, 80, 90, 100, 110, 120 MHz, …).

Esc or the Abort button stops a running measurement; data collected so far is kept.

## Raspberry Pi bridge

`rpi_bridge/rpi_bridge.py` forwards bytes unchanged between a TCP port and the StepperBoard's USB
serial port (the CRC32 framing is done by the application):

```bash
pip install pyserial
python3 rpi_bridge.py --serial /dev/ttyACM0 --port 5555
```

## Files

| Path | Purpose |
|---|---|
| `emc3d/core` | settings, data model, file format |
| `emc3d/instruments` | FPL (SCPI via pyvisa-py) and StepperBoard drivers |
| `emc3d/engine.py` | pre-scan and final measurement (no Qt) |
| `emc3d/gui` | PySide6 / pyqtgraph user interface |
| `emc3d/sim.py` | simulated FPL and StepperBoard |
| `examples/` | example CSV files (limit lines are **examples only**: check them against the standard) |
| `tests/` | `pytest` (run with `QT_QPA_PLATFORM=offscreen`) |

## Things to verify on real hardware

* All FPL SCPI is in `emc3d/instruments/fpl.py`. It was written from the FPL manual and tested only
  against the simulator. In particular, check that the `QPEak` detector and CISPR bandwidths are
  available on your instrument (an EMI option may be required) and the trace data format.
* The FPL is addressed through pyvisa-py as `TCPIP::<ip>::<port>::SOCKET` (default port 5025).
* The table position is an open-loop step counter: lost steps are not detected. Set the zero
  position manually with *Reset angle counter*.
* An FPL sweep cannot be interrupted mid-sweep; Abort takes effect when the current sweep ends.

## Notes

* Levels are shown in dBµV/m. **Transducers** (Edit settings → Limits and transducer): any number
  can be active at once and their factors (dB) are added, e.g. antenna + cable + preamp. *File*
  transducers come from a CSV and are added by this software; give one a frequency range to use
  different antennas in different bands (see `examples/transducer_*_EXAMPLE.csv`). Transducers
  stored in the FPL can be used as well, any number (choose them by name, or leave a single name empty
  to keep the active one): they are activated one by one and each is checked, the FPL applies them and
  then reports dBµV/m itself, and the software adds the file transducers on top. Without an FPL transducer the instrument's own is switched off so nothing is counted twice.
  The total of the file transducers is previewed in the dialog. Older settings files are converted.
* Measurement files can be large (points × angles × antenna positions × 2 traces).
* Parts of this software were drafted with the assistance of an AI tool (Claude).
