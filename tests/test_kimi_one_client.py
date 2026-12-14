"""N1 (task #100): one Kimi request, one public GET, one locked marker writer.

The R1 hard review's unowned nits (``manager/kimi/R1-hard-review.md``, "Nits" and duplication rows
5, 6 and 7), as the contract states them:

- every request to Kimi is ``claude_kimi.ask``'s: one header set (``request_headers``), one
  timeout, one reading of the answer (``KimiAnswer.reading``, R1's B2 as decided on board seq
  31309), for the usage read, the doctor's ``--live`` and the add command's key check alike;
  the host of a URL is said by ``claude_provider.host`` alone;
- the service's GET is public (``services.claude_accounts.http_get``), and every Kimi caller
  reaches it;
- the marker's two Kimi writers, ``claude_kimi.set_auto`` (the opt-in) and
  ``services.kimi_slots.write_slot`` (a key's add or re-key), go through
  ``claude_provider.update_marker``, under one lock: a re-key racing an enable loses neither.

Fake ``sk-kimi-test-…`` keys and scripted answers only: nothing here reaches the network.
"""

from __future__ import annotations

import ast
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import atomic, locking
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.models import CheckStatus, UsageCause
from aisquare.services import claude_accounts as service
from aisquare.services import diagnostics, kimi_slots
from tests.test_kimi_accounts_usage import (
    EDGE_403,
    EDGE_403_HTML,
    KIMI_401,
    KIMI_AUTH_403,
    KIMI_PLAN_403,
    KIMI_PLAN_403_OPENAI,
    _kimi_slot,
    _models_list,
    _usages,
)
from tests.test_usage_aware_accounts import _slot

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
MODELS = json.dumps(_models_list("k3.1-pro")).encode()


class _Recorder:
    """Kimi as one scripted answer for every request (or an ``OSError`` raised), every request
    kept: its URL, its headers and its timeout."""

    def __init__(self, answer: tuple[int, bytes] | OSError | None = None) -> None:
        self.answer = answer
        self.asked: list[tuple[str, dict[str, str], float]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes, Mapping[str, str]]:
        self.asked.append((url, dict(headers), timeout))
        if isinstance(self.answer, OSError):
            raise self.answer
        if self.answer is not None:
            return self.answer[0], self.answer[1], {}
        if url.endswith(claude_kimi.USAGES_PATH):
            return 200, json.dumps(_usages(0.2)).encode(), {}
        return 200, MODELS, {}


# ------------------------------------------------------------------- one request, one GET


def test_every_kimi_request_is_the_one_request_through_the_one_public_get(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The usage read (with the plan tier ``/me`` names beside it, #106), the doctor's
    ``--live`` and the add command's key check, each called the way rlx calls it (no ``fetch``
    handed in), reach ``services.claude_accounts.http_get`` and
    send one header set with one timeout: the two header sets the review found
    (``User-Agent: rlx-accounts`` beside ``aisquare-cli/<v>``) and the two timeouts (15 s, 10 s)
    are one. No private GET is left to stub around it."""
    kimi = _Recorder()
    monkeypatch.setattr(service, "http_get", kimi)
    slot = _kimi_slot("a", auto=True)

    service.read_usage([slot])
    rows = diagnostics._provider_slot_checks(live=True)
    assert kimi_slots.check_key("sk-kimi-test-add") == "global"

    asked = [(url.rsplit("/", 1)[-1], headers, timeout) for url, headers, timeout in kimi.asked]
    assert [path for path, _, _ in asked] == ["usages", "me", "models", "models"], asked
    assert [headers for _, headers, _ in asked] == [
        claude_kimi.request_headers("sk-kimi-test-a"),
        claude_kimi.request_headers("sk-kimi-test-a"),
        claude_kimi.request_headers("sk-kimi-test-a"),
        claude_kimi.request_headers("sk-kimi-test-add"),
    ]
    assert {timeout for _, _, timeout in asked} == {claude_kimi.TIMEOUT_SECONDS}
    assert {headers["User-Agent"] for _, headers, _ in asked} == {
        claude_kimi.request_headers("x")["User-Agent"]
    }
    assert rows and all(row.status is CheckStatus.ok for row in rows), rows
    assert not hasattr(service, "_http_get") and not hasattr(kimi_slots, "_http_get")
    assert not hasattr(kimi_slots, "_host") and not hasattr(kimi_slots, "CHECK_TIMEOUT_SECONDS")


def _calls(tree: ast.AST) -> list[tuple[str, int]]:
    """Every ``"x-api-key"`` written as a string of its own, and every ``….split("//", …)``."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value == "x-api-key":
            found.append(("x-api-key", node.lineno))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "split"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "//"
        ):
            found.append(('split("//")', node.lineno))
    return found


