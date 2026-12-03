import math
import threading

import numpy as np
import pytest

from emc3d.core.models import Marker, Measurement
from emc3d.core.settings import Transducer
from emc3d.engine import Aborted, Callbacks, FinalMeasurement, PreScan
from emc3d.instruments.link import InstrumentError
from emc3d.instruments.stepper import StepperError, frame, unframe


def test_frame_matches_protocol_example():
    assert frame("MOVE 1000") == "MOVE 1000*725B34E2"
    assert unframe("MOVE 1000*725B34E2") == ("MOVE 1000", True)
    assert unframe("MOVE 1000*00000000")[1] is False


def test_fpl_idn_and_sweep(fpl, settings):
    assert "FPL1003" in fpl.idn
    fpl.configure(settings)
    f, pk, av = fpl.sweep(settings.bands[0])
    assert len(f) == len(pk) == len(av) == 2001
    assert f[0] == 30e6 and f[-1] == 1e9
    assert pk.max() > av.max() - 1


def test_fpl_reports_instrument_errors(fpl, lab):
    fpl.write("BOGUS:CMD 1")
    with pytest.raises(InstrumentError):
        fpl.check("test")


def test_board_connect_applies_parameters(board, lab, settings):
    p = lab.board.params
    assert p["VREF"] == settings.vref_mv
    assert p["SPEED"] == round(settings.speed_deg_s * settings.steps_per_deg)
    assert lab.board.en == 1


def test_board_move_zero_and_angle(board, lab):
    board.move_to_deg(90.0)
    assert board.angle_deg == pytest.approx(90.0, abs=0.01)
    assert lab.world.pos_steps == 12000
    board.zero()
    assert board.angle_deg == 0 and lab.world.pos_steps == 0


def test_board_abort(board, lab, settings):
    settings.speed_deg_s = 10.0
    lab.board.time_scale = 1.0
    board.apply_parameters()
    ev = threading.Event()
    threading.Timer(0.3, ev.set).start()
    with pytest.raises(StepperError):
        board.move_to_deg(300.0, ev)
    assert board.angle_deg < 300.0


def test_prescan_finds_emitters(lab, fpl, board, settings):
    asked = []
    cb = Callbacks(ask_operator=lambda msg: asked.append(msg) or True)
    m = Measurement(settings)
    PreScan(settings, fpl, board, cb).run(m)
    assert len(asked) == 1 and "horizontal" in asked[0]
    (s,) = m.sets
    assert len(s.angles) == 72
    # emitter at 150 MHz, worst-case angle 130 deg
    mk = m.marker_at(149e6, 151e6)
    assert mk.angle_deg == 130.0
    assert mk.peak_dbuvm > 25
    # table returned to start angle
    assert board.angle_deg == 0


def test_transducer_is_applied(lab, fpl, board, settings):
    settings.transducers = [Transducer("AF", "file", [[1e6, 10.0], [10e9, 10.0]])]
    settings.angle_stop_deg = 40.0
    m = Measurement(settings)
    PreScan(settings, fpl, board, Callbacks()).run(m)
    mk = m.marker_at(44e6, 46e6)
    assert 45 < mk.peak_dbuvm < 50  # 38 dBuV emitter + 10 dB factor, noise margin


def test_prescan_abort_keeps_partial_data(lab, fpl, board, settings):
    ev = threading.Event()
    count = {"n": 0}

    def on_trace(*a):
        count["n"] += 1
        if count["n"] == 3:
            ev.set()

    m = Measurement(settings)
    with pytest.raises((Aborted, StepperError)):
        PreScan(settings, fpl, board, Callbacks(on_trace=on_trace), ev).run(m)
    assert len(m.sets[0].angles) == 3


def test_final_measurement_search_and_qp(lab, fpl, board, settings):
    m = Measurement(settings)
    PreScan(settings, fpl, board, Callbacks()).run(m)
    mk = m.marker_at(432e6, 435e6)  # 433.92 MHz emitter, worst angle 250
    m.markers = [mk]
    # pre-scan angle is deliberately off by 5 degrees; the +/-N search must recover it
    mk.angle_deg = 245.0
    settings.search_range_deg, settings.search_step_deg = 10.0, 2.5
    FinalMeasurement(settings, fpl, board, Callbacks()).run(m)
    assert mk.qp_angle_deg == 250.0
    assert math.isfinite(mk.qp_dbuvm)
    assert mk.qp_dbuvm < mk.peak_dbuvm + 1  # QP detector reads <= peak
    settings.limit = [[30e6, 30.0, float("nan")], [1e9, 30.0, float("nan")]]
    assert m.margin_db(mk) == pytest.approx(30.0 - mk.qp_dbuvm)


