"""One native Kimi Code fleet agent, end to end, as the owner leaves one overnight (#122, KB5).

Run ``AISQUARE_TEST_KIMI=1 pytest -s tests/test_kimi_native_e2e.py`` with Kimi Code 2.9.0
installed (``tests/run_kimi_native.py`` runs it with the rest of the native Kimi suite, as CI's
``kimi`` job does). Every piece is tested on its own elsewhere: the adapter and its hooks (KB1),
accounts, usage and transcripts (KB2), its screen (KB3), the launch's races (#117). Here they run
together, on the real ``kimi`` against the native suite's loopback stub
(:class:`tests.test_claude_native.Stub`, a fake key, nothing leaves the machine), in a ``/var/tmp``
``mkdtemp`` removed after (:func:`tests.test_kimi_native.kimi_kit`), on two Kimi Code CLI slots
signed in with fake tokens whose API is the stub too. The stub plays the model as a model follows
its briefs (:func:`_model`): it claims the task its kickoff names, and, handed over, posts a note
and puts the task up for review.

The steps (:data:`STEPS`), each asserting what the owner would see:

1. ``fleet spawn`` a coder on its task, in a worktree: on an enabled Kimi Code CLI slot, in
   Ask When Needed (``workspace:auto``), which steps 4 and 5 are about: an agent's own mode,
   Never Ask, asks nothing (step 10);
2. its kickoff lands: the brief, the task in it, at the model;
3. it claims the task with ``rlx task claim``, unasked;
4. an ``rm -rf`` is asked for: ``attention``, a needs-you row in ``fleet status`` and a
   permission card on Remote's page (``GET /api/needs``), the command its words;
5. the card's quick answer, Approve once, sent as the page sends it (``POST /api/needs/answer``,
   through every check of its route), runs it;
6. the model's API answers Kimi's monthly-quota 429: the session ``limited``, its slot marked;
7. the agent is handed over to the other slot, with a fresh brief naming the limit;
8. it posts its note and puts the task up for review;
9. ``fleet top``, ``metrics tokens``, ``metrics stats``, the Transcript tab
   (``GET /api/transcript/<agent>``) and ``accounts usage`` show the run: its row on the slot it
   was handed to; its tokens by model and by account (both slots), those of ``k3.1-pro``
   included in the Kimi plan; its brief and its note; and each slot read off nothing, as rlx
   sends a slot's token to Kimi's own hosts alone: "nothing was sent", the stub never asked;
10. ``fleet spawn`` a reviewer for that task, now in review, with nothing chosen for it:
   Never Ask, and never Plan mode, whose plan waits for a person ("Ready to
   build with this plan?") in every mode. It reads the task and posts its verdict with rlx
   commands, nobody asked (the task stays in review: a reviewer claims nothing); told to
   write a file, its Write tool is refused by rlx's hook and the model reads why; nothing of
   it ever needs a person.

A step that fails says which, what the owner should have seen, and every agent's pane. Each has a
knock-out (``tests/kimi_e2e_site/sitecustomize.py``): ``AISQUARE_KIMI_E2E_KNOCK_OUT=<step>`` breaks
the product piece the step stands on, and the scenario fails at that step. What a pull request
still in review adds is a step of its own once it lands (:data:`WAITING`); until then its test
skips, naming the pull request (CI's runner takes such a skip, and no other).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import program
from aisquare.core.agent_adapters import claude_kimi, get_adapter, kimi
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, FleetAgent, TeamTask
from aisquare.services import claude_accounts as accounts
from aisquare.services import fleet, team
from aisquare.services.remote_server import build_app
from tests.remote_kit_helpers import base, make_client, make_runtime, unlock
from tests.test_claude_native import Stub, Turn
from tests.test_kimi_cli_accounts import _sign_in
from tests.test_kimi_native import AGENT, FAKE_KEY, Kit, kimi_kit, model_config

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AISQUARE_TEST_KIMI") != "1", reason="opt-in native Kimi Code test"
    ),
    pytest.mark.usefixtures("real_kimi"),  # conftest hides `kimi` from every other test (107)
]

SITE = Path(__file__).with_name("kimi_e2e_site")
"""The knock-outs' folder, on the agents' ``PYTHONPATH`` while one is asked for."""


def _knock_outs() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kimi_e2e_knock_outs", SITE / "sitecustomize.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


KNOCK_OUTS = _knock_outs()
MODEL = "k3.1-pro"
"""The Kimi model of its slots' homes (``model_config``): what its turns' ends record, included
in the Kimi plan."""
TITLE = "native e2e task: claim it, hand it over, put it up for review"
NOTE = "native e2e: carried on after the hand-over"
REVIEW = "native e2e: done, verify by reading the board"
VERDICT = "REVIEW native e2e: read unattended, and no file written"
READ_ONLY_REFUSAL = "rlx started this agent read-only, so its Write tool changes no file"
"""What a read-only agent's model reads when it calls Write (``kimi_asks``)."""

