"""The CI test bed's doctor rows (``services.ci_doctor``): every question a developer would
ask, one line each. Dormant: ``aisquare doctor`` no longer shows them
(tests/test_doctor_leaves_out_retired_rows.py), so these call the parked ``checks()``.

Off is ``ok`` and touches nothing. On, the checks are asked in the order the
hooks would hit them, each probe is bounded by the transport's own deadline,
credentials never reach the output, and the descriptor is fetched without
being cached — a diagnostic must not create state.
"""

from __future__ import annotations

import socket
import time
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import paths
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import ci_client, ci_doctor, diagnostics
from tests.ci_support import RUN, wire
from tests.stub_ci_server import StubCI, error_v1, live_descriptor, serve


@pytest.fixture
def stub() -> Iterator[StubCI]:
    yield from serve()


def _ci_checks() -> dict[str, DoctorCheck]:
    return {c.name: c for c in ci_doctor.checks()}


def test_off_is_ok_and_asks_the_network_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off is the intended state for everyone not asked to run the experiment;
    a permanent warning trains people to ignore the one line that matters."""
    monkeypatch.delenv(ci_client.ENABLED_ENV_VAR, raising=False)
    monkeypatch.setattr(
        ci_client, "exchange", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
    )
    checks = _ci_checks()
    assert set(checks) == {"ci test bed"}
    assert checks["ci test bed"].status is CheckStatus.ok
    assert "off" in checks["ci test bed"].detail


def test_enabled_without_an_endpoint_warns_with_a_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    check = _ci_checks()["ci test bed"]
    assert check.status is CheckStatus.warn
    assert "not_configured" in check.detail and check.fix and "AISQUARE_CI_URL" in check.fix


def test_a_scheme_less_url_gets_its_own_line_not_a_reachability_guess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, "example.com")
    checks = _ci_checks()
    assert set(checks) == {"ci test bed"}
    assert checks["ci test bed"].status is CheckStatus.warn
    assert "http(s)://" in checks["ci test bed"].detail
    assert "reachable" not in checks["ci test bed"].detail


def test_a_missing_token_and_a_missing_run_are_named_separately(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, stub.url)
    no_key = _ci_checks()["ci test bed"]
    assert no_key.status is CheckStatus.warn and "bearer token" in no_key.detail
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    no_run = _ci_checks()["ci test bed"]
    assert no_run.status is CheckStatus.warn and "no run id" in no_run.detail
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, "kernel0001")
    bad_run = _ci_checks()["ci test bed"]
    assert bad_run.status is CheckStatus.warn and "not a run id" in bad_run.detail


def test_a_multi_line_token_is_named_not_echoed(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, stub.url)
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "sk-live-SUPERSECRET-1234\ninjected: x")
    check = _ci_checks()["ci test bed"]
    assert check.status is CheckStatus.warn and "more than one line" in check.detail
    assert check.fix and "one line" in check.fix
    for line in [*ci_doctor.checks(), *diagnostics.doctor()]:
        assert "SUPERSECRET" not in line.detail and "SUPERSECRET" not in (line.fix or "")


def test_a_healthy_stub_is_three_green_lines(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, isolated_home: Path
) -> None:
    wire(monkeypatch, stub)
    checks = _ci_checks()
    assert {name: c.status for name, c in checks.items()} == {
        "ci test bed": CheckStatus.ok,
        "ci endpoint": CheckStatus.ok,
        "ci descriptor": CheckStatus.ok,
    }
    assert RUN in checks["ci test bed"].detail
    assert "/ready answered 200" in checks["ci endpoint"].detail
    descriptor = checks["ci descriptor"].detail
    assert "hook_push on prompt_submit" in descriptor and "mcp_pull" in descriptor
    assert "60000 ms" in descriptor


def test_doctor_does_not_cache_the_descriptor_it_fetched(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, isolated_home: Path
) -> None:
    wire(monkeypatch, stub)
    ci_doctor.checks()
    assert not paths.ci_descriptor_path(RUN).exists()
    assert not paths.ci_cache_dir().exists()


@pytest.mark.parametrize(
    ("status", "phrase", "fix_word"),
    [(401, "token rejected", "AISQUARE_CI_KEY"), (404, "run not found", "AISQUARE_CI_RUN")],
)
def test_the_descriptor_line_says_which_credential_is_wrong(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, status: int, phrase: str, fix_word: str
) -> None:
    wire(monkeypatch, stub)
    stub.descriptor_json({"error": "no"}, status=status)
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn
    assert phrase in check.detail and check.fix and fix_word in check.fix
    assert "descriptor_unavailable" in check.detail


def test_the_descriptor_line_quotes_the_servers_error_code(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live 401 carries ``scope_resolution_failed`` and a sentence; both
    reach the line."""
    wire(monkeypatch, stub)
    stub.descriptor_json(
        error_v1("scope_resolution_failed", 401, "no valid experiment token."), status=401
    )
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn
    assert "token rejected (401) — scope_resolution_failed: no valid experiment token" in (
        check.detail
    )
    assert check.fix and "AISQUARE_CI_KEY" in check.fix


