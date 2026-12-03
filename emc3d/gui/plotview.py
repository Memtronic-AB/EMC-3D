"""Scan result plot with semi-automatic marker placement."""
from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt, Signal

from ..core.models import Marker, Measurement, ScanSet
from ..core.settings import Settings

pg.setConfigOptions(antialias=False, background="w", foreground="k")

COL_PEAK = "#d62728"
COL_AVG = "#1f77b4"
COL_LATEST_PEAK = (214, 39, 40, 90)
COL_LATEST_AVG = (31, 119, 180, 90)
COL_MARKER = "#ff7f0e"
COL_QP = "#9467bd"
Y_LABEL = "Level (dBµV/m)"


def _nice(x: float) -> float:
    """Smallest 1-2-5 x 10^k that is >= x."""
    e = 10.0 ** math.floor(math.log10(x))
    for m in (1, 2, 5, 10):
        if m * e >= x * (1 - 1e-9):
            return m * e
    return 10 * e


class LogMHzAxis(pg.AxisItem):
    """Axis whose values are log10(MHz).

    Wide views (more than a factor 4) get a grid line at every 1..9 x 10^n MHz. When zoomed in
    the lines follow a linear 1-2-5 spacing instead (..., 80, 90, 100, 110, 120, ...), finer the
    more you zoom, so there are always about 10-20 vertical lines.
    """

    def tickValues(self, minVal, maxVal, size):
        lo, hi = 10.0 ** minVal, 10.0 ** maxVal
        if hi / lo > 4:
            major, minor = [], []
            for dec in range(math.floor(minVal) - 1, math.ceil(maxVal) + 1):
                for m in range(1, 10):
                    v = math.log10(m * 10.0 ** dec)
                    if minVal <= v <= maxVal:
                        (major if m in (1, 2, 3, 5) else minor).append(v)
            return [(1.0, major), (0.5, minor)]

        def multiples(step):
            out, k = [], math.ceil(lo / step - 1e-9)
            while k * step <= hi * (1 + 1e-9) and len(out) < 400:
                out.append(math.log10(k * step))
                k += 1
            return out

        span = hi - lo
        major = multiples(_nice(span / 8))
        have = {round(v, 9) for v in major}
        minor = [v for v in multiples(_nice(span / 20)) if round(v, 9) not in have]
        return [(1.0, major), (0.5, minor)]

    def tickStrings(self, values, scale, spacing):
        return [f"{10 ** v:.6g}" for v in values]


class ConstrainedViewBox(pg.ViewBox):
    """Zoom in one direction only: hold Shift for frequency (x) only, Ctrl for level (y) only.
    Applies to the mouse wheel and to right-button drag zoom."""

    @staticmethod
    def _axis_for(ev):
        mods = ev.modifiers()
        if mods & Qt.ShiftModifier:
            return 0
        if mods & Qt.ControlModifier:
            return 1
        return None

    def wheelEvent(self, ev, axis=None):
        super().wheelEvent(ev, self._axis_for(ev) if axis is None else axis)

    def mouseDragEvent(self, ev, axis=None):
        if axis is None and ev.button() in (Qt.RightButton, Qt.MiddleButton):
            axis = self._axis_for(ev)
        super().mouseDragEvent(ev, axis)


def make_plot_widget(vb=None, log_x=True) -> pg.PlotWidget:
    axes = {"bottom": LogMHzAxis(orientation="bottom")} if log_x else None
    w = pg.PlotWidget(viewBox=vb or ConstrainedViewBox(), axisItems=axes)
    pi = w.getPlotItem()
    pi.showGrid(x=True, y=True, alpha=0.3)
    pi.setLabel("bottom", "Frequency (MHz)")
    pi.setLabel("left", Y_LABEL)
    if log_x:
        pi.setLogMode(x=True, y=False)
    return w


def limit_curves(settings: Settings, plot_item) -> None:
    """Draw the QP (solid) and average (dashed) limit lines on a log-MHz plot."""
    pts = settings.limit
    if not pts:
        return
    f = np.array([p[0] for p in pts]) / 1e6
    qp = np.array([p[1] for p in pts])
    plot_item.plot(f, qp, pen=pg.mkPen("k", width=2), name="QP limit")
    avg = np.array([p[2] for p in pts])
    if not np.isnan(avg).all():
        ok = ~np.isnan(avg)
        plot_item.plot(f[ok], avg[ok], pen=pg.mkPen("k", width=1.5, style=Qt.DashLine), name="AV limit")