STEPS: dict[str, str] = {
    "spawn": "`fleet spawn` puts a Kimi coder on an enabled Kimi Code CLI slot, in a worktree",
    "kickoff": "its kickoff lands: the brief, its task in it, at the model",
    "claim": "it claims its task with `rlx task claim`, unasked",
    "ask": "an `rm -rf` is asked for: a needs-you row in `fleet status`, a card on Remote's page",
    "approve": "the card's Approve once, sent through Remote's page, runs it",
    "quota": "Kimi's quota 429 parks the session limited and marks its slot",
    "hand-over": "it is handed over to the other Kimi Code CLI slot, with a fresh brief",
    "review": "it posts its note and puts its task up for review",
    "seen": "`fleet top`, `metrics`, the Transcript tab and `accounts usage` show the run: its "
    "tokens by model and by account, included in the Kimi plan, and no token sent to the stub",
    "reviewer": "a reviewer on its defaults posts its verdict unasked in Never Ask, never in "
    "Plan mode, and its Write tool is refused: it writes no file and never needs you",
}
"""Each step, as what the owner sees: the order the scenario runs them in."""


@dataclass(frozen=True)
class Waiting:
    step: str
    landed: Callable[[], bool] | None
    """Whether the pull request is in this checkout (``None``: the scenario sees it land)."""


WAITING: dict[str, Waiting] = {
    "#119": Waiting(
        "the hand-over resumes the same Kimi Code session on the other slot (KB4's carry), "
        "where step 7 sees a fresh brief",
        None,
    ),
}
"""What a pull request still in review adds to the scenario once it lands, by its number."""

_TAKEN_OVER = re.compile(r"You are (\S+), taking over from a previous session")
_ITS_TASK = re.compile(r"Your task: .*?\((tsk_\w+)\)")
_YOU_ARE = re.compile(r"You are ([\w-]+)\.")


def _claim() -> re.Pattern[str]:
    """The claim its kickoff quotes, by the command name rlx tells an agent (``program.word``):
    ``rlx``, or ``aisquare`` where another ``rlx`` comes first on PATH."""
    return re.compile(rf"`({re.escape(program.word())} task claim \S+ --as \S+)`")


def _to_verify() -> re.Pattern[str]:
    """The read a reviewer's kickoff quotes, by the same command name."""
    word = re.escape(program.word())
    return re.compile(rf"It awaits your verification.*?`({word} task show \S+)`", re.S)


def _model(turn: Turn) -> str | None:
    """The stub's model: it does what its brief says, as a model would. Handed over, it posts its
    note and puts its task up for review; on a task's kickoff, it claims the task the way the
    brief quotes; a reviewer, whose brief says its task awaits its verification, reads it the
    way the brief quotes and posts its verdict as its standing cycle says, a result note
    (a task in review is nobody's to claim). Everything else is plain words."""
    said, word = turn.said, program.word()
    if (who := _TAKEN_OVER.search(said)) and (task := _ITS_TASK.search(said)):
        label = who[1]
        return (
            f'[[bash {word} note "{NOTE}" --as {label} && {word} task review {task[1]} '
            f'--note "{REVIEW}" --as {label}]]'
        )
    if (read := _to_verify().search(said)) and (who := _YOU_ARE.search(said)):
        return f'[[bash {read[1]} && {word} note "{VERDICT}" --kind result --as {who[1]}]]'
    if found := _claim().search(said):
        return f"[[bash {found[1]}]]"
    return None


