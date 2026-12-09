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
    # Tester #5322 on round 2 (A12, A13, A19), each of which round 2 let through:
    "a-slash-before-the-password": "http://user:/QzKj7Wv@127.0.0.1:1",
    "encoded-twice": "http://user%253AQzKj7Wv%2540127.0.0.1:1",
    "a-slash-in-the-user": "http://us/QzKj7Wv@127.0.0.1:1",
    # Reviewer #5325 on round 2 (MINOR 2): a '/' before the user, which the RFC reads as a path.
    "a-slash-before-the-user": "http://dom/user:QzKj7Wv@127.0.0.1:1",
    "a-third-slash": "http:///user:QzKj7Wv@127.0.0.1:1",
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
    assert direct.reason is ClientReason.not_configured
    assert direct.detail == ci_client.refusal(url) != ""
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
        "http://127.0.0.1:8080",
        "HTTPS://ci.example",
        "http://[::1]:8080/v1",
        "http://ci_bed:8080/v1",
        "https://ci.example/a%20b",
    ],
    ids=[
        "plain",
        "loopback-with-a-port",
        "upper-case-scheme",
        "ipv6",
        "a-compose-service",
        "an-encoded-space-in-the-path",
    ],
)
def test_a_url_with_no_user_or_password_is_used_as_it_was(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
    assert ci_client.url_problem(url) == "" and ci_client.endpoint() == url


def test_a_url_with_no_scheme_is_refused_without_being_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 3 (manager on tester #5322): no row shows the test bed's URL, a refused one least
    of all; the scheme row says 'the test bed's URL'."""
    _switched_on(monkeypatch, "ci.example/PathQzKj")
    [row] = ci_doctor.checks()
    assert ci_client.url_problem("ci.example/PathQzKj") == ci_client.NO_SCHEME
    assert row.detail == (
        "enabled, but the test bed's URL is not a usable URL — it needs an http(s):// scheme; "
        "every prompt records not_configured"
    )


@pytest.mark.parametrize(
    "url",
    ["http:/QzKj7Wv", "http:/user:QzKj7Wv", "QzKj7Wv.example/x", "ftp://QzKj7Wv.example"],
    ids=["one-slash", "one-slash-and-a-colon", "no-scheme", "another-scheme"],
)
def test_the_scheme_row_never_prints_a_url_that_did_not_pass(
    url: str, monkeypatch: pytest.MonkeyPatch, looked_up: list[tuple[Any, ...]]
) -> None:
    """Reviewer #5325's MINOR 2: the scheme row printed ``http:/…`` whole through
    ``_display_url``. A URL that did not pass is never shown, whatever its shape."""
    _switched_on(monkeypatch, url)
    rows = ci_doctor.checks()
    assert ci_client.endpoint() == "" and looked_up == []
    said = [text or "" for row in rows for text in (row.detail, row.fix, row.ui_fix)]
    assert [text for text in said if SECRET in text] == [], said


@pytest.mark.parametrize(
    "url",
    ["http://QzKj7Wv\uff20127.0.0.1:1", "http://QzKj7Wv%EF%BC%A0127.0.0.1:1"],
    ids=["fullwidth-at", "fullwidth-at-encoded"],
)
def test_a_fullwidth_at_is_an_at_once_folded(url: str) -> None:
    """Reviewer #5325's NIT 3: nothing pinned the NFKC fold (a no-NFKC build passed every
    test). U+FF20, as it is or percent-encoded, is an '@' to urllib once it folds the host
    (its check raised an error naming it): refused as one, and by nothing else but the fold."""
    assert "@" not in url and "%40" not in url
    assert ci_client.url_problem(url) == ci_client.CREDENTIALS


def test_a_url_that_passes_is_shown_and_kept_as_its_host_and_port_alone(
    monkeypatch: pytest.MonkeyPatch, looked_up: list[tuple[Any, ...]]
) -> None:
    """Round 3: the rows and the refusal cache name a passed URL by its ``host:port``, never
    its path (which a base URL may carry) nor anything else of it."""
    url = "http://127.0.0.1:9/PathQzKj"  # nothing listens: the probes are refused at once
    _switched_on(monkeypatch, url)
    monkeypatch.setattr(socket, "getaddrinfo", _loopback_only(looked_up))

    rows = ci_doctor.checks()
    ci_augment.gate()  # writes the refusal the dead endpoint earns

    assert ci_client.host_port(url) == "127.0.0.1:9"
    assert rows[0].detail.startswith("enabled for 127.0.0.1:9, run "), rows[0].detail
    said = [text or "" for row in rows for text in (row.detail, row.fix, row.ui_fix)]
    assert [text for text in said if "PathQzKj" in text] == []
    assert _files_saying(paths.aisquare_home(), "PathQzKj") == []
    refused = json.loads(
        paths.ci_descriptor_path(RUN).with_suffix(".refused.json").read_text(encoding="utf-8")
    )
    assert refused["endpoint"] == "127.0.0.1:9"


def _loopback_only(asked: list[tuple[Any, ...]]) -> Any:
    """A resolver that answers loopback addresses alone and refuses, recording, every name."""
    real = socket.getaddrinfo

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host in ("127.0.0.1", "::1"):
            return real(host, *args, **kwargs)
        asked.append((host, *args))
        raise socket.gaierror(socket.EAI_NONAME, "not looked up in this test")

    return resolve


def test_this_build_keeps_no_refusal_for_a_url_it_refused() -> None:
    now = datetime.now(tz=UTC)
    ci_descriptor._write_refusal(RUN, "http 401", now, "http://us/QzKj7Wv@127.0.0.1:1")
    assert not paths.ci_descriptor_path(RUN).with_suffix(".refused.json").exists()


# --- the '@' at every place, in every spelling (round 3) -----------------------------------------

AT_SPELLINGS = {
    "plain": "@",
    "encoded": "%40",
    "encoded-twice": "%2540",
    "encoded-three-times": "%252540",
    "fullwidth": "\uff20",
    "fullwidth-encoded": "%EF%BC%A0",
    "fullwidth-encoded-twice": "%25EF%25BC%25A0",
}
"""Each way to write an ``@`` that a client may read as one: as it is, percent-encoded once,
twice and three times, and the fullwidth commercial at (U+FF20, which NFKC folds into one),
as it is and encoded."""

AT_PLACES = {
    "after-a-user": "http://QzKj7Wv{at}127.0.0.1:1",
    "in-the-user": "http://us{at}QzKj7Wv{at}127.0.0.1:1",
    "after-a-password": "http://user:QzKj7Wv{at}127.0.0.1:1",
    "in-the-password": "http://user:QzKj{at}7Wv{at}127.0.0.1:1",
    "after-an-empty-port": "http://user:/QzKj7Wv{at}127.0.0.1:1",
    "after-a-slash-in-the-user": "http://us/QzKj7Wv{at}127.0.0.1:1",
    "in-the-path": "http://127.0.0.1:1/QzKj7Wv{at}x",
    "in-the-query": "http://127.0.0.1:1/x?QzKj7Wv{at}y",
    "in-the-fragment": "http://127.0.0.1:1/x#QzKj7Wv{at}y",
}
"""Each place an ``@`` can stand (manager on tester #5322): every one written in the spelling
the case names, so no plain ``@`` beside it gives the case away."""

SWEPT_URLS = {
    f"{place}/{spelling}": template.replace("{at}", at)
    for place, template in AT_PLACES.items()
    for spelling, at in AT_SPELLINGS.items()
}


@pytest.mark.parametrize("url", list(SWEPT_URLS.values()), ids=list(SWEPT_URLS))
def test_an_at_anywhere_in_any_spelling_is_refused_and_nothing_says_the_url(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    looked_up: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A test bed's URL never needs an ``@``: one anywhere, however written, refuses it before
    any name is asked of the resolver, and no output, cache or store says the URL's secret."""
    caplog.set_level(logging.DEBUG)
    _switched_on(monkeypatch, url)

    assert ci_client.url_problem(url) == ci_client.CREDENTIALS
    assert ci_client.endpoint() == "" and ci_client.host_port(url) == ""
    gate = ci_augment.gate()
    recall = ci_recall.collective_intelligence_recall("why", wire_session_id(SESSION))
    rows = ci_doctor.checks()
    direct = ci_client.exchange(url, method="GET", deadline_ms=2_000)

    assert looked_up == [], "no name resolution at all"
    assert gate.reason is ClientReason.not_configured
    assert direct.reason is ClientReason.not_configured
    said = [
        gate.detail,
        json.dumps(recall, ensure_ascii=False),
        direct.detail,
        *(text or "" for row in rows for text in (row.detail, row.fix, row.ui_fix)),
        caplog.text,
    ]
    assert [text for text in said if any(part in text for part in FRAGMENTS)] == []
    for part in FRAGMENTS:
        assert _files_saying(paths.aisquare_home(), part) == []


# --- round 4 (reviewer #5360): a blank in the path, refusals by cause, the two checks pinned --

BLANKS = {
    "a-newline": "\n",
    "a-carriage-return": "\r",
    "a-tab": "\t",
    "a-space": " ",
    "a-delete": "\x7f",
    "an-ideographic-space": "\u3000",
}
"""A space or a control character in a URL's path, which http.client refused with an
``InvalidURL`` quoting the whole path into the gate, the recall, the refusal file and the
rows; the ideographic space (U+3000) is a space once NFKC folds it."""


@pytest.mark.parametrize("blank", list(BLANKS.values()), ids=list(BLANKS))
def test_a_blank_in_the_path_is_refused_as_unreadable_and_nothing_quotes_the_path(
    blank: str,
    monkeypatch: pytest.MonkeyPatch,
    looked_up: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    url = f"https://ci.example/t/QzKj7Wv{blank}x"
    _switched_on(monkeypatch, url)

    assert ci_client.url_problem(url) == ci_client.UNREADABLE
    gate = ci_augment.gate()
    recall = ci_recall.collective_intelligence_recall("why", wire_session_id(SESSION))
    rows = ci_doctor.checks()
    direct = ci_client.exchange(url, method="GET", deadline_ms=2_000)

    assert looked_up == []
    assert direct.detail == ci_client.UNREADABLE_REFUSED
    said = [
        gate.detail,
        json.dumps(recall, ensure_ascii=False),
        direct.detail,
        *(text or "" for row in rows for text in (row.detail, row.fix, row.ui_fix)),
        caplog.text,
    ]
    assert [text for text in said if any(part in text for part in FRAGMENTS)] == []
    for part in FRAGMENTS:
        assert _files_saying(paths.aisquare_home(), part) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://host.example./v1",
        "http://h\u00e9te.example/v1",
        "http://127.0.0.1:08080",
        "http://127.0.0.1:/x",
        "http://ci.example/a b",
    ],
    ids=["a-trailing-dot", "a-unicode-host", "a-padded-port", "an-empty-port", "a-blank"],
)
def test_a_url_that_cannot_be_read_is_never_said_to_hold_a_password(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewer #5360's NIT 2: refused with the credentials wording though it held none."""
    _switched_on(monkeypatch, url)
    [row] = ci_doctor.checks()
    assert ci_client.refusal(url) == (
        "the test bed's URL can't be used: it can't be read as http(s)://host[:port]/…"
    ), "what the transport, the gate and the recall say: never a password"
    assert row.detail == (
        "enabled, but the test bed's URL can't be read as http(s)://host[:port]/… — every "
        "prompt records not_configured"
    )
    assert row.ui_fix == "Give the test bed's URL as http(s)://host[:port]/…"
    assert "password" not in row.detail + (row.fix or "") + (row.ui_fix or "")


def test_a_nul_in_the_path_is_refused_by_the_transport_without_a_word_of_it() -> None:
    """A NUL no environment variable can hold; the transport refuses one all the same."""
    url = "https://ci.example/t/QzKj7Wv\x00x"
    direct = ci_client.exchange(url, method="GET", deadline_ms=2_000)
    assert ci_client.url_problem(url) == ci_client.UNREADABLE
    assert direct.reason is ClientReason.not_configured
    assert direct.detail == ci_client.UNREADABLE_REFUSED


def test_the_percent_check_alone_refuses_a_zone_id_in_the_host() -> None:
    """Reviewer #5360's NIT 3: a build without the '%' check passed every test. An IPv6 zone id
    written raw (``%eth0``) is a host Python's ipaddress takes and an authority urlsplit keeps
    exactly: the '%' check alone refuses it."""
    assert ci_client.url_problem("http://[fe80::1%eth0]:8080/") == ci_client.UNREADABLE


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:/x", "http://127.0.0.1:08080"], ids=["empty-port", "padded-port"]
)
def test_the_exact_host_and_port_check_alone_refuses_an_empty_or_padded_port(url: str) -> None:
    """Reviewer #5360's NIT 3: a build without the exact host[:port] comparison passed every
    test; urlsplit reads both of these as a host and a port (none, and 8080)."""
    assert ci_client.url_problem(url) == ci_client.UNREADABLE


def test_host_port_names_a_zero_port_as_it_is() -> None:
    """Reviewer #5360's NIT 3: ``:0`` was shown as ``:80``, the default it is not."""
    assert ci_client.host_port("http://127.0.0.1:0/") == "127.0.0.1:0"
    assert ci_client.host_port("http://127.0.0.1/") == "127.0.0.1:80"
    assert ci_client.host_port("https://ci_bed/") == "ci_bed:443"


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


def _refusal(run: str, endpoint: str) -> Path:
    path = paths.ci_descriptor_path(run).with_suffix(".refused.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"detail": "http 401", "until": "2099-01-01T00:00:00+00:00", "endpoint": endpoint}
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("by", ["the hooks' gate", "the doctor"])
def test_a_refusal_cache_that_kept_the_url_whole_is_deleted_when_the_url_is_refused(
    by: str,
    old_refusal: Path,
    monkeypatch: pytest.MonkeyPatch,
    looked_up: list[tuple[Any, ...]],
) -> None:
    """Reviewer #5246, MINOR 2: reproduced with rc's build, then this one's, in one home: the
    file kept ``"endpoint": "http://user:s3cr3t@…"``. The first refusal of such a URL deletes
    it, and every refusal that kept a URL rather than a ``host:port`` (round 3: a path may
    hold a secret too); one this build wrote stays."""
    kept = _refusal("run_other", "ci.example:443")
    whole = _refusal("run_whole", "https://ci.example/PathQzKj")
    _switched_on(monkeypatch, "http://user:QzKj7Wv@127.0.0.1:1")

    if by == "the doctor":
        ci_doctor.checks()
    else:
        ci_augment.gate()

    assert not old_refusal.exists() and not whole.exists()
    assert kept.exists(), "a refusal that names a host:port alone is kept"
    for part in (*FRAGMENTS, "PathQzKj"):
        assert _files_saying(paths.aisquare_home(), part) == []
    assert looked_up == []


def test_a_refusal_with_a_password_in_its_endpoint_is_deleted_on_read(old_refusal: Path) -> None:
    """Read for any base, the file goes, unread: what it says came from that URL."""
    now = datetime.now(tz=UTC)
    assert ci_descriptor._read_refusal(RUN, now, "https://ci.example") is None
    assert not old_refusal.exists()


def test_scrub_refusals_says_how_many_went(old_refusal: Path) -> None:
    _refusal("run_whole", "https://ci.example/base")
    _refusal("run_kept", "[::1]:8080")
    assert ci_descriptor.scrub_refusals() == 2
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
        "enabled, but the test bed's URL can't be used: it holds a user name or password — "
        "every prompt records not_configured"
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
