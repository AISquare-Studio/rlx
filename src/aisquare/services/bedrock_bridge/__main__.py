"""``python -m aisquare.services.bedrock_bridge serve|token <slot directory>``.

``serve`` is the bridge process (``lifecycle`` starts it, detached). ``token`` is the slot's
``apiKeyHelper``: it makes sure the bridge runs and prints the local token. Neither takes a
key on its command line or from its environment.
"""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("serve", "token"):
        sys.stderr.write("the bridge takes serve or token, then a slot's folder\n")
        return 2
    verb, place = argv[0], Path(argv[1])
    if verb == "token":
        from aisquare.services.bedrock_bridge import lifecycle

        status, out, err = lifecycle.helper_token(place)
        sys.stdout.write(out)
        sys.stderr.write(err)
        return status
    from aisquare.services.bedrock_bridge import server, slot_files

    try:
        return server.serve_slot(place)
    except Exception as exc:  # never a traceback: its text is the exception's, said by kind
        slot_files.log_line(place, f"the bridge failed: {type(exc).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
