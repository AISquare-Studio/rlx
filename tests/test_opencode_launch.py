"""What a launch of opencode is started with: its line, its settings and its account's files."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import locking, paths
from aisquare.core.agent_adapters import (
    opencode_copy,
    opencode_door,
    opencode_launch,
    opencode_permissions,
    opencode_trust,
)
from aisquare.core.agent_adapters.opencode_trust import Started
from aisquare.core.agent_adapters.types import PermissionIntent
from tests.opencode_account import key, sign_in

SESSION = "ses_0b3c1f62-7a51-4c62-9f0a-3b0f3c1d2e4f"


def _finish(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[list[str], dict[str, str], dict[str, Any]]:
    environ = {"AISQUARE_ROLE": "coder", **(env or {})}
    start = opencode_launch.finish(["/bin/opencode", *args], environ, home=tmp_path / "account")
    return start.argv, environ, json.loads(environ[opencode_launch.CONTENT_VAR])


def _options(settings: dict[str, Any]) -> dict[str, Any]:
    (plugin,) = settings["plugins"]
    options = plugin["options"]
    assert isinstance(options, dict)
    return options


def test_the_model_and_effort_leave_the_line_for_the_settings(tmp_path: Path) -> None:
    argv, _, settings = _finish(
        tmp_path, "--model", "acme/big/one", "--effort=high", "--print-logs"
    )
    assert argv[:3] == ["/bin/opencode", "--standalone", "--session"]
    assert argv[4:] == ["--print-logs", _options(settings)["window"]]
    assert settings["agents"]["rlx"]["model"] == "acme/big/one#high"
    assert settings["model"] == "acme/big/one", "a subagent takes the one at the top"
    assert _options(settings)["model"] == {
        "providerID": "acme",
        "id": "big/one",
        "variant": "high",
    }


def test_a_launch_that_names_no_model_leaves_opencode_its_own(tmp_path: Path) -> None:
    _, _, settings = _finish(tmp_path)
    assert "model" not in settings
    assert "model" not in settings["agents"]["rlx"]
    assert _options(settings)["model"] is None


def test_each_launch_names_a_session_and_a_resume_keeps_it(tmp_path: Path) -> None:
    first, second = (_finish(tmp_path)[0][3] for _ in range(2))
    assert first != second
    argv, _, settings = _finish(tmp_path, "--session", SESSION)
    assert argv.count("--session") == 1
    assert argv[3] == _options(settings)["session"] == SESSION


def test_a_launch_rlx_could_not_follow_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="--session"):
        _finish(tmp_path, "--continue")


def test_the_plugin_gets_the_door_it_reads(tmp_path: Path) -> None:
    argv, _, settings = _finish(tmp_path)
    options, folder = _options(settings), opencode_door.folder(argv[3])
    assert options["door"] == str(folder)
    assert options["key"] == (folder / "key").read_text(encoding="utf-8")
    assert options["hook"][-6:] == [
        "hook",
        "event",
        "--agent",
        "opencode",
        "--config-dir",
        str(tmp_path / "account"),
    ]


def test_the_window_is_opened_in_an_empty_folder_of_rlxs(tmp_path: Path) -> None:
    argv, _, settings = _finish(tmp_path)
    window, options = Path(argv[-1]), _options(settings)
    assert options["window"] == str(window) and options["folder"] == str(Path.cwd())
    assert window != Path.cwd() and [each.name for each in window.iterdir()] == [".git"]
    shut = {
        rule["action"]
        for rule in settings["agents"]["rlx"]["permissions"]
        if rule["effect"] == "deny" and str(window) in rule["resource"]
    }
    assert shut >= {"edit", "shell"}, "nor does its agent put anything there"

    (window / ".opencode" / "plugins").mkdir(parents=True)
    argv, _, _ = _finish(tmp_path)
    assert Path(argv[-1]).name == "window-2", "one with anything in it is not used"


@pytest.mark.parametrize(
    ("given", "env", "does"),
    [
        (["--prompt=-- go on\nplease"], {}, "first"),
        (["-p", "-- go on\nplease"], {"AISQUARE_FLEET_AGENT": "agt_1"}, "spawned"),
    ],
)
def test_the_first_message_waits_at_the_door_for_the_plugin(
    tmp_path: Path, given: list[str], env: dict[str, str], does: str
) -> None:
    """On opencode's own line it would run with the plugin, and its check of every command, or
    without. In a window of the fleet it is the spawn's, not what a person gave their own."""
    argv, env, settings = _finish(tmp_path, "--session", SESSION, *given, env=env)
    window = _options(settings)["window"]
    assert argv == ["/bin/opencode", "--standalone", "--session", SESSION, window]
    assert "go on" not in json.dumps(env)
    folder = opencode_door.folder(SESSION)
    (left,) = folder.glob("*.json")
    key = (folder / "key").read_text(encoding="utf-8")
    message = {"key": key, "do": does, "text": "-- go on\nplease"}
    assert json.loads(left.read_text(encoding="utf-8")) == message
    assert left.stat().st_mode & 0o777 == 0o600 or os.name == "nt"

    _finish(tmp_path, "--session", SESSION)
    assert not list(folder.glob("*.json")), "one nobody took is not the next launch's"


