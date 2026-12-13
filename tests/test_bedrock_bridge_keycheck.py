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
from tests.bedrock_fake import FAKE_KEY, FakeBedrock, Reply, stream_reply

PROFILE = "global.amazon.ergo-1.0"


@pytest.fixture
def fake() -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        yield running


def _check(fake: FakeBedrock, key: str = FAKE_KEY, region: str = "us-east-1") -> KeyCheck:
    return check_key(key, region, PROFILE, endpoint=fake.url)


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
        check_key(key, region, profile, endpoint=fake.url)
    assert fake.received == []


def test_an_endpoint_that_is_neither_aws_nor_loopback_is_refused() -> None:
    with pytest.raises(upstream.EndpointRefused):
        check_key(FAKE_KEY, "us-east-1", PROFILE, endpoint="https://bedrock.example.com")


def test_no_answer_is_an_oserror_that_names_no_key() -> None:
    closed = FakeBedrock()
    url = closed.url
    closed.server_close()  # nothing listens there now
    with pytest.raises(OSError) as raised:
        check_key(FAKE_KEY, "us-east-1", PROFILE, endpoint=url)
    assert isinstance(raised.value, upstream.UpstreamUnreachable)
    assert FAKE_KEY not in str(raised.value)