def _region_host_parsers(tree: ast.AST) -> list[str]:
    """Every function that names Kimi's regions (``REGIONS``) and takes a host out of a URL
    with ``urlparse``/``urlsplit`` (``.hostname``, ``.netloc``): a host read past
    ``claude_provider.host``."""
    found: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        inside = list(ast.walk(fn))
        regions = any(
            (isinstance(n, ast.Attribute) and n.attr == "REGIONS")
            or (isinstance(n, ast.Name) and n.id == "REGIONS")
            for n in inside
        )
        parsed = any(
            isinstance(n, ast.Attribute)
            and n.attr in ("hostname", "netloc")
            and isinstance(n.value, ast.Call)
            and getattr(n.value.func, "id", getattr(n.value.func, "attr", None))
            in ("urlparse", "urlsplit")
            for n in inside
        )
        if regions and parsed:
            found.append(fn.name)
    return found


def test_no_second_kimi_header_set_or_host_helper_is_written_anywhere() -> None:
    """The contract's grep, as a test: a Kimi request's key header is written in one place
    (``claude_kimi.request_headers``) and a URL's host is cut out of it in one
    (``claude_provider.host``). A second copy in any module of the package fails here."""
    where: dict[str, list[str]] = {}
    parsers: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Spelled with "/" on every platform: Windows' backslashes matched none of the
        # spots below (run 47284170718, windows-py3.12 shard 1).
        module = path.relative_to(SRC).as_posix()
        for what, line in _calls(tree):
            where.setdefault(what, []).append(f"{module}:{line}")
        parsers += [f"{module}:{name}" for name in _region_host_parsers(tree)]
    # One function reads a Kimi host past `host`, on purpose (tester's nit on #784):
    # `kimi_region` MATCHES a URL a person, a session or a settings file wrote, where
    # `urlparse`'s lowercased host without its port is what matching wants (launch's inherited
    # routing and the doctor's routing row both ask it); `host` SAYS where a request of ours
    # goes, as its URL spells it. Any other reader of a region's host fails here.
    assert parsers == ["core/agent_adapters/claude_provider.py:kimi_region"], parsers
    assert [spot.split(":")[0] for spot in where.get("x-api-key", [])] == [
        "core/agent_adapters/claude_kimi.py"
    ], where
    assert [spot.split(":")[0] for spot in where.get('split("//")', [])] == [
        "core/agent_adapters/claude_provider.py"
    ], where


# ------------------------------------------------------------- one reading of the answer


