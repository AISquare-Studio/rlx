"""A test that swallows the guard's refusal, as a product's ``except OSError`` would: the run
must still fail it, naming the test and the host (tests/test_no_test_reaches_the_network.py).
Aimed only at TEST-NET-1. Not collected by the suite (``sample_*``)."""

import contextlib
import urllib.error
import urllib.request


def test_swallows_a_refusal() -> None:
    with contextlib.suppress(urllib.error.URLError):  # a product that reads usage and shrugs
        urllib.request.urlopen("http://192.0.2.1:9/", timeout=1)
