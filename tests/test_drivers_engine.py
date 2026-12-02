import math
import threading

import numpy as np
import pytest

from emc3d.core.models import Marker, Measurement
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
    settings.transducer = [[1e6, 10.0], [10e9, 10.0]]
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
    settings.transducer_source = "instrument"
    settings.instrument_transducer = "AF_TEST"       # +10 dB in the simulated FPL
    settings.transducer = [[1e6, 50.0], [10e9, 50.0]]  # must be ignored in this mode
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
    settings.transducer_source = "instrument"
    settings.instrument_transducer = ""
    with pytest.raises(InstrumentError, match="No transducer is active"):
        fpl.configure(settings)
    lab.fpl.trans_on = True
    fpl.configure(settings)                # keeps whatever is active
    assert fpl.active_transducer == "AF_TEST"
    settings.instrument_transducer = "NOPE"
    with pytest.raises(InstrumentError, match="Could not activate"):
        fpl.configure(settings)


def test_software_transducer_switches_the_instrument_one_off(lab, fpl, settings):
    lab.fpl.trans_on = True                # the situation behind the -222 error
    settings.transducer_source = "file"
    fpl.configure(settings)                # must not raise
    assert not lab.fpl.trans_on and fpl.level_offset_db == 0.0
