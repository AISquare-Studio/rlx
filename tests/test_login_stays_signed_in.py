"""Staying signed in: the refresh token (public issue 657).

The access token lives an hour; the sign-in lives until the sign-in service ends it, and each
refresh gives a new pair and retires the refresh token it used (RFC 6749, section 6). When
it ends is the service's to say, in its token answer; rlx guesses no end. So rlx keeps the
refresh token, refreshes once when the access token is at its end or the server says it is
not valid, and stores the new pair in one write. Many
rlx processes share one file: one refreshes, and the others read what it wrote. Only
``invalid_grant`` ends a sign-in; ``invalid_client`` is about the program, not about you
(RFC 6749, section 5.2). People and words are made up.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import auth as auth_cli
from aisquare.cli.app import app
from aisquare.core import credentials, paths
from aisquare.services import iam
from tests.idp_stub import RLX, IdentityProviderStub

DEV_A = {"sub": "sub-dev-a", "email": "dev.a@example.com", "email_verified": True, "name": "Dev A"}
HOUR = 3600
PING = "api/v1/ping/"


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_cli, "_sleep", lambda _seconds: None)


@pytest.fixture
def signin() -> Iterator[IdentityProviderStub]:
    stub = IdentityProviderStub()
    stub.claims = dict(DEV_A)
    stub.token_lifetime = HOUR
    yield stub
    stub.close()


def _login(runner: CliRunner, url: str, *, json_mode: bool = False) -> Any:
    argv = ["login", "--no-browser", "--api-url", url]
    result = runner.invoke(app, ["--json", *argv] if json_mode else argv)
    assert result.exit_code == 0, result.output
    return result


def _later(monkeypatch: pytest.MonkeyPatch, stub: IdentityProviderStub, seconds: float) -> None:
    """Time passes, for the server and for this machine alike."""
    stub.skew += seconds
    ahead = timedelta(seconds=stub.skew)
    monkeypatch.setattr(iam, "_now", lambda: datetime.now(UTC) + ahead, raising=False)


def _server_later(stub: IdentityProviderStub, seconds: float) -> None:
    """Time passes for the server only: this machine still thinks the token is young."""
    stub.skew += seconds


# --------------------------------------------------------------------- it just works


@pytest.mark.parametrize("seen_by", ["this machine's clock", "the server's 401"])
def test_a_command_works_two_hours_after_the_sign_in(
    runner: CliRunner,
    signin: IdentityProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    seen_by: str,
) -> None:
    _login(runner, signin.url)
    if seen_by == "the server's 401":
        _server_later(signin, 2 * HOUR)
    else:
        _later(monkeypatch, signin, 2 * HOUR)

    result = iam.request(PING, api_url=signin.url)

    assert result.status == 200
    assert signin.refreshes == 1
    stored = credentials.load_all()
    assert stored["iam_refresh_token"] == signin.refresh_token(), "the new pair is stored"
    assert stored["iam_token"] == signin.issued[-1]
    again = iam.request(PING, api_url=signin.url)
    assert again.status == 200 and signin.refreshes == 1, "the new token is used, not renewed"


def test_ten_commands_at_once_refresh_once(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login(runner, signin.url)
    _later(monkeypatch, signin, 2 * HOUR)
    answers: list[int] = []
    failed: list[BaseException] = []

    def one() -> None:
        try:
            answers.append(iam.request(PING, api_url=signin.url).status)
        except BaseException as exc:  # a thread's failure is the test's
            failed.append(exc)

    threads = [threading.Thread(target=one) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert failed == [] and answers == [200] * 10
    assert signin.refreshes == 1
    assert not signin.families[-1]["off"], "the sign-in is still alive"


def test_a_lost_answer_does_not_end_the_sign_in(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server turned the pair, and its answer was lost on the way. rlx asks again at
    once with the same refresh token, inside the server's grace, and gets the same pair."""
    _login(runner, signin.url)
    _later(monkeypatch, signin, 2 * HOUR)
    signin.lose_refresh_answers = 1

    assert iam.request(PING, api_url=signin.url).status == 200

    assert signin.refreshes == 2
    assert not signin.families[-1]["off"]
    assert credentials.load_all()["iam_refresh_token"] == signin.refresh_token()


