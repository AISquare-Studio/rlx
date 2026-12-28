"""A sign-in stored before the move, once the environment's sign-in has an address of its own.

Such a sign-in was made at the API's own ``/o``, and its token is for a server that no
longer signs anyone in. It is told apart by what is stored (no issuer), never by asking
the old address. Every command says one line, with the one command to type, and nothing
goes to the old address: not a call, not a revocation at logout. An environment whose
sign-in has not moved keeps such a sign-in working, as before. People are made up.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import auth as auth_cli
from aisquare.cli.app import app
from aisquare.core import credentials, paths
from aisquare.services import iam
from tests.idp_stub import CLI, IdentityProviderStub

MOVED = "AISquare's sign-in has moved. Sign in once more: rlx login"
OLD_TOKEN = "aisq_" + "o" * 43


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_cli, "_sleep", lambda _seconds: None)


@pytest.fixture
def old() -> Iterator[IdentityProviderStub]:
    """The API's own address, which signed people in before the move, and still answers."""
    stub = IdentityProviderStub()
    yield stub
    stub.close()


@pytest.fixture
def signin() -> Iterator[IdentityProviderStub]:
    """The sign-in service, at its own address."""
    stub = IdentityProviderStub()
    yield stub
    stub.close()


def _stored_before_the_move(api_url: str) -> None:
    """The credentials file as 0.10.6 wrote it: no issuer, ``aisquare-cli``, 90 days."""
    document = {
        "api_key": "keep-me",
        "iam_api_url": api_url,
        "iam_token": OLD_TOKEN,
        "iam_token_expires_at": (datetime.now(UTC) + timedelta(days=89)).isoformat(),
        "iam_scope": "openid profile email aisquare",
        "iam_sub": "sub-dev-a",
        "iam_email": "dev.a@example.com",
        "iam_name": "Dev A",
        "iam_client_id": CLI,
    }
    path = paths.credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _moved(monkeypatch: pytest.MonkeyPatch, signin: IdentityProviderStub) -> None:
    monkeypatch.setenv("AISQUARE_ISSUER", signin.issuer)


@pytest.mark.parametrize(
    "argv",
    [["whoami"], ["auth", "status"], ["auth", "token"], ["explainability", "workspaces"]],
    ids=lambda argv: " ".join(argv),
)
def test_an_old_sign_in_gets_one_line_and_no_call(
    runner: CliRunner,
    old: IdentityProviderStub,
    signin: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    _stored_before_the_move(old.url)
    _moved(monkeypatch, signin)
    monkeypatch.setenv("AISQUARE_API_URL", old.url)

    result = runner.invoke(app, argv)

    assert result.exit_code != 0
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert lines == [f"✗ {MOVED}"], result.output
    assert old.requests == [] and signin.requests == [], "the old address is asked nothing"
    assert OLD_TOKEN not in result.output


def test_logout_gives_an_old_sign_in_back_to_the_address_that_issued_it(
    runner: CliRunner,
    old: IdentityProviderStub,
    signin: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one call that goes to the old address: the old token, given back to the address
    that issued it, as the program that it was issued to. Nothing goes to the sign-in
    service, and the line says 'given back' because the old address answered."""
    old.issued.append(OLD_TOKEN)
    old.issued_to[OLD_TOKEN] = CLI
    _stored_before_the_move(old.url)
    _moved(monkeypatch, signin)

    result = runner.invoke(app, ["logout"])

    assert result.exit_code == 0, result.output
    assert old.paths() == ["/o/revoke_token/"], "one call, and only that one"
    assert old.revocations == [(OLD_TOKEN, CLI)]
    assert signin.requests == []
    assert "given back" in result.output
    stored = credentials.load_all()
    assert "iam_token" not in stored and stored["api_key"] == "keep-me"


def test_with_no_answer_an_old_sign_in_is_removed_and_the_line_says_until_when(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old address does not answer: the sign-in is removed from this laptop all the
    same, and the line says the truth, with the date until which it stays valid there."""
    gone = IdentityProviderStub()
    url = gone.url
    gone.close()
    _stored_before_the_move(url)
    _moved(monkeypatch, signin)
    until = (datetime.now(UTC) + timedelta(days=89)).astimezone().strftime("%b %d, %Y")

    result = runner.invoke(app, ["logout"])

    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "given back" not in said and "did not answer" in said
    assert "could not be ended at the server" in said
    assert f"It ends by itself on {until}." in said
    assert "iam_token" not in credentials.load_all()
    assert signin.requests == []


@pytest.mark.parametrize("how", ["a redirect", "a refusal"])
def test_an_old_address_that_answers_without_taking_it_back_is_said_so(
    runner: CliRunner,
    old: IdentityProviderStub,
    signin: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """The old address answers, but does not take the sign-in back (a redirect, which is not
    followed, or a refusal): the line says that, and not that it did not answer."""
    if how == "a redirect":
        old.redirects["/o/revoke_token/"] = f"{signin.url}/elsewhere/"
    else:
        old.issued.append(OLD_TOKEN)
        old.issued_to[OLD_TOKEN] = "another-program"
    _stored_before_the_move(old.url)
    _moved(monkeypatch, signin)

    result = runner.invoke(app, ["logout"])

    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "did not take it back" in said and "did not answer" not in said
    assert "could not be ended at the server" in said
    assert signin.requests == []


def test_signing_in_once_more_replaces_it_without_sending_it(
    runner: CliRunner,
    old: IdentityProviderStub,
    signin: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored_before_the_move(old.url)
    _moved(monkeypatch, signin)

    result = runner.invoke(app, ["login", "--no-browser", "--api-url", old.url])

    assert result.exit_code == 0, result.output
    assert old.requests == []
    sent = json.dumps([[r["pairs"], r["headers"]] for r in signin.requests])
    assert OLD_TOKEN not in sent
    whoami = runner.invoke(app, ["whoami"])
    assert whoami.exit_code == 0 and MOVED not in whoami.output


def test_where_the_sign_in_has_not_moved_an_old_sign_in_still_works(
    runner: CliRunner, old: IdentityProviderStub
) -> None:
    """No address of its own for the sign-in (no table entry, no ``AISQUARE_ISSUER``): the
    API is still its own sign-in service, and a sign-in made there is what it always was."""
    old.issued.append(OLD_TOKEN)
    old.issued_to[OLD_TOKEN] = CLI
    _stored_before_the_move(old.url)

    whoami = runner.invoke(app, ["whoami"])
    assert whoami.exit_code == 0, whoami.output
    assert MOVED not in whoami.output
    assert iam.request("api/v1/ping/", api_url=old.url).status == 200


def test_signed_in_quietly_is_none_for_an_old_sign_in(
    old: IdentityProviderStub, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The best-effort callers (a key's revocation) get no session, and send nothing."""
    _stored_before_the_move(old.url)
    _moved(monkeypatch, signin)
    assert iam.signed_in_quietly() is None
    session: Any = iam.stored_session()
    assert session is not None and iam.from_before_the_move(session)