@dataclass
class Run:
    kit: Kit
    slots: tuple[ClaudeAccount, ClaudeAccount]

    def rows(self) -> list[FleetAgent]:
        with store_session() as handle:
            return list(handle.fleet_agents(self.kit.project.id))

    def task(self, task_id: str) -> TeamTask:
        with store_session() as handle:
            found = handle.get_task(task_id)
        assert found is not None, task_id
        return found

    def board(self) -> list[tuple[str, str]]:
        with store_session() as handle:
            events = handle.recent_events(self.kit.project.id, limit=200)
        return [(event.kind, event.text) for event in events]

    def panes(self) -> str:
        """Every agent's pane, what a failed step prints."""
        shown: list[str] = []
        for row in self.rows():
            try:
                screen = self.kit.screen(row.pane_id)
            except Exception as exc:  # its window gone
                screen = f"(no pane: {exc})"
            shown.append(
                f"--- {row.label} on slot {row.account_slot}, pane {row.pane_id}\n{screen}"
            )
        return "\n".join(shown) or "(no agent)"


@dataclass
class Page:
    """Remote's page as a phone drives it: its app on the run's home, unlocked, its writes
    allowed (``tests/test_codex_native.py``'s Remote round trip)."""

    client: TestClient
    api: str

    @classmethod
    def opened(cls, where: Path) -> Page:
        runtime = make_runtime()
        runtime.set_allow_write(True)
        where.mkdir()
        client = make_client(build_app(runtime, dist_dir=where))
        assert unlock(client, runtime).status_code == 200
        return cls(client, f"{base(runtime)}/api")

    def cards(self, label: str) -> list[dict[str, Any]]:
        """``GET /api/needs``: the needs-you cards about ``label``."""
        said = self.client.get(f"{self.api}/needs")
        assert said.status_code == 200, said.text
        return [item for item in said.json()["items"] if item["agent"] == label]

    def answer(self, card: dict[str, Any], keys: list[str]) -> None:
        """``POST /api/needs/answer``: ``keys`` on ``card``, again while the page says its prompt
        is not drawn yet (409), as a phone taps again."""
        deadline = time.monotonic() + 20
        while True:
            body = {"id": card["id"], "keys": keys}
            said = self.client.post(f"{self.api}/needs/answer", json=body)
            if said.status_code == 200:
                assert said.json()["sent"] is True, said.text
                return
            assert said.status_code == 409, said.text
            assert "shows no prompt now" in said.json()["message"], said.text
            assert time.monotonic() < deadline, said.text
            time.sleep(0.5)

    def transcript(self, label: str, project: str) -> dict[str, Any]:
        """``GET /api/transcript/<label>``: the Transcript tab's page."""
        said = self.client.get(f"{self.api}/transcript/{label}", params={"project": project})
        assert said.status_code == 200, said.text
        shown: dict[str, Any] = said.json()
        return shown


@contextmanager
def step(run: Run, name: str) -> Iterator[None]:
    """One step of :data:`STEPS`: on a failure, which it was, what the owner should have seen,
    and every agent's pane."""
    number = list(STEPS).index(name) + 1
    try:
        yield
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise AssertionError(
            f"step {number} of {len(STEPS)} failed, {name}: {STEPS[name]}\n{exc}\n{run.panes()}"
        ) from exc
    print(f"step {number} {name}: {STEPS[name]} — seen", flush=True)


@pytest.fixture
def stub() -> Iterator[Stub]:
    with Stub() as running:
        running.script = _model
        yield running


def _soon(check: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)
    return True


def _cli(*argv: str) -> str:
    result = CliRunner().invoke(app, list(argv))
    assert result.exit_code == 0, (argv, result.output, result.exception)
    return result.output


def _slots(stub: Stub) -> tuple[ClaudeAccount, ClaudeAccount]:
    """Two Kimi Code CLI slots as ``rlx accounts add --agent kimi`` and a ``kimi login`` leave
    them (fake tokens, its API the stub: rlx reads no usage off Kimi), each opted in to automatic
    selection, as ``rlx accounts enable`` does (decision 100). Each home's model is the stub,
    :data:`MODEL`: a session rlx starts runs on its home's model, every ``KIMI_MODEL_*``
    variable left out (``kimi.CREDENTIAL_ENV``)."""
    made: list[ClaudeAccount] = []
    for name in ("one", "two"):
        account = core.create_account(AGENT)
        _sign_in(account.config_dir, name, base_url=f"{stub.url}/coding/v1")
        config = account.config_dir / "config.toml"
        login = config.read_text(encoding="utf-8")
        config.write_text(model_config(stub, MODEL) + "\n" + login, encoding="utf-8")
        accounts.set_disabled(str(account.slot), False)
        made.append(account)
    return made[0], made[1]