@pytest.mark.parametrize(
    ("answer", "reading"),
    [
        ((200, MODELS), "answered"),
        (KIMI_401, "refused"),
        (KIMI_AUTH_403, "refused"),
        (KIMI_PLAN_403, "plan_refused"),
        (KIMI_PLAN_403_OPENAI, "plan_refused"),
        (EDGE_403, "unreadable"),
        (EDGE_403_HTML, "unreadable"),
        ((503, b"upstream down"), "unreadable"),
        (TimeoutError("timed out"), "unreadable"),
        ((404, b'{"error":"not found"}'), "not_there"),
        ((429, b'{"error":{"type":"rate_limit_error"}}'), "rate_limited"),
    ],
    ids=[
        "200",
        "401",
        "kimi-403",
        "plan-403",
        "plan-403-openai",
        "cloudflare-403",
        "html-403",
        "503",
        "timeout",
        "404",
        "429",
    ],
)
def test_the_key_check_the_usage_read_and_the_doctor_read_one_answer_alike(
    fake_home: Path, answer: tuple[int, bytes] | OSError, reading: str
) -> None:
    """One answer, one reading, three readers that agree on it. The add command's key check
    refused a key on any 403 before (``status in (401, 403)``), so Cloudflare's 403, which
    says nothing of the key, told the user their Console key was wrong; it now says Kimi could
    not be asked, as the usage read (a reading not taken now) and the doctor (nothing said of
    the key) do. A refusal of the key itself is a refusal to all three."""
    slot = _kimi_slot("a", auto=True)
    provider = claude_provider.provider_of(slot)
    assert provider is not None
    kimi = _Recorder(answer)

    said = claude_kimi.ask(provider.base_url, claude_kimi.MODELS_PATH, "sk-kimi-test-a", fetch=kimi)
    assert said.reading == reading
    assert said.host == provider.host == "api.kimi.ai"

    if reading == "answered":
        assert kimi_slots.check_key("sk-kimi-test-a", "global", fetch=kimi) == "global"
    elif reading == "refused":
        with pytest.raises(kimi_slots.KeyRejected, match=r"Kimi refused the key \(api\.kimi\.ai\)"):
            kimi_slots.check_key("sk-kimi-test-a", "global", fetch=kimi)
    elif reading == "plan_refused":
        with pytest.raises(kimi_slots.NoKimiCode, match="plan has no Kimi Code access") as plan:
            kimi_slots.check_key("sk-kimi-test-a", "global", fetch=kimi)
        assert "refused the key" not in str(plan.value), plan.value
    else:
        with pytest.raises(kimi_slots.KimiUnreachable) as unreachable:
            kimi_slots.check_key("sk-kimi-test-a", "global", fetch=kimi)
        assert "refused" not in str(unreachable.value), unreachable.value

    usage = claude_kimi.usage(provider, now=None, fetch=kimi)
    assert (usage.cause is UsageCause.key_refused) == (reading == "refused"), usage
    assert (usage.cause is UsageCause.plan_refused) == (reading == "plan_refused"), usage
    doctor = {check.name: check for check in claude_kimi.checks(provider, fetch=kimi)}
    refused_said = "Kimi refused the key" in doctor.get("key", doctor["endpoint"]).detail
    assert refused_said == (reading == "refused"), doctor
    plan_said = "plan" in doctor and not doctor["plan"].ok
    assert plan_said == (reading == "plan_refused"), doctor


# ------------------------------------------------------------------- one marker writer


def _rekey(account: Any) -> None:
    kimi_slots.write_slot(account, "sk-kimi-test-new", region="china", model="k3.1-pro[1m]")


def _enable(account: Any) -> None:
    assert claude_kimi.set_auto(account, True)


@pytest.mark.parametrize(
    ("first", "second"),
    [(_rekey, _enable), (_enable, _rekey)],
    ids=["a-re-key-then-an-enable", "an-enable-then-a-re-key"],
)
def test_a_re_key_racing_an_enable_loses_neither_write(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, first: Any, second: Any
) -> None:
    """The review's race, made to happen every time: ``first`` has read the marker and is about
    to write it back when ``second`` starts. Unlocked, ``second`` read the same old marker,
    wrote its field, and ``first``'s write put the old one back: a re-key's new region and
    model lost under an opt-in, or the opt-in lost under a re-key. Through the one locked
    writer, ``second`` waits for the lock, then reads what ``first`` wrote: both stand.

    No sleep decides it: ``first`` holds its write until ``second`` has either finished (which
    only an unlocked writer can do) or been turned away by the lock."""
    account = _kimi_slot("old")
    marker = account.config_dir / core.MARKER
    first_read = threading.Event()
    go_on = threading.Event()
    failures: list[BaseException] = []
    real_write = atomic.write_replacing
    real_lock = locking.lock_exclusive

    def write(target: Path, body: Any, **kwargs: Any) -> bool:
        if threading.current_thread().name == "first" and Path(target) == marker:
            first_read.set()
            go_on.wait(timeout=30)
        return real_write(target, body, **kwargs)

    def lock(fd: int) -> None:
        try:
            real_lock(fd)
        except OSError:
            if threading.current_thread().name == "second":
                go_on.set()  # turned away: ``first`` holds the marker's lock
            raise

    monkeypatch.setattr(atomic, "write_replacing", write)
    monkeypatch.setattr(locking, "lock_exclusive", lock)

    def run(name: str, step: Any) -> threading.Thread:
        def body() -> None:
            try:
                step(account)
            except BaseException as exc:  # handed to the test thread
                failures.append(exc)
            finally:
                if name == "second":
                    go_on.set()

        thread = threading.Thread(target=body, name=name)
        thread.start()
        return thread

    one = run("first", first)
    assert first_read.wait(timeout=30)
    two = run("second", second)
    one.join(timeout=60)
    two.join(timeout=60)

    assert failures == []
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data.get(claude_kimi.AUTO_FIELD) is True, data
    record = data[claude_provider.MARKER_FIELD]
    assert (record["region"], record["model"]) == ("china", "k3.1-pro[1m]"), data
    assert (data["slot"], data["created_by"]) == (account.slot, data["created_by"])
    assert (account.config_dir / claude_provider.MARKER_LOCK).is_file()


