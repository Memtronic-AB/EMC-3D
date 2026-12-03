import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtWidgets  # noqa: E402

from conftest import small_settings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    QtCore.QSettings.setDefaultFormat(QtCore.QSettings.IniFormat)
    QtCore.QSettings.setPath(QtCore.QSettings.IniFormat, QtCore.QSettings.UserScope, str(tmp_path / "qs"))
    from emc3d.gui.main_window import MainWindow
    w = MainWindow()
    # answer the operator prompt automatically
    monkeypatch.setattr(MainWindow, "_on_ask", lambda self, msg: (w.asked.append(msg), self.job.answer(True)))
    w.asked = []
    w.settings = small_settings()
    w.board.settings = w.settings
    w.settings.angle_stop_deg = 355.0
    w.start_simulators()
    w.fpl.connect(w.settings.fpl_ip, w.settings.fpl_port)
    w.board.connect(w.settings.rpi_ip, w.settings.rpi_port)
    w.show()
    yield w
    w.dirty = False
    w.close()


def wait_for(cond, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_full_workflow(win, tmp_path):
    win.settings.limit = [[30e6, 30.0, float("nan")], [1e9, 37.0, float("nan")]]
    win.settings.limit_name = "test"
    win.run_prescan()
    assert wait_for(lambda: win.job is None), "pre-scan did not finish"
    m = win.measurement
    assert m is not None and len(m.sets) == 1 and len(m.sets[0].angles) == 72
    assert len(win.asked) == 1

    # draw a square around the 150 MHz emitter
    import math
    lo, hi = math.log10(140), math.log10(160)
    win.plot._rect(lo, hi, 0.0, 80.0)
    assert len(m.markers) == 1 and m.markers[0].angle_deg == 130.0
    # step the marker with an arrow key and drag it back
    win.plot.select(0)
    win.plot._drag(0, math.log10(m.markers[0].freq_hz / 1e6), True)
    assert win.table.rowCount() == 1

    win.run_final()
    assert wait_for(lambda: win.job is None), "final measurement did not finish"
    mk = m.markers[0]
    assert mk.has_qp and mk.qp_angle_deg == pytest.approx(130.0, abs=2.5)
    assert win.table.item(0, 3).text() != ""

    # analysis pages
    for i in range(4):
        win.show_analysis(i)
        QtWidgets.QApplication.processEvents()
    win.analysis.slider.setValue(10)

    # files and exports
    from emc3d import export
    from emc3d.core.models import Measurement
    p = tmp_path / "m.emc3d"
    m.save(p)
    assert Measurement.load(p).markers[0].qp_dbuvm == pytest.approx(mk.qp_dbuvm)
    export.export_markers_csv(m, str(tmp_path / "m.csv"))
    export.export_traces_csv(m, str(tmp_path / "t.csv"))
    export.save_png(win.plot.pw, str(tmp_path / "p.png"))
    export.export_pdf(m, win.plot.pw, str(tmp_path / "r.pdf"))
    assert (tmp_path / "r.pdf").stat().st_size > 2000
    assert "149." in (tmp_path / "m.csv").read_text(encoding="utf-8-sig")

    if os.environ.get("EMC3D_SHOTS"):
        shots = os.environ["EMC3D_SHOTS"]
        win.tabs.setCurrentWidget(win.plot)
        win.resize(1250, 780)
        QtWidgets.QApplication.processEvents()
        win.grab().save(os.path.join(shots, "scan.png"))
        win.tabs.setCurrentIndex(1)
        win.grab().save(os.path.join(shots, "markers.png"))
        for i, name in enumerate(("angle", "envelope", "heat", "polar")):
            win.show_analysis(i)
            QtWidgets.QApplication.processEvents()
            win.grab().save(os.path.join(shots, f"analysis_{name}.png"))


def test_dialogs_construct(win, tmp_path):
    from emc3d.gui.dialogs import ConnectDialog, SettingsDialog, TableDialog
    d = SettingsDialog(win.settings)
    s = d.collect()
    assert s.bands == win.settings.bands and s.heights_m == win.settings.heights_m
    assert s.steps_per_deg == pytest.approx(win.settings.steps_per_deg)
    ConnectDialog(win)
    t = TableDialog(win)
    t._tick()
    assert "°" in t.angle.text()


def test_abort_keeps_partial_data(win):
    win.run_prescan()
    assert wait_for(lambda: win.measurement and win.measurement.sets and len(win.measurement.sets[0].angles) >= 3)
    win.abort_job()
    assert wait_for(lambda: win.job is None)
    assert 3 <= len(win.measurement.sets[0].angles) < 72


def test_transducer_editor_in_settings_dialog(win):
    from emc3d.core.settings import Transducer
    from emc3d.gui.dialogs import SettingsDialog
    win.settings.transducers = [Transducer("AF", "file", [[30e6, 10.0], [1e9, 20.0]]),
                                Transducer("Cable", "file", [[1e6, 2.0], [10e9, 2.0]])]
    d = SettingsDialog(win.settings, None, win.fpl)
    ed = d.tr_editor
    assert ed.table.rowCount() == 2
    ed.table.item(1, 0).setCheckState(QtCore.Qt.Unchecked)           # disable the cable
    ed.table.item(0, 3).setText("100")                               # AF from 100 MHz
    ed.add_instrument()
    ed.table.item(2, 1).setText("AF_TEST")
    out = d.collect().transducers
    assert [t.enabled for t in out] == [True, False, True]
    assert out[0].f_start_hz == 100e6 and out[2].source == "instrument" and out[2].name == "AF_TEST"
    ed.add_instrument()                                              # a second FPL one is allowed
    ed.table.item(3, 1).setText("CABLE_X")
    assert len(ed.transducers()) == 4
    assert [t.name for t in d.collect().transducers if t.source == "instrument"] == ["AF_TEST", "CABLE_X"]
    ed.table.selectRow(3)
    ed.remove()
    ed.table.selectRow(0)
    ed.remove()
    assert len(d.collect().transducers) == 2


def _synthetic_measurement(settings):
    import numpy as np
    from emc3d.core.models import Measurement, ScanSet
    freq = np.linspace(30e6, 1e9, 2000)
    m = Measurement(settings)
    s = ScanSet("H", 1.0, freq)
    rng = np.random.default_rng(0)
    for ang in range(0, 360, 30):
        pk = rng.normal(5, 1, freq.size)
        pk[500] = 40 - 0.1 * abs(ang - 90)
        pk[1200] = 35 - 0.1 * abs(ang - 200)
        s.add(float(ang), pk, pk - 8)
    m.sets = [s]
    return m


def test_delete_marker_from_table_updates_plot(win):
    from PySide6.QtTest import QTest
    m = _synthetic_measurement(win.settings)
    win._set_measurement(m)
    for lo, hi in ((140e6, 160e6), (590e6, 610e6), (30e6, 1e9)):
        import math
        win.plot._rect(math.log10(lo / 1e6), math.log10(hi / 1e6), 0.0, 80.0)
    assert len(m.markers) == 3 and win.table.rowCount() == 3
    assert len(win.plot.c_marks.getData()[0]) == 3 and len(win.plot._labels) == 3

    # select row 1 and delete it with the Delete key
    win.table.selectRow(1)
    keep = [m.markers[0], m.markers[2]]
    QTest.keyClick(win.table, QtCore.Qt.Key_Delete)
    assert m.markers == keep
    assert win.table.rowCount() == 2
    assert len(win.plot.c_marks.getData()[0]) == 2 and len(win.plot._labels) == 2
    assert win.dirty

    # the button and the plot selection stay consistent
    win.plot.select(1)
    win.table.selectRow(0)
    win.del_row_btn.click()
    assert len(m.markers) == 1 and win.plot.selected is None
    assert win.table.rowCount() == 1 and len(win.plot.c_marks.getData()[0]) == 1

    # not while a measurement is running
    win.plot.locked = True
    assert win.plot.delete_marker(0) is False and len(m.markers) == 1
    win.plot.locked = False


def test_polar_radial_zoom(app):
    import math
    from emc3d.gui.analysis import AnalysisWidget
    w = AnalysisWidget()
    w.set_y_range(0.0, 80.0)
    m = _synthetic_measurement(small_settings())
    m.settings.limit = [[30e6, 30.0, float("nan")], [1e9, 30.0, float("nan")]]
    w.set_measurement(m)
    w.show_page(3)
    w.freq_spin.setValue(m.sets[0].freq_hz[500] / 1e6)
    assert (w.r_min.value(), w.r_max.value()) == (0.0, 80.0)

    # wheel up near the middle of the radius zooms in and keeps the level under the pointer
    x, y = 0.0, 50.0                       # rho = 0.5 -> 40 dBuV/m
    w._polar_wheel(120, x, y)
    lo, hi = w.polar_range
    assert hi - lo == pytest.approx(64.0) and lo + 0.5 * (hi - lo) == pytest.approx(40.0)
    assert (w.r_min.value(), w.r_max.value()) == (pytest.approx(lo, abs=0.05), pytest.approx(hi, abs=0.05))
    w._polar_wheel(-120, x, y)             # and back out
    assert w.polar_range[1] - w.polar_range[0] == pytest.approx(80.0)

    # fit to data: the 90 deg peak is 40 dBuV/m, the limit 30
    w.polar_fit()
    lo, hi = w.polar_range
    assert lo <= 0 + 5 and hi >= 40 and hi - lo >= 10
    # typed values
    w.r_min.setValue(20.0)
    w.r_max.setValue(45.0)
    w._radial_edited()
    assert w.polar_range == (20.0, 45.0)
    assert "centre 20 and edge 45" in w.polar_title.text()
    w.polar_reset()
    assert w.polar_range is None and w.r_max.value() == 80.0
    # a settings change resets a custom scale
    w.polar_range = (10.0, 20.0)
    w.set_y_range(0.0, 60.0)
    assert w.polar_range is None and w.r_max.value() == 60.0


def _wheel(widget, delta, modifiers=QtCore.Qt.NoModifier):
    from PySide6 import QtGui
    vp = widget.viewport()
    pos = QtCore.QPointF(vp.width() / 2, vp.height() / 2)
    ev = QtGui.QWheelEvent(pos, vp.mapToGlobal(pos), QtCore.QPoint(0, 0), QtCore.QPoint(0, delta),
                           QtCore.Qt.NoButton, modifiers, QtCore.Qt.NoScrollPhase, False)
    QtWidgets.QApplication.sendEvent(vp, ev)
    QtWidgets.QApplication.processEvents()


def test_frequency_axis_has_fine_grid_lines():
    import math
    from emc3d.gui.plotview import LogMHzAxis
    ax = LogMHzAxis(orientation="bottom")

    def mhz(lo, hi):
        levels = ax.tickValues(math.log10(lo), math.log10(hi), 800)
        return sorted({round(10 ** v, 6) for _s, vals in levels for v in vals})

    zoomed = mhz(75, 125)
    assert all(f in zoomed for f in (80, 90, 100, 110, 120))
    assert len(zoomed) >= 8
    wide = mhz(30, 1000)
    assert all(f in wide for f in (30, 40, 50, 60, 70, 80, 90, 100, 200, 500, 1000))
    assert 10 < len(mhz(300, 400)) < 60                # still readable when zoomed further
    assert ax.tickStrings([math.log10(110.0)], 1, 1) == ["110"]


def test_zoom_one_direction_only(win):
    win._set_measurement(_synthetic_measurement(win.settings))
    win.show()
    QtWidgets.QApplication.processEvents()
    vb = win.plot.pi.vb

    def ranges():
        return [tuple(r) for r in vb.viewRange()]

    x0, y0 = ranges()
    _wheel(win.plot.pw, 120)
    x1, y1 = ranges()
    assert x1 != x0 and y1 != y0                       # plain wheel: both axes
    _wheel(win.plot.pw, 120, QtCore.Qt.ShiftModifier)
    x2, y2 = ranges()
    assert x2 != x1 and y2 == pytest.approx(y1)        # Shift: frequency only
    _wheel(win.plot.pw, 120, QtCore.Qt.ControlModifier)
    x3, y3 = ranges()
    assert y3 != y2 and x3 == pytest.approx(x2)        # Ctrl: level only


def test_polar_frequency_slider_and_marker_jump(app):
    import math
    from emc3d.gui.analysis import SLIDER_STEPS, AnalysisWidget
    from emc3d.core.models import Marker
    m = _synthetic_measurement(small_settings())
    m.markers = [Marker(float(m.sets[0].freq_hz[500]), "H", 1.0, 90.0, 40.0),
                 Marker(float(m.sets[0].freq_hz[1200]), "H", 1.0, 180.0, 35.0)]
    w = AnalysisWidget()
    w.set_measurement(m)
    w.show_page(3)
    assert w.marker_combo.count() == 3
    lo, hi = m.sets[0].freq_hz[0], m.sets[0].freq_hz[-1]

    w.freq_slider.setValue(0)
    assert w.freq_spin.value() == pytest.approx(lo / 1e6, rel=1e-6)
    w.freq_slider.setValue(SLIDER_STEPS)
    assert w.freq_spin.value() == pytest.approx(hi / 1e6, rel=1e-6)
    w.freq_slider.setValue(SLIDER_STEPS // 2)           # logarithmic: the geometric mean
    assert w.freq_spin.value() == pytest.approx(math.sqrt(lo * hi) / 1e6, rel=1e-3)
    assert "MHz" in w.polar_title.text()

    w.freq_spin.setValue(100.0)                         # typing a frequency moves the slider
    assert w.freq_slider.value() == pytest.approx(
        math.log(100e6 / lo) / math.log(hi / lo) * SLIDER_STEPS, abs=1)

    w._marker_picked(2)                                 # jump to the second marker
    assert w.freq_spin.value() == pytest.approx(m.markers[1].freq_hz / 1e6)
    assert f"{m.markers[1].freq_hz / 1e6:.3f}" in w.polar_title.text()


def test_heat_map_hover_reads_out_coordinates(app):
    import math
    from emc3d.gui.analysis import AnalysisWidget
    m = _synthetic_measurement(small_settings())
    w = AnalysisWidget()
    w.resize(900, 700)
    w.set_measurement(m)
    w.show_page(2)
    w.show()
    QtWidgets.QApplication.processEvents()
    f0 = m.sets[0].freq_hz[500]                          # the 40 dBuV/m line at 90 deg
    vb = w.heat_pw.getPlotItem().vb
    scene = vb.mapViewToScene(QtCore.QPointF(math.log10(f0 / 1e6), 90.0))
    w._heat_hover(scene)
    text = w.heat_info.text()
    assert "90°" in text and "MHz" in text and "dBµV/m" in text
    level = float(text.split("level")[1].split("dB")[0])
    assert level == pytest.approx(40.0, abs=0.6)
    assert w.heat_cross.isVisible()
    w._heat_hover(vb.mapViewToScene(QtCore.QPointF(5.0, 90.0)))   # outside the data: hidden
    assert not w.heat_cross.isVisible()