def test_the_fix_follows_the_status_not_words_in_the_servers_message(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 whose sentence says "token" must still point at the run; the
    word-matching this replaced would have pointed at the key."""
    wire(monkeypatch, stub)
    stub.descriptor_json(error_v1("not_found", 404, "no run for this token"), status=404)
    check = _ci_checks()["ci descriptor"]
    assert check.fix and "AISQUARE_CI_RUN" in check.fix and "AISQUARE_CI_KEY" not in check.fix


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("dependency_unavailable", "postgres lease expired; the pool is restarting"),
        ("contract_version_mismatch", "request body did not match the endpoint's contract"),
    ],
)
def test_a_servers_sentence_cannot_pick_the_client_side_fixes(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, code: str, message: str
) -> None:
    """ "expired" and "contract_version" select fixes for the client's OWN parse
    details — an expired descriptor, a skewed contract_version. Quoted from a
    server refusal they must not: a 503 whose message says "expired" is not an
    expired run, and the server's catch-all code for a malformed request is
    literally contract_version_mismatch."""
    wire(monkeypatch, stub)
    stub.descriptor_json(error_v1(code, 503, message), status=503)
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn and code in check.detail
    assert check.fix and "AISQUARE_CI=0" in check.fix, check.fix


def test_a_503_on_the_descriptor_route_names_the_servers_reason(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, stub)
    stub.descriptor_json(
        error_v1("dependency_unavailable", 503, f"run {RUN} has no completed build"), status=503
    )
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn
    assert "dependency_unavailable" in check.detail and "no completed build" in check.detail
    assert check.fix and "AISQUARE_CI=0" in check.fix


def test_an_expired_run_is_named_as_expired(stub: StubCI, monkeypatch: pytest.MonkeyPatch) -> None:
    wire(monkeypatch, stub)
    stub.descriptor_json(live_descriptor(expires_at="2026-01-01T00:00:00Z"))
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn and "expired" in check.detail


def test_an_unreachable_server_warns_truthfully(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, "http://127.0.0.1:1")
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)
    checks = _ci_checks()
    assert checks["ci endpoint"].status is CheckStatus.warn
    assert "prompts still work" in checks["ci endpoint"].detail
    assert "descriptor line" in checks["ci endpoint"].detail, "it defers; it does not predict"
    assert checks["ci descriptor"].status is CheckStatus.warn
    assert "descriptor_unavailable" in checks["ci descriptor"].detail, "the line that knows says so"


def test_credentials_in_the_url_never_reach_the_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing the doctor says carries the URL's password: no row's detail, nor its fix in
    the shell's words or the app's. Since #82 the URL is refused before any probe, so no
    transport is asked at all. The transport is the suite's stand-in all the same (#80): a
    probe that slipped past the refusal is recorded here, answered as the resolver once
    answered ``user:s3cr3t@127.0.0.1``, and fails the test; it never reaches a resolver."""
    asked: list[str] = []

    def resolver_fails(request: Any, timeout: float) -> Any:
        asked.append(request.full_url)
        raise urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided"))

    monkeypatch.setattr(ci_client, "urlopen", resolver_fails)
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, "http://user:s3cr3t@127.0.0.1:1")
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)
    for check in [*ci_doctor.checks(), *diagnostics.doctor()]:
        assert "s3cr3t" not in check.detail
        assert "s3cr3t" not in (check.fix or "")
        assert "s3cr3t" not in (check.ui_fix or "")
    assert asked == [], "refused before any probe (#82): the transport is never asked"


