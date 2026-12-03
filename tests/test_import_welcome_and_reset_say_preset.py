"""Three services' sentences the app shows say rlx's words: preset, and no command (#83).

The rule is R13 (the app never points a person to the command line) and Q15 (the app calls a
role's binding its preset). Each sentence is tested both ways: where the app shows it, and at
a shell, where it is byte for byte what it was.

**The persona Import dialog's "no engine" refusal** (``services/persona_import.py``).

Tester #5278 on #26, live on rc ef0485d0: with no import engine able to run, the Import dialog
(the Personas page's Import, and the Spawn dialog's Persona Import…) showed "… api engine: no
usable credentials — set ANTHROPIC_API_KEY or run `ant auth login`) — start or bind a manager
(its agent on PATH and signed in), or install aisquare-cli[llm] and provide Anthropic
credentials". That is a command, the CLI's word for a preset and a pip extra, in the app.
``services/persona_import.py`` composes it, so the app gets rlx's words through
``shell_advice``, and a shell's text is byte for byte what it was. #79's sweep
(``tests/test_service_words_the_app_shows.py``) now reads that file too.

**Welcome's agent step** (``services/first_run.py``, reviewer #5292 on #26): with a config
that will not parse, step 2 showed "could not read the agent binding: …". It now says "the
manager's preset" in the app. **The explainability Reset** (``services/explainability_ops.py``,
the same review): an env file that holds more than rlx's lines ended "or the binding's
env_files.X". The app now says to unset the key in the role's preset in App settings.

The import engines here are the real ones (the suite's ``no_real_llm_import`` replaces them), and
neither can run. The manager engine's process is refused as a missing binary is
(``FileNotFoundError``), and nothing is started. The api engine gets a stand-in ``anthropic``
module, so no request is made; tests never call the SDK (``pyproject.toml``).
"""

from __future__ import annotations

import subprocess
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal, NoReturn

import pytest
from textual.pilot import Pilot
from textual.widgets import Input, Static
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.persona_dialogs import WRITES, ImportPersonaScreen
from aisquare.core import harness
from aisquare.core import program as prog
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.config import load_config, save_config
from aisquare.core.personas import PersonaError
from aisquare.services import agent_launch, first_run, persona_import
from aisquare.services import explainability_ops as ops
from aisquare.services import personas as personas_service
from tests.test_service_words_the_app_shows import FLAG, SHELL_LINE
from tests.test_ui_personas import Host, drive, press, settle, shown
from tests.test_ui_spawn import BIND_WORDS

_REAL_MANAGER = persona_import.draft_with_manager
_REAL_API = persona_import.draft_with_api

Outcome = Literal["no credentials", "rejected", "no sdk"]

API_REASON: dict[Outcome, tuple[str, str]] = {
    "no credentials": (
        "api engine: no usable credentials — set ANTHROPIC_API_KEY or run `ant auth login`",
        "api engine: no usable credentials",
    ),
    "rejected": (
        "api engine: no usable credentials — set ANTHROPIC_API_KEY or run `ant auth login`",
        "api engine: no usable credentials",
    ),
    "no sdk": (
        "api engine: the anthropic SDK is not installed — pip install 'aisquare-cli[llm]'",
        "api engine: the anthropic SDK is not installed",
    ),
}
"""Each way the api engine cannot run: the reason a shell reads, and the one the app shows."""

SHELL_FIXES = (
    "start or bind a manager (its agent on PATH and signed in), or install aisquare-cli[llm] "
    "and provide Anthropic credentials"
)
"""The CLI's way out, byte for byte what rc ef0485d0 printed."""

APP_FIXES = (
    "install the manager's agent and sign it in on the Accounts page, or change the manager's "
    "preset in Settings ▸ App settings; the api engine needs Anthropic credentials set in the "
    "environment rlx runs in"
)

