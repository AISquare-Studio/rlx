"""A Kimi account's plan cell: its membership tier, read from Kimi's ``/me`` (#106).

The Accounts page and ``accounts list``/``usage`` show every account's plan: Claude's
``max 5x``/``max 20x``, Codex's ``plus``, and a Kimi account's tier — ``Kimi Ultra`` — which
``GET /coding/v1/me`` names as ``user_level_name``. ``/me`` also answers the person's email,
nickname, ids and avatar: rlx reads the level's name alone and keeps nothing else
(``claude_kimi.plan_tier``). It is asked beside a usage read Kimi answered, at most once a day
per key (``refresh_plan``), and a key that changed is asked again; until a tier is read, or when
``/me`` names none, the cell says the brand, ``Kimi Code``.

Every key here is a fake ``sk-kimi-test-…``; every request goes to a scripted Kimi.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.services import claude_accounts as service
from tests.test_codex_device_sign_in import _claude_installed
from tests.test_kimi_accounts_usage import KIMI_401, _kimi_slot, _usages

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

#: ``/me`` as it answered a Kimi Code Console key (2026-12-04), its personal fields made up.
ME = {
    "id": "u-0000-made-up",
    "email": "person@example.com",
    "nickname": "made-up nickname",
    "avatar": "https://example.com/avatar.png",
    "user_level": 30,
    "user_level_name": "Ultra",
}
PERSONAL = ("u-0000-made-up", "person@example.com", "made-up nickname", "avatar.png")


class _Kimi:
    """A scripted Kimi: ``/usages`` and ``/me`` by key, every request kept (path, key)."""

    def __init__(
        self,
        usages: Mapping[str, Any],
        me: Mapping[str, Any],
    ) -> None:
        self.usages = dict(usages)
        self.me = dict(me)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        key = headers["Authorization"].removeprefix("Bearer ")
        path = url.rsplit("/", 1)[-1]
        self.calls.append((path, key))
        table = self.usages if path == "usages" else self.me
        answer = table.get(key, KIMI_401)
        if isinstance(answer, tuple):
            return answer
        if isinstance(answer, bytes):
            return 200, answer
        return 200, json.dumps(answer).encode()

    def asked(self, path: str) -> int:
        return sum(1 for asked, _key in self.calls if asked == path)


def _read(account: Any, kimi: _Kimi, now: datetime = NOW) -> None:
    reading = claude_kimi.account_usage(account, now=now, fetch=kimi)
    assert reading is not None


def test_the_plan_cell_says_the_tier_me_names_and_rlx_keeps_nothing_else_of_it(
    fake_home: Path,
) -> None:
    account = _kimi_slot("a")
    assert claude_kimi.plan_label(account) == "Kimi Code"  # no tier read yet: the brand
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4, now=NOW)}, {"sk-kimi-test-a": ME})

    _read(account, kimi)

    assert kimi.asked("me") == 1
    assert claude_kimi.plan_label(account) == "Kimi Ultra"
    assert core.kind(account.agent).subscription(account) == "Kimi Ultra"  # the plan cell's
    kept = (account.config_dir / claude_kimi.PLAN_FILE).read_text(encoding="utf-8")
    assert sorted(json.loads(kept)) == ["digest", "read_at", "tier"]
    assert not [word for word in (*PERSONAL, "sk-kimi-test-a") if word in kept]
    assert json.loads(kept)["digest"] == core.provider_fingerprint(account)


def test_me_is_asked_once_a_day_per_key_and_again_for_a_new_key(fake_home: Path) -> None:
    account = _kimi_slot("a")
    usages = {key: _usages(0.4, now=NOW) for key in ("sk-kimi-test-a", "sk-kimi-test-b")}
    pro = {**ME, "user_level_name": "Allegretto"}
    kimi = _Kimi(usages, {"sk-kimi-test-a": ME, "sk-kimi-test-b": pro})

    _read(account, kimi)
    _read(account, kimi, NOW + timedelta(hours=23))
    assert kimi.asked("usages") == 2 and kimi.asked("me") == 1  # a day's tier stands

    _read(account, kimi, NOW + timedelta(days=1, minutes=1))
    assert kimi.asked("me") == 2

    # A new key may be another membership: the old tier is not its, and /me is asked again.
    (account.config_dir / claude_provider.KEY_FILE).write_text("sk-kimi-test-b\n")
    assert claude_kimi.plan_label(account) == "Kimi Code"
    _read(account, kimi, NOW + timedelta(days=1, minutes=2))
    assert kimi.asked("me") == 3 and claude_kimi.plan_label(account) == "Kimi Allegretto"


@pytest.mark.parametrize(
    "answer",
    [
        404,
        KIMI_401,
        b"<html>not json</html>",
        {**ME, "user_level_name": None},
        {**ME, "user_level_name": "[bold red]Ultra[/]"},
        {**ME, "user_level_name": "a sentence far longer than any tier is"},
        ["not", "an", "object"],
    ],
)
def test_a_me_that_names_no_tier_leaves_the_brand_and_is_asked_again_a_day_later(
    fake_home: Path, answer: Any
) -> None:
    account = _kimi_slot("a")
    me = (answer, b"") if isinstance(answer, int) else answer
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4, now=NOW)}, {"sk-kimi-test-a": me})

    _read(account, kimi)
    _read(account, kimi, NOW + timedelta(hours=2))

    assert claude_kimi.plan_label(account) == "Kimi Code"
    assert kimi.asked("me") == 1  # recorded as none: not asked at every read


def test_a_tier_named_kimi_is_not_said_twice(fake_home: Path) -> None:
    account = _kimi_slot("a")
    kimi = _Kimi(
        {"sk-kimi-test-a": _usages(0.4, now=NOW)},
        {"sk-kimi-test-a": {**ME, "user_level_name": "Kimi Pro"}},
    )
    _read(account, kimi)
    assert claude_kimi.plan_label(account) == "Kimi Pro"


def test_a_read_kimi_did_not_answer_asks_no_me(fake_home: Path) -> None:
    """A refused key (or no answer) is no reading: the one request it made is the usage read."""
    account = _kimi_slot("a")
    kimi = _Kimi({"sk-kimi-test-a": KIMI_401}, {"sk-kimi-test-a": ME})
    _read(account, kimi)
    assert kimi.asked("me") == 0 and claude_kimi.plan_label(account) == "Kimi Code"


def test_the_cli_tables_show_the_tier_and_the_month_in_the_pages_columns(
    fake_home: Path, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``accounts usage`` and ``accounts list --usage``: the Kimi month in the month column (no
    spill line), its week ``—``, and its tier in the plan column, as the page's row says."""
    _claude_installed(monkeypatch)
    account = _kimi_slot("a")
    now = service._now()
    kimi = _Kimi({"sk-kimi-test-a": _usages(0.4, month=0.6, now=now)}, {"sk-kimi-test-a": ME})
    monkeypatch.setattr(service, "http_get", kimi)

    usage = runner.invoke(app, ["accounts", "usage", "--refresh"], env={"COLUMNS": "1000"})
    listed = runner.invoke(app, ["accounts", "list", "--usage"], env={"COLUMNS": "1000"})

    # `accounts usage` in the page's order; `accounts list` keeps its plan where it always had it,
    # before the hooks (a Claude-only listing is what it was), and adds the month after the week.
    for result, columns, cells in (
        (usage, r"session used +week used +month used +plan", r"{five} +— +{month} +Kimi Ultra"),
        (
            listed,
            r"plan +hooks +session used +week used +month used",
            r"Kimi Ultra .*{five} +— +{month}",
        ),
    ):
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        header = next(line for line in lines if "session used" in line)
        assert re.search(columns, header), header
        (row,) = [line for line in lines if line.lstrip().startswith(f"{account.slot} ")]
        # Its five hours, its week (none: a dim dash), its month, its tier.
        said = cells.format(five=r"40% · resets in 2h \(.*\)", month=r"60% · resets in 20d \(.*\)")
        assert re.search(said, row), row
        assert not [line for line in lines if line.strip().startswith("month ")], lines
    assert kimi.asked("me") == 1  # the second command's read is the cache's
