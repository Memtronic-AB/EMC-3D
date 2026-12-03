# EMC-3D Specification

Write a program in Python to be executed on Windows which communicates with a remotely connected Rohde&Schwarz FPL1003. The connection is done via ethernet. 

The UI should be written in PySide6 and pyqtgraph.

## Front end

The software shall have a menu bar at the top containing "File, Settings, Test, Analyze, About", a main result part in the middle and a status bar at the bottom.

### File

Contains "Load measurement", "Save measurement", "Quit".

### Settings

Contains "Load setting", "Recent settings", "Edit settings".

### Test

Contains "Connect to instrument", "Run pre-scan", "Run final measurement", "Run table manually".

### Analyze

An angle slider, an all-angle envelope, a waterfall/heat-map of frequency × angle × level (the "3D" view) and a polar plot at a selected frequency.

### Status bar

One part shows whether the instrument is connected, one shows whether the stepper board is connected, and one shows the rotational angle.

## Functionality

The basic functionality of the software is to perform an "EMI measurement" according to the FPL manuals at the same time as rotating the DUT. This is what "Run pre-scan" above refers to. The rotation of the table is done using the stepper motor, the antenna polarization and height is adjusted manually by the operator when instructed to do this by the software. 

The strategy is step-and-sweep. The number of measurement angles, direction and part of table rotation angle range is setable. After one scan the operator is instructed to alter antenna polarization and height until all is measured.

Peak trace is used for worst-case angle. There shall be a ±N° search before the QP measurement.

The spectrums with rotation, polarization and antenna height information shall be saved to file for later analysis within the software.  

## Result window

During pre-scanning a plot containing average and peak measurement shall be shown as "peak-hold" in the result part of the window. At the same time the latest scan shall be shown as "non-peak-hold". 

This is also where markers are placed. When the final measurement has been carried out the Quasi-peak value shall be shown as a "star" in the same plot. 

## Final measurement workflow

Marker placement is semi-automatic. If a square is drawn around a section, the highest peak value is selected within this square. The marker can also be dragged and stepped using arrow keys. It shall also be possible to delete a marker. 

When markers have been placed, "Run final measurement" is executed. During this part a final measurement using Quasi-peak detectors is carried out on the frequencies selected, at the rotation, the antenna polarization and height which is worst-case.

QP measurement shall be possible to measure all in one go or one selected only. If all are measured at once the order of markers are to be sorted to do the QP measurements by 1) antenna height, 2) polarization 3) angle. This to minimise operator involvement.

A marker's contents. Frequency, the worst angle found in the pre-scan, the peak level and the QP level.

The marker information shall also be compiled into a table on a different tab next to the scan window. The table shall contain Frequency, measured Quasi-peak value, rotation, and margin to limit line.

## Result analysis

The software shall be possible to run without an instrument connected. Then a saved measurement can be analysed. It shall be possible to view the plot collected at different rotational angles using a sliding bar selecting the angle.

## Edit settings

The "Edit settings" item shall show a window where settings can be altered. Settings can, when ready, be saved to file.

Settings shall at least include:

- Transducer settings: any number of transducers active at the same time (their factors are added), each either a CSV file applied by the software (optionally limited to a frequency range) or one transducer stored in the instrument
- Limit lines (CISPR 11/32, EN 55032, EN 55011, IEC 61326…)
- Frequency range to test
- Vertical scale (y-axis range of the plot; unit is always dBµV/m)
- RBW per frequency band according to CISPR (e.g. 9 kHz and 120 kHz), set up as a band table (start frequency, stop frequency, RBW, VBW) that can be imported from and exported to CSV
- VBW
- Number of scans per rotational position
- Settling time after move before QP-detector is activated
- Dwell time for QP-detector
- Rotational angle steps
- Rotational angle speed used during test
- Other stepper motor parameters, set together with the speed: acceleration, deceleration, start speed, direction inversion and motor current (VREF)
- Antenna polarisations to use
- Antenna heights to use.

## Connect to instruments

Here IP addresses (and port for RPi) can be set for the instruments (FPL and RPi for stepper control). `*IDN?` queries can be sent as well. Use pyvisa-py for instrument connect.

## Table movement

The table is controlled using a stepper motor drive board connected to a Raspberry Pi via USB. The RPi in turn can be accessed the same way as the instrument via ethernet.

The protocol for the stepper motor controller (StepperBoard) is a text-based protocol, not SCPI. It is described in the StepperBoard repository (`docs/protokoll.md`, host tool `tools/stepper.py`). Over USB every line has the form `<PAYLOAD>*<CRC32>\n`, with the CRC-32 (zlib) calculated over the payload. Replies are `OK`, `ERR` or spontaneous `EVT` lines (e.g. `EVT DONE POS=<n>` when a move has finished). The commands used by EMC-3D are `EN`, `MOVE`, `MOVETO`, `STOP`, `ABORT`, `POS`, `SETPOS`, `SET`/`GET` (SPEED, ACCEL, DECEL, VSTART, DIRINV, VREF), `STATUS`, `PING` and `VER`.

The stepper motor drives the table with a gear ratio of 12:90 (7.5 motor turns per table turn). There are 6400 pulses to one motor turn, which gives 48000 steps per table revolution (133.33 steps per degree of table, resolution 0.0075°). The EMC-3D application works in degrees of table and converts to and from steps. Steps per motor turn and the gear ratio shall be configurable.

The RPi TCP to serial bridge shall be a deliverable as well. It forwards the CRC-framed lines transparently between a TCP socket and the USB serial port of the StepperBoard; the CRC framing is handled by the EMC-3D application.

Speed, acceleration, deceleration, start speed, direction inversion and motor current (VREF) are set together, in the settings and in the "Run table manually" window. After power-up VREF is 0 mV and the motor gets no current, so the application must send these parameters, including VREF, and `EN 1` after connecting.
There is no homing (the `HOME` command and end stop are not used) but rather a button to zero the angle (`SETPOS 0`, only possible when the table is at rest).

Safety of movement does not need to be addressed .

## Run table manually

The window shown upon executing this menu item shall present the following:

- Reset angle counter (in degrees on table)
- Go to selected angle
- Set rotational speed

## Reporting
CSV export, png of the plot and a pdf report

