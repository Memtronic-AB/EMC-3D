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
        win.tabs.setCurrentWidget(win.table)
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