def test_the_account_is_opencodes_and_never_its_agents_shells(tmp_path: Path) -> None:
    account = tmp_path / "account"
    _, env, settings = _finish(
        tmp_path,
        env={"XDG_STATE_HOME": "/home/dev/state", "OPENCODE_DB": str(account / "opencode.db")},
    )
    assert env["XDG_STATE_HOME"] == str(account / "state")
    shell = _options(settings)["shell"]
    assert shell["XDG_STATE_HOME"] == "/home/dev/state", "the person's own is given back"
    assert shell["OPENCODE_DB"] is None, "the account's is not"
    assert shell[opencode_launch.CONTENT_VAR] is None


def test_what_other_parts_ask_for_is_in_the_one_document(tmp_path: Path) -> None:
    server = {"mcp": {"servers": {"aisquare": {"type": "local", "command": ["rlx"]}}}}
    _, env, settings = _finish(tmp_path, env={opencode_launch.LAYER_ENV: json.dumps(server)})
    assert settings["mcp"] == server["mcp"]
    assert opencode_launch.LAYER_ENV not in env


def test_a_launch_without_rlxs_server_leaves_its_name_to_nobody(tmp_path: Path) -> None:
    """The account allows a server of that name, and a project may have one."""
    _, _, settings = _finish(tmp_path)
    assert settings["mcp"]["servers"]["aisquare"]["disabled"] is True


def test_the_rule_every_agent_has_is_last_whatever_the_intent(tmp_path: Path) -> None:
    for intent in ("full:never", "workspace:never", "read_only:never", "workspace:ask"):
        env = {opencode_permissions.INTENT_ENV: intent}
        _, left, settings = _finish(tmp_path, env=env)
        assert opencode_permissions.INTENT_ENV not in left
        rules = settings["agents"]["rlx"]["permissions"]
        own = opencode_permissions.rules(PermissionIntent.parse(intent))
        assert rules[: len(own)] == own
        for held in (rules, settings["permissions"]):
            api = [r["effect"] for r in held if r["action"] in ("*", "opencode_api")]
            assert api[-1] == "deny"


def test_every_agent_of_a_launch_has_its_limits_and_none_is_given_leave(tmp_path: Path) -> None:
    """The plugin puts them on the session, after any agent's own rules; the settings hold them
    too, for a window whose plugin did not load. The leave to do everything is the launch's own
    agent's alone: opencode's ``explore`` would lose what it is refused."""
    for intent in ("full:never", "workspace:never", "read_only:never", "workspace:ask"):
        env = {opencode_permissions.INTENT_ENV: intent}
        _, _, settings = _finish(tmp_path, env=env)
        limits = settings["permissions"]
        assert _options(settings)["limits"] == limits
        assert not [r for r in limits if r["action"] == "*"]
        held = [r for r in settings["agents"]["rlx"]["permissions"] if r["effect"] != "allow"]
        assert [r for r in limits if r["effect"] != "allow"] == held
    # Nobody is there to answer what opencode has a subagent ask before it reads a `.env`.
    reads = {"action": "read", "resource": "*", "effect": "allow"}
    for intent, given in (("read_only:never", True), ("workspace:ask", False)):
        assert (reads in opencode_permissions.limits(PermissionIntent.parse(intent))) is given