class MarkerViewBox(ConstrainedViewBox):
    rectSelected = Signal(float, float, float, float)   # x0, x1 (log10 MHz), y0, y1 (dBuV/m)
    markerDragged = Signal(int, float, bool)            # index, x (log10 MHz), finished
    markerClicked = Signal(object)                      # index or None

    def __init__(self):
        super().__init__()
        self.marker_mode = True
        self.hit_test = lambda scene_pos: None
        self._drag: int | None = None

    def mouseClickEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            idx = self.hit_test(ev.scenePos())
            self.markerClicked.emit(idx)
            if idx is not None:
                ev.accept()
                return
        super().mouseClickEvent(ev)

    def mouseDragEvent(self, ev, axis=None):
        if ev.button() == Qt.LeftButton:
            if ev.isStart():
                self._drag = self.hit_test(ev.buttonDownScenePos())
            if self._drag is not None:
                ev.accept()
                p = self.mapSceneToView(ev.scenePos())
                self.markerDragged.emit(self._drag, p.x(), ev.isFinish())
                if ev.isFinish():
                    self._drag = None
                return
            if self.marker_mode or ev.modifiers() & Qt.ShiftModifier:
                ev.accept()
                if ev.isFinish():
                    self.rbScaleBox.hide()
                    a = self.mapSceneToView(ev.buttonDownScenePos())
                    b = self.mapSceneToView(ev.scenePos())
                    d = ev.scenePos() - ev.buttonDownScenePos()
                    if abs(d.x()) > 3 and abs(d.y()) > 3:
                        self.rectSelected.emit(min(a.x(), b.x()), max(a.x(), b.x()),
                                               min(a.y(), b.y()), max(a.y(), b.y()))
                else:
                    self.updateScaleBox(ev.buttonDownPos(), ev.pos())
                return
        super().mouseDragEvent(ev, axis)


