"""The models Kimi Code can be given as the one choice for every agent (``services.one_model``).

Kimi Code writes the models of the account a home is signed in to into its ``config.toml``
(``[models."kimi-code/…"]``, each with the name it shows), at the sign-in and whenever it
refreshes them, and refuses to run one that is not there. It has no name for the latest.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from aisquare.core import regular_files
from aisquare.core.agent_adapters import kimi_config
from aisquare.core.agent_adapters.types import ModelOffer, NativeChoice


def _first_text(table: dict[str, object], *names: str) -> str | None:
    return next((v for n in names if isinstance(v := table.get(n), str) and v), None)


def _tail(model: str) -> str:
    """``k3.1-pro`` for ``kimi-code/k3.1-pro``: a session reports either."""
    return model.strip().lower().rpartition("/")[2]


class KimiModels:
    """Kimi Code's ``AgentAdapter.model_list``: the models of ``config``, a home's settings
    file, ``default`` the one rlx starts it on."""

    def __init__(self, config: str, default: str) -> None:
        self._config = config
        self.start = NativeChoice(model=default)

    def _list(self, home: Path) -> dict[str, str]:
        """``home``'s models with the name each shows, in its file's order; ``{}`` for none."""
        try:
            found = kimi_config.settings(regular_files.read_regular_text(home / self._config)).get(
                "models"
            )
        except (OSError, UnicodeError, ValueError):
            return {}
        named: dict[str, str] = {}
        for model, table in (found if isinstance(found, dict) else {}).items():
            if isinstance(table, dict):
                over = table.get("overrides")
                own = (
                    _first_text(over, "display_name", "displayName")
                    if isinstance(over, dict)
                    else None
                )
                label = own or _first_text(table, "display_name", "displayName")
                named[str(model)] = label or str(model).rpartition("/")[2]
        return named

    def offers(self, homes: Sequence[Path]) -> tuple[ModelOffer, ...]:
        every: dict[str, str] = {}
        for home in homes:
            for model, label in self._list(home).items():
                every.setdefault(model, label)
        return tuple(ModelOffer(model, label) for model, label in every.items())

    def efforts(self, name: str, homes: Sequence[Path]) -> tuple[str, ...]:
        return ()  # rlx gives Kimi Code no effort

    def asked(self, name: str, home: Path | None) -> str | None:
        return name

    def can_ask(self, name: str, home: Path) -> bool:
        return name in self._list(home)

    def meets(self, name: str, runs: str, home: Path | None) -> bool:
        return _tail(name) == _tail(runs)

    def wrote(self, transcript: Path, since: datetime) -> str | None:
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.latest_model(transcript, since)

    def whole(self, name: str, given: str | None) -> bool:
        return True

    def refused(self, error: str | None, message: str | None) -> bool:
        return "is not configured in config.toml" in (message or "")

    def later(self, model: str, than: str) -> bool:
        return False  # it has no name for the latest

    def shown(self, model: str, homes: Sequence[Path] = ()) -> str:
        """The name a home's own list gives it, else its id's last part."""
        for home in homes:
            for listed, label in self._list(home).items():
                if _tail(listed) == _tail(model):
                    return label
        return model.rpartition("/")[2]