def test_the_marker_writer_keeps_every_other_field_and_writes_nothing_it_was_not_asked_to(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``update_marker``'s ``change`` decides whether anything is written; whatever it does not
    touch stays as it was, and a marker that is no JSON object is not written over: read under
    the lock, it is a ``ValueError`` (``read_marker``), which ``set_auto`` answers ``False``,
    though the slot read as Kimi's a moment before (the marker replaced in between)."""
    account = _kimi_slot("a")
    marker = account.config_dir / core.MARKER
    before = marker.read_bytes()
    provider = claude_provider.provider_of(account)
    assert provider is not None

    assert not claude_provider.update_marker(account, lambda data: False)
    assert marker.read_bytes() == before
    assert claude_provider.update_marker(account, lambda data: data.update(note="x") is None)
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data["note"] == "x" and data[claude_provider.MARKER_FIELD]
    assert data["slot"] == account.slot

    marker.write_text("[1, 2]", encoding="utf-8")
    assert claude_kimi.set_auto(account, True) is False  # no longer read as Kimi's
    with pytest.raises(ValueError, match="no JSON object"):
        claude_provider.update_marker(account, lambda data: True)
    # Kimi's when asked, no object under the lock: nothing written, and no exception.
    monkeypatch.setattr(claude_kimi, "provider_of", lambda _account: provider)
    assert claude_kimi.set_auto(account, True) is False
    assert marker.read_text(encoding="utf-8") == "[1, 2]"


def test_reading_the_opt_in_keeps_one_answer_for_the_marker_however_often_it_is_asked(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``auto_selectable`` is asked by every automatic choice. Its parse of the marker is kept
    by ``core.parsed_files`` under the marker's path and the parse function: one defined per
    call was never found again, so each call parsed the marker anew and left one more dead
    entry in the shared LRU (32 answers), pushing the slots' ``.claude.json`` parses out (H1 on
    #744, board seq 31302). Asked three times, the marker is one entry, and it answers."""
    from aisquare.core import parsed_files

    account = _kimi_slot("a", auto=True)
    marker = account.config_dir / core.MARKER
    settled = parsed_files._clock() + 10 * parsed_files.RACY_NS  # long since written
    monkeypatch.setattr(parsed_files, "_clock", lambda: settled)

    assert all(claude_kimi.auto_selectable(account) for _ in range(3))
    with parsed_files._LOCK:
        kept = [key for key in parsed_files._KEPT if key[0] == marker]
    assert len(kept) == 1, kept


# ------------------------------------------------------------------- Anthropic, as before


def test_an_anthropic_only_machine_asks_and_writes_as_before(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no Kimi slot, nothing of N1 shows: the usage read asks Anthropic's endpoint through
    the same GET with Anthropic's own headers (no Kimi header set), an opt-in on an Anthropic
    slot writes nothing, and no slot gains a marker lock."""
    work = _slot("work@example.com", "tok-work")
    marker = work.config_dir / core.MARKER
    before = marker.read_bytes()
    asked: list[tuple[str, dict[str, str]]] = []

    def anthropic(
        url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes, Mapping[str, str]]:
        asked.append((url, dict(headers)))
        return 200, b'{"five_hour": {"utilization": 10, "resets_at": null}}', {}

    monkeypatch.setattr(service, "http_get", anthropic)
    readings = service.read_usage([work])

    assert work.slot in readings
    assert len(asked) == 1 and "anthropic.com" in asked[0][0], asked
    assert "x-api-key" not in asked[0][1] and asked[0][1]["Authorization"] == "Bearer tok-work"
    assert claude_kimi.set_auto(work, True) is False
    assert marker.read_bytes() == before
    assert list(fake_home.rglob(claude_provider.MARKER_LOCK)) == []