NEVER_IN_THE_APP = ("ant auth login", "aisquare-cli[llm]", "pip install", "pip ")
"""What tester #5278 read in the dialog: a command, the ``llm`` extra and pip."""


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The real engines, and no ``claude`` to start: the manager engine's process is refused
    as a binary not on PATH is. Only ``persona_import`` sees the stand-in ``Popen``."""
    monkeypatch.setattr(persona_import, "draft_with_manager", _REAL_MANAGER)
    monkeypatch.setattr(persona_import, "draft_with_api", _REAL_API)
    calls: list[list[str]] = []

    def popen(argv: list[str], **_: Any) -> subprocess.Popen[str]:
        calls.append(list(argv))
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    module = types.ModuleType("subprocess")
    module.__dict__.update(vars(subprocess))
    module.__dict__["Popen"] = popen
    monkeypatch.setattr(persona_import, "subprocess", module)
    return calls


def _no_api(monkeypatch: pytest.MonkeyPatch, outcome: Outcome) -> None:
    """The api engine cannot run: an SDK with no credentials anywhere (the bare ``TypeError``
    the real one raises), an SDK whose key is refused, or no SDK."""
    if outcome == "no sdk":
        monkeypatch.setitem(sys.modules, "anthropic", None)
        return

    class AnthropicError(Exception):
        pass

    class AuthenticationError(AnthropicError):
        pass

    class _Messages:
        def parse(self, **_: Any) -> object:
            if outcome == "rejected":
                raise AuthenticationError("401")
            raise TypeError(
                "Could not resolve authentication method. Expected either api_key or "
                "auth_token to be set."
            )

    class Anthropic:
        def __init__(self) -> None:
            self.messages = _Messages()

        def close(self) -> None:
            pass

    module = types.ModuleType("anthropic")
    module.__dict__.update(
        Anthropic=Anthropic, AnthropicError=AnthropicError, AuthenticationError=AuthenticationError
    )
    monkeypatch.setitem(sys.modules, "anthropic", module)


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Notes that are no skill, so an engine must draft them (tester #5278's ``scout.md``)."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)  # outside any repository: the import writes the user's layer
    notes = tmp_path / "scout.md"
    notes.write_text("Scout the codebase before you change it.\n", encoding="utf-8")
    yield notes


def _manager_reason() -> str:
    return f"manager engine: {persona_import.manager().binary.binary!r} is not on PATH"


def _refusal(reasons: list[str], fixes: str) -> str:
    return f"no import engine could run ({'; '.join(reasons)}) — {fixes}"


def _at_a_shell(notes: Path) -> PersonaError:
    """The same import as the dialog's defaults send it (``import_kwargs``), at a shell."""
    with pytest.raises(PersonaError) as caught:
        personas_service.import_source(
            str(notes),
            layer=WRITES,
            root=None,
            name=None,
            force=False,
            llm="auto",
            condense=False,
            engine=None,
            model=None,
            confirm=lambda _view: True,
        )
    return caught.value


def _in_the_dialog(notes: Path) -> str:
    """What the real Import dialog's status line shows, with the app up in this process."""

    async def scenario(pilot: Pilot[None], host: Host) -> str:
        dialog = host.screen
        assert isinstance(dialog, ImportPersonaScreen)
        dialog.query_one("#import-source", Input).value = str(notes)
        await pilot.pause()
        await press(pilot, "#import-submit")
        await settle(pilot)
        return shown(dialog.query_one("#import-status", Static))

    prog.enter_app()
    try:
        return drive(scenario, dialog=ImportPersonaScreen(None))
    finally:
        prog.leave_app()


@pytest.mark.parametrize("outcome", list(API_REASON))
def test_the_import_dialog_with_no_engine_says_where_in_rlx_to_act_and_names_no_command(
    started: list[list[str]],
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: Outcome,
) -> None:
    _no_api(monkeypatch, outcome)
    shell_reason, app_reason = API_REASON[outcome]

    status = _in_the_dialog(source)
    shell = _at_a_shell(source)

    assert shell.code == "no_import_engine"
    assert shell.rule == _refusal([_manager_reason(), shell_reason], SHELL_FIXES)
    assert status == str(shell).replace(
        shell.rule, _refusal([_manager_reason(), app_reason], APP_FIXES)
    )
    assert status.endswith(APP_FIXES)
    assert BIND_WORDS.search(status) is None
    assert FLAG.search(status) is None
    assert SHELL_LINE.search(status) is None
    assert [word for word in NEVER_IN_THE_APP if word in status] == []
    assert len(started) == 2, "the manager engine was asked once in each place, and ran nothing"