def test_final_measurement_prompts_per_antenna_change(lab, fpl, board, settings):
    asked = []
    m = Measurement(settings)
    m.markers = [Marker(150e6, "V", 2.0, 130.0, 30.0), Marker(150e6, "H", 1.0, 130.0, 30.0),
                 Marker(433.92e6, "H", 1.0, 250.0, 30.0)]
    settings.search_range_deg = 0
    FinalMeasurement(settings, fpl, board, Callbacks(ask_operator=lambda t: asked.append(t) or True)).run(m)
    assert len(asked) == 2  # H 1 m (two markers), then V 2 m
    assert "horizontal" in asked[0] and "vertical" in asked[1]
    assert all(x.has_qp for x in m.markers)


def test_fpl_falls_back_when_dbuv_is_refused(lab, fpl, settings):
    """Some instrument states reject UNIT:POW DBUV (error -222); readings are then converted."""
    lab.fpl.reject_dbuv = True
    lab.fpl.unit = "DBM"
    fpl.configure(settings)
    assert fpl.level_offset_db == 107.0 and "converting" in fpl.unit_note
    _f, pk, _a = fpl.sweep(settings.bands[0])
    assert 25 < pk.max() < 45      # emitters are 27-38 dBuV, not -80 dBm
    lab.fpl.unit = "WATT"
    with pytest.raises(InstrumentError):
        fpl.configure(settings)


def test_instrument_transducer_is_used_and_not_added_twice(lab, fpl, board, settings):
    settings.transducers = [Transducer("AF_TEST", "instrument")]   # +10 dB in the simulated FPL
    settings.angle_stop_deg = 40.0
    assert fpl.transducer_catalog() == ["AF_TEST", "CABLE_X"]
    m = Measurement(settings)
    PreScan(settings, fpl, board, Callbacks()).run(m)
    assert lab.fpl.trans_on and fpl.active_transducer == "AF_TEST"
    assert not any(c.startswith(("UNIT:POW", "CALC:UNIT:POW")) and "?" not in c for c in lab.fpl.log)
    mk = m.marker_at(44e6, 46e6)          # 38 dBuV emitter + 10 dB from the instrument
    assert 45 < mk.peak_dbuvm < 50
    assert m.info["transducer"] == "AF_TEST"


def test_instrument_transducer_keep_active_and_missing(lab, fpl, settings):
    settings.transducers = [Transducer("", "instrument")]
    with pytest.raises(InstrumentError, match="No transducer is active"):
        fpl.configure(settings)
    lab.fpl.trans_on = True
    fpl.configure(settings)                # keeps whatever is active
    assert fpl.active_transducer == "AF_TEST"
    settings.transducers = [Transducer("NOPE", "instrument")]
    with pytest.raises(InstrumentError, match="does not accept the transducer name"):
        fpl.configure(settings)


def test_software_transducer_switches_the_instrument_one_off(lab, fpl, settings):
    lab.fpl.trans_on = True                # the situation behind the -222 error
    settings.transducers = [Transducer("Cable", "file", [[1e6, 2.0], [10e9, 2.0]])]
    fpl.configure(settings)                # must not raise
    assert not lab.fpl.trans_on and fpl.level_offset_db == 0.0


def test_several_transducers_are_summed_with_frequency_ranges():
    from emc3d.core.settings import Settings
    s = Settings(transducers=[
        Transducer("Biconical", "file", [[30e6, 10.0], [200e6, 10.0]], 30e6, 200e6),
        Transducer("Logper", "file", [[200e6, 20.0], [1e9, 20.0]], 200e6, 1e9),
        Transducer("Cable", "file", [[1e6, 2.0], [10e9, 2.0]]),
        Transducer("Off", "file", [[1e6, 99.0], [10e9, 99.0]], enabled=False),
        Transducer("Preamp", "instrument"),            # applied by the FPL, not by the software
    ])
    assert s.transducer_factor(100e6) == pytest.approx(12.0)
    assert s.transducer_factor(500e6) == pytest.approx(22.0)
    assert s.transducer_factor(20e6) == pytest.approx(2.0)      # only the cable below the biconical range
    f = np.array([100e6, 500e6])
    assert s.transducer_factor(f) == pytest.approx([12.0, 22.0])
    assert s.transducer_factor(np.array([1e6, 2e6])) == pytest.approx([2.0, 2.0])
    assert s.transducer_names("AF_REAL") == "Biconical, Logper, Cable, Preamp"
    assert Settings(transducers=[Transducer("", "instrument")]).transducer_names("AF_REAL") == "AF_REAL"


