"""A test bed URL that holds a user name or password, however spelt, goes nowhere (#82 round 2).

Reviewer #5246 on round 1: ``carries_userinfo`` read the host part as ``urlsplit`` does, but
urllib unquotes the host and ``http.client`` takes what follows the last ``:`` for a port. Four
forms got past it and leaked: a percent-encoded user and password (``user%3As3cr3t%40host``,
which urllib unquoted into the name it asked the resolver for), a ``/``, ``?`` or ``#`` inside
the password (an ``InvalidURL`` quoting ``s3c``), and a fullwidth commercial at (U+FF20: an
NFKC ``ValueError`` quoting the whole password). ``endpoint()`` took all four, so the secret
reached the hooks' gate detail, the agent's recall text, the descriptor refusal cache on disk
and the parked Doctor rows.

Each form here, the reviewer's four among them, is refused before any name is looked up (a
spy on ``socket.getaddrinfo`` that records and refuses), and no output says any part of the
secret: the gate, the recall the agent reads, the Doctor's rows, a request straight to the
transport, the logs, and every file under the test's home (the cache and the store).
"""

from __future__ import annotations

import json
import logging
import socket
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.doctor import names_a_command, ui_way
from aisquare.core import paths
from aisquare.models import CheckStatus, ClientReason
from aisquare.services import ci_augment, ci_client, ci_descriptor, ci_doctor, ci_recall
from aisquare.services.ci_contract import wire_session_id
from tests.ci_support import RUN, SESSION
from tests.stub_ci_server import StubCI, serve

pytestmark = pytest.mark.usefixtures("project_capture")

SECRET = "QzKj"
"""What no output may say: the start of every password below, and all a cut-short one leaves
in urllib's error (``nonnumeric port: 'QzKj'``). Upper and lower case: no id the store makes
up (lower-case base32 and hex) can hold it by chance, as ``s3c`` could."""

FORMS = {
    "user-and-password": "http://user:QzKj7Wv@127.0.0.1:1",
    "percent-encoded": "http://user%3AQzKj7Wv%40127.0.0.1:1",
    "a-slash-in-the-password": "http://user:QzKj/7Wv@127.0.0.1:1",
    "a-question-mark-in-the-password": "http://user:QzKj?7Wv@127.0.0.1:1",
    "a-hash-in-the-password": "http://user:QzKj#7Wv@127.0.0.1:1",
    "a-fullwidth-at": "http://user:QzKj7Wv\uff20127.0.0.1:1",
    "a-percent-encoded-fullwidth-at": "http://user:QzKj7Wv%EF%BC%A0127.0.0.1:1",
    "digits-then-a-slash": "http://user:123/QzKj7Wv@127.0.0.1:1",
    "a-user-alone": "http://QzKj7Wv@127.0.0.1:1",
    "a-password-alone": "http://:QzKj7Wv@127.0.0.1:1",
    "no-scheme": "user:QzKj7Wv@127.0.0.1:1",
    "unreadable": "http://[QzKj7Wv",
}
"""Every spelling of a user name or password the round-2 review found or implies."""

FRAGMENTS = (SECRET, "7Wv")
"""Both halves of every password above, either side of where a ``/``, ``?`` or ``#`` cuts it:
neither may be said (tester #5253: the row printed fragments)."""