SECRET_URL = "http://user:s3cr3t@127.0.0.1:1"
"""A test bed URL with a user and password in it (#82)."""


@pytest.fixture
def looked_up(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every name resolution from here on: recorded, and refused, never sent to a resolver."""
    import socket

    asked: list[tuple[Any, ...]] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        asked.append(args)
        raise socket.gaierror(socket.EAI_NONAME, "not looked up in this test")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return asked


def _secret_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, SECRET_URL)
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)


def test_a_url_with_a_user_and_password_is_refused_and_never_looked_up(
    monkeypatch: pytest.MonkeyPatch, looked_up: list[tuple[Any, ...]]
) -> None:
    """#82, found by #80's network guard: urllib took ``user:s3cr3t@127.0.0.1`` for the host
    and asked the resolver for it, the credential in the DNS query. The test bed's auth is
    its bearer token (``AISQUARE_CI_KEY``) with no Basic auth, so the URL is refused: not
    configured, as a scheme-less one is. No name is looked up, by the doctor or by a request
    straight to the transport, and nothing said carries the password."""
    _secret_url(monkeypatch)

    rows = ci_doctor.checks()
    direct = ci_client.exchange(f"{SECRET_URL}/ready", method="GET", deadline_ms=2_000)

    assert looked_up == [], "no name resolution at all, the password in it or not"
    assert ci_client.endpoint() == "", "refused, as not configured"
    assert direct.reason == "not_configured" and direct.status is None
    assert direct.detail == ci_client.CREDENTIALS_REFUSED
    said = [direct.detail, *(text for row in rows for text in (row.detail, row.fix, row.ui_fix))]
    assert not [text for text in said if text and ("s3cr3t" in text or "user:" in text)], said


def test_the_test_bed_row_says_why_the_url_is_refused_in_the_app_s_words_and_the_shell_s(
    monkeypatch: pytest.MonkeyPatch, looked_up: list[tuple[Any, ...]]
) -> None:
    _secret_url(monkeypatch)

    [row] = ci_doctor.checks()

    assert row.name == "ci test bed" and row.status is CheckStatus.warn
    assert row.detail == (
        "enabled, but the test bed's URL can't be used: it holds a user name or password — "
        "every prompt records not_configured"
    ), "never the URL, nor any part of it (round 2, reviewer #5246)"
    assert row.fix == (
        "Give the URL alone and the token on its own: export AISQUARE_CI_URL=https://… and "
        "export AISQUARE_CI_KEY=…"
    )
    assert row.ui_fix == (
        "Give the test bed's URL without a user name or password, and its token as AISQUARE_CI_KEY"
    )


@pytest.mark.parametrize(
    "url",
    ["https://ci.example/base", "http://127.0.0.1:8080"],
    ids=["plain", "loopback-with-a-port"],
)
def test_a_url_with_no_user_or_password_is_used_as_it_was(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
    assert not ci_client.carries_userinfo(url)
    assert ci_client.endpoint() == url


@pytest.mark.parametrize(
    "url",
    [
        "http://user:s3cr3t@127.0.0.1:1",
        "https://user@ci.example",
        "https://:s3cr3t@ci.example",
        "https://ci.example/a@b",
    ],
    ids=["user-and-password", "a-user", "a-password", "an-@-in-the-path"],
)
def test_any_at_in_the_url_is_refused_a_user_a_password_or_one_in_the_path(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
    assert ci_client.carries_userinfo(url) and ci_client.endpoint() == ""


def test_a_black_hole_endpoint_cannot_hang_the_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic: a fake transport that sleeps well past the probe bound,
    recording the timeout it was handed. The bound is the transport's wall
    clock, so the sleep never matters and the timeout kwarg is what we asked."""
    seen: list[float] = []

    def black_hole(request: Any, timeout: float) -> Any:
        seen.append(timeout)
        time.sleep(60.0)  # a minute, not three seconds: the deadline fires first, however slow
        raise AssertionError("unreachable: the deadline fires first")

    monkeypatch.setattr(ci_client, "urlopen", black_hole)
    monkeypatch.setattr(ci_doctor, "_CI_PROBE_MS", 200)
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.URL_ENV_VAR, "http://blackhole.invalid")
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)
    started = time.monotonic()
    checks = _ci_checks()
    assert time.monotonic() - started < 30.0  # half the black hole's minute
    assert checks["ci endpoint"].status is CheckStatus.warn
    assert checks["ci descriptor"].status is CheckStatus.warn
    assert seen and all(abs(t - 0.2) < 0.01 for t in seen)


