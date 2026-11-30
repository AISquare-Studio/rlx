"""A module fixture that reaches for the network before any test's window opens: the session's end
must fail on it (tests/test_no_test_reaches_the_network.py). Aimed only at TEST-NET-1. Not
collected by the suite (``sample_*``)."""

import contextlib
import socket

import pytest


@pytest.fixture(scope="module")
def reached() -> None:
    with contextlib.suppress(OSError):
        socket.create_connection(("192.0.2.1", 9), timeout=1)


def test_uses_a_module_fixture_that_reached(reached: None) -> None:
    assert reached is None
