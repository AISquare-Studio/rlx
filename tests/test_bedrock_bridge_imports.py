"""What the process that reads the Bedrock key loads: rlx's own code, the standard library and
the OS trust store's package, and nothing else, as docs/amazon-ergo.md says."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests.bedrock_fake import FAKE_KEY

TRUST = {"truststore", "certifi"}
"""What ``core.tls`` verifies Bedrock's certificate with: the OS trust store, or certifi's bundle
for an interpreter that cannot import truststore."""

SERVE = """
import sys

began = set(sys.modules)  # what this Python loads for itself (a .pth of setuptools', say)
import json
from importlib.metadata import packages_distributions
from pathlib import Path

from aisquare.core import tls
from aisquare.services.bedrock_bridge import (
    __main__, converse, eventstream, keycheck, messages, server, slot_files, upstream
)

tls.ssl_context()
key = slot_files.read_key(Path(sys.argv[1]))
tops = {name.partition(".")[0] for name in set(sys.modules) - began}
packages = packages_distributions()
other = [t for t in tops if t in packages and t not in sys.stdlib_module_names and t != "aisquare"]
print(json.dumps({"key": key, "other": sorted(other)}))
"""


def test_the_process_that_reads_the_key_loads_only_rlx_the_library_and_the_trust_store(
    tmp_path: Path,
) -> None:
    """Started as the bridge is (``-E -P``): what it serves with, its TLS context and a
    request's key read load no third-party package but the trust store's."""
    key = tmp_path / "ergo.key"
    key.write_text(FAKE_KEY + "\n", encoding="utf-8")
    ran = subprocess.run(
        [sys.executable, "-E", "-P", "-c", SERVE, str(key)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout)
    assert said["key"] == FAKE_KEY  # the read went through the rule
    assert set(said["other"]) <= TRUST, said["other"]
