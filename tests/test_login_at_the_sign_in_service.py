"""``rlx login`` at the sign-in service's own address (public issue 655).

The sign-in service has an address of its own, and the API keeps its address, which stays
the name of the environment: stored projects are matched to a sign-in by it. rlx learns
the sign-in address from the table of environments, or from ``AISQUARE_ISSUER``; an API
the table does not know is its own sign-in service, at ``{api_url}/o``, as every server
was before the move.

The sign-in service speaks the open standards and nothing else: OpenID Connect Discovery
(its ``issuer`` is the address that was asked), RFC 8628 (the device grant), RFC 8707 (one
``resource`` for each service the token is for) and OpenID Connect Core (the ``id_token``
in the first answer says who signed in, for this program). Two stubs on loopback stand
for the sign-in service and for the API. People, services and addresses are made up.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import auth as auth_cli
from aisquare.cli.app import app
from aisquare.core import credentials, environments, paths
from aisquare.services import iam
from tests.idp_stub import CLI, DISCOVERY_PATH, RLX, IdentityProviderStub

DEV_A = {"sub": "sub-dev-a", "email": "dev.a@example.com", "email_verified": True, "name": "Dev A"}
START = "/o/device-authorization/"


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_cli, "_sleep", lambda _seconds: None)


@pytest.fixture
def signin() -> Iterator[IdentityProviderStub]:
    """The sign-in service."""
    stub = IdentityProviderStub()
    stub.claims = dict(DEV_A)
    yield stub
    stub.close()


@pytest.fixture
def api() -> Iterator[IdentityProviderStub]:
    """The API: a server with no sign-in of its own, as the old address is after the move."""
    stub = IdentityProviderStub(discovery=False)
    yield stub
    stub.close()


def _local(monkeypatch: pytest.MonkeyPatch, **fields: Any) -> None:
    """The table's row for a stack on this machine, with ``fields`` changed: every stub
    here is on loopback, so that is the row each of them belongs to."""
    monkeypatch.setattr(
        environments,
        "ENVIRONMENTS",
        tuple(replace(e, **fields) if e.name == "local" else e for e in environments.ENVIRONMENTS),
    )


def _login(runner: CliRunner, url: str, *, json_mode: bool = False) -> Any:
    argv = ["login", "--no-browser", "--api-url", url]
    return runner.invoke(app, ["--json", *argv] if json_mode else argv)


def _start(stub: IdentityProviderStub) -> dict[str, Any]:
    [start] = [r for r in stub.requests if r["path"] == START]
    return start


# --------------------------------------------------------------------- the address


@pytest.mark.parametrize("named_by", ["the table", "AISQUARE_ISSUER"])
def test_login_asks_the_sign_in_address_and_never_the_api(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    named_by: str,
) -> None:
    if named_by == "the table":
        _local(monkeypatch, issuer=signin.issuer)
    else:
        monkeypatch.setenv("AISQUARE_ISSUER", signin.issuer)

    result = _login(runner, api.url)

    assert result.exit_code == 0, result.output
    assert api.requests == [], "the API is not asked anything to sign in"
    assert signin.paths() == [DISCOVERY_PATH, START, "/o/token/", "/o/token/"]
    stored = credentials.load_all()
    assert stored["iam_environment"] == api.url, "the API's address stays the environment's name"
    session = iam.stored_session()
    assert session is not None
    assert session.issuer == signin.issuer


def test_a_sign_in_address_over_plain_http_is_refused(
    runner: CliRunner, api: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AISQUARE_ISSUER", "http://signin.example/o")
    result = _login(runner, api.url, json_mode=True)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "issuer_not_https"
    assert api.requests == []
    assert "iam_token" not in credentials.load_all()


def test_a_server_that_does_not_know_rlx_is_asked_once(runner: CliRunner) -> None:
    """The sign-in service has no record of rlx yet: one start, refused, and a line. rlx no
    longer starts again as ``aisquare-cli``: the sign-in service has no such program, and a
    second start only costs one more of the starts it allows each hour."""
    stub = IdentityProviderStub(clients=())
    try:
        result = _login(runner, stub.url)
        assert result.exit_code == 1
        assert stub.starts() == [RLX]
        assert "invalid_client" in result.output
        assert "iam_token" not in credentials.load_all()
    finally:
        stub.close()


# --------------------------------------------------------------------- the services


def test_login_names_every_service_it_will_call(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = ("https://lists.example/", "https://notes.example/")
    _local(monkeypatch, issuer=signin.issuer, services=services, scopes=("lists:read",))

    result = _login(runner, api.url)

    assert result.exit_code == 0, result.output
    start = _start(signin)
    assert signin.resources() == list(services), "one resource line for each service, in order"
    assert start["form"]["scope"] == "openid profile email lists:read"
    name = start["form"]["device_name"]
    assert name and len(name) <= 64 and name.isprintable(), "one line, at most 64 signs"
    assert "x-device-name" not in start["headers"], "the machine's name goes in the form"
    assert credentials.load_all()["iam_scope"] == "openid profile email lists:read"


def test_a_service_the_sign_in_does_not_serve_stops_the_sign_in_and_says_so(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signin.audiences = ("https://lists.example/",)
    services = ("https://lists.example/", "https://notes.example/")
    _local(monkeypatch, issuer=signin.issuer, services=services)

    result = _login(runner, api.url)

    assert result.exit_code == 1
    assert "invalid_target" in result.output
    assert signin.polls() == 0
    assert "iam_token" not in credentials.load_all()


# --------------------------------------------------------------------- who signed in


def test_who_i_am_comes_from_the_id_token(runner: CliRunner, signin: IdentityProviderStub) -> None:
    result = _login(runner, signin.url)

    assert result.exit_code == 0, result.output
    assert "/o/userinfo/" not in signin.paths(), "the first answer said who it is"
    assert "Signed in as dev.a@example.com" in result.output
    stored = credentials.load_all()
    assert (stored["iam_sub"], stored["iam_email"], stored["iam_name"]) == (
        "sub-dev-a",
        "dev.a@example.com",
        "Dev A",
    )
    asked = len(signin.requests)
    whoami = runner.invoke(app, ["whoami"])
    assert whoami.exit_code == 0, whoami.output
    assert "Dev A (dev.a@example.com)" in whoami.output
    assert len(signin.requests) == asked, "whoami reads the file and asks nobody"


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-program"},
        {"aud": ["another-program", "a-third-program"]},
        {"aud": [RLX, "another-program"], "azp": "another-program"},
    ],
    ids=["another", "a-list-without-rlx", "rlx-but-given-to-another"],
)
def test_an_id_token_for_another_program_is_refused(
    runner: CliRunner, signin: IdentityProviderStub, claims: dict[str, Any]
) -> None:
    signin.id_token_overrides = claims
    result = _login(runner, signin.url, json_mode=True)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "invalid_id_token"
    assert "iam_token" not in credentials.load_all()


def test_an_id_token_out_of_date_is_refused(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    signin.id_token_overrides = {"exp": int(time.time()) - 3600}
    result = _login(runner, signin.url, json_mode=True)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "invalid_id_token"
    assert "iam_token" not in credentials.load_all()


@pytest.mark.parametrize("where", ["discovery", "id_token"])
def test_an_answer_from_another_issuer_is_refused(
    runner: CliRunner, signin: IdentityProviderStub, where: str
) -> None:
    elsewhere = "https://elsewhere.example/o"
    if where == "discovery":
        signin.discovery_overrides = {"issuer": elsewhere}
    else:
        signin.id_token_overrides = {"iss": elsewhere}

    result = _login(runner, signin.url, json_mode=True)

    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert error == ("unsupported_server" if where == "discovery" else "invalid_id_token")
    if where == "discovery":
        assert START not in signin.paths(), "refused before a code was asked for"
    assert "iam_token" not in credentials.load_all()


@pytest.mark.parametrize("userinfo", [True, False], ids=["userinfo", "no-userinfo"])
def test_with_no_id_token_userinfo_says_who_and_without_either_nothing_is_stored(
    runner: CliRunner, userinfo: bool
) -> None:
    stub = IdentityProviderStub(id_token=False, userinfo=userinfo)
    stub.claims = dict(DEV_A)
    try:
        result = _login(runner, stub.url, json_mode=True)
        if userinfo:
            assert result.exit_code == 0, result.output
            assert stub.paths()[-1] == "/o/userinfo/"
            assert credentials.load_all()["iam_email"] == "dev.a@example.com"
        else:
            assert result.exit_code == 1
            assert json.loads(result.stdout)["error"] == "unsupported_server"
            assert "iam_token" not in credentials.load_all()
    finally:
        stub.close()


# --------------------------------------------------------------------- tokens stay home


def _stored_before_the_move(api_url: str, token: str) -> None:
    """A sign-in as 0.10.6 stored it: made at the API's own ``/o``, as ``aisquare-cli``."""
    document = {
        "iam_api_url": api_url,
        "iam_token": token,
        "iam_token_expires_at": (datetime.now(UTC) + timedelta(days=60)).isoformat(),
        "iam_scope": "openid profile email aisquare",
        "iam_sub": "sub-dev-a",
        "iam_email": "dev.a@example.com",
        "iam_name": "Dev A",
        "iam_client_id": CLI,
    }
    path = paths.credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def test_a_sign_in_from_before_the_move_is_never_sent_to_the_sign_in_service(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = "aisq_" + "o" * 43
    _stored_before_the_move(api.url, old)
    _local(monkeypatch, issuer=signin.issuer)

    result = _login(runner, api.url)

    assert result.exit_code == 0, result.output
    sent = json.dumps([[r["pairs"], r["headers"]] for r in signin.requests])
    assert old not in sent, "the old token belongs to another server"
    assert signin.revocations == []
    assert api.requests == []


def test_logout_gives_the_token_back_where_it_was_issued(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local(monkeypatch, issuer=signin.issuer)
    assert _login(runner, api.url).exit_code == 0
    refresh = signin.refresh_token()

    result = runner.invoke(app, ["logout"])

    assert result.exit_code == 0, result.output
    assert "revoked on the server" in result.output
    assert signin.revocations == [(refresh, RLX)]
    assert api.requests == []


def test_a_sign_in_by_an_older_rlx_after_this_one_drops_the_issuer(
    runner: CliRunner,
    signin: IdentityProviderStub,
    api: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An rlx of 0.10.6 still running signs in after this one: it replaces only the eight
    keys it knows, so this one's issuer stays in the file beside a token it did not issue.
    The issuer is bound to its token, so it is read only beside that token: the older
    token reads as made at the API's own /o, and goes to no sign-in service."""
    _local(monkeypatch, issuer=signin.issuer)
    assert _login(runner, api.url).exit_code == 0
    older = "aisq_" + "p" * 43
    eight = (
        "iam_api_url",
        "iam_token",
        "iam_token_expires_at",
        "iam_scope",
        "iam_sub",
        "iam_email",
        "iam_name",
        "iam_client_id",
    )
    credentials.store(
        replace=eight,
        iam_api_url=api.url,
        iam_token=older,
        iam_scope="openid profile email aisquare",
        iam_sub="sub-dev-a",
        iam_email="dev.a@example.com",
        iam_client_id=CLI,
    )
    assert "iam_issuer" in credentials.load_all(), "the older rlx left it, as it does"

    session = iam.stored_session()

    assert session is not None and session.token == older
    assert session.issued_by == iam.default_issuer(api.url)
    asked = len(signin.requests)
    runner.invoke(app, ["logout"])
    sent = json.dumps([[r["pairs"], r["headers"]] for r in signin.requests[asked:]])
    assert older not in sent, "the older token goes to no sign-in service"
