import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emc3d.core.settings import Band, Settings  # noqa: E402
from emc3d.instruments.fpl import FPL  # noqa: E402
from emc3d.instruments.stepper import StepperBoard  # noqa: E402
from emc3d.sim import SimulatedLab  # noqa: E402


def small_settings() -> Settings:
    s = Settings()
    s.bands = [Band(30e6, 1e9, 120e3, 300e3, points=2001)]
    s.angle_start_deg, s.angle_stop_deg, s.angle_step_deg = 0.0, 355.0, 5.0
    s.heights_m = [1.0]
    s.polarisations = ["H"]
    s.settling_time_s = 0.0
    s.qp_dwell_s = 0.01
    s.search_dwell_s = 0.01
    s.speed_deg_s = 360.0
    s.accel_deg_s2 = 3600.0
    s.decel_deg_s2 = 3600.0
    return s


@pytest.fixture
def settings():
    return small_settings()


@pytest.fixture
def lab(settings):
    lab = SimulatedLab(settings)
    yield lab
    lab.close()


@pytest.fixture
def fpl(lab):
    f = FPL()
    f.connect(lab.host, lab.fpl_port)
    yield f
    f.close()


@pytest.fixture
def board(lab, settings):
    b = StepperBoard(settings)
    b.connect(lab.host, lab.board_port)
    yield b
    b.close()
