"""Dialogs: Edit settings, Connect to instruments, Run table manually."""
from __future__ import annotations

import copy

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from ..core.settings import (Band, Settings, export_bands_csv, import_bands_csv,
                             import_limit_csv, import_transducer_csv)
from .workers import CallThread


def dspin(lo, hi, val, dec=2, suffix="", step=None):
    w = QtWidgets.QDoubleSpinBox()
    w.setDecimals(dec)
    w.setRange(lo, hi)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    if step:
        w.setSingleStep(step)
    return w


def ispin(lo, hi, val, suffix=""):
    w = QtWidgets.QSpinBox()
    w.setRange(lo, hi)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    return w


def _form(widgets: list[tuple[str, QtWidgets.QWidget]]) -> QtWidgets.QWidget:
    w = QtWidgets.QWidget()
    f = QtWidgets.QFormLayout(w)
    for label, wid in widgets:
        f.addRow(label, wid)
    return w


# ===================================================================== settings
class SettingsDialog(QtWidgets.QDialog):
    saveRequested = QtCore.Signal(object)   # Settings -> main window saves to a file

    def __init__(self, settings: Settings, parent=None, fpl=None):
        super().__init__(parent)
        self.fpl = fpl
        self.setWindowTitle("Edit settings")
        self.resize(760, 640)
        self._limit = copy.deepcopy(settings.limit)
        self._transducer = copy.deepcopy(settings.transducer)
        self._base = settings
        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._tab_measurement(), "Measurement")
        tabs.addTab(self._tab_limits(), "Limits and transducer")
        tabs.addTab(self._tab_rotation(), "Rotation and antenna")
        tabs.addTab(self._tab_motor(), "Stepper motor")
        tabs.addTab(self._tab_connection(), "Connection")

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        save = bb.addButton("Save to file…", QtWidgets.QDialogButtonBox.ActionRole)
        save.clicked.connect(self._save)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(bb)
        self._load(settings)

    # ---- tabs ----
    def _tab_measurement(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.addWidget(QtWidgets.QLabel(
            "<b>Frequency bands (CISPR)</b> – each band is swept with its own RBW/VBW. "
            "The first start and last stop frequency make up the frequency range to test."))
        self.band_table = QtWidgets.QTableWidget(0, 5)
        self.band_table.setHorizontalHeaderLabels(["Start (MHz)", "Stop (MHz)", "RBW (kHz)", "VBW (kHz)",
                                                   "Points (0 = auto)"])
        self.band_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("Add band", self._band_add), ("Remove band", self._band_remove),
                         ("Import CSV…", self._band_import), ("Export CSV…", self._band_export)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addWidget(self.band_table)
        lay.addLayout(row)

        self.y_min = dspin(-100, 300, 0, 1, "dBµV/m")
        self.y_max = dspin(-100, 300, 80, 1, "dBµV/m")
        self.ref = dspin(-100, 200, 80, 1, "dBµV")
        self.att = dspin(0, 79, 10, 0, "dB")
        self.scans = ispin(1, 1000, 1)
        self.settle = dspin(0, 600, 0.5, 2, "s")
        self.qp_dwell = dspin(0.01, 600, 1.0, 2, "s")
        self.search_rng = dspin(0, 180, 10, 1, "°")
        self.search_step = dspin(0.1, 90, 2.5, 2, "°")
        self.search_dwell = dspin(0.001, 60, 0.1, 3, "s")
        lay.addWidget(_form([
            ("Vertical scale, lower (unit dBµV/m):", self.y_min),
            ("Vertical scale, upper (unit dBµV/m):", self.y_max),
            ("Reference level (analyser):", self.ref),
            ("RF attenuation (analyser):", self.att),
            ("Number of scans per rotational position:", self.scans),
            ("Settling time after move (before measuring / QP):", self.settle),
            ("Dwell time for QP detector:", self.qp_dwell),
            ("Worst-case angle search before QP, ± range:", self.search_rng),
            ("   search step:", self.search_step),
            ("   dwell per search position (peak):", self.search_dwell),
        ]))
        return w

    def _tab_limits(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.limit_name = QtWidgets.QLineEdit()
        self.limit_info = QtWidgets.QLabel()
        self.trans_name = QtWidgets.QLineEdit()
        self.trans_info = QtWidgets.QLabel()
        g1 = QtWidgets.QGroupBox("Limit line (CISPR 11/32, EN 55032, EN 55011, IEC 61326 …)")
        f1 = QtWidgets.QFormLayout(g1)
        f1.addRow("Name:", self.limit_name)
        f1.addRow("Data:", self.limit_info)
        r1 = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Import CSV…")
        b.clicked.connect(self._limit_import)
        c = QtWidgets.QPushButton("Clear")
        c.clicked.connect(self._limit_clear)
        r1.addWidget(b)
        r1.addWidget(c)
        r1.addStretch(1)
        f1.addRow(r1)
        f1.addRow(QtWidgets.QLabel("CSV columns: frequency, QP limit [, average limit] in dBµV/m. "
                                   "A unit in the header (Hz/kHz/MHz/GHz) is honoured."))
        g2 = QtWidgets.QGroupBox("Transducer (antenna factor + cable loss − preamp gain)")
        f2 = QtWidgets.QFormLayout(g2)
        self.rb_file = QtWidgets.QRadioButton("From a CSV file (the factor is added by this software)")
        self.rb_inst = QtWidgets.QRadioButton("Use a transducer stored in the instrument (the FPL applies it)")
        self.rb_none = QtWidgets.QRadioButton("No transducer (readings are used as they are)")
        for rb in (self.rb_file, self.rb_inst, self.rb_none):
            rb.toggled.connect(self._trans_mode_changed)
            f2.addRow(rb)
        self.inst_name = QtWidgets.QComboBox()
        self.inst_name.setEditable(True)
        self.inst_name.setToolTip("Name of the transducer factor in the FPL. Leave empty to keep the one "
                                  "that is already active on the instrument.")
        self.inst_read = QtWidgets.QPushButton("Read list from instrument")
        self.inst_read.clicked.connect(self._inst_read_list)
        self.inst_msg = QtWidgets.QLabel("")
        self.inst_row = QtWidgets.QWidget()
        ir = QtWidgets.QHBoxLayout(self.inst_row)
        ir.setContentsMargins(0, 0, 0, 0)
        ir.addWidget(self.inst_name, 1)
        ir.addWidget(self.inst_read)
        f2.addRow("Instrument transducer:", self.inst_row)
        f2.addRow("", self.inst_msg)
        f2.addRow("CSV name:", self.trans_name)
        f2.addRow("CSV data:", self.trans_info)
        r2 = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Import CSV…")
        b.clicked.connect(self._trans_import)
        c = QtWidgets.QPushButton("Clear")
        c.clicked.connect(self._trans_clear)
        r2.addWidget(b)
        r2.addWidget(c)
        r2.addStretch(1)
        f2.addRow(r2)
        self.trans_help = QtWidgets.QLabel(
            "CSV columns: frequency, factor in dB. The factor is added to the analyser reading (dBµV) "
            "to give dBµV/m. Log-frequency interpolation.")
        self.trans_help.setWordWrap(True)
        f2.addRow(self.trans_help)
        self.trans_widgets = (self.trans_name, self.trans_info, b, c, self.trans_help)
        lay.addWidget(g1)
        lay.addWidget(g2)
        lay.addStretch(1)
        return w

    def _tab_rotation(self):
        self.a_start = dspin(-3600, 3600, 0, 2, "°")
        self.a_stop = dspin(-3600, 3600, 355, 2, "°")
        self.a_step = dspin(0.01, 360, 5, 2, "°")
        self.direction = QtWidgets.QComboBox()
        self.direction.addItems(["Increasing angle", "Decreasing angle"])
        self.pol_h = QtWidgets.QCheckBox("Horizontal (H)")
        self.pol_v = QtWidgets.QCheckBox("Vertical (V)")
        pol = QtWidgets.QWidget()
        pl = QtWidgets.QHBoxLayout(pol)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(self.pol_h)
        pl.addWidget(self.pol_v)
        self.heights = QtWidgets.QLineEdit()
        self.heights.setToolTip("Comma-separated list in metres with '.' as decimal mark, e.g. 1, 1.5, 2, 4")
        self.angle_info = QtWidgets.QLabel()
        for wd in (self.a_start, self.a_stop, self.a_step):
            wd.valueChanged.connect(self._angle_info)
        return _form([("Table start angle:", self.a_start), ("Table stop angle:", self.a_stop),
                      ("Rotational angle step:", self.a_step), ("Direction:", self.direction),
                      ("Number of measurement angles:", self.angle_info),
                      ("Antenna polarisations to use:", pol),
                      ("Antenna heights to use (m):", self.heights)])

    def _tab_motor(self):
        self.speed = dspin(0.01, 360, 10, 2, "°/s")
        self.accel = dspin(0.01, 100000, 20, 2, "°/s²")
        self.decel = dspin(0.01, 100000, 20, 2, "°/s²")
        self.vstart = dspin(0.01, 360, 0.5, 2, "°/s")
        self.dirinv = QtWidgets.QCheckBox("Invert direction")
        self.vref = ispin(0, 3300, 800, "mV")
        self.ppt = ispin(1, 1_000_000, 6400, "pulses / motor turn")
        self.g_motor = dspin(0.01, 10000, 12, 2)
        self.g_table = dspin(0.01, 10000, 90, 2)
        self.steps_info = QtWidgets.QLabel()
        for wd in (self.ppt, self.g_motor, self.g_table):
            wd.valueChanged.connect(self._steps_info)
        return _form([("Rotational angle speed (table):", self.speed), ("Acceleration:", self.accel),
                      ("Deceleration:", self.decel), ("Start speed:", self.vstart),
                      ("Direction:", self.dirinv), ("Motor current (VREF):", self.vref),
                      ("Pulses per motor turn:", self.ppt), ("Gear ratio, motor side:", self.g_motor),
                      ("Gear ratio, table side:", self.g_table), ("Resulting resolution:", self.steps_info)])

    def _tab_connection(self):
        self.fpl_ip = QtWidgets.QLineEdit()
        self.fpl_port = ispin(1, 65535, 5025)
        self.rpi_ip = QtWidgets.QLineEdit()
        self.rpi_port = ispin(1, 65535, 5555)
        return _form([("FPL IP address:", self.fpl_ip), ("FPL port:", self.fpl_port),
                      ("Raspberry Pi IP address:", self.rpi_ip), ("Raspberry Pi bridge port:", self.rpi_port)])

    # ---- band table ----
    def _band_row(self, b: Band):
        r = self.band_table.rowCount()
        self.band_table.insertRow(r)
        for c, v in enumerate((b.start_hz / 1e6, b.stop_hz / 1e6, b.rbw_hz / 1e3, b.vbw_hz / 1e3, b.points)):
            self.band_table.setItem(r, c, QtWidgets.QTableWidgetItem(f"{v:g}"))

    def _band_add(self):
        self._band_row(Band(30e6, 1e9, 120e3, 300e3))

    def _band_remove(self):
        r = self.band_table.currentRow()
        if r >= 0:
            self.band_table.removeRow(r)

    def _band_import(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import bands", "", "CSV (*.csv *.txt)")
        if path:
            try:
                bands = import_bands_csv(path)
            except Exception as exc:  # noqa: BLE001
                QtWidgets.QMessageBox.warning(self, "Import bands", str(exc))
                return
            self.band_table.setRowCount(0)
            for b in bands:
                self._band_row(b)

    def _band_export(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export bands", "bands.csv", "CSV (*.csv)")
        if path:
            export_bands_csv(self._bands(), path)

    def _bands(self) -> list[Band]:
        out = []
        for r in range(self.band_table.rowCount()):
            v = [float(self.band_table.item(r, c).text().replace(",", ".")) for c in range(5)]
            out.append(Band(v[0] * 1e6, v[1] * 1e6, v[2] * 1e3, v[3] * 1e3, int(v[4])))
        return out

    # ---- limits / transducer ----
    def _info(self, pts, label, kind):
        if not pts:
            label.setText(f"No {kind} loaded")
        else:
            label.setText(f"{len(pts)} points, {pts[0][0] / 1e6:g}–{pts[-1][0] / 1e6:g} MHz")

    def _limit_import(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import limit line", "", "CSV (*.csv *.txt)")
        if path:
            try:
                self._limit = import_limit_csv(path)
            except Exception as exc:  # noqa: BLE001
                QtWidgets.QMessageBox.warning(self, "Import limit line", str(exc))
                return
            if not self.limit_name.text():
                self.limit_name.setText(path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0])
            self._info(self._limit, self.limit_info, "limit line")

    def _limit_clear(self):
        self._limit = []
        self._info(self._limit, self.limit_info, "limit line")

    def _trans_import(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import transducer", "", "CSV (*.csv *.txt)")
        if path:
            try:
                self._transducer = import_transducer_csv(path)
            except Exception as exc:  # noqa: BLE001
                QtWidgets.QMessageBox.warning(self, "Import transducer", str(exc))
                return
            if not self.trans_name.text():
                self.trans_name.setText(path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0])
            self._info(self._transducer, self.trans_info, "transducer")

    def _trans_mode_changed(self):
        file_mode, inst_mode = self.rb_file.isChecked(), self.rb_inst.isChecked()
        for w in self.trans_widgets:
            w.setEnabled(file_mode)
        self.inst_row.setEnabled(inst_mode)
        self.inst_msg.setText("The analyser's own transducer decides the unit (dBµV/m); it is switched on "
                              "when a measurement starts." if inst_mode else "")

    def _inst_read_list(self):
        if self.fpl is None or not self.fpl.connected:
            self.inst_msg.setText("Connect to the FPL first (Test → Connect to instrument).")
            return
        self.inst_msg.setText("Reading …")
        th = CallThread(self.fpl.transducer_catalog, self)

        def done(err, names):
            if err:
                self.inst_msg.setText("Could not read the list: " + err)
                return
            cur = self.inst_name.currentText()
            self.inst_name.clear()
            self.inst_name.addItems(names)
            self.inst_name.setCurrentText(cur)
            self.inst_msg.setText(f"{len(names)} transducer(s) found in the instrument.")
        th.done.connect(done)
        th.finished.connect(th.deleteLater)
        self._keep = th
        th.start()

    def _trans_clear(self):
        self._transducer = []
        self._info(self._transducer, self.trans_info, "transducer")

    def _angle_info(self):
        s = self._tmp_angles()
        self.angle_info.setText(f"{len(s.angles())} angles")

    def _tmp_angles(self):
        return Settings(angle_start_deg=self.a_start.value(), angle_stop_deg=self.a_stop.value(),
                        angle_step_deg=self.a_step.value())

    def _steps_info(self):
        spd = self.ppt.value() * self.g_table.value() / self.g_motor.value() / 360.0
        self.steps_info.setText(f"{spd:.3f} steps per degree of table ({1 / spd:.4f}° per step)")

    # ---- load / collect ----
    def _load(self, s: Settings):
        for b in s.bands:
            self._band_row(b)
        self.y_min.setValue(s.y_min)
        self.y_max.setValue(s.y_max)
        self.ref.setValue(s.ref_level_dbuv)
        self.att.setValue(s.attenuation_db)
        self.scans.setValue(s.scans_per_position)
        self.settle.setValue(s.settling_time_s)
        self.qp_dwell.setValue(s.qp_dwell_s)
        self.search_rng.setValue(s.search_range_deg)
        self.search_step.setValue(s.search_step_deg)
        self.search_dwell.setValue(s.search_dwell_s)
        self.limit_name.setText(s.limit_name)
        self.trans_name.setText(s.transducer_name)
        {"file": self.rb_file, "instrument": self.rb_inst, "none": self.rb_none}.get(
            s.transducer_source, self.rb_file).setChecked(True)
        self.inst_name.setCurrentText(s.instrument_transducer)
        self._trans_mode_changed()
        self._info(self._limit, self.limit_info, "limit line")
        self._info(self._transducer, self.trans_info, "transducer")
        self.a_start.setValue(s.angle_start_deg)
        self.a_stop.setValue(s.angle_stop_deg)
        self.a_step.setValue(s.angle_step_deg)
        self.direction.setCurrentIndex(0 if s.direction >= 0 else 1)
        self.pol_h.setChecked("H" in s.polarisations)
        self.pol_v.setChecked("V" in s.polarisations)
        self.heights.setText(", ".join(f"{h:g}" for h in s.heights_m))
        self.speed.setValue(s.speed_deg_s)
        self.accel.setValue(s.accel_deg_s2)
        self.decel.setValue(s.decel_deg_s2)
        self.vstart.setValue(s.vstart_deg_s)
        self.dirinv.setChecked(bool(s.dir_invert))
        self.vref.setValue(s.vref_mv)
        self.ppt.setValue(s.pulses_per_motor_turn)
        self.g_motor.setValue(s.gear_motor)
        self.g_table.setValue(s.gear_table)
        self.fpl_ip.setText(s.fpl_ip)
        self.fpl_port.setValue(s.fpl_port)
        self.rpi_ip.setText(s.rpi_ip)
        self.rpi_port.setValue(s.rpi_port)
        self._angle_info()
        self._steps_info()

    def collect(self) -> Settings:
        s = copy.deepcopy(self._base)
        s.bands = self._bands()
        s.y_min, s.y_max = self.y_min.value(), self.y_max.value()
        s.ref_level_dbuv, s.attenuation_db = self.ref.value(), self.att.value()
        s.scans_per_position = self.scans.value()
        s.settling_time_s, s.qp_dwell_s = self.settle.value(), self.qp_dwell.value()
        s.search_range_deg, s.search_step_deg = self.search_rng.value(), self.search_step.value()
        s.search_dwell_s = self.search_dwell.value()
        s.limit, s.limit_name = copy.deepcopy(self._limit), self.limit_name.text()
        s.transducer, s.transducer_name = copy.deepcopy(self._transducer), self.trans_name.text()
        s.transducer_source = ("instrument" if self.rb_inst.isChecked()
                               else "none" if self.rb_none.isChecked() else "file")
        s.instrument_transducer = self.inst_name.currentText().strip()
        s.angle_start_deg, s.angle_stop_deg = self.a_start.value(), self.a_stop.value()
        s.angle_step_deg = self.a_step.value()
        s.direction = 1 if self.direction.currentIndex() == 0 else -1
        s.polarisations = [p for p, c in (("H", self.pol_h), ("V", self.pol_v)) if c.isChecked()]
        s.heights_m = [float(x) for x in self.heights.text().replace(";", ",").split(",") if x.strip()]
        s.speed_deg_s, s.accel_deg_s2 = self.speed.value(), self.accel.value()
        s.decel_deg_s2, s.vstart_deg_s = self.decel.value(), self.vstart.value()
        s.dir_invert = 1 if self.dirinv.isChecked() else 0
        s.vref_mv = self.vref.value()
        s.pulses_per_motor_turn = self.ppt.value()
        s.gear_motor, s.gear_table = self.g_motor.value(), self.g_table.value()
        s.fpl_ip, s.fpl_port = self.fpl_ip.text().strip(), self.fpl_port.value()
        s.rpi_ip, s.rpi_port = self.rpi_ip.text().strip(), self.rpi_port.value()
        return s

    def _collect_checked(self) -> Settings | None:
        try:
            s = self.collect()
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Settings", f"Invalid value: {exc}")
            return None
        errs = s.validate()
        if errs:
            QtWidgets.QMessageBox.warning(self, "Settings", "\n".join(errs))
            return None
        return s

    def _accept(self):
        s = self._collect_checked()
        if s is not None:
            self.result_settings = s
            self.accept()

    def _save(self):
        s = self._collect_checked()
        if s is not None:
            self.saveRequested.emit(s)


# ===================================================================== connect
class ConnectDialog(QtWidgets.QDialog):
    """Connect to the FPL and to the RPi (stepper), and send *IDN? / PING / VER."""
    changed = QtCore.Signal()
    simulatorsRequested = QtCore.Signal()

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.setWindowTitle("Connect to instruments")
        self.resize(620, 480)
        s = win.settings
        self.fpl_ip = QtWidgets.QLineEdit(s.fpl_ip)
        self.fpl_port = ispin(1, 65535, s.fpl_port)
        self.rpi_ip = QtWidgets.QLineEdit(s.rpi_ip)
        self.rpi_port = ispin(1, 65535, s.rpi_port)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)

        def btn(text, fn):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            return b

        grid = QtWidgets.QGridLayout()
        grid.addWidget(QtWidgets.QLabel("<b>Spectrum analyser (FPL)</b>"), 0, 0, 1, 5)
        grid.addWidget(QtWidgets.QLabel("IP:"), 1, 0)
        grid.addWidget(self.fpl_ip, 1, 1)
        grid.addWidget(QtWidgets.QLabel("Port:"), 1, 2)
        grid.addWidget(self.fpl_port, 1, 3)
        grid.addWidget(btn("Connect", self._fpl_connect), 2, 0)
        grid.addWidget(btn("Disconnect", self._fpl_disconnect), 2, 1)
        grid.addWidget(btn("Send *IDN?", self._fpl_idn), 2, 3)
        grid.addWidget(QtWidgets.QLabel("<b>Raspberry Pi (stepper control)</b>"), 3, 0, 1, 5)
        grid.addWidget(QtWidgets.QLabel("IP:"), 4, 0)
        grid.addWidget(self.rpi_ip, 4, 1)
        grid.addWidget(QtWidgets.QLabel("Port:"), 4, 2)
        grid.addWidget(self.rpi_port, 4, 3)
        grid.addWidget(btn("Connect", self._rpi_connect), 5, 0)
        grid.addWidget(btn("Disconnect", self._rpi_disconnect), 5, 1)
        grid.addWidget(btn("Send PING / VER", self._rpi_ping), 5, 3)
        sim = btn("Use simulators (no hardware)", self._sim)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(grid)
        lay.addWidget(sim)
        lay.addWidget(self.log, 1)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        close.rejected.connect(self.accept)
        close.clicked.connect(self.accept)
        lay.addWidget(close)

    def _store(self):
        s = self.win.settings
        s.fpl_ip, s.fpl_port = self.fpl_ip.text().strip(), self.fpl_port.value()
        s.rpi_ip, s.rpi_port = self.rpi_ip.text().strip(), self.rpi_port.value()

    def _run(self, text, fn, after=None):
        self.log.appendPlainText(text)
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        th = CallThread(fn, self)

        def done(err, res):
            QtWidgets.QApplication.restoreOverrideCursor()
            self.log.appendPlainText(("ERROR: " + err) if err else (f"→ {res}" if res else "OK"))
            if after and not err:
                after(res)
            self.changed.emit()
        th.done.connect(done)
        th.finished.connect(th.deleteLater)
        self._keep = th
        th.start()

    def _fpl_connect(self):
        self._store()
        self._run(f"Connecting to FPL {self.fpl_ip.text()}:{self.fpl_port.value()} …",
                  lambda: self.win.fpl.connect(self.fpl_ip.text().strip(), self.fpl_port.value()))

    def _fpl_disconnect(self):
        self.win.fpl.close()
        self.log.appendPlainText("FPL disconnected")
        self.changed.emit()

    def _fpl_idn(self):
        self._run("*IDN?", lambda: self.win.fpl.query("*IDN?"))

    def _rpi_connect(self):
        self._store()
        self._run(f"Connecting to stepper board via {self.rpi_ip.text()}:{self.rpi_port.value()} …",
                  lambda: self.win.board.connect(self.rpi_ip.text().strip(), self.rpi_port.value()))

    def _rpi_disconnect(self):
        self.win.board.close()
        self.log.appendPlainText("Stepper board disconnected")
        self.changed.emit()

    def _rpi_ping(self):
        self._run("PING / VER", lambda: self.win.board.command("PING") + " | " + self.win.board.command("VER"))

    def _sim(self):
        self.log.appendPlainText("Starting simulated FPL and StepperBoard on localhost …")
        self.simulatorsRequested.emit()
        s = self.win.settings
        self.fpl_ip.setText(s.fpl_ip)
        self.fpl_port.setValue(s.fpl_port)
        self.rpi_ip.setText(s.rpi_ip)
        self.rpi_port.setValue(s.rpi_port)
        self._fpl_connect()
        QtCore.QTimer.singleShot(400, self._rpi_connect)


# ===================================================================== table
class TableDialog(QtWidgets.QDialog):
    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.setWindowTitle("Run table manually")
        s = win.settings
        self.angle = QtWidgets.QLabel("–")
        f = self.angle.font()
        f.setPointSize(26)
        f.setBold(True)
        self.angle.setFont(f)
        self.goto = dspin(-3600, 3600, 0, 2, "°", 1.0)
        self.speed = dspin(0.01, 360, s.speed_deg_s, 2, "°/s")
        self.accel = dspin(0.01, 100000, s.accel_deg_s2, 2, "°/s²")
        self.decel = dspin(0.01, 100000, s.decel_deg_s2, 2, "°/s²")
        self.vstart = dspin(0.01, 360, s.vstart_deg_s, 2, "°/s")
        self.vref = ispin(0, 3300, s.vref_mv, "mV")
        self.dirinv = QtWidgets.QCheckBox("Invert direction")
        self.dirinv.setChecked(bool(s.dir_invert))
        self.msg = QtWidgets.QLabel("")

        def btn(text, fn):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            return b

        form = QtWidgets.QFormLayout()
        form.addRow("Go to angle:", self.goto)
        form.addRow(btn("Go to selected angle", self._go))
        form.addRow(QtWidgets.QLabel(""))
        form.addRow("Rotational speed:", self.speed)
        form.addRow("Acceleration:", self.accel)
        form.addRow("Deceleration:", self.decel)
        form.addRow("Start speed:", self.vstart)
        form.addRow("Motor current (VREF):", self.vref)
        form.addRow("", self.dirinv)
        form.addRow(btn("Set rotational speed and motor parameters", self._set_params))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(btn("Reset angle counter (zero)", self._zero))
        row.addWidget(btn("Stop", self._stop))
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Table angle (degrees on table):"))
        lay.addWidget(self.angle)
        lay.addLayout(form)
        lay.addLayout(row)
        lay.addWidget(self.msg)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(200)
        self._tick()

    def _tick(self):
        b = self.win.board
        self.angle.setText(f"{b.angle_deg:.2f}°" if b.connected else "not connected")

    def _need(self) -> bool:
        if not self.win.board.connected:
            self.msg.setText("Connect to the stepper board first (Test → Connect to instrument).")
            return False
        return True

    def _async(self, fn, ok_text):
        th = CallThread(fn, self)
        th.done.connect(lambda err, _r: self.msg.setText(("Error: " + err) if err else ok_text))
        th.finished.connect(th.deleteLater)
        self._keep = th
        th.start()

    def _go(self):
        if self._need():
            self.msg.setText("Moving …")
            self._async(lambda: self.win.board.move_to_deg(self.goto.value()), "Done.")

    def _set_params(self):
        s = self.win.settings
        s.speed_deg_s, s.accel_deg_s2, s.decel_deg_s2 = self.speed.value(), self.accel.value(), self.decel.value()
        s.vstart_deg_s, s.vref_mv = self.vstart.value(), self.vref.value()
        s.dir_invert = 1 if self.dirinv.isChecked() else 0
        if self._need():
            self._async(self.win.board.apply_parameters, "Parameters set.")
        else:
            self.msg.setText("Stored in the settings; sent to the board when it is connected.")

    def _zero(self):
        if self._need():
            if QtWidgets.QMessageBox.question(self, "Reset angle counter",
                                              "Declare the current table position to be 0°?") \
                    == QtWidgets.QMessageBox.Yes:
                self._async(self.win.board.zero, "Angle counter reset to 0°.")

    def _stop(self):
        if self.win.board.connected:
            self.win.board.abort()
            self.msg.setText("Stop sent.")