@pytest.mark.parametrize("answer", ["invalid_client", "invalid_client_400", "server_error"])
def test_an_unknown_program_answer_keeps_the_sign_in(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """``invalid_client`` says that the server does not know rlx right now: a fault of the
    program's record, not of the person's sign-in. So does a server error. rlx says to try
    again, and the sign-in stays; once the server answers again, the same sign-in works."""
    _login(runner, signin.url)
    kept = credentials.load_all()["iam_refresh_token"]
    _later(monkeypatch, signin, 2 * HOUR)
    signin.refresh_answer = answer

    with pytest.raises(iam.IamError) as caught:
        iam.request(PING, api_url=signin.url)

    assert caught.value.code == "try_again"
    assert "Try again" in caught.value.message and "ended" not in caught.value.message
    assert credentials.load_all()["iam_refresh_token"] == kept
    signin.refresh_answer = "ok"
    assert iam.request(PING, api_url=signin.url).status == 200


# --------------------------------------------------------------------- how it ends


def test_a_refused_refresh_ends_the_sign_in_with_one_line(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials.store(api_key="keep-me")
    _login(runner, signin.url)
    _later(monkeypatch, signin, 2 * HOUR)
    signin.refresh_answer = "invalid_grant"

    with pytest.raises(iam.IamError) as caught:
        iam.request(PING, api_url=signin.url)

    assert caught.value.code == "signed_out"
    assert caught.value.message == "Your sign-in has ended. Sign in again: rlx login."
    assert iam.stored_session() is None
    assert credentials.load_all()["api_key"] == "keep-me"


def test_a_copy_of_the_sign_in_used_later_ends_it(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy of the file in a second place: the first to refresh turns the pair, and the
    copy brings the retired refresh token later. The server ends the sign-in, for both."""
    _login(runner, signin.url)
    copy = paths.credentials_path().read_text(encoding="utf-8")
    _later(monkeypatch, signin, 2 * HOUR)
    assert iam.request(PING, api_url=signin.url).status == 200
    _later(monkeypatch, signin, 2 * HOUR)
    paths.credentials_path().write_text(copy, encoding="utf-8")

    with pytest.raises(iam.IamError) as caught:
        iam.request(PING, api_url=signin.url)

    assert caught.value.code == "signed_out"
    assert signin.families[-1]["off"]


def test_logout_gives_back_the_refresh_token(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    _login(runner, signin.url)
    refresh = signin.refresh_token()

    result = runner.invoke(app, ["logout"])

    assert result.exit_code == 0, result.output
    assert "revoked on the server" in result.output
    assert signin.revocations == [(refresh, RLX)], "RFC 7009: the refresh token ends it all"
    assert signin.families[-1]["off"]
    assert iam.stored_session() is None


def test_an_environment_token_is_never_refreshed(
    signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AISQUARE_TOKEN", "aisq_" + "e" * 43)
    with pytest.raises(iam.IamError) as caught:
        iam.request(PING, api_url=signin.url)
    assert caught.value.code == "session_expired"
    assert signin.refreshes == 0


# --------------------------------------------------------------------- the end of a sign-in


def test_the_end_shown_comes_from_the_token_answer(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    """The sign-in service says when a sign-in ends (``refresh_token_expires_in``, as GitHub
    and Google say it). rlx shows that, and no number of its own."""
    signin.refresh_token_lifetime = 20 * 86400
    login = _login(runner, signin.url)
    end = (datetime.now(UTC) + timedelta(days=20)).astimezone().strftime("%b %d, %Y")
    assert f"Your sign-in lasts until {end}" in login.output
    whoami = runner.invoke(app, ["whoami"])
    assert "expires in 20 days" in whoami.output
    assert "ends in" not in whoami.output


def test_no_end_is_shown_when_the_answer_has_none(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no end in the answer, rlx shows none, and does not guess one: the token renews
    itself until the sign-in service ends it, and then it says so once."""
    login = _login(runner, signin.url)
    assert "lasts until" not in login.output and "expires" not in login.output
    whoami = runner.invoke(app, ["whoami"])
    assert "renews itself" in whoami.output and "expires in" not in whoami.output
    _later(monkeypatch, signin, 40 * 86400)
    signin.refresh_answer = "invalid_grant"
    with pytest.raises(iam.IamError) as caught:
        iam.request(PING, api_url=signin.url)
    assert caught.value.message == "Your sign-in has ended. Sign in again: rlx login."


def test_two_days_before_the_end_it_says_so(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    signin.refresh_token_lifetime = 2 * 86400
    said = "Your sign-in ends in 2 days. Then sign in again: rlx login."

    login = _login(runner, signin.url)
    whoami = runner.invoke(app, ["whoami"])

    assert said in " ".join(login.output.split())
    assert said in " ".join(whoami.output.split())
    assert "expires in 2 days" in whoami.output


def test_a_renewal_keeps_the_end_and_rewrites_the_print(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each renewal writes the new pair with a new print, so the new keys stay this sign-in's,
    and the end the service said."""
    signin.refresh_token_lifetime = 20 * 86400
    _login(runner, signin.url)
    _later(monkeypatch, signin, 2 * HOUR)
    assert iam.request(PING, api_url=signin.url).status == 200
    session = iam.stored_session()
    assert session is not None and session.refresh_token == signin.refresh_token()
    assert session.expires_in_days() == 20


def test_a_logout_during_a_renewal_leaves_nobody_signed_in(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A renewal has turned the pair and its answer is on its way when the person signs out.
    The logout waits for the renewal, gives back the newest refresh token and forgets it:
    the renewal does not sign the person in again."""
    stub = IdentityProviderStub(threaded=True)
    stub.claims = dict(DEV_A)
    stub.token_lifetime = HOUR
    try:
        _login(runner, stub.url)
        _later(monkeypatch, stub, 2 * HOUR)
        stub.refresh_delay = 1.0
        failed: list[BaseException] = []

        def renew() -> None:
            # The renewal alone, as a command does it before its call: the call after it
            # would meet the ended sign-in and clean up, which hides the window.
            try:
                session = iam.stored_session()
                assert session is not None
                iam.refreshed(session)
            except BaseException as exc:  # what the renewal met is the test's to read
                failed.append(exc)

        renewing = threading.Thread(target=renew)
        renewing.start()
        for _ in range(100):
            if stub.refreshes:
                break
            time.sleep(0.02)
        result = runner.invoke(app, ["logout"])
        renewing.join(timeout=15)

        assert result.exit_code == 0, result.output
        assert iam.stored_session() is None, "signed out, and not signed in again"
        assert stub.families[-1]["off"], "the sign-in was given back"
    finally:
        stub.close()


# --------------------------------------------------------------------- what is kept


def test_an_older_rlx_beside_it_finds_no_sign_in(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    """An rlx from before this one, still running, reads ``iam_token`` and ``iam_api_url``
    and would send the new token to the old address. The new sign-in keeps the
    environment's name under a key of its own, and the old one goes out in the same write:
    the older rlx finds no sign-in."""
    _login(runner, signin.url)
    stored = credentials.load_all()
    assert "iam_api_url" not in stored
    assert stored["iam_environment"] == signin.url
    session = iam.stored_session()
    assert session is not None and session.api_url == signin.url


def test_the_refresh_token_never_shows(runner: CliRunner, signin: IdentityProviderStub) -> None:
    signin.refresh_token_lifetime = 20 * 86400
    login = _login(runner, signin.url, json_mode=True)
    refresh = signin.refresh_token()
    shown = [
        login.output,
        runner.invoke(app, ["--json", "whoami"]).output,
        runner.invoke(app, ["--json", "auth", "status", "--live"]).output,
        runner.invoke(app, ["auth", "status"]).output,
        runner.invoke(app, ["auth", "token"]).output,
    ]
    assert refresh and all(refresh not in text for text in shown)
    assert json.loads(login.stdout)["expires_at"], "login --json says when the sign-in ends"


def test_an_older_rlx_sign_in_over_this_one_is_never_renewed(
    runner: CliRunner, signin: IdentityProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An rlx of 0.10.6 still running signs in after this one, and replaces only the keys it
    knows: this one's refresh token, its moment of sign-in and its environment's key stay
    beside a token they were not written for. None of them is read beside it, so the older
    token is never renewed with this one's refresh token, which would end this sign-in."""
    _login(runner, signin.url)
    older, elsewhere = "aisq_" + "p" * 43, "http://127.0.0.1:9"
    credentials.store(
        replace=("iam_api_url", "iam_token", "iam_token_expires_at", "iam_scope", "iam_sub",
                 "iam_email", "iam_name", "iam_client_id"),
        iam_api_url=elsewhere,
        iam_token=older,
        iam_scope="openid profile email aisquare",
        iam_sub="sub-dev-b",
        iam_email="dev.b@example.com",
        iam_name="Dev B",
        iam_client_id="aisquare-cli",
    )  # fmt: skip
    session = iam.stored_session()
    assert session is not None, "that 0.10.6 sign-in, whole"
    assert (session.api_url, session.token, session.email) == (
        elsewhere,
        older,
        "dev.b@example.com",
    )
    assert session.refresh_token == "" and session.issued_by == iam.default_issuer(elsewhere)
    monkeypatch.setenv("AISQUARE_API_URL", elsewhere)
    _later(monkeypatch, signin, 2 * HOUR)

    with pytest.raises(iam.IamError):
        iam.request(PING, api_url=elsewhere)

    assert signin.refreshes == 0, "it renews nothing"
    assert not signin.families[-1]["off"], "this sign-in's refresh token was not spent"


def test_one_day_before_the_end_it_says_day_not_days(
    runner: CliRunner, signin: IdentityProviderStub
) -> None:
    signin.refresh_token_lifetime = 30 * 3600
    _login(runner, signin.url)
    whoami = runner.invoke(app, ["whoami"])
    assert "expires in 1 day ·" in whoami.output or whoami.output.rstrip().endswith(
        "expires in 1 day"
    ), whoami.output
    assert "1 days" not in whoami.output
