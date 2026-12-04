"""A test that reads the explainability proxy's port on this machine past its seam and swallows
what it gets, as ``probe_proxy`` would: the run must still fail it, naming the port and the seam to
stub (tests/test_no_test_reaches_the_network.py, CI9). Refused before the connect, so a real proxy
there is never read. Not collected by the suite (``sample_*``)."""

import contextlib
import urllib.error
import urllib.request


def test_reads_the_proxy_port() -> None:
    with contextlib.suppress(urllib.error.URLError):  # a health read that shrugs, past the stub
        urllib.request.urlopen("http://127.0.0.1:9090/health", timeout=1)