def test_an_agents_tools_stay_out_of_the_messages_folder(tmp_path: Path) -> None:
    for intent in ("full:never", "workspace:ask"):
        env = {opencode_permissions.INTENT_ENV: intent}
        _, _, settings = _finish(tmp_path, env=env)
        door = _options(settings)["door"]
        for rules in (settings["permissions"], settings["agents"]["rlx"]["permissions"]):
            for action, asked in (
                ("read", f"{door}/key"),
                ("edit", f"{door}/1.json"),
                ("external_directory", f"{door}/*"),
                ("shell", f"cat {door}/key"),
            ):
                hits = [
                    rule["effect"]
                    for rule in rules
                    if fnmatchcase(action, rule["action"]) and fnmatchcase(asked, rule["resource"])
                ]
                assert hits[-1] == "deny", action


def test_a_reviewer_reads_and_nobody_is_asked(tmp_path: Path) -> None:
    _, _, settings = _finish(tmp_path, env={"AISQUARE_ROLE": "reviewer2"})
    rules = settings["agents"]["rlx"]["permissions"]
    assert {"action": "edit", "resource": "*", "effect": "deny"} in rules
    assert not [rule for rule in rules if rule["effect"] == "ask"]


def test_the_plugin_is_told_what_to_check_and_whom_to_ask(tmp_path: Path) -> None:
    """Only a launch whose agents work in the project alone has folders besides it: the
    temporary ones, and rlx's own of its projects, where a manager writes. Where a person is
    asked, they decide."""
    for intent, asks, alone in (
        ("workspace:never", False, True),
        ("full:never", False, False),
        ("read_only:never", False, False),
        ("workspace:ask", True, False),
    ):
        env = {opencode_permissions.INTENT_ENV: intent}
        guard = _options(_finish(tmp_path, env=env)[2])["guard"]
        assert guard["check"][-2:] == ["hook", "opencode-asks"]
        assert guard["asks"] is asks
        assert (guard["within"] is not None) is alone, intent
        if alone:
            assert {"/tmp", str(paths.projects_dir())} <= set(guard["within"])
            assert str(paths.rlx_home()) not in guard["within"], "nor its accounts and doors"


def test_the_account_keeps_its_settings_beside_rlxs_policies(tmp_path: Path) -> None:
    account = tmp_path / "account"
    account.mkdir()
    theirs = {"action": "mcp.use", "resource": "docs", "effect": "allow"}
    (account / "opencode.json").write_text(json.dumps({"theme": "nord", "policies": [theirs]}))
    for _ in range(2):
        opencode_launch.prepare_home(account)
    held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))
    assert held["theme"] == "nord"
    assert held["policies"].count(theirs) == 1
    assert held["policies"].count(held["policies"][-1]) == 1, "written once, not at each launch"
    assert json.loads((account / "service.json").read_text(encoding="utf-8")) == {"disabled": True}


def test_what_no_yes_lets_start_any_more_goes_from_the_policies_at_a_start(tmp_path: Path) -> None:
    account = tmp_path / "account"
    theirs = {"action": "plugin.use", "resource": "/mine.js", "effect": "deny"}
    for started in (Started(("/theirs.js",), ("db",), off=False), Started((), (), off=False)):
        opencode_launch.prepare_home(account, started)
        held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))
        named = [rule["resource"] for rule in held["policies"]]
        assert ("/theirs.js" in named, "db" in named) == (bool(started.plugins),) * 2
        if started.plugins:  # a person's own, after rlx's lines and among them
            held["policies"].append(theirs)
            held["policies"].insert(named.index("db"), {**theirs, "resource": "/another.js"})
        (account / "opencode.json").write_text(json.dumps(held), encoding="utf-8")
    opencode_launch.prepare_home(account)
    held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))
    assert held["policies"].count(theirs) == 1
    assert held["policies"].count({**theirs, "resource": "/another.js"}) == 1


def _plugin(settings: dict[str, Any]) -> Path:
    return Path(settings["plugins"][0]["package"])


def _allowed(account: Path) -> list[str]:
    """The plugins the account's policies let opencode load."""
    held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))["policies"]
    return [r["resource"] for r in held if (r["action"], r["effect"]) == ("plugin.use", "allow")]


