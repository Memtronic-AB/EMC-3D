"""Analyze views: angle slider, all-angle envelope, frequency x angle heat map, polar plot."""
from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, Signal

from ..core.models import Measurement, ScanSet
from ..core.settings import interp_log
from .plotview import (COL_AVG, COL_PEAK, ConstrainedViewBox, LogMHzAxis, Y_LABEL, limit_curves,
                       make_plot_widget)

PAGES = ("Angle view", "Envelope", "Heat map (3D)", "Polar plot")
POLAR_R = 100.0   # outer radius of the polar plot in plot units
SLIDER_STEPS = 4000   # resolution of the (logarithmic) polar frequency slider


class PolarViewBox(pg.ViewBox):
    """Fixed view; the mouse wheel zooms the radial scale (dB per ring) instead of the picture."""
    wheelZoomed = Signal(float, float, float)   # wheel delta, view x, view y

    def __init__(self):
        super().__init__()
        self.setMouseEnabled(False, False)
        self.setMenuEnabled(False)

    def wheelEvent(self, ev, axis=None):
        p = self.mapSceneToView(ev.scenePos())
        self.wheelZoomed.emit(float(ev.delta()), p.x(), p.y())
        ev.accept()

    def mouseDragEvent(self, ev, axis=None):
        ev.ignore()


