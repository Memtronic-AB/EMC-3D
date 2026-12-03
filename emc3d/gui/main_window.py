"""Main window: menus, result tabs, status bar and the measurement jobs."""
from __future__ import annotations

import copy
import math
import os

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import __version__, export
from ..core.models import Measurement
from ..core.settings import Settings
from ..engine import FinalMeasurement, PreScan
from ..instruments.fpl import FPL
from ..instruments.stepper import StepperBoard
from ..sim import SimulatedLab
from .analysis import PAGES, AnalysisWidget
from .dialogs import ConnectDialog, SettingsDialog, TableDialog
from .plotview import ScanPlot
from .workers import CallThread, JobThread

MEAS_FILTER = "EMC-3D measurement (*.emc3d)"
SET_FILTER = "EMC-3D settings (*.json)"
MAX_RECENT = 8


class MarkerTable(QtWidgets.QTableWidget):
    deleteRequested = QtCore.Signal(int)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.currentRow() >= 0:
            self.deleteRequested.emit(self.currentRow())
            return
        super().keyPressEvent(ev)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("EMC-3D")
        self.resize(1250, 780)
        self.qs = QtCore.QSettings("Megger", "EMC-3D")
        self.settings = Settings()
        self.fpl = FPL()
        self.board = StepperBoard(self.settings)
        self.measurement: Measurement | None = None
        self.dirty = False
        self.job: JobThread | None = None
        self.lab: SimulatedLab | None = None
        self._sync = False

        self._build_ui()
        self._build_menus()
        self._build_statusbar()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._update_status)
        self.timer.start(250)
        self._load_last_settings()
        self._set_measurement(None)
        self._update_status()

    # ================================================================ UI
    def _build_ui(self):
        self.tabs = QtWidgets.QTabWidget()
        self.plot = ScanPlot()
        self.plot.markersChanged.connect(self._markers_changed)
        self.plot.selectionChanged.connect(self._plot_selected)
        self.table = MarkerTable(0, 0)
        self.table.deleteRequested.connect(self.delete_marker_row)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._table_selected)
        self.analysis = AnalysisWidget()
        self.tabs.addTab(self.plot, "Scan")
        page = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(page)
        pl.setContentsMargins(4, 4, 4, 4)
        bar = QtWidgets.QHBoxLayout()
        self.del_row_btn = QtWidgets.QPushButton("Delete selected marker")
        self.del_row_btn.clicked.connect(lambda: self.delete_marker_row(self.table.currentRow()))
        bar.addWidget(self.del_row_btn)
        bar.addWidget(QtWidgets.QLabel("Select a row, then click the button, press Delete or right-click."))
        bar.addStretch(1)
        pl.addLayout(bar)
        pl.addWidget(self.table, 1)
        self.tabs.addTab(page, "Markers")
        self.tabs.addTab(self.analysis, "Analysis")
        self.setCentralWidget(self.tabs)
        self.tabs.currentChanged.connect(
            lambda i: self.analysis.refresh_markers() if self.tabs.widget(i) is self.analysis else None)

    def _act(self, menu, text, slot, shortcut=None):
        a = QtGui.QAction(text, self)
        if shortcut:
            a.setShortcut(shortcut)
        a.triggered.connect(lambda _=False: slot())
        menu.addAction(a)
        return a

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        self._act(m, "Load measurement…", self.load_measurement, "Ctrl+O")
        self._act(m, "Save measurement…", self.save_measurement, "Ctrl+S")
        m.addSeparator()
        self._act(m, "Export marker table (CSV)…", self.export_markers)
        self._act(m, "Export traces (CSV)…", self.export_traces)
        self._act(m, "Export plot (PNG)…", self.export_png)
        self._act(m, "Export report (PDF)…", self.export_pdf)
        m.addSeparator()
        self._act(m, "Quit", self.close, "Ctrl+Q")

        m = mb.addMenu("&Settings")
        self._act(m, "Load setting…", self.load_settings_dialog)
        self.recent_menu = m.addMenu("Recent settings")
        self._act(m, "Edit settings…", self.edit_settings)
        self._rebuild_recent()

        m = mb.addMenu("&Test")
        self.test_actions = [
            self._act(m, "Connect to instrument…", self.connect_instruments),
            self._act(m, "Run pre-scan", self.run_prescan, "F5"),
            self._act(m, "Run final measurement", self.run_final, "F6"),
            self._act(m, "Run table manually…", self.run_table),
        ]
        m.addSeparator()
        self.abort_action = self._act(m, "Abort", self.abort_job, "Esc")
        self.abort_action.setEnabled(False)

        m = mb.addMenu("&Analyze")
        for i, name in enumerate(PAGES):
            self._act(m, name, lambda i=i: self.show_analysis(i))

        m = mb.addMenu("&About")
        self._act(m, "About EMC-3D", self.about)

    def _build_statusbar(self):
        sb = self.statusBar()
        self.lbl_fpl = QtWidgets.QLabel()
        self.lbl_board = QtWidgets.QLabel()
        self.lbl_angle = QtWidgets.QLabel()
        for lb in (self.lbl_fpl, self.lbl_board, self.lbl_angle):
            lb.setMinimumWidth(170)
            lb.setFrameStyle(QtWidgets.QFrame.StyledPanel | QtWidgets.QFrame.Sunken)
            sb.addPermanentWidget(lb)
        self.abort_btn = QtWidgets.QPushButton("Abort")
        self.abort_btn.setEnabled(False)
        self.abort_btn.clicked.connect(self.abort_job)
        sb.addPermanentWidget(self.abort_btn)

    def _update_status(self):
        def dot(ok, text):
            return f"<span style='color:{'#2e9e44' if ok else '#c0392b'}'>●</span> {text}"
        self.lbl_fpl.setText(dot(self.fpl.connected, "FPL connected" if self.fpl.connected else "FPL not connected"))
        b = self.board.connected
        self.lbl_board.setText(dot(b, "Table connected" if b else "Table not connected"))
        self.lbl_angle.setText(f"Angle: {self.board.angle_deg:.2f}°" if b else "Angle: –")

    # ================================================================ helpers
    def info(self, text):
        QtWidgets.QMessageBox.information(self, "EMC-3D", text)

    def warn(self, text):
        QtWidgets.QMessageBox.warning(self, "EMC-3D", text)

    def _set_measurement(self, m: Measurement | None, dirty: bool = False):
        self.measurement = m
        self.dirty = dirty
        self.plot.set_settings(self.settings)
        self.plot.set_measurement(m)
        self.analysis.set_y_range(self.settings.y_min, self.settings.y_max)
        self.analysis.set_measurement(m)
        self._refresh_table()
        self._update_title()

    def _update_title(self):
        self.setWindowTitle("EMC-3D" + (" *" if self.dirty else ""))

    def _confirm_discard(self) -> bool:
        if self.dirty and self.measurement is not None:
            r = QtWidgets.QMessageBox.question(
                self, "Unsaved measurement", "The current measurement has not been saved. Discard it?")
            return r == QtWidgets.QMessageBox.Yes
        return True

    # ================================================================ markers table
    def _refresh_table(self):
        self._sync = True
        rows = export.marker_rows(self.measurement) if self.measurement else []
        hdr = ["No", "Frequency (MHz)", "Peak (dBµV/m)", "Quasi-peak (dBµV/m)", "Rotation (°)",
               "Polarisation", "Height (m)", "QP limit (dBµV/m)", "Margin (dB)"]
        self.table.setColumnCount(len(hdr))
        self.table.setHorizontalHeaderLabels(hdr)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                txt = "" if isinstance(v, float) and math.isnan(v) else (
                    f"{v:.3f}" if c == 1 else f"{v:.2f}" if isinstance(v, float) else str(v))
                it = QtWidgets.QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 8 and txt:
                    it.setForeground(QtGui.QBrush(QtGui.QColor("#2e7d32" if row[8] >= 0 else "#c62828")))
                self.table.setItem(r, c, it)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        if self.plot.selected is not None and self.plot.selected < len(rows):
            self.table.selectRow(self.plot.selected)
        self._sync = False

    def _table_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        menu = QtWidgets.QMenu(self)
        menu.addAction(f"Delete marker {row + 1}", lambda: self.delete_marker_row(row))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def delete_marker_row(self, row: int):
        """Delete a marker chosen in the table; the plot is updated through ScanPlot."""
        if self.job:
            self.statusBar().showMessage("Markers cannot be changed while a measurement is running.", 5000)
            return
        self.plot.delete_marker(row)

    def _markers_changed(self):
        self.dirty = True
        self._update_title()
        self._refresh_table()

    def _plot_selected(self, idx):
        if self._sync:
            return
        self._sync = True
        if idx is None:
            self.table.clearSelection()
        else:
            self.table.selectRow(idx)
        self._sync = False

    def _table_selected(self):
        if self._sync:
            return
        rows = self.table.selectionModel().selectedRows()
        self.plot.select(rows[0].row() if rows else None)

    # ================================================================ files
    def _dir(self, key="dir"):
        return self.qs.value(key, "") or ""

    def _pick_open(self, title, flt):
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, title, self._dir(), flt)
        if p:
            self.qs.setValue("dir", os.path.dirname(p))
        return p

    def _pick_save(self, title, flt, name):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, title, os.path.join(self._dir(), name), flt)
        if p:
            self.qs.setValue("dir", os.path.dirname(p))
        return p

    def load_measurement(self):
        if not self._confirm_discard():
            return
        p = self._pick_open("Load measurement", MEAS_FILTER + ";;All files (*)")
        if not p:
            return
        try:
            m = Measurement.load(p)
        except Exception as exc:  # noqa: BLE001
            self.warn(f"Could not load measurement:\n{exc}")
            return
        self._set_measurement(m)
        self.statusBar().showMessage(f"Loaded {p}", 5000)

    def save_measurement(self):
        if not self.measurement:
            self.warn("There is no measurement to save.")
            return
        p = self._pick_save("Save measurement", MEAS_FILTER, "measurement.emc3d")
        if not p:
            return
        if not p.lower().endswith(".emc3d"):
            p += ".emc3d"
        try:
            self.measurement.save(p)
        except Exception as exc:  # noqa: BLE001
            self.warn(f"Could not save measurement:\n{exc}")
            return
        self.dirty = False
        self._update_title()
        self.statusBar().showMessage(f"Saved {p}", 5000)

    def _export(self, title, flt, name, fn):
        if not self.measurement:
            self.warn("There is no measurement to export.")
            return
        p = self._pick_save(title, flt, name)
        if p:
            try:
                fn(p)
                self.statusBar().showMessage(f"Exported {p}", 5000)
            except Exception as exc:  # noqa: BLE001
                self.warn(f"Export failed:\n{exc}")

    def export_markers(self):
        self._export("Export marker table", "CSV (*.csv)", "markers.csv",
                     lambda p: export.export_markers_csv(self.measurement, p))

    def export_traces(self):
        self._export("Export traces", "CSV (*.csv)", "traces.csv",
                     lambda p: export.export_traces_csv(self.measurement, p))

    def export_png(self):
        self.tabs.setCurrentWidget(self.plot)
        self._export("Export plot", "PNG (*.png)", "plot.png", lambda p: export.save_png(self.plot.pw, p))

    def export_pdf(self):
        self.tabs.setCurrentWidget(self.plot)
        self._export("Export report", "PDF (*.pdf)", "report.pdf",
                     lambda p: export.export_pdf(self.measurement, self.plot.pw, p))

    # ================================================================ settings
    def _load_last_settings(self):
        p = self.qs.value("last_settings", "")
        if p and os.path.exists(p):
            try:
                self.apply_settings(Settings.load(p))
            except Exception:  # noqa: BLE001 - fall back to defaults
                pass

    def _recent(self) -> list[str]:
        v = self.qs.value("recent", [])
        return [v] if isinstance(v, str) else list(v or [])

    def _remember(self, path: str):
        r = [p for p in self._recent() if p != path]
        r.insert(0, path)
        self.qs.setValue("recent", r[:MAX_RECENT])
        self.qs.setValue("last_settings", path)
        self._rebuild_recent()

    def _rebuild_recent(self):
        self.recent_menu.clear()
        rec = [p for p in self._recent() if os.path.exists(p)]
        for p in rec:
            a = self.recent_menu.addAction(p)
            a.triggered.connect(lambda _=False, p=p: self.load_settings(p))
        self.recent_menu.setEnabled(bool(rec))

    def apply_settings(self, s: Settings):
        self.settings = s
        self.board.settings = s
        if self.measurement:
            # The limit line is an evaluation choice, so it follows the current settings;
            # transducer and bands stay as measured.
            self.measurement.settings.limit = copy.deepcopy(s.limit)
            self.measurement.settings.limit_name = s.limit_name
            self.measurement.settings.y_min, self.measurement.settings.y_max = s.y_min, s.y_max
        self.plot.set_settings(s)
        self.plot.refresh()
        self.analysis.set_y_range(s.y_min, s.y_max)
        self._refresh_table()
        if self.board.connected and not self.job:
            th = CallThread(self.board.apply_parameters, self)
            th.done.connect(lambda err, _r: err and self.warn(f"Could not update the motor parameters: {err}"))
            th.finished.connect(th.deleteLater)
            self._param_thread = th
            th.start()

    def load_settings_dialog(self):
        p = self._pick_open("Load settings", SET_FILTER + ";;All files (*)")
        if p:
            self.load_settings(p)

    def load_settings(self, p: str):
        try:
            s = Settings.load(p)
        except Exception as exc:  # noqa: BLE001
            self.warn(f"Could not load settings:\n{exc}")
            return
        self.apply_settings(s)
        self._remember(p)
        self.statusBar().showMessage(f"Settings loaded from {p}", 5000)

    def _save_settings_to_file(self, s: Settings):
        p = self._pick_save("Save settings", SET_FILTER, "settings.json")
        if p:
            if not p.lower().endswith(".json"):
                p += ".json"
            s.save(p)
            self._remember(p)
            self.statusBar().showMessage(f"Settings saved to {p}", 5000)

    def edit_settings(self):
        dlg = SettingsDialog(self.settings, self, self.fpl)
        dlg.saveRequested.connect(self._save_settings_to_file)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self.apply_settings(dlg.result_settings)

    # ================================================================ instruments / table
    def connect_instruments(self):
        dlg = ConnectDialog(self, self)
        dlg.changed.connect(self._update_status)
        dlg.simulatorsRequested.connect(self.start_simulators)
        dlg.exec()
        self._update_status()

    def start_simulators(self):
        if self.lab is None:
            self.lab = SimulatedLab(self.settings)
        s = self.settings
        s.fpl_ip, s.fpl_port = self.lab.host, self.lab.fpl_port
        s.rpi_ip, s.rpi_port = self.lab.host, self.lab.board_port

    def run_table(self):
        TableDialog(self, self).show()
        # kept alive by Qt parent; non-modal so the status bar angle keeps updating

    def show_analysis(self, i: int):
        self.tabs.setCurrentWidget(self.analysis)
        self.analysis.show_page(i)

    # ================================================================ jobs
    def _ready(self) -> bool:
        if not (self.fpl.connected and self.board.connected):
            self.warn("Connect to the FPL and the stepper board first (Test → Connect to instrument).")
            return False
        return True

    def _start(self, job):
        self.job = JobThread(job, self)
        j = self.job
        j.progress.connect(lambda t: self.statusBar().showMessage(t))
        j.trace.connect(self._on_trace)
        j.marker.connect(lambda _m: (self.plot.refresh(), self._refresh_table()))
        j.ask.connect(self._on_ask)
        j.finished_job.connect(self._job_finished)
        for a in self.test_actions:
            a.setEnabled(False)
        self.plot.locked = True
        self.abort_action.setEnabled(True)
        self.abort_btn.setEnabled(True)
        j.start()

    def _on_trace(self, a):
        aset, angle, freq, peak, avg = a
        if self.plot.view_combo.count() != len(self.measurement.sets) + 1:
            self.plot.sets_changed()
        self.plot.show_latest((freq, peak, avg))
        self.plot.refresh()
        self.dirty = True

    def _on_ask(self, message: str):
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Operator action required")
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setText(message)
        ok = box.addButton("OK, continue", QtWidgets.QMessageBox.AcceptRole)
        box.addButton("Abort", QtWidgets.QMessageBox.RejectRole)
        box.exec()
        self.job.answer(box.clickedButton() is ok)

    def _job_finished(self, err, aborted):
        for a in self.test_actions:
            a.setEnabled(True)
        self.plot.locked = False
        self.abort_action.setEnabled(False)
        self.abort_btn.setEnabled(False)
        self.job.deleteLater()
        self.job = None
        self.plot.show_latest(None)
        self.plot.sets_changed()
        self.plot.refresh()
        self.analysis.set_measurement(self.measurement)
        self._refresh_table()
        self._update_title()
        if err:
            self.warn(f"The measurement stopped because of an error:\n\n{err}")
            self.statusBar().showMessage("Measurement failed.", 10000)
        elif aborted:
            self.statusBar().showMessage("Measurement aborted. Data collected so far is kept.", 10000)

    def abort_job(self):
        if self.job:
            self.job.abort_event.set()
            self.board.abort()
            self.statusBar().showMessage("Aborting …")

    def run_prescan(self):
        if not self._ready():
            return
        errs = self.settings.validate()
        if errs:
            self.warn("Settings problem:\n" + "\n".join(errs))
            return
        if not self._confirm_discard():
            return
        s = copy.deepcopy(self.settings)
        m = Measurement(s)
        self._set_measurement(m, dirty=True)
        self.tabs.setCurrentWidget(self.plot)
        self._start(lambda cb, ev: PreScan(s, self.fpl, self.board, cb, ev).run(m))

    def run_final(self):
        m = self.measurement
        if not m or not m.markers:
            self.warn("Place markers on the scan first.")
            return
        if not self._ready():
            return
        selected = None
        sel = self.plot.selected
        if sel is not None and sel < len(m.markers) and len(m.markers) > 1:
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("Run final measurement")
            box.setText("Measure all markers, or only the selected one?")
            b_all = box.addButton("All markers", QtWidgets.QMessageBox.AcceptRole)
            b_sel = box.addButton("Selected only", QtWidgets.QMessageBox.AcceptRole)
            box.addButton(QtWidgets.QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is b_sel:
                selected = [m.markers[sel]]
            elif box.clickedButton() is not b_all:
                return
        # QP settings come from the current settings; transducer and bands stay as measured.
        s = copy.deepcopy(self.settings)
        s.transducers = copy.deepcopy(m.settings.transducers)
        s.bands = copy.deepcopy(m.settings.bands)
        s.limit, s.limit_name = copy.deepcopy(m.settings.limit), m.settings.limit_name
        self.board.settings = s
        self.tabs.setCurrentWidget(self.plot)
        self.dirty = True
        self._start(lambda cb, ev: FinalMeasurement(s, self.fpl, self.board, cb, ev).run(m, selected))

    # ================================================================ misc
    def about(self):
        QtWidgets.QMessageBox.about(
            self, "About EMC-3D",
            f"<b>EMC-3D</b> {__version__}<br>Radiated EMI measurement with a Rohde &amp; Schwarz FPL1003 "
            "and a stepper-driven turntable.<br><br>"
            "Peak and average pre-scan with step-and-sweep, manual markers, then quasi-peak final "
            "measurement at the worst-case table angle.<br><br>"
            "Parts of this software were drafted with the assistance of an AI tool (Claude).")

    def closeEvent(self, ev):
        if self.job:
            self.warn("A measurement is running. Abort it before closing.")
            ev.ignore()
            return
        if not self._confirm_discard():
            ev.ignore()
            return
        self.timer.stop()
        self.board.close()
        self.fpl.close()
        if self.lab:
            self.lab.close()
        ev.accept()
