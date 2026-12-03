"""Editor for a list of transducers that are active at the same time (factors are summed)."""
from __future__ import annotations

import copy
import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from ..core.settings import Transducer, import_transducer_csv
from .plotview import make_plot_widget
from .workers import CallThread

COLS = ["On", "Name", "Source", "From (MHz)", "To (MHz)", "Data"]
HELP = ("Several transducers can be active at once and their factors are added, e.g. an antenna, a cable "
        "and a preamplifier. Give a file transducer a frequency range to use different antennas in "
        "different bands (empty = whole range). CSV columns: frequency, factor in dB. The factors are "
        "added to the analyser reading (dBµV) to give dBµV/m. A transducer stored in the FPL "
        "(at most one) is applied by the instrument itself; the software adds the others on top.")


class TransducerEditor(QtWidgets.QWidget):
    changed = QtCore.Signal()

    def __init__(self, fpl=None, range_fn=None, parent=None):
        super().__init__(parent)
        self.fpl = fpl
        self.range_fn = range_fn or (lambda: (30e6, 1e9))
        self._items: list[Transducer] = []
        self._busy = False

        self.table = QtWidgets.QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        h.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self._item_changed)
        self.table.setMinimumHeight(120)

        def btn(text, fn):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            return b

        row = QtWidgets.QHBoxLayout()
        for text, fn in (("Add from CSV…", self.add_file), ("Add FPL transducer", self.add_instrument),
                         ("Choose FPL name…", self.choose_name), ("Replace data…", self.replace_data),
                         ("Remove", self.remove)):
            row.addWidget(btn(text, fn))
        row.addStretch(1)
        self.msg = QtWidgets.QLabel("")
        help_ = QtWidgets.QLabel(HELP)
        help_.setWordWrap(True)

        self.plot = make_plot_widget()
        self.plot.setLabel("left", "Factor (dB)")
        self.plot.setMinimumHeight(170)
        self.plot.setMaximumHeight(220)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.table)
        lay.addLayout(row)
        lay.addWidget(self.msg)
        lay.addWidget(QtWidgets.QLabel("Total factor added by the software (thick line) and each transducer:"))
        lay.addWidget(self.plot)
        lay.addWidget(help_)

    # ---------------- model ----------------
    def set_transducers(self, items: list[Transducer]) -> None:
        self._items = copy.deepcopy(items)
        self._render()

    def transducers(self) -> list[Transducer]:
        return copy.deepcopy(self._items)

    def refresh_plot(self) -> None:
        self._plot()

    # ---------------- view ----------------
    def _render(self) -> None:
        self._busy = True
        self.table.setRowCount(len(self._items))
        for r, t in enumerate(self._items):
            on = QtWidgets.QTableWidgetItem()
            on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            on.setCheckState(Qt.Checked if t.enabled else Qt.Unchecked)
            self.table.setItem(r, 0, on)
            name = QtWidgets.QTableWidgetItem(t.name)
            self.table.setItem(r, 1, name)
            fixed = Qt.ItemIsEnabled | Qt.ItemIsSelectable
            self.table.setItem(r, 2, self._ro("FPL" if t.source == "instrument" else "File", fixed))
            if t.source == "file":
                self.table.setItem(r, 3, QtWidgets.QTableWidgetItem(f"{t.f_start_hz / 1e6:g}" if t.f_start_hz else ""))
                self.table.setItem(r, 4, QtWidgets.QTableWidgetItem(f"{t.f_stop_hz / 1e6:g}" if t.f_stop_hz else ""))
                data = (f"{len(t.points)} points, {t.points[0][0] / 1e6:g}–{t.points[-1][0] / 1e6:g} MHz"
                        if t.points else "no data")
            else:
                self.table.setItem(r, 3, self._ro("–", fixed))
                self.table.setItem(r, 4, self._ro("–", fixed))
                data = ("applied by the FPL" + ("" if t.name else " (keeps the active one)"))
            self.table.setItem(r, 5, self._ro(data, fixed))
        self._busy = False
        self._plot()

    @staticmethod
    def _ro(text, flags):
        it = QtWidgets.QTableWidgetItem(text)
        it.setFlags(flags)
        return it

    def _plot(self) -> None:
        pi = self.plot.getPlotItem()
        pi.clear()
        lo, hi = self.range_fn()
        f = np.logspace(math.log10(lo), math.log10(hi), 300)
        total = np.zeros_like(f)
        for t in self._items:
            if t.enabled and t.source == "file" and t.points:
                y = t.factor(f)
                total += y
                pi.plot(f / 1e6, y, pen=pg.mkPen((140, 140, 200), width=1))
        pi.plot(f / 1e6, total, pen=pg.mkPen("k", width=2.5))
        pi.setXRange(math.log10(lo / 1e6), math.log10(hi / 1e6), padding=0.02)
        pi.enableAutoRange(axis="y")
        has_inst = any(t.enabled and t.source == "instrument" for t in self._items)
        self.msg.setText("A transducer stored in the FPL is applied by the instrument and is not drawn here."
                         if has_inst else "")

    def _selected(self) -> int | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    # ---------------- edits ----------------
    def _item_changed(self, item) -> None:
        if self._busy or item.row() >= len(self._items):
            return
        t, c = self._items[item.row()], item.column()
        if c == 0:
            t.enabled = item.checkState() == Qt.Checked
        elif c == 1:
            t.name = item.text().strip()
        elif c in (3, 4):
            txt = item.text().strip().replace(",", ".")
            try:
                v = float(txt) * 1e6 if txt not in ("", "-", "–") else 0.0
                if v < 0:
                    raise ValueError
            except ValueError:
                self.msg.setText("Enter a frequency in MHz (empty = unlimited).")
                self._render()
                return
            if c == 3:
                t.f_start_hz = v
            else:
                t.f_stop_hz = v
        self._plot()
        self.changed.emit()

    def _pick_csv(self, title: str):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, title, "", "CSV (*.csv *.txt)")
        if not path:
            return None
        try:
            pts = import_transducer_csv(path)
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, title, str(exc))
            return None
        if not pts:
            QtWidgets.QMessageBox.warning(self, title, "The file contains no data.")
            return None
        return path, pts

    def add_file(self) -> None:
        got = self._pick_csv("Add transducer")
        if got:
            path, pts = got
            name = path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            self._items.append(Transducer(name=name, source="file", points=pts))
            self._render()
            self.table.selectRow(len(self._items) - 1)
            self.changed.emit()

    def add_instrument(self) -> None:
        if any(t.source == "instrument" for t in self._items):
            self.msg.setText("Only one transducer stored in the FPL can be used. Edit or remove the existing one.")
            return
        self._items.append(Transducer(name="", source="instrument"))
        self._render()
        self.table.selectRow(len(self._items) - 1)
        self.msg.setText("Enter the name of the transducer in the FPL, or leave it empty to keep the active one.")
        self.changed.emit()

    def replace_data(self) -> None:
        i = self._selected()
        if i is None or self._items[i].source != "file":
            self.msg.setText("Select a file transducer first.")
            return
        got = self._pick_csv("Replace transducer data")
        if got:
            self._items[i].points = got[1]
            self._render()
            self.table.selectRow(i)
            self.changed.emit()

    def remove(self) -> None:
        i = self._selected()
        if i is not None:
            del self._items[i]
            self._render()
            self.changed.emit()

    def choose_name(self) -> None:
        i = self._selected()
        if i is None or self._items[i].source != "instrument":
            self.msg.setText("Select an FPL transducer row first.")
            return
        if self.fpl is None or not self.fpl.connected:
            self.msg.setText("Connect to the FPL first (Test → Connect to instrument).")
            return
        self.msg.setText("Reading the list from the instrument …")
        th = CallThread(self.fpl.transducer_catalog, self)

        def done(err, names):
            if err:
                self.msg.setText("Could not read the list: " + err)
                return
            self.msg.setText(f"{len(names)} transducer(s) found in the instrument.")
            if i >= len(self._items):
                return
            name, ok = QtWidgets.QInputDialog.getItem(self, "Transducer in the FPL", "Name:", names,
                                                      max(0, names.index(self._items[i].name))
                                                      if self._items[i].name in names else 0, True)
            if ok:
                self._items[i].name = name.strip()
                self._render()
                self.changed.emit()
        th.done.connect(done)
        th.finished.connect(th.deleteLater)
        self._keep = th
        th.start()