def _nice_step(span: float, rings: int = 6) -> float:
    raw = span / rings
    for c in (0.5, 1, 2, 5, 10, 20, 50, 100):
        if c >= raw:
            return c
    return 100.0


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

        # ---- polar controls: frequency and radial scale ----
        self.polar_range: tuple[float, float] | None = None   # None = vertical scale from the settings
        self.freq_spin = QtWidgets.QDoubleSpinBox()
        self.freq_spin.setDecimals(3)
        self.freq_spin.setRange(0.001, 100000)
        self.freq_spin.setSuffix(" MHz")
        self.freq_spin.setValue(100.0)
        self.freq_spin.valueChanged.connect(self._freq_spin_changed)
        self.freq_slider = QtWidgets.QSlider(Qt.Horizontal)
        self.freq_slider.setRange(0, SLIDER_STEPS)
        self.freq_slider.setPageStep(SLIDER_STEPS // 100)
        self.freq_slider.valueChanged.connect(self._freq_slider_moved)
        self.marker_combo = QtWidgets.QComboBox()
        self.marker_combo.setToolTip("Jump to the frequency (and antenna position) of a marker")
        self.marker_combo.activated.connect(self._marker_picked)
        self.r_min = QtWidgets.QDoubleSpinBox()
        self.r_max = QtWidgets.QDoubleSpinBox()
        for sp in (self.r_min, self.r_max):
            sp.setDecimals(1)
            sp.setRange(-100, 300)
            sp.setSuffix(" dBµV/m")
            sp.setSingleStep(1.0)
            sp.editingFinished.connect(self._radial_edited)
        fit_btn = QtWidgets.QPushButton("Fit to data")
        fit_btn.clicked.connect(self.polar_fit)
        reset_btn = QtWidgets.QPushButton("Reset scale")
        reset_btn.clicked.connect(self.polar_reset)
        self.freq_row = QtWidgets.QWidget()
        fv = QtWidgets.QVBoxLayout(self.freq_row)
        fv.setContentsMargins(0, 0, 0, 0)
        r1 = QtWidgets.QHBoxLayout()
        r1.addWidget(QtWidgets.QLabel("Frequency:"))
        r1.addWidget(self.freq_spin)
        r1.addWidget(self.freq_slider, 1)
        r1.addWidget(self.marker_combo)
        r2 = QtWidgets.QHBoxLayout()
        r2.addWidget(QtWidgets.QLabel("Radial scale, centre:"))
        r2.addWidget(self.r_min)
        r2.addWidget(QtWidgets.QLabel("edge:"))
        r2.addWidget(self.r_max)
        r2.addWidget(fit_btn)
        r2.addWidget(reset_btn)
        r2.addWidget(QtWidgets.QLabel("Mouse wheel zooms the radial scale at the pointer."))
        r2.addStretch(1)
        fv.addLayout(r1)
        fv.addLayout(r2)

        # ---- trace plot (angle view & envelope) ----
        self.trace_pw = make_plot_widget()
        self.trace_pi = self.trace_pw.getPlotItem()
        # ---- heat map ----
        self.heat_pw = pg.PlotWidget(viewBox=ConstrainedViewBox(),
                                     axisItems={"bottom": LogMHzAxis(orientation="bottom")})
        self.heat_pw.setLabel("bottom", "Frequency (MHz)")
        self.heat_pw.setLabel("left", "Table angle (°)")
        self.heat_img = pg.ImageItem()
        self.heat_pw.addItem(self.heat_img)
        self.heat_bar = pg.ColorBarItem(values=(0, 80), colorMap=pg.colormap.get("viridis"),
                                        interactive=False, label=Y_LABEL)
        self.heat_bar.setImageItem(self.heat_img, insert_in=self.heat_pw.getPlotItem())
        self.heat_info = QtWidgets.QLabel("Move the pointer over the map to read frequency, angle and level.")
        self.heat_data = None       # (cols[angle, column], angles, x0, x1) of the drawn map
        self.heat_pw.scene().sigMouseMoved.connect(self._heat_hover)
        self.heat_cross = pg.TextItem("", color="k", anchor=(0, 1), fill=(255, 255, 255, 200))
        self.heat_pw.addItem(self.heat_cross, ignoreBounds=True)
        self.heat_cross.hide()
        heat_page = QtWidgets.QWidget()
        hl = QtWidgets.QVBoxLayout(heat_page)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(self.heat_pw, 1)
        hl.addWidget(self.heat_info)
        # ---- polar ----
        self.polar_vb = PolarViewBox()
        self.polar_vb.wheelZoomed.connect(self._polar_wheel)
        self.polar_pw = pg.PlotWidget(viewBox=self.polar_vb)
        self.polar_pw.getPlotItem().hideButtons()
        self.polar_pw.setAspectLocked(True)
        self.polar_pw.hideAxis("bottom")
        self.polar_pw.hideAxis("left")
        self.polar_title = QtWidgets.QLabel("")
        self.polar_title.setAlignment(Qt.AlignCenter)

        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self.trace_pw)       # 0 angle view / 1 envelope (shared)
        self.stack.addWidget(heat_page)           # 2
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
        self.polar_range = None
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
        self._sync_freq_slider()
        self.refresh_markers()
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
        edges = np.clip(np.searchsorted(f, grid), 0, len(f) - 1)[:-1]
        mat = s.peak_matrix()                                       # angles x freq
        # reduceat keeps one column per log step even when a sweep point is wider than a step
        cols = np.maximum.reduceat(mat, edges, axis=1)
        order = np.argsort(s.angles)
        cols = cols[order]
        angles = np.array(s.angles)[order]
        x0, x1 = math.log10(f[0] / 1e6), math.log10(f[-1] / 1e6)
        step = (angles[1] - angles[0]) if len(angles) > 1 else 1.0
        self.heat_data = (cols, angles, x0, x1, step, s.label)
        self.heat_img.setImage(cols.T, autoLevels=False, levels=self.y_range)
        self.heat_img.setColorMap(pg.colormap.get("viridis"))
        self.heat_img.setRect(QtCore.QRectF(x0, angles[0] - step / 2, x1 - x0, angles[-1] - angles[0] + step))
        self.heat_bar.setLevels(self.y_range)
        self.heat_pw.setXRange(x0, x1, padding=0)
        self.heat_pw.setYRange(angles[0] - step / 2, angles[-1] + step / 2, padding=0)

    def _heat_hover(self, scene_pos) -> None:
        vb = self.heat_pw.getPlotItem().vb
        if self.heat_data is None or self.page_combo.currentIndex() != 2 \
                or not vb.sceneBoundingRect().contains(scene_pos):
            self.heat_cross.hide()
            return
        cols, angles, x0, x1, step, label = self.heat_data
        p = vb.mapSceneToView(scene_pos)
        if not (x0 <= p.x() <= x1) or not (angles[0] - step / 2 <= p.y() <= angles[-1] + step / 2):
            self.heat_cross.hide()
            return
        col = min(cols.shape[1] - 1, int((p.x() - x0) / (x1 - x0) * cols.shape[1]))
        row = int(np.argmin(np.abs(angles - p.y())))
        text = (f"{label}:  frequency {10 ** p.x():.4g} MHz   angle {angles[row]:g}°   "
                f"level {cols[row, col]:.1f} dBµV/m (peak)")
        self.heat_info.setText(text)
        self.heat_cross.setText(f"{10 ** p.x():.4g} MHz, {angles[row]:g}°, {cols[row, col]:.1f} dBµV/m")
        self.heat_cross.setPos(p.x(), p.y())
        self.heat_cross.show()

    # ---- polar plot: frequency selection ----
    def _freq_limits(self) -> tuple[float, float]:
        s = self._set()
        if s is None or len(s.freq_hz) < 2:
            return 1e6, 1e9
        return float(s.freq_hz[0]), float(s.freq_hz[-1])

    def _sync_freq_slider(self) -> None:
        lo, hi = self._freq_limits()
        f = min(max(self.freq_spin.value() * 1e6, lo), hi)
        pos = round(math.log(f / lo) / math.log(hi / lo) * SLIDER_STEPS)
        self.freq_slider.blockSignals(True)
        self.freq_slider.setValue(int(pos))
        self.freq_slider.blockSignals(False)

    def _freq_spin_changed(self) -> None:
        self._sync_freq_slider()
        self._draw_polar()

    def _freq_slider_moved(self, pos: int) -> None:
        lo, hi = self._freq_limits()
        f = lo * (hi / lo) ** (pos / SLIDER_STEPS)
        self.freq_spin.blockSignals(True)
        self.freq_spin.setValue(f / 1e6)
        self.freq_spin.blockSignals(False)
        self._draw_polar()

    def refresh_markers(self) -> None:
        """List the markers so the polar plot can jump to one."""
        self.marker_combo.blockSignals(True)
        self.marker_combo.clear()
        self.marker_combo.addItem("Jump to marker …")
        for i, mk in enumerate(self.m.markers if self.m else [], 1):
            self.marker_combo.addItem(f"{i}: {mk.freq_hz / 1e6:.3f} MHz  ({mk.pol} {mk.height_m:g} m, {mk.angle_deg:g}°)")
        self.marker_combo.blockSignals(False)

    def _marker_picked(self, index: int) -> None:
        if index <= 0 or not self.m or index > len(self.m.markers):
            return
        mk = self.m.markers[index - 1]
        for i, s in enumerate(self.m.sets):          # show the antenna position the marker belongs to
            if s.pol == mk.pol and abs(s.height_m - mk.height_m) < 1e-6:
                self.set_combo.blockSignals(True)
                self.set_combo.setCurrentIndex(i)
                self.set_combo.blockSignals(False)
                break
        self.freq_spin.setValue(mk.freq_hz / 1e6)
        self.marker_combo.setCurrentIndex(0)
        self._rebuild()

    # ---- polar plot: radial scale ----
    def _polar_limits(self) -> tuple[float, float]:
        return self.polar_range or self.y_range

    def _radial_edited(self) -> None:
        lo, hi = self.r_min.value(), self.r_max.value()
        if hi - lo < 1.0:
            lo, hi = self._polar_limits()
        self.polar_range = (lo, hi)
        self._draw_polar()

    def polar_reset(self) -> None:
        self.polar_range = None
        self._draw_polar()

    def polar_fit(self) -> None:
        """Scale the radius to the data at the selected frequency (and the limit, if any)."""
        s = self._set()
        if s is None or not s.peak:
            return
        fi = int(np.argmin(np.abs(s.freq_hz - self.freq_spin.value() * 1e6)))
        vals = [row[fi] for row in s.peak] + [row[fi] for row in s.avg]
        if self.m and self.m.settings.limit:
            vals.append(float(interp_log(s.freq_hz[fi], self.m.settings.limit, col=1)))
        lo = math.floor((min(vals) - 3) / 5) * 5
        hi = math.ceil((max(vals) + 3) / 5) * 5
        self.polar_range = (lo, max(hi, lo + 10))
        self._draw_polar()

    def _polar_wheel(self, delta: float, x: float, y: float) -> None:
        """Zoom the radial scale around the level under the pointer."""
        lo, hi = self._polar_limits()
        span = hi - lo
        rho = min(1.0, math.hypot(x, y) / POLAR_R)
        level = lo + rho * span
        factor = 0.8 if delta > 0 else 1.25
        new_span = min(400.0, max(2.0, span * factor))
        new_lo = level - rho * new_span
        self.polar_range = (new_lo, new_lo + new_span)
        self._draw_polar()

    def _draw_polar(self) -> None:
        pw = self.polar_pw
        pw.clear()
        lo, hi = self._polar_limits()
        span = max(hi - lo, 1e-6)
        for sp, v in ((self.r_min, lo), (self.r_max, hi)):
            sp.blockSignals(True)
            sp.setValue(v)
            sp.blockSignals(False)
        s = self._set()
        if s is None or not s.peak:
            self.polar_title.setText("No data")
            return
        R = POLAR_R

        def rad(level):
            return np.clip((np.asarray(level, dtype=float) - lo) / span, 0.0, 1.0) * R

        fi = int(np.argmin(np.abs(s.freq_hz - self.freq_spin.value() * 1e6)))
        f = s.freq_hz[fi]
        order = np.argsort(s.angles)
        th = np.radians(np.array(s.angles)[order])
        circle = np.linspace(0, 2 * np.pi, 241)
        step = _nice_step(span)
        level = math.ceil(lo / step - 1e-9) * step
        while level <= hi + 1e-9:
            r = float(rad(level))
            if r > 0:
                edge = abs(level - hi) < 1e-9
                pw.plot(r * np.sin(circle), r * np.cos(circle),
                        pen=pg.mkPen((90, 90, 90) if edge else (190, 190, 190), width=1.5 if edge else 1))
            lab = pg.TextItem(f"{level:g}", color=(110, 110, 110), anchor=(0, 1))
            pw.addItem(lab)
            lab.setPos(1.5, r)
            level += step
        for a in range(0, 360, 30):
            pw.plot([0, R * math.sin(math.radians(a))], [0, R * math.cos(math.radians(a))],
                    pen=pg.mkPen((220, 220, 220), width=1))
            t = pg.TextItem(f"{a}°", color=(90, 90, 90), anchor=(0.5, 0.5))
            pw.addItem(t)
            t.setPos(1.08 * R * math.sin(math.radians(a)), 1.08 * R * math.cos(math.radians(a)))

        def curve(vals, color, name):
            r = rad(np.array([row[fi] for row in vals])[order])
            r = np.append(r, r[0])
            tt = np.append(th, th[0])
            pw.plot(r * np.sin(tt), r * np.cos(tt), pen=pg.mkPen(color, width=2), name=name)

        curve(s.peak, COL_PEAK, "Peak")
        curve(s.avg, COL_AVG, "Average")
        has_limit = bool(self.m and self.m.settings.limit)
        if has_limit:
            lim = float(interp_log(f, self.m.settings.limit, col=1))
            if lo < lim <= hi:
                r = float(rad(lim))
                pw.plot(r * np.sin(circle), r * np.cos(circle), pen=pg.mkPen("k", width=2, style=Qt.DashLine))
        self.polar_title.setText(
            f"{s.label} at {f / 1e6:.3f} MHz — rings every {step:g} dB, centre {lo:g} and edge {hi:g} dBµV/m"
            + (", dashed ring: QP limit" if has_limit else "")
            + ". Values outside the scale are clipped at the centre/edge.")
        pw.setRange(xRange=(-1.25 * R, 1.25 * R), yRange=(-1.25 * R, 1.25 * R))
