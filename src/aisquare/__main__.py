"""Support ``python -m aisquare``."""

import sys

if __name__ == "__main__" and sys.argv[1:3] == ["hook", "kimi-asks"]:
    # Before every Bash call of a native Kimi Code agent: the standard library only, never
    # the CLI, whose start costs seconds on a loaded machine (``core.kimi_asks``).
    from aisquare.core.kimi_asks import main as _kimi_asks

    sys.exit(_kimi_asks(sys.argv[3:]))

from aisquare.cli.app import main

if __name__ == "__main__":
    main(prog_name="aisquare")