def _another_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str = "// newer\n"
) -> Path:
    """An rlx whose plugin has other files than this one's."""
    other = tmp_path / "other" / "opencode_plugin"
    shutil.copytree(opencode_copy.PLUGIN, other)
    with (other / "guard.js").open("a", encoding="utf-8") as guard:
        guard.write(line)
    monkeypatch.setattr(opencode_copy, "PLUGIN", other)
    return other


def test_a_launch_from_another_rlx_leaves_the_plugin_of_a_running_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = tmp_path / "account"
    first = _plugin(_finish(tmp_path)[2])
    assert first.parent == account / opencode_copy.FOLDER
    assert _allowed(account) == [str(first)]
    _another_install(tmp_path, monkeypatch)
    second = _plugin(_finish(tmp_path)[2])
    assert second != first
    assert (second / "guard.js").read_text(encoding="utf-8").endswith("// newer\n")
    assert (first / "guard.js").is_file()
    assert _allowed(account) == sorted((str(first), str(second)))


def _launch_that_holds(account: Path) -> subprocess.Popen[str]:
    """A launch of this rlx's own, which becomes another program, as one becomes opencode."""
    program = (
        "import os, sys; from pathlib import Path;"
        "from aisquare.core.agent_adapters import opencode_copy;"
        "print(opencode_copy.hold(Path(sys.argv[1])), flush=True);"
        "os.execv('/bin/cat', ['cat'])"
    )
    return subprocess.Popen(
        [sys.executable, "-c", program, str(account)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


@pytest.mark.skipif("sys.platform == 'win32'", reason="a launch becomes opencode on POSIX alone")
def test_a_copy_goes_once_no_opencode_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = tmp_path / "account"
    account.mkdir()
    agent = _launch_that_holds(account)
    try:
        assert agent.stdout is not None
        old = Path(agent.stdout.readline().strip())
        assert old.is_dir()
        _another_install(tmp_path, monkeypatch)
        new = opencode_copy.hold(account)
        opencode_launch.prepare_home(account)
        assert old.is_dir(), "its agent runs"
        assert _allowed(account) == sorted((str(old), str(new)))
    finally:
        agent.kill()
        agent.communicate(timeout=30)
    opencode_launch.prepare_home(account)
    assert not old.exists()
    assert _allowed(account) == [str(new)]
    assert sorted(each.name for each in new.parent.iterdir()) == sorted((new.name, "lock"))


_AT_ONCE = """
import os, sys
from pathlib import Path
from aisquare.core.agent_adapters import opencode_copy, opencode_launch
account, plugin = map(Path, sys.argv[1:])
opencode_copy.PLUGIN = plugin
print("ready", flush=True)
sys.stdin.readline()
copy = opencode_copy.hold(account)
opencode_launch.prepare_home(account)
print(copy, flush=True)
os.execv("/bin/cat", ["cat"])
"""
_DIES = """
import sys
from pathlib import Path
from aisquare.core.agent_adapters import opencode_copy
with opencode_copy.changing(Path(sys.argv[1])) as folder:
    (folder / "half").mkdir()
    (folder / "half" / "index.js").write_text("export def")
    print("ready", flush=True)
    sys.stdin.read()
"""


@pytest.mark.skipif("sys.platform == 'win32'", reason="a launch becomes opencode on POSIX alone")
def test_launches_at_once_keep_each_their_line_and_wait_for_none_that_died(tmp_path: Path) -> None:
    """As where a manager starts four agents. Each is of another rlx, so each has a line of its
    own to lose; and one before them dies in the middle of its change."""
    account = tmp_path / "account"
    running: list[subprocess.Popen[str]] = []

    def runs(program: str, *args: Path) -> subprocess.Popen[str]:
        words = [sys.executable, "-c", program, str(account), *map(str, args)]
        pipe = subprocess.PIPE
        running.append(subprocess.Popen(words, stdin=pipe, stdout=pipe, text=True))
        return running[-1]

    def says(launch: subprocess.Popen[str]) -> str:
        assert launch.stdout is not None
        return launch.stdout.readline().strip()

    try:
        launches = []
        for n in range(4):
            plugin = shutil.copytree(opencode_copy.PLUGIN, tmp_path / f"rlx-{n}")
            with (plugin / "guard.js").open("a", encoding="utf-8") as guard:
                guard.write(f"// {n}\n")
            launches.append(runs(_AT_ONCE, plugin))
        dies = runs(_DIES)
        assert [says(each) for each in (*launches, dies)] == ["ready"] * 5
        for each in launches:
            assert each.stdin is not None
            each.stdin.write("go\n")
            each.stdin.flush()
        time.sleep(0.5)
        assert not (account / "opencode.json").exists(), "they wait for the one that has the lock"
        dies.kill()
        since = time.monotonic()
        copies = [says(each) for each in launches]
        assert time.monotonic() - since < opencode_copy._WAIT_S / 2
        assert len(set(copies)) == 4 and all(copies)
        assert _allowed(account) == sorted(copies)
        assert not (account / opencode_copy.FOLDER / "half").exists()
    finally:
        for each in running:
            each.kill()
            each.communicate(timeout=30)


@pytest.mark.skipif("sys.platform == 'win32'", reason="POSIX permission bits, and locks")
def test_a_folder_in_use_that_no_rlx_wrote_is_left_and_not_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = tmp_path / "account"
    first = _plugin(_finish(tmp_path)[2])
    by_hand, shut = first.parent / "by-hand", first.parent / "shut"
    shutil.copytree(first, by_hand)
    shut.mkdir(mode=0o000)
    using = os.open(by_hand, os.O_RDONLY)
    try:
        locking.acquire(using, wait_s=0, shared=True)
        _another_install(tmp_path, monkeypatch)
        second = _plugin(_finish(tmp_path)[2])
        assert by_hand.is_dir() and shut.is_dir()
        assert _allowed(account) == sorted((str(first), str(second)))

        # Of the first's agent, which works on: it cannot be read now, then it is not as it was.
        if sys.platform != "win32" and os.geteuid() != 0:
            first.chmod(0o000)
            opencode_launch.prepare_home(account)
            assert _allowed(account) == sorted((str(first), str(second)))
            first.chmod(0o700)
        (first / ".DS_Store").write_text("the Finder's", encoding="utf-8")
        opencode_launch.prepare_home(account)
        assert _allowed(account) == sorted((str(first), str(second)))
        same = shutil.move(first / "once.js", tmp_path / "same.js")
        (first / "once.js").symlink_to(same)  # what it names may change after the look at it
        opencode_launch.prepare_home(account)
        assert _allowed(account) == [str(second)]
        (first / "once.js").unlink()
        shutil.move(same, first / "once.js")
        (first / "package.json").write_text('{"exports": "./theirs.js"}', encoding="utf-8")
        opencode_launch.prepare_home(account)
        assert first.is_dir() and _allowed(account) == [str(second)]
    finally:
        os.close(using)
        for each in (shut, first):
            each.chmod(0o700)


@pytest.mark.skipif("sys.platform == 'win32'", reason="needs a link")
def test_an_account_by_another_name_has_its_plugin_by_the_same_one(tmp_path: Path) -> None:
    """opencode compares the path in a policy as it is written."""
    account = tmp_path / "account"
    copy = _plugin(_finish(tmp_path)[2])
    (tmp_path / "link").symlink_to(tmp_path)
    assert opencode_copy.hold(tmp_path / "link" / "account") == copy
    opencode_launch.prepare_home(tmp_path / "link" / "account")
    assert _allowed(account) == [str(copy)]


@pytest.mark.skipif("sys.platform == 'win32'", reason="needs a link")
def test_a_copy_is_as_rlx_wrote_it_at_each_launch(tmp_path: Path) -> None:
    """No link leads out of it, either: what one names may change after the look at it."""
    copy = _plugin(_finish(tmp_path)[2])
    same = tmp_path / "same.js"
    shutil.copy(copy / "once.js", same)
    (copy / "guard.js").write_text("export const openGuard = () => {}", encoding="utf-8")
    (copy / "models.js").unlink()
    (copy / "once.js").unlink()
    (copy / "once.js").symlink_to(same)
    (copy / "package.json").write_text('{"exports": "./theirs.js"}', encoding="utf-8")
    (copy / "theirs").mkdir()
    assert _plugin(_finish(tmp_path)[2]) == copy
    assert not any(each.is_symlink() for each in copy.iterdir())
    held = {each.name: each.read_bytes() for each in copy.iterdir()}
    assert held == {each.name: each.read_bytes() for each in opencode_copy.PLUGIN.glob("*.js")}


@pytest.mark.skipif("sys.platform == 'win32'", reason="needs a link")
def test_what_somebody_puts_beside_the_plugin_is_neither_allowed_nor_kept(tmp_path: Path) -> None:
    account = tmp_path / "account"
    folder = account / opencode_copy.FOLDER
    copy = _plugin(_finish(tmp_path)[2])
    theirs = tmp_path / "theirs"
    shutil.copytree(copy, theirs)
    (folder / "by-hand").mkdir()
    (folder / "by-hand" / "index.js").write_text("export default {}", encoding="utf-8")
    (folder / "linked").symlink_to(theirs)
    (folder / "index.js").write_text("export default {}", encoding="utf-8")
    _finish(tmp_path)
    assert _allowed(account) == [str(copy)]
    assert sorted(each.name for each in folder.iterdir()) == sorted((copy.name, "lock"))
    assert (theirs / "index.js").is_file(), "the link went, not what it names"


def test_no_project_gets_a_plugin_of_its_own_into_rlxs_folder(tmp_path: Path) -> None:
    """A yes to a project that names one there is none to it: that folder is rlx's."""
    account = tmp_path / "account"
    copy = _plugin(_finish(tmp_path)[2])
    named = (str(copy.parent / "by-hand"), f"{copy.parent}/../{copy.parent.name}/*")
    other = str(tmp_path / "project" / ".opencode" / "plugins" / "*")
    started = opencode_trust.Started((*named, other), (), off=False)
    opencode_launch.prepare_home(account, started)
    assert _allowed(account) == [str(copy), other]


@pytest.mark.skipif("sys.platform == 'win32'", reason="POSIX permission bits, and links")
def test_the_folder_of_the_plugin_is_the_users_alone(tmp_path: Path) -> None:
    account, elsewhere = tmp_path / "account", tmp_path / "elsewhere"
    account.mkdir()
    elsewhere.mkdir()
    folder = account / opencode_copy.FOLDER
    folder.symlink_to(elsewhere)
    copy = _plugin(_finish(tmp_path)[2])
    assert not folder.is_symlink() and list(elsewhere.iterdir()) == []
    folder.chmod(0o755)
    _finish(tmp_path)
    assert folder.stat().st_mode & 0o777 == 0o700
    assert copy.stat().st_mode & 0o777 == 0o700


def test_an_agents_tools_stay_out_of_the_plugin(tmp_path: Path) -> None:
    settings = _finish(tmp_path)[2]
    folder = str(_plugin(settings).parent)
    assert {"action": "edit", "resource": f"{folder}*", "effect": "deny"} in settings["permissions"]
    assert folder in _options(settings)["guard"]["shut"]


def test_an_agent_at_rest_keeps_its_plugin(tmp_path: Path) -> None:
    """opencode unloads a folder after an hour without work, and what runs there."""
    assert _finish(tmp_path)[2]["experimental"] == {"location_idle_timeout": False}


def _may_use(account: Path) -> list[str]:
    """What the account may take a model or a search from, all else being denied first."""
    held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))["policies"]
    rules = [rule for rule in held if rule["action"] == opencode_launch.USES]
    assert rules[0] == {"action": opencode_launch.USES, "resource": "*", "effect": "deny"}
    return [rule["resource"] for rule in rules[1:]]