@pytest.fixture
def looked_up(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every name resolution from here on: recorded, and refused, never sent to a resolver."""
    asked: list[tuple[Any, ...]] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        asked.append(args)
        raise socket.gaierror(socket.EAI_NONAME, "not looked up in this test")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return asked


@pytest.fixture(autouse=True)
def _never_this_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The recall tool snapshots the process's project, which must never be this checkout."""
    monkeypatch.chdir(tmp_path)


def _switched_on(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)


def _files_saying(root: Path, secret: str) -> list[str]:
    """Each file under ``root`` whose bytes hold ``secret``, with the bytes around it: the
    caches, the store, any log."""
    if not root.exists():
        return []
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        body = path.read_bytes()
        at = body.find(secret.encode())
        if at >= 0:
            found.append(f"{path.relative_to(root)}: {body[max(at - 80, 0) : at + 40]!r}")
    return found


@pytest.mark.parametrize("url", list(FORMS.values()), ids=list(FORMS))
def test_a_url_holding_a_user_name_or_password_is_never_looked_up_nor_said(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    looked_up: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _switched_on(monkeypatch, url)

    assert ci_client.carries_userinfo(url), "refused for what it may hold"
    assert ci_client.endpoint() == ""
    gate = ci_augment.gate()
    recall = ci_recall.collective_intelligence_recall("why", wire_session_id(SESSION))
    rows = ci_doctor.checks()
    direct = ci_client.exchange(f"{url}/ready", method="GET", deadline_ms=2_000)

    assert looked_up == [], "no name resolution at all"
    assert gate.reason is ClientReason.not_configured
    assert direct.reason is ClientReason.not_configured and direct.detail == ci_client.URL_REFUSED
    said = [
        gate.detail,
        json.dumps(recall, ensure_ascii=False),
        direct.detail,
        *(text or "" for row in rows for text in (row.detail, row.fix, row.ui_fix)),
        caplog.text,
    ]
    assert [text for text in said if any(part in text for part in FRAGMENTS)] == []
    for part in FRAGMENTS:
        assert _files_saying(paths.aisquare_home(), part) == [], "no cache, store or log"


@pytest.mark.parametrize("url", list(FORMS.values()), ids=list(FORMS))
def test_the_cli_s_doctor_and_the_hooks_never_say_it(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    looked_up: list[tuple[Any, ...]],
    runner: CliRunner,
) -> None:
    """Tester #5253's harness (manager #5255): ``rlx doctor``, ``doctor --json``, and the
    ``session-start`` and ``user-prompt-submit`` hooks with the test bed on, each read whole
    for either half of the password, as is every name asked of the resolver."""
    _switched_on(monkeypatch, url)

    def payload(**extra: object) -> str:
        return json.dumps({"session_id": SESSION, "cwd": str(tmp_path), **extra})

    ran = {
        "doctor": runner.invoke(app, ["doctor"]),
        "doctor --json": runner.invoke(app, ["doctor", "--json"]),
        "session-start": runner.invoke(
            app, ["hook", "session-start"], input=payload(source="startup")
        ),
        "user-prompt-submit": runner.invoke(
            app, ["hook", "user-prompt-submit"], input=payload(prompt="why did it leak")
        ),
    }

    assert {name: "Traceback" in result.output for name, result in ran.items()} == dict.fromkeys(
        ran, False
    )
    said = {
        name: [part for part in FRAGMENTS if part in result.output] for name, result in ran.items()
    }
    assert said == {name: [] for name in ran}, said
    assert [args for args in looked_up if any(part in repr(args) for part in FRAGMENTS)] == []
    for part in FRAGMENTS:
        assert _files_saying(paths.aisquare_home(), part) == []


@pytest.mark.parametrize(
    "url",
    [
        "https://ci.example/base",
        "https://ci.example/a@b",
        "http://127.0.0.1:8080",
        "HTTPS://ci.example",
        "http://[::1]:8080/v1",
    ],
    ids=["plain", "an-at-in-the-path", "loopback-with-a-port", "upper-case-scheme", "ipv6"],
)
def test_a_url_with_no_user_or_password_is_used_as_it_was(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
    assert ci_client.url_problem(url) == "" and ci_client.endpoint() == url


def test_a_url_with_no_scheme_and_no_user_is_named_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one refusal that still shows the URL: it holds nothing to hide."""
    _switched_on(monkeypatch, "ci.example/base")
    [row] = ci_doctor.checks()
    assert ci_client.url_problem("ci.example/base") == ci_client.NO_SCHEME
    assert row.detail.startswith("enabled, but ci.example/base is not a usable URL"), row.detail


# --- the refusal cache an earlier build wrote (MINOR 2) ------------------------------------------


@pytest.fixture
def old_refusal() -> Iterator[Path]:
    """A refusal as a build before #82 wrote it: the URL whole, password and all, beside a
    detail that quotes it."""
    path = paths.ci_descriptor_path(RUN).with_suffix(".refused.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    until = (datetime.now(tz=UTC) + timedelta(minutes=5)).isoformat()
    path.write_text(
        json.dumps(
            {
                "detail": "transport_error: nonnumeric port: 'QzKj'",
                "until": until,
                "endpoint": "http://user:QzKj7Wv@127.0.0.1:1",
            }
        ),
        encoding="utf-8",
    )
    yield path


@pytest.mark.parametrize("by", ["the hooks' gate", "the doctor"])
def test_a_refusal_cache_that_kept_the_url_whole_is_deleted_when_the_url_is_refused(
    by: str,
    old_refusal: Path,
    monkeypatch: pytest.MonkeyPatch,
    looked_up: list[tuple[Any, ...]],
) -> None:
    """Reviewer #5246, MINOR 2: reproduced with rc's build, then this one's, in one home: the
    file kept ``"endpoint": "http://user:s3cr3t@…"``. The first refusal of such a URL deletes
    it; a refusal against a clean URL stays."""
    clean = paths.ci_descriptor_path("run_other").with_suffix(".refused.json")
    clean.write_text(
        json.dumps(
            {
                "detail": "http 401",
                "until": "2099-01-01T00:00:00+00:00",
                "endpoint": "https://ci.example",
            }
        ),
        encoding="utf-8",
    )
    _switched_on(monkeypatch, "http://user:QzKj7Wv@127.0.0.1:1")

    if by == "the doctor":
        ci_doctor.checks()
    else:
        ci_augment.gate()

    assert not old_refusal.exists()
    assert clean.exists(), "a refusal with no user or password in it is kept"
    assert _files_saying(paths.aisquare_home(), SECRET) == []
    assert looked_up == []


def test_a_refusal_with_a_password_in_its_endpoint_is_deleted_on_read(old_refusal: Path) -> None:
    """Read for any base, the file goes, unread: what it says came from that URL."""
    now = datetime.now(tz=UTC)
    assert ci_descriptor._read_refusal(RUN, now, "https://ci.example") is None
    assert not old_refusal.exists()


def test_scrub_refusals_says_how_many_went(old_refusal: Path) -> None:
    assert ci_descriptor.scrub_refusals() == 1
    assert ci_descriptor.scrub_refusals() == 0


# --- the parked rows' fixes in the app (NITs) ----------------------------------------------------


@pytest.fixture
def stub() -> Iterator[StubCI]:
    yield from serve()


def _warnings(monkeypatch: pytest.MonkeyPatch, stub: StubCI) -> list[Any]:
    """Each parked test bed row that warns, across the states that make one."""
    rows = []
    states: list[dict[str, str | None]] = [
        {ci_client.URL_ENV_VAR: None},
        {ci_client.URL_ENV_VAR: "ci.example"},
        {ci_client.URL_ENV_VAR: "http://user:QzKj7Wv@127.0.0.1:1"},
        {ci_client.KEY_ENV_VAR: None},
        {ci_client.KEY_ENV_VAR: "a\nb"},
        {ci_client.RUN_ENV_VAR: None},
        {ci_client.RUN_ENV_VAR: "not-a-run"},
        {ci_client.URL_ENV_VAR: "http://127.0.0.1:9"},  # nothing answers: the endpoint row
    ]
    for state in states:
        _switched_on(monkeypatch, stub.url)
        for name, value in state.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        rows += [row for row in ci_doctor.checks() if row.status is CheckStatus.warn]
    return rows


def test_every_parked_row_s_export_fix_has_the_app_s_words(
    monkeypatch: pytest.MonkeyPatch, stub: StubCI
) -> None:
    """Reviewer #5246's NIT: the sibling rows' ``export …`` fixes had no ui_fix, and
    ``names_a_command`` did not know ``export``, so the app would show them as they are."""
    rows = _warnings(monkeypatch, stub)
    named = [row for row in rows if row.fix and names_a_command(row.fix)]
    assert len(named) >= 7, [row.detail for row in rows]
    assert [row.name for row in named if row.ui_fix is None] == []
    shown = [ui_way(row, {}) or "" for row in rows]
    assert [way for way in shown if names_a_command(way)] == []


def test_the_url_row_says_a_user_name_or_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer #5246's NIT: 'a user and password' for a URL with one of them."""
    _switched_on(monkeypatch, "http://QzKj7Wv@127.0.0.1:1")
    [row] = ci_doctor.checks()
    assert row.detail == (
        "enabled, but the test bed's URL can't be used: it holds a user name or password, or "
        "can't be read — every prompt records not_configured"
    )
    assert row.ui_fix == (
        "Give the test bed's URL without a user name or password, and its token as AISQUARE_CI_KEY"
    )


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("export AISQUARE_CI_URL=https://…", True),
        ("Check the server, or turn the test bed off: export AISQUARE_CI=0", True),
        ("export the report as a file", False),
        ("exported AISQUARE_CI_URL=x", False),
    ],
)
def test_the_doctor_s_command_pattern_knows_an_export(line: str, named: bool) -> None:
    assert names_a_command(line) is named
