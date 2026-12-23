"""The key check an Ergo slot's add asks before it makes the slot (``bedrock_bridge.check_key``).

One ConverseStream call proves the key, its Region and the model's access; a Converse call
would pass a key the bridge's streamed turns are then refused (streaming is its own IAM
action). Each refusal comes back as Bedrock's status, exception name and words, the key taken
out, so the add can say what to fix. All against a fake Bedrock on loopback.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from aisquare.services.bedrock_bridge import KeyCheck, check_key, keycheck, upstream
from tests import bedrock_fake
from tests.bedrock_fake import FAKE_KEY, FakeBedrock, Reply, stream_reply


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


PROFILE = "global.amazon.ergo-1.0"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, running.url)
        yield running


def _check(fake: FakeBedrock, key: str = FAKE_KEY, region: str = "us-east-1") -> KeyCheck:
    return check_key(key, region, PROFILE)


def test_a_good_key_is_one_small_converse_stream_call_and_ok(fake: FakeBedrock) -> None:
    fake.queue.append(stream_reply(thinking=None, text=None, stop="max_tokens"))
    assert _check(fake, key=f"  {FAKE_KEY}\n") == KeyCheck(ok=True, status=200)
    (sent,) = fake.received
    assert sent.path == f"/model/{PROFILE}/converse-stream"
    assert sent.authorization == f"Bearer {FAKE_KEY}"
    assert sent.body == keycheck.CHECK_BODY
    assert sent.body["inferenceConfig"] == {"maxTokens": 16}
    assert sent.body["additionalModelRequestFields"] == {"reasoning_config": "low"}


@pytest.mark.parametrize("name", ["ThrottlingException", "ServiceQuotaExceededException"])
def test_a_throttle_proves_the_key_its_quota_is_spent(fake: FakeBedrock, name: str) -> None:
    fake.queue.append(
        Reply(status=429, headers={"x-amzn-errortype": name}, error={"message": "slow"})
    )
    found = _check(fake)
    assert (found.ok, found.status, found.aws_code) == (True, 429, name)


@pytest.mark.parametrize(
    ("status", "errortype", "message", "code"),
    [
        (
            403,
            "AccessDeniedException",
            "not authorized to perform bedrock:InvokeModelWithResponseStream",
            "AccessDeniedException",
        ),
        (
            403,
            "UnrecognizedClientException",
            "Credential should be scoped to a valid region.",
            "UnrecognizedClientException",
        ),
        (401, "", "Invalid API Key format", None),
        (404, "ResourceNotFoundException", "Model not found", "ResourceNotFoundException"),
        (
            400,
            "ValidationException:http://internal.amazon.com/coral/x/",
            "The provided model identifier is invalid.",
            "ValidationException",
        ),
    ],
)
def test_a_refusal_comes_back_as_bedrocks_status_name_and_words(
    fake: FakeBedrock, status: int, errortype: str, message: str, code: str | None
) -> None:
    headers = {"x-amzn-errortype": errortype} if errortype else {}
    fake.queue.append(Reply(status=status, headers=headers, error={"message": message}))
    assert _check(fake) == KeyCheck(ok=False, status=status, aws_code=code, aws_message=message)


def test_the_exception_name_is_read_from_the_body_when_the_header_is_missing(
    fake: FakeBedrock,
) -> None:
    fake.queue.append(
        Reply(
            status=403, error={"__type": "com.amazon.coral#AccessDeniedException", "Message": "no"}
        )
    )
    found = _check(fake)
    assert (found.aws_code, found.aws_message) == ("AccessDeniedException", "no")


def test_bedrocks_words_never_carry_the_key_back(fake: FakeBedrock) -> None:
    fake.queue.append(
        Reply(
            status=403,
            headers={"x-amzn-errortype": "UnrecognizedClientException"},
            error={"message": f"bad key {FAKE_KEY}"},
        )
    )
    found = _check(fake)
    assert found.aws_message == "bad key [redacted]"


@pytest.mark.parametrize(
    ("key", "region", "profile"),
    [
        (FAKE_KEY, "not a region", PROFILE),
        (FAKE_KEY, "us-east-1\n", PROFILE),
        (FAKE_KEY, "us.east-1", PROFILE),
        (FAKE_KEY, "us-east-1.evil.example", PROFILE),
        (FAKE_KEY, "us-east-1", "amazon.ergo-1.0"),
        ("two words", "us-east-1", PROFILE),
        ("", "us-east-1", PROFILE),
        ("ABSKé", "us-east-1", PROFILE),
    ],
)
def test_a_region_profile_or_key_that_is_no_such_thing_is_refused_and_nothing_is_sent(
    fake: FakeBedrock, key: str, region: str, profile: str
) -> None:
    with pytest.raises(ValueError):
        check_key(key, region, profile)
    assert fake.received == []


@pytest.mark.parametrize(
    ("named", "in_pytest"),
    [
        ("https://bedrock.example.com", True),
        ("http://10.0.0.7:8080", True),
        ("http://127.0.0.1:8080/steal", True),
        ("http://127.0.0.1:8080", False),
        ("http://127.0.0.1:99999", True),
        ("http://127.0.0.1.nip.io:8080", True),
        ("http://user@127.0.0.1:8080", True),
        ("https://127.0.0.1:8080", True),
        ("http://127.0.0.1", True),
    ],
)
def test_the_test_endpoint_switch_is_loopback_alone_and_inside_pytest_alone_and_else_refuses(
    monkeypatch: pytest.MonkeyPatch, named: str, in_pytest: bool
) -> None:
    monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, named)
    if not in_pytest:
        monkeypatch.delenv("PYTEST_CURRENT_TEST")
    with pytest.raises(upstream.EndpointRefused):
        check_key(FAKE_KEY, "us-east-1", PROFILE)


def test_outside_pytest_and_without_the_switch_the_key_goes_to_the_regions_endpoint_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(upstream.TEST_ENDPOINT_ENV, raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    assert (
        upstream.endpoint_in_use("eu-west-3") == "https://bedrock-runtime.eu-west-3.amazonaws.com"
    )


def test_inside_pytest_without_the_switch_nothing_is_sent_and_never_to_aws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(upstream.TEST_ENDPOINT_ENV, raising=False)
    with pytest.raises(upstream.EndpointRefused, match="inside a pytest run"):
        upstream.endpoint_in_use("us-east-1")
    with pytest.raises(upstream.EndpointRefused):
        check_key(FAKE_KEY, "us-east-1", PROFILE)


def test_no_answer_is_an_oserror_that_names_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = FakeBedrock()
    monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, closed.url)
    closed.server_close()  # nothing listens there now
    with pytest.raises(OSError) as raised:
        check_key(FAKE_KEY, "us-east-1", PROFILE)
    assert isinstance(raised.value, upstream.UpstreamUnreachable)
    assert FAKE_KEY not in str(raised.value)


def test_a_key_bedrock_refuses_in_its_own_words_is_said_to_need_another_key(
    fake: FakeBedrock,
) -> None:
    said = "Authentication failed: Please make sure your API Key is valid."
    fake.queue.append(Reply(status=403, error={"Message": said}))
    found = _check(fake)
    assert not found.ok
    assert found.key_refused
    assert found.aws_message == said


def test_missing_permissions_are_no_refused_key(fake: FakeBedrock) -> None:
    fake.queue.append(
        Reply(
            status=403,
            headers={"x-amzn-errortype": "AccessDeniedException"},
            error={"message": "not authorized to perform bedrock:InvokeModelWithResponseStream"},
        )
    )
    found = _check(fake)
    assert not found.ok
    assert not found.key_refused


def test_the_key_rule_is_the_providers_one(
    fake: FakeBedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import key_rule
    from aisquare.core.agent_adapters import claude_provider

    assert claude_provider.key_flaw is key_rule.key_flaw  # the add's rule and the bridge's
    monkeypatch.setattr(key_rule, "key_flaw", lambda key: "split")
    with pytest.raises(ValueError):
        _check(fake)
    assert fake.received == []


# review round 3 (seq 11553), 3: the key leaves Bedrock's words before they are cut


def test_a_long_key_bedrock_echoes_across_the_cut_never_comes_back_in_part(
    fake: FakeBedrock,
) -> None:
    long_key = "ABSK" + "Q" * 696
    echoed = "x" * 450 + f" {long_key} was not accepted"
    fake.queue.append(
        Reply(
            status=400,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": echoed},
        )
    )
    found = check_key(long_key, "us-east-1", PROFILE)
    said = found.aws_message or ""
    assert "[redacted]" in said
    pieces = [long_key[4:][at : at + 24] for at in range(0, 672, 12)]
    assert not [piece for piece in pieces if piece in said]


# tester round 2 (U4): what "unreachable" says is chosen by kind, never the exception's text


@pytest.mark.parametrize(
    "failure",
    [
        OSError(f"connection reset while sending x-api-key: {FAKE_KEY}"),
        ConnectionRefusedError(f"Authorization: Bearer {FAKE_KEY}"),
        TimeoutError(f"timed out; header was {FAKE_KEY}"),
    ],
)
def test_unreachable_words_never_quote_the_failures_own_text(failure: BaseException) -> None:
    said = upstream._unreachable_words(failure)
    assert FAKE_KEY not in said and "Bearer" not in said and "x-api-key" not in said
    assert said.startswith("Amazon Bedrock")