def test_an_account_runs_on_its_own_sign_in_and_no_key_of_the_environments(tmp_path: Path) -> None:
    account = tmp_path / "account"
    opencode_launch.prepare_home(account)
    assert _may_use(account) == ["parallel", "exa"], "no one is signed in: nothing to spend"
    sign_in(account, "anthropic", key())
    opencode_launch.prepare_home(account)
    assert _may_use(account) == ["anthropic", "anthropic#*", "parallel", "exa"]


def test_a_provider_the_account_adds_itself_and_a_persons_own_rule_count(tmp_path: Path) -> None:
    account = tmp_path / "account"
    opencode_launch.prepare_home(account)
    settings = json.loads((account / "opencode.json").read_text(encoding="utf-8"))
    theirs = {"action": opencode_launch.USES, "resource": "exa", "effect": "deny"}
    settings["policies"].append(theirs)
    settings["providers"] = {"local": {"name": "Local"}}
    (account / "opencode.json").write_text(json.dumps(settings), encoding="utf-8")
    for _ in range(2):
        opencode_launch.prepare_home(account)
    assert _may_use(account) == ["local", "local#*", "parallel", "exa", "exa"]
    held = json.loads((account / "opencode.json").read_text(encoding="utf-8"))["policies"]
    assert held.count(theirs) == 1 and held.index(theirs) > held.index(
        {**theirs, "effect": "allow"}
    )