def test_software_and_instrument_transducers_combine(lab, fpl, board, settings):
    settings.transducers = [Transducer("AF_TEST", "instrument"),                     # +10 dB in the FPL
                            Transducer("Cable", "file", [[1e6, 3.0], [10e9, 3.0]])]  # +3 dB in the software
    settings.angle_stop_deg = 40.0
    m = Measurement(settings)
    PreScan(settings, fpl, board, Callbacks()).run(m)
    mk = m.marker_at(44e6, 46e6)           # 38 dBuV emitter + 10 + 3 dB
    assert 48 < mk.peak_dbuvm < 53
    assert m.info["transducer"] == "AF_TEST, Cable"


def test_transducer_validation():
    from emc3d.core.settings import Settings
    s = Settings(transducers=[Transducer("A", "instrument"), Transducer("", "instrument"),
                              Transducer("C", "file"), Transducer("D", "file", [[1e6, 1.0]], 5e6, 2e6)])
    errs = " ".join(s.validate())
    assert "each one needs a name" in errs and "'C' has no data" in errs and "'D'" in errs
    ok = Settings(transducers=[Transducer("A", "instrument"), Transducer("B", "instrument")])
    assert ok.validate() == []


def test_old_settings_files_are_migrated():
    from emc3d.core.settings import Settings
    old = Settings().to_dict()
    old.pop("transducers")
    old.update(transducer_source="file", transducer_name="Old AF", transducer=[[30e6, 5.0], [1e9, 9.0]])
    s = Settings.from_dict(old)
    assert [t.name for t in s.transducers] == ["Old AF"] and s.transducers[0].points[1] == [1e9, 9.0]
    old.update(transducer_source="instrument", instrument_transducer="AF1")
    t = Settings.from_dict(old).transducers[0]
    assert (t.source, t.name) == ("instrument", "AF1")
    old.update(transducer_source="none")
    assert Settings.from_dict(old).transducers == []


def test_several_fpl_transducers_are_active_together(lab, fpl, board, settings):
    settings.transducers = [Transducer("AF_TEST", "instrument"),      # +10 dB in the FPL
                            Transducer("CABLE_X", "instrument"),      # +3 dB in the FPL
                            Transducer("Preamp", "file", [[1e6, -2.0], [10e9, -2.0]])]   # -2 dB in the software
    settings.angle_stop_deg = 40.0
    m = Measurement(settings)
    PreScan(settings, fpl, board, Callbacks()).run(m)
    assert lab.fpl.trans_active == {"AF_TEST", "CABLE_X"}
    assert not any(c.startswith(("UNIT:POW", "CALC:UNIT:POW")) and "?" not in c for c in lab.fpl.log)
    mk = m.marker_at(44e6, 46e6)           # 38 dBuV emitter + 10 + 3 - 2
    assert 46 < mk.peak_dbuvm < 51
    assert m.info["transducer"] == "AF_TEST, CABLE_X, Preamp"


def test_instrument_that_allows_only_one_transducer_gives_a_clear_error(lab, fpl, settings):
    lab.fpl.single_transducer = True
    settings.transducers = [Transducer("AF_TEST", "instrument"), Transducer("CABLE_X", "instrument")]
    with pytest.raises(InstrumentError, match="did not keep the transducer 'AF_TEST'"):
        fpl.configure(settings)


def test_software_mode_switches_all_fpl_transducers_off(lab, fpl, settings):
    lab.fpl.trans_active = {"AF_TEST", "CABLE_X"}
    settings.transducers = []
    fpl.configure(settings)                # must not raise (a unit change is refused while one is active)
    assert lab.fpl.trans_active == set()