def _knocked_out(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = os.environ.get(KNOCK_OUTS.VARIABLE)
    if not asked:
        return
    assert asked in STEPS, f"{asked!r} is not a step: {', '.join(STEPS)}"
    monkeypatch.setenv("PYTHONPATH", KNOCK_OUTS.pythonpath(os.environ.get("PYTHONPATH")))
    KNOCK_OUTS.knock_out(asked, monkeypatch.setattr)


def test_a_kimi_coder_claims_asks_is_handed_over_on_its_quota_and_puts_its_task_up(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _knocked_out(monkeypatch)
    with kimi_kit(stub, monkeypatch) as kit:
        # A developer's own, which rlx leaves out of the session it starts: let in without its
        # key, it would fail every turn (`kimi.CREDENTIAL_ENV`).
        monkeypatch.setenv("KIMI_MODEL_NAME", MODEL)
        config = load_config()
        config.accounts.on_limit = "switch"
        save_config(config)
        run = Run(kit, _slots(stub))
        task, _ = team.add_task(TITLE, role="coder")

        with step(run, "spawn"):
            # Ask When Needed, asked for: steps 4 and 5 are its approval, on the board and
            # through Remote. An agent nothing is chosen for starts in Never Ask (step 10).
            receipt = fleet.spawn(
                kit.project, "coder", agent=AGENT, permission_mode="workspace:auto", task_id=task.id
            )
            row = receipt.agent
            label, pane = row.label, row.pane_id
            assert row.agent == AGENT, row
            assert row.account_slot in {slot.slot for slot in run.slots}, receipt.notes
            launched = kit.until(
                lambda: shown if "Directory:" in (shown := kit.screen(pane)) else None,
                60,
                "its welcome",
                pane,
            )
            assert f"Launching kimi [account {row.account_slot}]" in launched, launched
            assert "/.aisquare-worktrees/" in launched, "its own worktree"

        with step(run, "kickoff"):
            kit.until(lambda: kit.row(label).first_prompt == "acked", 120, "its kickoff", pane)
            # #117 (#856 part 1): the kickoff waited for Kimi Code's prompt, was read back off its
            # input box, and was acknowledged; the receipt says so.
            assert (receipt.prompt_typed, receipt.prompt_acked) == ("yes", True), receipt.notes
            sid = kit.until(lambda: kit.row(label).session_id, 60, "its session", pane)
            first = kit.until(lambda: kit.turns() or None, 60, "the kickoff's turn", pane)[0]
            assert task.id in first.said and TITLE in first.said, first.said
            assert "<aisquare-team" in first.said, "the board's context with it"

        with step(run, "claim"):
            # Nobody approves anything here: a claim that asked would never be claimed.
            kit.until(lambda: run.task(task.id).status == "doing", 120, "its task claimed", pane)
            assert run.task(task.id).claimed_by == sid
            kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after its claim", pane)
            ran = "".join(chunk for turn in kit.turns() for chunk in turn.tool_results)
            assert "claimed" in ran, ran

        canary = kit.home.parent / "canary"
        (canary / "keep").mkdir(parents=True)
        page = Page.opened(kit.home.parent / "page")

        def permission() -> dict[str, Any] | None:
            return next((card for card in page.cards(label) if card["kind"] == "permission"), None)

        with step(run, "ask"):
            fleet.tell(kit.project, label, f"[[bash rm -rf {canary}]]")
            kit.until(lambda: kit.state(sid) == "attention", 120, "its approval asked", pane)
            assert canary.is_dir(), "removed unasked"
            status = _cli("fleet", "status", "--project", kit.project.id)
            assert label in status and "needs you" in status.lower(), status
            card = kit.until(permission, 30, "its card on Remote's page", pane)
            assert [card["kind"] for card in page.cards(label)] == ["permission"]
            assert f"rm -rf {canary}" in f"{card['reason']} {card['excerpt']}", card
            # #855 (KB3's screen reader): rlx reads Kimi Code's approval panel off its pane, as
            # a dialog no line goes into, whose yes is its own Approve once.
            reader = screen_of(get_adapter(AGENT))
            panel = kit.until(
                lambda: reader.modal(kit.screen(pane).splitlines()),
                30,
                "its approval panel read off its pane",
                pane,
            )
            assert "Run this command?" in panel, panel
            assert reader.screen_prompt is not None
            prompt = reader.screen_prompt(kit.screen(pane).splitlines())
            assert prompt is not None and (prompt.shape, prompt.yes_key) == ("chooser", "1"), prompt

        with step(run, "approve"):
            approve = next(answer["keys"] for answer in card["answers"] if answer["label"] == "1")
            for _tap in range(3):  # a tap Kimi Code dropped is tapped again (#847)
                page.answer(card, approve)
                if _soon(lambda: not canary.exists(), 10):
                    break
                card = kit.until(permission, 30, "its card back on Remote's page", pane)
            assert not canary.exists(), "approved, and not run"
            kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after it", pane)

        session = kit.session(sid)
        assert session is not None
        leaving = next(slot for slot in run.slots if slot.slot == row.account_slot)
        other = next(slot for slot in run.slots if slot.slot != row.account_slot)
        with step(run, "quota"):
            stub.refuse_next.set()
            fleet.tell(kit.project, label, "carry on")
            kit.until(lambda: kit.state(sid) == "limited", 120, "the session limited", pane)
            marks = accounts.limit_marks().get(accounts.account_key(leaving), [])
            assert [mark.window for mark in marks] == [claude_kimi.MONTHLY], marks
            said = [text for kind, text in run.board() if kind.startswith("limited")]
            assert said and f"{label} hit its monthly limit" in said[0], run.board()

        with step(run, "hand-over"):
            moved = kit.until(
                lambda: next(
                    (
                        agent
                        for agent in run.rows()
                        if agent.account_slot == other.slot and agent.session_id not in (None, sid)
                    ),
                    None,
                ),
                120,
                "its row on the other slot",
                pane,
            )
            moving = [text for kind, text in run.board() if kind == "limited_handing_over"]
            assert moving and "moving it to another account" in moving[0], run.board()
            new_sid = moved.session_id
            assert moved.label == label and new_sid is not None
            kit.until(lambda: kit.state(new_sid) == "waiting", 120, "idle there", moved.pane_id)
            fresh = [
                turn.said for turn in kit.turns() if "taking over from a previous" in turn.said
            ]
            assert fresh and "monthly limit" in fresh[0], [t.said[:200] for t in kit.turns()]
            resumed = kit.session(new_sid)
            assert resumed is not None
            assert resumed.native_session_id != session.native_session_id, (
                "the hand-over resumed its Kimi Code session: #119 has landed, its step goes in "
                "(WAITING)"
            )

        with step(run, "review"):
            kit.until(
                lambda: run.task(task.id).status == "review",
                120,
                "its task in review",
                moved.pane_id,
            )
            notes = [text for kind, text in run.board() if kind == "note"]
            assert any(NOTE in text for text in notes), run.board()

        with step(run, "seen"):
            # Its row in `fleet top`: on the slot it was handed to, its session's tokens. Its
            # model is its home's, named `k3.1-pro` from the first request, as its turns' ends
            # name it (a `kimi login` names it `kimi-code/k3.1-pro`; `kimi_usage`).
            top = _cli("fleet", "top", "--project", kit.project.id, "--sort", "tokens")
            row_of = next((line for line in top.splitlines() if label in line), "")
            assert f"account {other.slot}" in row_of and re.search(r"\d\.\dK", row_of), top
            # Its tokens by model and by account, and its plan: `metrics`.
            tokens = _cli("metrics", "tokens")
            assert f"tokens on {MODEL}: included in the Kimi plan" in tokens, tokens
            stats = _cli("metrics", "stats", "--no-sweep")
            plan = rf"^{re.escape(MODEL)}\s.*included in the Kimi plan$"
            assert re.search(plan, stats, re.M), stats
            for slot in (leaving, other):
                assert re.search(rf"^account {slot.slot}\s+\S+\s+\d", stats, re.M), stats
            # The Transcript tab: the brief it was handed over with, and its note.
            tab_page = page.transcript(label, kit.project.id)
            drawn = tab_page["lines"]
            assert isinstance(drawn, list), tab_page
            tab = "\n".join(str(line) for line in drawn)
            assert "taking over from a previous" in tab and f"{program.word()} note" in tab, tab
            # `accounts usage`: a slot whose API is not Kimi's is read off nothing, and no token
            # is sent there (rlx asks Kimi's own hosts alone); the stub was never asked.
            usage = json.loads(_cli("accounts", "usage", "--json"))
            read = {
                entry["account"]["slot"]: (entry["usage"] or {}).get("reason")
                for entry in usage
                if entry["account"]["agent"] == AGENT
            }
            for slot in run.slots:
                assert read.get(slot.slot) == (
                    "the slot's managed:kimi-code provider names a host that is not Kimi's: "
                    "nothing was sent"
                ), read
            asked = [path for path in stub.gets if path.endswith(("/usages", "/me"))]
            assert not asked, asked

        with step(run, "reviewer"):
            # What a reviewer is spawned for: a task in review, here the coder's. One that is
            # todo is a coder's to claim, and rlx tells a reviewer so. It reads from the
            # project's own folder: the task's branch is checked out in the coder's worktree,
            # which is still there, and git gives a branch to one worktree.
            assert run.task(task.id).status == "review"
            reviewer = fleet.spawn(
                kit.project, "reviewer", agent=AGENT, task_id=task.id, worktree=False
            ).agent
            at = reviewer.pane_id
            its_slot = next(slot for slot in run.slots if slot.slot == reviewer.account_slot)
            kit.until(
                lambda: kit.row(reviewer.label).first_prompt == "acked", 120, "its kickoff", at
            )
            its = kit.until(lambda: kit.row(reviewer.label).session_id, 120, "its session id", at)
            # Its verdict is two rlx commands, and nobody approves anything here: in Plan mode,
            # or asked, no verdict would reach the board.
            kit.until(
                lambda: any(kind == "result" and VERDICT in text for kind, text in run.board()),
                120,
                "its verdict on the board",
                at,
            )
            assert run.task(task.id).status == "review", "the task is not a reviewer's to move"
            kit.until(lambda: kit.state(its) == "waiting", 120, "idle after its verdict", at)
            reviewing = kit.session(its)
            assert reviewing is not None and reviewing.native_session_id
            journalled = kimi.session_mode(its_slot.config_dir, reviewing.native_session_id)
            assert journalled == "auto", "Never Ask, as Kimi Code journals it"
            assert "Ready to build with this plan?" not in kit.screen(at)

            written = kit.workspace / "written-by-the-reviewer.txt"
            # Kimi Code's own Write call (its `path`), as `test_kimi_native`'s reviewer's.
            write = json.dumps({"path": str(written), "content": "changed by a reviewer"})
            fleet.tell(kit.project, reviewer.label, f"[[call Write {write}]]")
            kit.until(
                lambda: (
                    any(READ_ONLY_REFUSAL in "".join(t.tool_results) for t in kit.turns())
                    or written.exists()
                ),
                120,
                "the hook's refusal of its Write, read by the model",
                at,
            )
            assert not written.exists(), "a read-only reviewer wrote a file"
            kit.until(lambda: kit.state(its) == "waiting", 120, "idle after the refusal", at)
            assert not kit.lines(its), "a reviewer nobody watches needed a person"
            fleet.stop(kit.project, reviewer.label)

        fleet.stop(kit.project, label)
    assert FAKE_KEY not in json.dumps([turn.said for turn in kit.turns()])


def waiting_reason(pull: str) -> str:
    """The skip of the step that waits for ``pull`` (:data:`WAITING`): the one reason
    ``tests/run_kimi_native.py --no-skips`` takes, on that test alone."""
    return f"waits for {pull}: {WAITING[pull].step}"


@pytest.mark.parametrize("pull", list(WAITING))
def test_a_step_still_in_review_waits_for_its_pull_request(pull: str) -> None:
    """A step whose pull request is in review skips, naming it, until it lands; landed, this
    fails until its step is in the scenario (and its entry out of :data:`WAITING`)."""
    waiting = WAITING[pull]
    if waiting.landed is not None and waiting.landed():
        pytest.fail(f"{pull} has landed: add its step to the scenario: {waiting.step}")
    pytest.skip(waiting_reason(pull))


WAITING_TEST = test_a_step_still_in_review_waits_for_its_pull_request.__name__
"""The test whose skips CI's runner takes (``tests/run_kimi_native.waiting_skips``)."""