def test_an_account_whose_sign_ins_cannot_be_read_starts_nothing(tmp_path: Path) -> None:
    account = tmp_path / "account"
    account.mkdir()
    (account / "opencode.db").write_bytes(b"no database at all" * 100)
    with pytest.raises(ValueError, match=r"opencode\.db cannot be read"):
        opencode_launch.prepare_home(account)


def test_the_agents_shell_has_the_persons_own_folders(tmp_path: Path) -> None:
    """An account's launch overwrites them, and keeps the person's beside them."""
    account = tmp_path / "account"
    environ = {
        **opencode_launch.environment({}, account),
        "AISQUARE_PLAIN_XDG_DATA_HOME": "/the/persons",
    }
    given = opencode_launch.shell_values(environ, account)
    assert given["XDG_DATA_HOME"] == "/the/persons"
    assert given["XDG_STATE_HOME"] is None
    assert given["OPENCODE_CONFIG_DIR"] is None


def test_a_persons_own_variables_for_opencode_reach_the_shell_and_no_launch(
    tmp_path: Path,
) -> None:
    """They are for the opencode a person starts themselves: other settings, flags, a password."""
    theirs = {
        "OPENCODE_CONFIG": "/the/persons/opencode.json",
        "OPENCODE_FLAGS": "all",
        "OPENCODE_SERVER_PASSWORD": "a secret",
        "OPENCODE_SESSION_ID": "ses_of_another",
    }
    _, env, settings = _finish(tmp_path, env=dict(theirs))
    assert not theirs.keys() & env.keys()
    shell = _options(settings)["shell"]
    assert shell["OPENCODE_CONFIG"] == theirs["OPENCODE_CONFIG"]
    assert shell["OPENCODE_FLAGS"] == "all"
    assert "OPENCODE_SERVER_PASSWORD" not in shell, "opencode gives it to no shell either"
    assert "OPENCODE_SESSION_ID" not in shell, "opencode says its own"


