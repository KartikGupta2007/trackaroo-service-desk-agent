import random

import pytest

from support import mock


@pytest.fixture(autouse=True)
def fresh_tools():
    """Fresh in-process mock-tools state: no failures, no delay, seeded randomness."""
    mock.cfg.failure_rate, mock.cfg.min_delay_ms, mock.cfg.max_delay_ms = 0.0, 0, 0
    mock.cfg.rng = random.Random(7)
    mock.load_state()
