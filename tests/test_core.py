import math

import numpy as np

from emc3d.core.models import Marker, Measurement, ScanSet, sort_markers_for_qp
from emc3d.core.settings import (Band, Settings, export_bands_csv, import_bands_csv,
                                 import_limit_csv, import_transducer_csv, interp_log)


def test_steps_per_degree():
    s = Settings()
    assert s.steps_per_deg == 6400 * 90 / 12 / 360  # 133.33
    assert round(s.steps_per_deg * 360) == 48000


def test_angles_direction():
    s = Settings(angle_start_deg=0, angle_stop_deg=20, angle_step_deg=5, direction=1)
    assert s.angles() == [0, 5, 10, 15, 20]
    s.direction = -1
    assert s.angles() == [20, 15, 10, 5, 0]


def test_settings_roundtrip(tmp_path):
    s = Settings(limit=[[30e6, 30.0, float("nan")], [230e6, 37.0, 27.0]])
    s.bands = [Band(150e3, 30e6, 9e3, 30e3), Band(30e6, 1e9, 120e3, 300e3)]
    p = tmp_path / "s.json"
    s.save(p)
    t = Settings.load(p)
    assert t.bands == s.bands
    assert math.isnan(t.limit[0][2]) and t.limit[1][2] == 27.0


def test_band_csv_with_units(tmp_path):
    p = tmp_path / "bands.csv"
    p.write_text("start_MHz;stop_MHz;rbw_kHz;vbw_kHz\n30;1000;120;300\n", encoding="utf-8")
    (b,) = import_bands_csv(p)
    assert (b.start_hz, b.stop_hz, b.rbw_hz, b.vbw_hz) == (30e6, 1e9, 120e3, 300e3)
    out = tmp_path / "out.csv"
    export_bands_csv([b], out)
    assert import_bands_csv(out) == [b]


def test_limit_and_transducer_csv(tmp_path):
    p = tmp_path / "lim.csv"
    p.write_text("frequency_MHz,qp,avg\n30,40,\n230,47,37\n", encoding="utf-8")
    lim = import_limit_csv(p)
    assert lim[0][0] == 30e6 and math.isnan(lim[0][2]) and lim[1][2] == 37
    p2 = tmp_path / "t.csv"
    p2.write_text("30e6,10\n1e9,20\n", encoding="utf-8")
    tr = import_transducer_csv(p2)
    assert interp_log(30e6, tr) == 10
    assert 10 < interp_log(100e6, tr) < 20  # log interpolation


def _measurement():
    s = Settings(limit=[[30e6, 40.0, float("nan")], [1e9, 40.0, float("nan")]])
    freq = np.linspace(30e6, 1e9, 1000)
    m = Measurement(s)
    a = ScanSet("H", 1.0, freq)
    b = ScanSet("V", 2.0, freq)
    for ang in (0.0, 90.0, 180.0):
        pk = np.full(1000, 10.0)
        if ang == 90.0:
            pk[500] = 50.0
        a.add(ang, pk, pk - 8)
        pk2 = np.full(1000, 12.0)
        if ang == 180.0:
            pk2[500] = 55.0
        b.add(ang, pk2, pk2 - 8)
    m.sets = [a, b]
    return m, freq


def test_worst_case_picks_set_and_angle():
    m, freq = _measurement()
    mk = m.marker_at(freq[495], freq[505])
    assert (mk.pol, mk.height_m, mk.angle_deg, mk.peak_dbuvm) == ("V", 2.0, 180.0, 55.0)
    mk = m.marker_at(freq[495], freq[505], only=m.sets[0])
    assert (mk.pol, mk.angle_deg) == ("H", 90.0)


def test_margin_and_qp_sort():
    m, _ = _measurement()
    mk = Marker(100e6, "H", 1.0, 0.0, 50.0, qp_dbuvm=35.0)
    assert m.margin_db(mk) == 5.0
    assert math.isnan(m.margin_db(Marker(100e6, "H", 1.0, 0.0, 50.0)))
    ms = [Marker(1, "V", 2.0, 10, 0), Marker(1, "H", 2.0, 20, 0), Marker(1, "V", 1.0, 5, 0),
          Marker(1, "H", 1.0, 30, 0), Marker(1, "H", 1.0, 10, 0)]
    order = [(x.height_m, x.pol, x.angle_deg) for x in sort_markers_for_qp(ms)]
    assert order == [(1.0, "H", 10), (1.0, "H", 30), (1.0, "V", 5), (2.0, "H", 20), (2.0, "V", 10)]


def test_measurement_file_roundtrip(tmp_path):
    m, freq = _measurement()
    m.markers.append(Marker(100e6, "H", 1.0, 90.0, 50.0, qp_dbuvm=33.0, qp_angle_deg=92.5))
    m.markers.append(Marker(200e6, "V", 2.0, 180.0, 55.0))
    p = tmp_path / "x.emc3d"
    m.save(p)
    n = Measurement.load(p)
    assert len(n.sets) == 2 and n.sets[1].label == "V 2 m"
    assert np.allclose(n.sets[1].peak_matrix(), m.sets[1].peak_matrix())
    assert n.markers[0].qp_dbuvm == 33.0 and not n.markers[1].has_qp
    assert n.markers[0].rotation_deg == 92.5
