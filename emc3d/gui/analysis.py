"""Analyze views: angle slider, all-angle envelope, frequency x angle heat map, polar plot."""
from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from ..core.models import Measurement, ScanSet
from ..core.settings import interp_log
from .plotview import (COL_AVG, COL_PEAK, LogMHzAxis, Y_LABEL, limit_curves, make_plot_widget)

PAGES = ("Angle view", "Envelope", "Heat map (3D)", "Polar plot")


class AnalysisWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.m: Measurement | None = None
        self.y_range = (0.0, 80.0)

        self.set_combo = QtWidgets.QComboBox()
        self.set_combo.currentIndexChanged.connect(self._rebuild)
        self.page_combo = QtWidgets.QComboBox()
        self.page_combo.addItems(PAGES)
        self.page_combo.currentIndexChanged.connect(self._page_changed)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("View:"))
        top.addWidget(self.page_combo)
        top.addSpacing(12)
        top.addWidget(QtWidgets.QLabel("Antenna position:"))
        top.addWidget(self.set_combo)
        top.addStretch(1)

        # ---- slider (angle view) ----
        self.slider = QtWidgets.QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self._update_angle)
        self.angle_label = QtWidgets.QLabel("Angle: –")
        self.angle_label.setMinimumWidth(110)
        self.slider_row = QtWidgets.QWidget()
        sl = QtWidgets.QHBoxLayout(self.slider_row)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.angle_label)
        sl.addWidget(self.slider, 1)

        # ---- polar frequency ----
        self.freq_spin = QtWidgets.QDoubleSpinBox()
        self.freq_spin.setDecimals(3)
        self.freq_spin.setRange(0.001, 100000)
        self.freq_spin.setSuffix(" MHz")
        self.freq_spin.setValue(100.0)
        self.freq_spin.valueChanged.connect(self._draw_polar)
        self.freq_row = QtWidgets.QWidget()
        fl = QtWidgets.QHBoxLayout(self.freq_row)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(QtWidgets.QLabel("Frequency:"))
        fl.addWidget(self.freq_spin)
        fl.addWidget(QtWidgets.QLabel("(snaps to the nearest sweep point)"))
        fl.addStretch(1)

        # ---- trace plot (angle view & envelope) ----
        self.trace_pw = make_plot_widget()
        self.trace_pi = self.trace_pw.getPlotItem()
        # ---- heat map ----
        self.heat_pw = pg.PlotWidget(axisItems={"bottom": LogMHzAxis(orientation="bottom")})
        self.heat_pw.setLabel("bottom", "Frequency (MHz)")
        self.heat_pw.setLabel("left", "Table angle (°)")
        self.heat_img = pg.ImageItem()
        self.heat_pw.addItem(self.heat_img)
        self.heat_bar = pg.ColorBarItem(values=(0, 80), colorMap=pg.colormap.get("viridis"),
                                        interactive=False, label=Y_LABEL)
        self.heat_bar.setImageItem(self.heat_img, insert_in=self.heat_pw.getPlotItem())
        # ---- polar ----
        self.polar_pw = pg.PlotWidget()
        self.polar_pw.setAspectLocked(True)
        self.polar_pw.hideAxis("bottom")
        self.polar_pw.hideAxis("left")
        self.polar_title = QtWidgets.QLabel("")
        self.polar_title.setAlignment(Qt.AlignCenter)

        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self.trace_pw)       # 0 angle view / 1 envelope (shared)
        self.stack.addWidget(self.heat_pw)        # 2
        polar = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(polar)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(self.polar_pw, 1)
        pl.addWidget(self.polar_title)
        self.stack.addWidget(polar)               # 3

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(top)
        lay.addWidget(self.stack, 1)
        lay.addWidget(self.slider_row)
        lay.addWidget(self.freq_row)
        self._page_changed()

    # ---------------- public ----------------
    def show_page(self, index: int) -> None:
        self.page_combo.setCurrentIndex(index)

    def set_measurement(self, m: Measurement | None) -> None:
        self.m = m
        self.set_combo.blockSignals(True)
        self.set_combo.clear()
        for s in (m.sets if m else []):
            self.set_combo.addItem(s.label)
        self.set_combo.blockSignals(False)
        self._rebuild()

    def set_y_range(self, lo: float, hi: float) -> None:
        self.y_range = (lo, hi)
        self._rebuild()

    # ---------------- internals ----------------
    def _set(self) -> ScanSet | None:
        if not self.m or not self.m.sets:
            return None
        i = max(0, self.set_combo.currentIndex())
        return self.m.sets[i] if i < len(self.m.sets) else None

    def _page_changed(self) -> None:
        p = self.page_combo.currentIndex()
        self.stack.setCurrentIndex({0: 0, 1: 0, 2: 1, 3: 2}[p])
        self.slider_row.setVisible(p == 0)
        self.freq_row.setVisible(p == 3)
        self._rebuild()

    def _rebuild(self) -> None:
        s = self._set()
        n = len(s.angles) if s else 0
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(0, n - 1))
        self.slider.setEnabled(n > 1)
        self.slider.blockSignals(False)
        p = self.page_combo.currentIndex()
        if p in (0, 1):
            self._draw_traces()
        elif p == 2:
            self._draw_heat()
        else:
            self._draw_polar()

    def _draw_traces(self) -> None:
        pi = self.trace_pi
        pi.clear()
        s = self._set()
        pi.setYRange(*self.y_range, padding=0)
        if s is None or not s.peak:
            self.angle_label.setText("Angle: –")
            return
        lo, hi = s.freq_hz[0] / 1e6, s.freq_hz[-1] / 1e6
        pi.setXRange(math.log10(lo), math.log10(hi), padding=0.02)
        f = s.freq_hz / 1e6
        env = s.envelope()
        limit_curves(self.m.settings, pi)
        if self.page_combo.currentIndex() == 1:
            pi.plot(f, env[1], pen=pg.mkPen(COL_AVG, width=1.5), name="Average envelope")
            pi.plot(f, env[0], pen=pg.mkPen(COL_PEAK, width=1.5), name="Peak envelope")
            self.angle_label.setText("")
        else:
            pi.plot(f, env[0], pen=pg.mkPen((150, 150, 150), width=1), name="Peak envelope (all angles)")
            self._angle_curves = (pi.plot(f, s.peak[0], pen=pg.mkPen(COL_PEAK, width=1.5), name="Peak"),
                                  pi.plot(f, s.avg[0], pen=pg.mkPen(COL_AVG, width=1.5), name="Average"))
            for c in self._angle_curves:
                c.setDownsampling(auto=True, method="peak")
                c.setClipToView(True)
            self._update_angle()

    def _update_angle(self) -> None:
        s = self._set()
        if s is None or not s.peak or self.page_combo.currentIndex() != 0:
            return
        i = min(self.slider.value(), len(s.peak) - 1)
        self._angle_curves[0].setData(s.freq_hz / 1e6, s.peak[i])
        self._angle_curves[1].setData(s.freq_hz / 1e6, s.avg[i])
        self.angle_label.setText(f"Angle: {s.angles[i]:g}°")

    def _draw_heat(self) -> None:
        s = self._set()
        if s is None or len(s.peak) < 1:
            self.heat_img.clear()
            return
        f = s.freq_hz
        n_cols = 1200
        grid = np.logspace(math.log10(f[0]), math.log10(f[-1]), n_cols + 1)
        edges = np.unique(np.clip(np.searchsorted(f, grid), 0, len(f) - 1))
        mat = s.peak_matrix()                                       # angles x freq
        cols = np.maximum.reduceat(mat, edges[:-1] if len(edges) > 1 else [0], axis=1)
        order = np.argsort(s.angles)
        cols = cols[order]
        angles = np.array(s.angles)[order]
        x0, x1 = math.log10(f[0] / 1e6), math.log10(f[-1] / 1e6)
        step = (angles[1] - angles[0]) if len(angles) > 1 else 1.0
        self.heat_img.setImage(cols.T, autoLevels=False, levels=self.y_range)
        self.heat_img.setColorMap(pg.colormap.get("viridis"))
        self.heat_img.setRect(QtCore.QRectF(x0, angles[0] - step / 2, x1 - x0, angles[-1] - angles[0] + step))
        self.heat_bar.setLevels(self.y_range)
        self.heat_pw.setXRange(x0, x1, padding=0)
        self.heat_pw.setYRange(angles[0] - step / 2, angles[-1] + step / 2, padding=0)

    def _draw_polar(self) -> None:
        pw = self.polar_pw
        pw.clear()
        s = self._set()
        if s is None or not s.peak:
            self.polar_title.setText("No data")
            return
        lo, hi = self.y_range
        fi = int(np.argmin(np.abs(s.freq_hz - self.freq_spin.value() * 1e6)))
        f = s.freq_hz[fi]
        order = np.argsort(s.angles)
        th = np.radians(np.array(s.angles)[order])
        for ring in np.arange(lo + 10, hi + 0.1, 10):
            r = ring - lo
            t = np.linspace(0, 2 * np.pi, 181)
            pw.plot(r * np.sin(t), r * np.cos(t), pen=pg.mkPen((190, 190, 190), width=1))
            lab = pg.TextItem(f"{ring:g}", color=(120, 120, 120), anchor=(0, 1))
            pw.addItem(lab)
            lab.setPos(2, r)
        for a in range(0, 360, 30):
            pw.plot([0, (hi - lo) * math.sin(math.radians(a))], [0, (hi - lo) * math.cos(math.radians(a))],
                    pen=pg.mkPen((220, 220, 220), width=1))
            t = pg.TextItem(f"{a}°", color=(90, 90, 90), anchor=(0.5, 0.5))
            pw.addItem(t)
            t.setPos((hi - lo + 6) * math.sin(math.radians(a)), (hi - lo + 6) * math.cos(math.radians(a)))

        def curve(vals, color, name):
            v = np.array([row[fi] for row in vals])[order]
            r = np.clip(v - lo, 0, None)
            r = np.append(r, r[0])
            tt = np.append(th, th[0])
            pw.plot(r * np.sin(tt), r * np.cos(tt), pen=pg.mkPen(color, width=2), name=name)

        curve(s.peak, COL_PEAK, "Peak")
        curve(s.avg, COL_AVG, "Average")
        if self.m and self.m.settings.limit:
            lim = float(interp_log(f, self.m.settings.limit, col=1)) - lo
            t = np.linspace(0, 2 * np.pi, 181)
            pw.plot(lim * np.sin(t), lim * np.cos(t), pen=pg.mkPen("k", width=2, style=Qt.DashLine))
        self.polar_title.setText(f"{s.label} at {f / 1e6:.3f} MHz — radius: {lo:g} to {hi:g} dBµV/m"
                                 + (", dashed ring: QP limit" if self.m and self.m.settings.limit else ""))
        pw.setRange(xRange=(-(hi - lo) - 10, (hi - lo) + 10), yRange=(-(hi - lo) - 10, (hi - lo) + 10))
