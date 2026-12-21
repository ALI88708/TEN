"""Shared test hygiene.

TekSession tracks a process-wide active-session singleton. Tests start real
session objects with faked hardware, so a session that outlives its test (for
example a start thread that is still waiting for provisioning) must never make
the NEXT test fail with SessionAlreadyRunning.
"""
from __future__ import annotations

import pytest

from tek_runtime import session as _session


@pytest.fixture(autouse=True)
def _reset_active_session_singleton():
    yield
    _session._active_session = None
