# EMC-3D Specification

Write a program in Python to be executed on Windows which communicates with a remotely connected Rohde&Schwarz FPL1003. The connection is done via ethernet.

## Front end

The software shall have a menu bar at the top containing "File, Settings, Test, About", a main result part in the middle and a status bar at the bottom.

### File

Contains "Load measurement", "Save measurement", "Quit".

### Settings

Contains "Load setting", "Recent settings", "Edit settings".

### Test

Contains "Connect to instrument", "Run pre-scan", "Run final measurement", "Run table manually".

### Analyze

TBD

### Status bar

One part shows whether the instrument is connected, one shows whether the stepper board is connected, and one shows the rotational angle.

## Functionality

The basic functionality of the software is to perform an "EMI measurement" according to the FPL manuals at the same time as rotating the DUT. This is what "Run pre-scan" above refers to. The rotation of the table is done using the stepper motor, the antenna polarization and height is adjusted manually by the operator when instructed to do this by the software. 

The spectrums with rotation, polarization and antenna height information shall be saved to file for later analysis within the software. Markers are then placed manually in the software by the operator and "Run final measurement" is executed. During this part a final measurement using Quasi-peak detectors is carried out on the frequencies selected and at the rotation which is worst-case.

## Result window

During scanning a plot containing average and peak measurement shall be shown as "peak-hold" in the result part of the window. This is also where markers are placed. When the final measurement has been carried out the Quasi-peak value shall be shown as a "star" in the same plot. The marker information shall also be compiled into a table on a different tab next to the scan window. The table shall contain Frequency, Quasi-peak value, rotation, and margin to limit line.

## Result analysis

The software shall be possible to run without an instrument connected. Then a saved measurement can be analysed. It shall be possible to view the plot collected at different rotational angles using a sliding bar selecting the angle.

## Edit settings

The "Edit settings" item shall show a window where settings can be altered. Settings can, when ready, be saved to file.

Settings shall at least include:

- Transducer settings
- Limit lines (CISPR 11/32, EN 55032, EN 55011, IEC 61326…)
- Frequency range to test
- Vertical scale (dBµV or dBµV/m)
- VBW
- RBW
- Number of scans per rotational position
- Vertical scale
- Settling time after move before QP-detector is activated
- Dwell time for QP-detector
- Rotational angle steps
- Rotational angle speed used during test
- Antenna polarisations to use
- Antenna heights to use.

## Connect to instruments

Here IP addresses can be set for the instruments (FPL and RPi for stepper control). `*IDN?` queries can be sent as well.

## Run table manually

The table is controlled using a stepper motor drive board connected to a Raspberry Pi via USB. The RPi in turn can be accessed the same way as the instrument via ethernet. The drive board uses SCPI as protocol. The stepper motor drives the table with a gear ratio of 12:90.

The window shown upon executing this menu item shall present the following:

- Reset angle counter (in degrees on table)
- Go to selected angle
- Set rotational speed
