"""Support ``python -m aisquare``."""

import sys

if __name__ == "__main__" and sys.argv[1:3] == ["hook", "kimi-asks"]:
    # Before every Bash call of a native Kimi Code agent: the standard library only, never
    # the CLI, whose start costs seconds on a loaded machine
    # (``core.agent_adapters.kimi_asks``). Loaded from its file: importing it by name would
    # run its package's ``__init__``, which registers every adapter and imports pydantic.
    import importlib.util
    from pathlib import Path

    _file = Path(__file__).with_name("core") / "agent_adapters" / "kimi_asks.py"
    _spec = importlib.util.spec_from_file_location("_aisquare_kimi_asks", _file)
    if _spec is not None and _spec.loader is not None and _file.is_file():
        _module = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_module)
        sys.exit(_module.main(sys.argv[3:]))
    from aisquare.core.agent_adapters.kimi_asks import main as _kimi_asks  # no file: by name

    sys.exit(_kimi_asks(sys.argv[3:]))

from aisquare.cli.app import main
from aisquare.core import program

if __name__ == "__main__":
    main(prog_name=program.word())