class ScanPlot(QtWidgets.QWidget):
    markersChanged = Signal()
    selectionChanged = Signal(object)   # marker index or None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.measurement: Measurement | None = None
        self.settings = Settings()
        self.selected: int | None = None
        self.locked = False   # set while a measurement runs: markers cannot be edited
        self._labels: list[pg.TextItem] = []

        bar = QtWidgets.QHBoxLayout()
        self.view_combo = QtWidgets.QComboBox()
        self.view_combo.setToolTip("Which antenna position(s) to show and to place markers on")
        self.view_combo.currentIndexChanged.connect(lambda _: self.refresh())
        self.mode_btn = QtWidgets.QCheckBox("Marker mode (draw a square round a peak)")
        self.mode_btn.setChecked(True)
        self.mode_btn.toggled.connect(self._mode_changed)
        self.del_btn = QtWidgets.QPushButton("Delete marker")
        self.del_btn.clicked.connect(self.delete_selected)
        bar.addWidget(QtWidgets.QLabel("Show:"))
        bar.addWidget(self.view_combo)
        bar.addSpacing(16)
        bar.addWidget(self.mode_btn)
        bar.addStretch(1)
        bar.addWidget(QtWidgets.QLabel("Wheel zooms (Shift: frequency only, Ctrl: level only). Click a marker to select it; drag or ←/→ to move, Del to delete."))
        bar.addWidget(self.del_btn)

        self.vb = MarkerViewBox()
        self.vb.hit_test = self._hit_test
        self.vb.rectSelected.connect(self._rect)
        self.vb.markerDragged.connect(self._drag)
        self.vb.markerClicked.connect(self._clicked)
        self.pw = make_plot_widget(self.vb)
        self.pi: pg.PlotItem = self.pw.getPlotItem()
        self.pi.addLegend(offset=(-10, 10))

        self.c_avg = self.pi.plot(pen=pg.mkPen(COL_AVG, width=1.5), name="Average (peak-hold)")
        self.c_peak = self.pi.plot(pen=pg.mkPen(COL_PEAK, width=1.5), name="Peak (peak-hold)")
        self.c_lavg = self.pi.plot(pen=pg.mkPen(COL_LATEST_AVG, width=1), name="Average (latest scan)")
        self.c_lpeak = self.pi.plot(pen=pg.mkPen(COL_LATEST_PEAK, width=1), name="Peak (latest scan)")
        for c in (self.c_avg, self.c_peak, self.c_lavg, self.c_lpeak):
            c.setDownsampling(auto=True, method="peak")
            c.setClipToView(True)
        self.c_marks = self.pi.plot(pen=None, symbol="t1", symbolSize=13, symbolBrush=COL_MARKER,
                                    symbolPen="k", name="Markers")
        self.c_sel = self.pi.plot(pen=None, symbol="o", symbolSize=22, symbolBrush=None,
                                  symbolPen=pg.mkPen("k", width=2))
        self.c_qp = self.pi.plot(pen=None, symbol="star", symbolSize=17, symbolBrush=COL_QP,
                                 symbolPen="k", name="Quasi-peak")
        self._limit_items: list = []

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(bar)
        lay.addWidget(self.pw, 1)

    # ---------------- data ----------------
    def set_settings(self, s: Settings) -> None:
        self.settings = s
        self.pi.setYRange(s.y_min, s.y_max, padding=0)
        lo, hi = s.frequency_range()
        self.pi.setXRange(math.log10(lo / 1e6), math.log10(hi / 1e6), padding=0.02)
        self._draw_limit()

    def _draw_limit(self) -> None:
        for it in self._limit_items:
            self.pi.removeItem(it)
        before = set(self.pi.items)
        limit_curves(self.measurement.settings if self.measurement else self.settings, self.pi)
        self._limit_items = [i for i in self.pi.items if i not in before]

    def set_measurement(self, m: Measurement | None) -> None:
        self.measurement = m
        self.selected = None
        self._update_combo()
        self._draw_limit()
        self.show_latest(None)
        self.refresh()

    def _update_combo(self) -> None:
        cur = self.view_combo.currentData()
        self.view_combo.blockSignals(True)
        self.view_combo.clear()
        self.view_combo.addItem("All antenna positions", None)
        for i, s in enumerate(self.measurement.sets if self.measurement else []):
            self.view_combo.addItem(s.label, (s.pol, s.height_m))
        k = self.view_combo.findData(cur)
        self.view_combo.setCurrentIndex(max(0, k))
        self.view_combo.blockSignals(False)

    def sets_changed(self) -> None:
        """Call when a new ScanSet was added during scanning."""
        self._update_combo()

    def view_set(self) -> ScanSet | None:
        d = self.view_combo.currentData()
        if d is None or self.measurement is None:
            return None
        return self.measurement.find_set(*d)

    def _view_sets(self) -> list[ScanSet]:
        if self.measurement is None:
            return []
        s = self.view_set()
        return [s] if s else list(self.measurement.sets)

    def show_latest(self, trace) -> None:
        if trace is None:
            for c in (self.c_lpeak, self.c_lavg):
                c.setData([], [])
            return
        f, pk, av = trace
        self.c_lpeak.setData(f / 1e6, pk)
        self.c_lavg.setData(f / 1e6, av)

    def refresh(self) -> None:
        sets = [s for s in self._view_sets() if s.envelope() is not None]
        if sets:
            f = sets[0].freq_hz / 1e6
            ep = np.max([s.envelope()[0] for s in sets if len(s.freq_hz) == len(f)], axis=0)
            ea = np.max([s.envelope()[1] for s in sets if len(s.freq_hz) == len(f)], axis=0)
            self.c_peak.setData(f, ep)
            self.c_avg.setData(f, ea)
        else:
            self.c_peak.setData([], [])
            self.c_avg.setData([], [])
        self._draw_markers()

    def _draw_markers(self) -> None:
        for t in self._labels:
            self.pi.removeItem(t)
        self._labels = []
        ms = self.measurement.markers if self.measurement else []
        if not ms:
            for c in (self.c_marks, self.c_sel, self.c_qp):
                c.setData([], [])
            return
        self.c_marks.setData([m.freq_hz / 1e6 for m in ms], [m.peak_dbuvm for m in ms])
        q = [m for m in ms if m.has_qp]
        self.c_qp.setData([m.freq_hz / 1e6 for m in q], [m.qp_dbuvm for m in q])
        if self.selected is not None and 0 <= self.selected < len(ms):
            m = ms[self.selected]
            self.c_sel.setData([m.freq_hz / 1e6], [m.peak_dbuvm])
        else:
            self.c_sel.setData([], [])
        for i, m in enumerate(ms):
            t = pg.TextItem(str(i + 1), color="k", anchor=(0.5, 1.6))
            self.pi.addItem(t)
            t.setPos(math.log10(m.freq_hz / 1e6), m.peak_dbuvm)
            self._labels.append(t)

    # ---------------- interaction ----------------
    def _mode_changed(self, on: bool) -> None:
        self.vb.marker_mode = on

    def _hit_test(self, scene_pos) -> int | None:
        if not self.measurement:
            return None
        best, best_d = None, 12.0
        for i, m in enumerate(self.measurement.markers):
            sp = self.vb.mapViewToScene(QtCore.QPointF(math.log10(m.freq_hz / 1e6), m.peak_dbuvm))
            d = math.hypot(sp.x() - scene_pos.x(), sp.y() - scene_pos.y())
            if d < best_d:
                best, best_d = i, d
        return best

    def select(self, idx: int | None) -> None:
        self.selected = idx
        self._draw_markers()
        self.selectionChanged.emit(idx)

    def _clicked(self, idx) -> None:
        self.setFocus()
        self.select(idx)

    def _rect(self, x0, x1, y0, y1) -> None:
        if not self.measurement or self.locked:
            return
        mk = self.measurement.marker_at(10 ** x0 * 1e6, 10 ** x1 * 1e6, self.view_set(), (y0, y1))
        if mk is None:
            return
        self.measurement.markers.append(mk)
        self.setFocus()
        self.markersChanged.emit()
        self.select(len(self.measurement.markers) - 1)

    def _replace_at_bin(self, idx: int, f_hz: float) -> None:
        """Move marker idx to the bin nearest f_hz (worst-case set/angle re-evaluated)."""
        m = self.measurement
        ref = self.view_set() or (m.sets[0] if m.sets else None)
        if ref is None:
            return
        fi = int(np.clip(np.searchsorted(ref.freq_hz, f_hz), 0, len(ref.freq_hz) - 1))
        if fi > 0 and abs(ref.freq_hz[fi - 1] - f_hz) < abs(ref.freq_hz[fi] - f_hz):
            fi -= 1
        new = m.marker_at(ref.freq_hz[fi], ref.freq_hz[fi], self.view_set())
        if new is not None:
            m.markers[idx] = new

    def _drag(self, idx: int, x: float, finished: bool) -> None:
        if self.locked or not self.measurement or idx >= len(self.measurement.markers):
            return
        self._replace_at_bin(idx, 10 ** x * 1e6)
        self.selected = idx
        self._draw_markers()
        if finished:
            self.markersChanged.emit()
            self.selectionChanged.emit(idx)

    def delete_marker(self, idx: int) -> bool:
        """Remove marker idx from the measurement and from the plot. Returns True if removed."""
        if self.locked or not self.measurement or not 0 <= idx < len(self.measurement.markers):
            return False
        del self.measurement.markers[idx]
        if self.selected is not None:
            if self.selected == idx:
                self.selected = None
            elif self.selected > idx:
                self.selected -= 1
        self._draw_markers()
        self.markersChanged.emit()
        self.selectionChanged.emit(self.selected)
        return True

    def delete_selected(self) -> None:
        if self.selected is not None:
            self.delete_marker(self.selected)

    def keyPressEvent(self, ev) -> None:
        if (not self.locked and self.measurement and self.selected is not None
                and self.selected < len(self.measurement.markers)):
            step = 10 if ev.modifiers() & Qt.ShiftModifier else 1
            ref = self.view_set() or (self.measurement.sets[0] if self.measurement.sets else None)
            if ev.key() in (Qt.Key_Left, Qt.Key_Right) and ref is not None:
                m = self.measurement.markers[self.selected]
                fi = int(np.argmin(np.abs(ref.freq_hz - m.freq_hz))) + (step if ev.key() == Qt.Key_Right else -step)
                fi = int(np.clip(fi, 0, len(ref.freq_hz) - 1))
                self._replace_at_bin(self.selected, float(ref.freq_hz[fi]))
                self._draw_markers()
                self.markersChanged.emit()
                self.selectionChanged.emit(self.selected)
                return
            if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self.delete_selected()
                return
        super().keyPressEvent(ev)