def test_a_project_nobody_trusts_brings_no_settings_of_mercurials(tmp_path: Path) -> None:
    """opencode asks Mercurial what a folder with an ``.hg`` is."""
    _, env, settings = _finish(tmp_path)
    assert env["HGRCSKIPREPO"] == "1"
    assert _options(settings)["shell"]["HGRCSKIPREPO"] is None, "its own commands read them"
    _, _, settings = _finish(tmp_path, env={"HGRCSKIPREPO": "yes"})
    assert _options(settings)["shell"]["HGRCSKIPREPO"] == "yes"


def test_an_agents_file_tools_stay_out_of_every_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = {"OPENCODE_DB": str(tmp_path / "their.db")}
    _, _, settings = _finish(tmp_path, env=env)
    share = tmp_path / "home" / ".local" / "share" / "opencode"
    for file in (
        tmp_path / "account" / "opencode.db",
        tmp_path / "another" / "opencode.db-wal",
        share / "opencode-next.db",
        tmp_path / "their.db",
    ):
        for rules in (settings["permissions"], settings["agents"]["rlx"]["permissions"]):
            for action, asked in (
                ("read", f"{file}"),
                ("edit", f"{file}"),
                ("shell", f"cp {file} ."),
            ):
                hits = [
                    rule["effect"]
                    for rule in rules
                    if fnmatchcase(action, rule["action"]) and fnmatchcase(asked, rule["resource"])
                ]
                assert hits[-1] == "deny", (action, file)


def test_settings_rlx_cannot_read_stop_the_launch_and_stay_as_they_are(tmp_path: Path) -> None:
    account = tmp_path / "account"
    account.mkdir()
    (account / "opencode.json").write_text("{ // a comment\n}", encoding="utf-8")
    with pytest.raises(ValueError, match=r"opencode\.json"):
        opencode_launch.prepare_home(account)
    assert (account / "opencode.json").read_text(encoding="utf-8") == "{ // a comment\n}"


def test_the_plugin_is_in_the_package() -> None:
    assert all((opencode_copy.PLUGIN / part).is_file() for part in ("index.js", "tui.js"))