def test_the_cli_s_persona_import_prints_the_shell_s_way_out_byte_for_byte(
    started: list[list[str]],
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    """``rlx persona import``, at a shell: its refusal names the binding, ``ant auth login``
    and the ``llm`` extra, as it did before #83."""
    _no_api(monkeypatch, "no credentials")

    done = runner.invoke(app, ["persona", "import", str(source), "--yes"])

    assert done.exit_code == 1, done.output
    said = " ".join(done.output.split())
    expected = _refusal([_manager_reason(), API_REASON["no credentials"][0]], SHELL_FIXES)
    assert " ".join(expected.split()) in said
    assert started, "the manager engine was asked"


# --- Welcome's agent step: the manager's preset (reviewer #5292 on #26) -------------------


UNREADABLE = "config.toml: [team.profiles.manager] is not a table"
"""Why step 2 could not read whose agent it looks for, as the resolvers raise it."""


@pytest.fixture
def unreadable_preset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both of step 2's resolvers refuse the manager's settings (``harness.resolve_binary``
    for Claude Code, ``agent_launch.resolve`` for another agent), as a config they cannot read
    makes them: the step still reads the rest, and says why."""

    def refuse(*_args: object, **_kwargs: object) -> NoReturn:
        raise ValueError(UNREADABLE)

    monkeypatch.setattr(harness, "resolve_binary", refuse)
    monkeypatch.setattr(agent_launch, "resolve", refuse)


def _both(read: Callable[[], str | None]) -> tuple[str, str]:
    """What ``read`` says at a shell, then where the app shows it."""
    shell = read()
    prog.enter_app()
    try:
        app_side = read()
    finally:
        prog.leave_app()
    assert shell is not None and app_side is not None
    return shell, app_side


def _the_clause(problem: str, lead: str) -> str:
    """The one clause of a problem list (``"; "``-joined) that starts with ``lead``."""
    [clause] = [part for part in problem.split("; ") if part.startswith(lead)]
    return clause


def test_welcome_s_claude_code_step_says_the_manager_s_preset_when_its_preset_cannot_be_read(
    unreadable_preset: None,
) -> None:
    """``first_run.py:322``: Welcome's step 2 (welcome.py) shows the problem as it is."""

    def read() -> str | None:
        return first_run.probe_claude(
            sign_in=False,
            which=lambda _name: None,
            connected=lambda: False,
            signed_in=lambda: False,
            hooks_off=lambda: None,
            refusal=lambda: None,
        ).problem

    shell, app_side = _both(read)

    at_a_shell = _the_clause(shell, "could not read ")
    in_the_app = _the_clause(app_side, "could not read ")
    assert at_a_shell.startswith("could not read the agent binding: ")
    assert in_the_app == at_a_shell.replace(
        "could not read the agent binding: ", "could not read the manager's preset: ", 1
    )
    assert BIND_WORDS.search(app_side) is None


def test_welcome_s_other_agent_step_says_the_manager_s_preset_when_its_preset_cannot_be_read(
    unreadable_preset: None,
) -> None:
    """``first_run.py:531``: the same, for an agent that is not Claude Code (Codex)."""

    def read() -> str | None:
        return first_run._probe_agent(
            get_adapter("codex"), sign_in=False, which=lambda _name: None, cwd=None
        ).problem

    shell, app_side = _both(read)

    at_a_shell = _the_clause(shell, "could not read the agent")
    in_the_app = _the_clause(app_side, "could not read the manager")
    assert at_a_shell.startswith("could not read the agent binding: ")
    assert in_the_app == at_a_shell.replace(
        "could not read the agent binding: ", "could not read the manager's preset: ", 1
    )
    assert BIND_WORDS.search(app_side) is None


# --- the explainability Reset's env file: the preset's Unset key (reviewer #5292 on #26) ---


def test_the_app_s_reset_says_to_unset_the_key_in_the_preset_and_a_shell_names_the_binding(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``explainability_ops.py:3133``: an env file that holds more than rlx's lines is never
    edited, so its entry is kept, and the reset says what to do instead. The app's Reset
    (views/explainability.py) shows it as ``reset incomplete — <where>: <why>``."""
    from aisquare.cli.ui.views import explainability as explainability_view
    from tests.test_explainability_routing import HEADERS, FakeServer, _configure, _profile

    _configure(enabled=False)
    holder = tmp_path / "headers"
    holder.write_text(f"Authorization: Bearer corp-SECRET\n{HEADERS}\n", encoding="utf-8")
    config = load_config()
    config.team.profiles["coder"] = _profile()
    config.team.profiles["coder"].env_files["ANTHROPIC_CUSTOM_HEADERS"] = str(holder)
    save_config(config)
    monkeypatch.setattr(ops, "_fleet_tmux_server", lambda: FakeServer(running=False))

    def read() -> str | None:
        return explainability_view.reset_routing().message

    shell, app_side = _both(read)

    lead = f"{holder} holds more than ours — remove our lines from it yourself, or "
    assert f"{lead}the binding's env_files.ANTHROPIC_CUSTOM_HEADERS" in shell
    assert (
        f"{lead}unset ANTHROPIC_CUSTOM_HEADERS in coder's preset in Settings ▸ App settings"
        in app_side
    )
    assert BIND_WORDS.search(app_side) is None
    assert "SECRET" not in app_side
    assert load_config().team.profiles["coder"].env_files == {
        "ANTHROPIC_CUSTOM_HEADERS": str(holder)
    }


@pytest.mark.parametrize("source", ["config", "env", "env:global", "default"])
def test_welcome_names_where_a_missing_agent_was_chosen_in_the_app_s_words(source: str) -> None:
    """Reviewer #5342 on #83: step 2 said "(set by: config)", "(set by: env)" or "(set by:
    env:global)" for an agent the fleet starts that is not on PATH. It now takes #701's words
    for where a role's binary came from (``fleet._CHOSEN_IN_APP``): the role's preset, the
    environment rlx runs in, or the default."""
    from aisquare.cli.ui.views import welcome
    from aisquare.services import fleet as fleet_service

    missing = first_run.ClaudeState(wanted="/opt/demo/agent", source=source)

    said = welcome.claude_text(missing, platform="darwin").plain

    assert said.startswith(
        f"✗ The fleet starts /opt/demo/agent ({fleet_service._CHOSEN_IN_APP[source]}), "
        "and it is not on your PATH."
    )
    assert "set by" not in said and f": {source}" not in said
    assert BIND_WORDS.search(said) is None
