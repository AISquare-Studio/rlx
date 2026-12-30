"""The installed version of this CLI, resolved without the top-level package.

Load-bearing, not a stylistic split. The explainability SDK is distributed as
``aisquare`` and installs its own ``aisquare/__init__.py`` into the very
directory this package occupies; pip's RECORD for the two distributions
overlaps on exactly that one file and the last writer wins it without a
warning. Subpackages never collide, and an absent ``__init__.py`` just makes
``aisquare`` a PEP 420 namespace package where ``aisquare.cli`` still imports —
so ``from aisquare import __version__`` was the single import in the tree that
could not survive having the SDK installed alongside us. Distribution metadata
is immune to which ``__init__.py`` is on disk, and to there being none.

See ``tests/test_sdk_coexistence.py``, which pins the whole reduction.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

DISTRIBUTION = "aisquare-cli"

PRODUCT_NAME = "rlx"
"""The product's name, as its command is spelled (#133): the app window's title. The package,
the ``aisquare`` and ``asq`` commands and every other name are unchanged."""

PRODUCT_LOGO = r"r\x"
"""The product's logo, ``r\\x``: r, a backslash, x, in the terminal's own font (the owner,
2026-11-17, R23). The app's top-left corner draws it, where :data:`PRODUCT_NAME` was
(``cli.ui.sidebar.fleet_title``), and so does the small picture of the app in *What's new*
(``cli.ui.whats_new_scene``); everything else says rlx. Plain text, never markup."""

try:
    __version__ = version(DISTRIBUTION)
except PackageNotFoundError:  # pragma: no cover - only when running from a raw checkout
    __version__ = "0.0.0+uninstalled"
"""rlx's version: ``pyproject.toml``'s, as this install's metadata has it. The one place rlx
reads it (VR1, ``tests/test_one_place_sets_rlx_s_version.py``): everything else that knows or
shows rlx's version reads it here."""


def release_name(release: str | None = None) -> str:
    """How rlx names a release of itself to a person: ``rlx 0.10.2.1``. This install's
    (:data:`__version__`), or ``release`` when it is another's: an update, another instance,
    the install a move goes back to. Every place that shows rlx's version says it so (VR1)."""
    return f"{PRODUCT_NAME} {__version__ if release is None else release}"


__all__ = ["DISTRIBUTION", "PRODUCT_LOGO", "PRODUCT_NAME", "__version__", "release_name"]
