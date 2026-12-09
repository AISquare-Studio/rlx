"""Run by the suite's ``.pth`` (``rlx_network_guard.PTH_LINE``) in every Python of the venv whose
environment names this file (``RLX_TESTS_NETWORK_GUARD``): a ``python -E`` or ``-I`` child too,
which skips ``PYTHONPATH`` and so this directory's ``sitecustomize``. It installs the network
guard (``rlx_network_guard``), once. Not a test module, and nothing outside a test run sets the
variable."""

import importlib.util
import sys
from pathlib import Path

if "rlx_network_guard" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "rlx_network_guard", Path(__file__).with_name("rlx_network_guard.py")
    )
    if _spec is not None and _spec.loader is not None:
        _guard = importlib.util.module_from_spec(_spec)
        sys.modules["rlx_network_guard"] = _guard
        _spec.loader.exec_module(_guard)
sys.modules["rlx_network_guard"].install()