def test_the_checks_still_answer_when_the_url_is_garbage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typo'd URL used to raise out of the port parser and lose the whole report."""
    monkeypatch.setenv(ci_client.ENABLED_ENV_VAR, "1")
    monkeypatch.setenv(ci_client.KEY_ENV_VAR, "k")
    monkeypatch.setenv(ci_client.RUN_ENV_VAR, RUN)
    for url in ("http://localhost:99999", "http://host:notaport", "http://a..example.com"):
        monkeypatch.setenv(ci_client.URL_ENV_VAR, url)
        # A port that is no port is a URL urllib cannot read: refused, and said so without it
        # (#82 round 2); a host that does not answer, the endpoint row.
        assert any(
            c.name in ("ci endpoint", "ci test bed") and c.status is CheckStatus.warn
            for c in ci_doctor.checks()
        ), url
        assert any(c.name == "python" for c in diagnostics.doctor()), "the rest of doctor answers"


def test_a_transport_failure_that_mentions_expiry_does_not_get_the_fresh_run_fix(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An expired TLS certificate says "expired" too. The fix ladder must match
    the client's own phrase for an expired descriptor, not the word."""
    from aisquare.services import ci_descriptor

    wire(monkeypatch, stub)
    monkeypatch.setattr(
        ci_descriptor,
        "fetch",
        lambda *a, **k: ci_descriptor.DescriptorResult(
            None, "transport_error: [SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired"
        ),
    )
    check = _ci_checks()["ci descriptor"]
    assert check.status is CheckStatus.warn
    assert check.fix and "fresh run" not in check.fix and "AISQUARE_CI=0" in check.fix


def test_the_endpoint_line_does_not_predict_what_the_descriptor_line_knows(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, isolated_home: Path
) -> None:
    """/ready down while the descriptor route answers: the endpoint line must not
    say every turn will fail when the line beneath it proves otherwise."""
    wire(monkeypatch, stub)
    stub.ready_status = 503
    checks = _ci_checks()
    assert checks["ci endpoint"].status is CheckStatus.warn
    assert "every turn records" not in checks["ci endpoint"].detail
    assert "descriptor line" in checks["ci endpoint"].detail
    assert checks["ci descriptor"].status is CheckStatus.ok


def test_doctor_says_when_the_hooks_use_a_cached_descriptor_the_server_no_longer_publishes(
    stub: StubCI, monkeypatch: pytest.MonkeyPatch, isolated_home: Path
) -> None:
    """doctor fetches fresh; the hooks read the cache. When they disagree, every
    verdict above describes a descriptor the hooks are not using yet."""
    from aisquare.services import ci_descriptor

    wire(monkeypatch, stub)
    ci_descriptor.current(RUN, base=stub.url, key="k")  # cache the vendored (hook_push) descriptor
    stub.descriptor_json(live_descriptor(delivery=[{"kind": "direct_api"}]))
    checks = _ci_checks()
    assert "direct_api only" in checks["ci descriptor"].detail
    stale = checks["ci descriptor cache"]
    assert stale.status is CheckStatus.warn
    assert "hook_push on prompt_submit" in stale.detail and "direct_api only" in stale.detail
    assert "2099-01-01" in stale.detail
    ci_descriptor.forget(RUN)
    assert "ci descriptor cache" not in _ci_checks(), "silent when the two agree or none is cached"
