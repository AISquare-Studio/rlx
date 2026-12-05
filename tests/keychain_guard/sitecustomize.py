"""Loaded by every Python child that inherits the suite's environment: conftest puts this
directory first on ``PYTHONPATH`` (``tests/conftest.py``'s ``keychain_guard``).

It installs ``rlx_keychain_guard``'s audit hook first, so a child can never run the real macOS
Keychain tool, another credential store's tool or (outside the native suites) a real agent
binary, nor open the developer's real home, which the environment names
(``RLX_TESTS_GUARDED_PATHS``, #54). It points the child's ``claude_accounts.KEYCHAIN_TOOL`` at
the fake named by ``RLX_TESTS_KEYCHAIN_TOOL`` when a test gives it one. Then, on its own, the
network guard (``rlx_network_guard``, #80), so a child reaches no host but this machine; and
the suite's machine (``rlx_machine_readings``, TP2), so a child reads the memory, load and
file events conftest gives the run, never this machine's. A bootstrap that fails says so
and never takes the Keychain guard with it. Not a test module.
"""

import importlib.util
import os
import runpy
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "rlx_keychain_guard", Path(__file__).with_name("rlx_keychain_guard.py")
)
if _spec is not None and _spec.loader is not None:
    guard = importlib.util.module_from_spec(_spec)
    sys.modules["rlx_keychain_guard"] = guard
    _spec.loader.exec_module(guard)
    guard.install()
    fake = os.environ.get(guard.FAKE_VAR)
    if fake:
        try:
            from aisquare.core import claude_accounts
        except ImportError:  # a child that doesn't run rlx
            pass
        else:
            claude_accounts.KEYCHAIN_TOOL = fake


# The network guard after the Keychain guard, and on its own: a bootstrap that fails (a
# platform's socket missing a method, #5290) must never leave a child without the Keychain
# guard. It says why on stderr, and the child runs on, without the network guard.
try:
    runpy.run_path(str(Path(__file__).with_name("network_guard_boot.py")))
except Exception as exc:
    sys.stderr.write(f"rlx test guard: the network guard did not install: {exc!r}\n")


# The suite's machine on its own too (TP2): a child's memory, load and fseventsd reads answer
# from the suite, never from this Mac. A failure says so on stderr and leaves both guards
# above in place.
try:
    _readings_spec = importlib.util.spec_from_file_location(
        "rlx_machine_readings", Path(__file__).with_name("rlx_machine_readings.py")
    )
    if _readings_spec is None or _readings_spec.loader is None:
        raise ImportError("rlx_machine_readings.py has no loader")
    _readings = importlib.util.module_from_spec(_readings_spec)
    sys.modules["rlx_machine_readings"] = _readings
    _readings_spec.loader.exec_module(_readings)
    _readings.install()
except Exception as exc:
    sys.stderr.write(f"rlx test guard: the suite's machine did not install: {exc!r}\n")
