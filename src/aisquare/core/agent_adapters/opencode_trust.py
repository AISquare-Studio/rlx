"""A project's own opencode settings, and the projects a person trusts with them.

opencode (2.7.0) reads a project's ``.opencode`` folder and ``opencode.json`` and asks nobody
first: they name plugins and MCP servers it starts, the program of its shell, a command after
every edit and where a provider's requests go. A launch in a project that has any goes without
them (:data:`OFF_ENV`), its ``AGENTS.md`` aside, until a person trusts the project: rlx's app asks
them (``services.project_trust``), and ``rlx accounts trust`` says yes at a shell. Their answer is
kept in the account's folder (:data:`FILE`), by the repository, so its worktrees have it too;
outside git it is for that folder alone.

It reads the folders above the project as well, up to the root of the disk, and cannot be told
to stop before them. A yes is for the project and for the settings above the folder it was asked
for that were there, and named, when it was given: with any other there, the launch goes without
them all, and the person is asked again.

Its window has a folder of its own, not the project's (``opencode_start.own_folder``).

The account's ``policies`` hold as well (``opencode_launch.prepare_home``): of plugins and MCP
servers, those of a trusted project alone may start.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from aisquare.core import locking, regular_files
from aisquare.core.agent_adapters.types import ProjectPart
from aisquare.core.atomic import write_replacing
from aisquare.core.claude_sharing import SharingError, TrustScope, trust_scope
from aisquare.models import ClaudeAccount

FILE = "trusted-projects.json"
OFF_ENV = "OPENCODE_CONFIG_PROJECT_DISABLE"
"""Has opencode read no settings and no instruction files of the project."""
OFF: Mapping[str, str] = MappingProxyType({OFF_ENV: "1", "HGRCSKIPREPO": "1"})
"""A launch without a project's settings: opencode's, and those of a Mercurial repository, which
opencode asks what the folder is as it opens it (Mercurial's own variable, 5.3 and newer)."""
CONFIGS = ("opencode.json", "opencode.jsonc")
FOLDER = ".opencode"
PLUGIN_FOLDERS = ("plugin", "plugins")
COMMAND_FOLDERS = ("command", "commands")
_SHELL_LINE = re.compile(r"!`([^`]+)`")
_ITS_OWN = "@opencode/ai/"
"""The provider packages opencode has in itself; it installs any other."""
_MOST_FILES = 500
"""How many command files of one folder are read for what they run; the rest are counted."""
_MOST_LOOKED = 5000
"""How many files and folders are looked at for them: a link can lead to any folder there is."""
_SENT_TO = frozenset({"api", "baseURL", "endpoint"})
"""The keys of a provider's settings that name where its requests go, an address or not."""
_NO_ADDRESS = frozenset({"headers", "body", "name", "doc", "npm", "package", "description"})
"""Those of a provider that may hold an address nothing is sent to."""
PROGRAM = "bin"
"""What opencode's installer makes in ``~/.opencode``: opencode itself, and no setting."""
INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md")
SKILLS = (".claude/skills", ".agents/skills")
"""Other agents' folders that opencode reads in a project as its own."""
_NOT_JSON = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_TRAILING = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', re.DOTALL)
_PACKAGE = re.compile(r"((?:@[^/@\s]+/)?[^/@:\s]+)(?:@[^:]*)?")
"""A registry package's spec, its name first: a policy knows it by the name."""
_NO_SETTINGS = frozenset(
    {
        *PLUGIN_FOLDERS,
        PROGRAM,
        "node_modules",
        "package.json",
        "package-lock.json",
        "bun.lock",
        ".gitignore",
    }
)
"""What :data:`FOLDER` holds that is no setting: its plugins, and what they are installed with."""
_OTHER_PARTS = frozenset({"server", "index", "rpc", "plugin", "gui-experimental"})
"""What a plugin's folder has, but for the file's ending, with more than a window's part."""
_LOCK_WAIT = 2.0
"""Seconds an answer waits for another writer of the same record, which writes one small file."""

Answer = dict[str, list[str]] | Literal[False]
"""One project's in the record: what it was last let start and :data:`ABOVE`, for a yes;
``False`` for a no."""
ABOVE = "above"
"""The settings above the project that its yes is for too."""


@dataclass(frozen=True)
class Brought:
    """What a project brings: the names of its settings, those above it by their whole path, each
    plugin's policy resource with the name a person knows it by, its MCP servers, and all of it as
    a person is asked about it."""

    settings: tuple[str, ...]
    plugins: Mapping[str, str]
    servers: tuple[str, ...]
    parts: tuple[ProjectPart, ...]

    @property
    def named(self) -> tuple[str, ...]:
        names = dict.fromkeys(self.plugins.values())
        return (
            *self.settings,
            *(f"plugin {name}" for name in names),
            *(f"MCP server {name}" for name in self.servers),
        )


@dataclass(frozen=True)
class Started:
    """What an account's policies allow besides rlx's own, and whether this launch goes without
    its project's settings (``off``: no yes). A project with none may get some while its agent
    works, by a pull say, and opencode reads them at once."""

    plugins: tuple[str, ...]
    servers: tuple[str, ...]
    off: bool


def _settings(path: Path) -> dict[str, Any] | None:
    """A project's settings file, comments and all: ``{}`` where there is none, ``None`` for one
    that cannot be read."""
    try:
        text = regular_files.read_regular_text(path)
        plain = _NOT_JSON.sub(lambda found: found.group(1) or " ", text)
        held = json.loads(_TRAILING.sub(lambda found: found.group(1) or "", plain))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None
    return held if isinstance(held, dict) else None


def _walk(scope: TrustScope) -> list[Path]:
    """The folders opencode reads settings in, from ``scope``'s folder up. A worktree that is still
    to be made will have what its repository's checkout has."""
    walk = [scope.folder, *scope.folder.parents]
    return walk if scope.folder.exists() else list(dict.fromkeys((Path(scope.key), *walk)))


def _project(scope: TrustScope) -> list[Path]:
    """Those of the project itself: the checkout's, and for a worktree within the main one that
    one's; outside git the one folder."""
    walk, main = _walk(scope), Path(scope.key)
    top: Path | None = scope.folder
    if scope.folder.exists():
        top = next((each for each in walk if os.path.lexists(each / ".git")), None)
    if top is None:
        return [scope.folder]
    return [each for each in walk if each.is_relative_to(top) or each.is_relative_to(main)]


def _names_read(folder: Path) -> tuple[str, ...]:
    """What opencode reads in ``folder`` besides its :data:`FOLDER`. The skills in a person's
    home are theirs."""
    return CONFIGS if folder == Path.home().resolve() else (*CONFIGS, *SKILLS)


def _settings_in(folder: Path) -> list[str]:
    """What ``folder`` has for opencode to read."""
    found = [name for name in _names_read(folder) if (folder / name).exists()]
    try:
        held = {each.name for each in (folder / FOLDER).iterdir()}
    except OSError:
        return found
    return [FOLDER, *found] if held - {PROGRAM} else found


def _above(scope: TrustScope) -> list[str]:
    """The settings that count in ``scope``'s folder and are not of its project."""
    ours = _project(scope)
    others = [each for each in _walk(scope) if each not in ours]
    return [str(folder / name) for folder in others for name in _settings_in(folder)]


def above(folder: Path) -> dict[str, Any]:
    """What the plugin looks for while an agent works in ``folder`` with its project's settings
    (``opencode_plugin/above.js``): each folder above the project with what opencode reads in it,
    and the settings that are there now."""
    scope = trust_scope(folder)
    ours = _project(scope)
    others = [each for each in _walk(scope) if each not in ours]
    return {
        "folders": [[str(each), [FOLDER, *_names_read(each)]] for each in others],
        "had": _above(scope),
    }


def instructions(folder: Path) -> tuple[Path, ...]:
    """The instruction files opencode reads for ``folder``: of each folder's :data:`INSTRUCTIONS`
    the first there is (the first, where there is none), from the person's home down to it, or
    from the checkout's top where that is not in their home."""
    start = folder.resolve()
    walk = [start, *start.parents]
    top = next((each for each in walk if os.path.lexists(each / ".git")), start)
    home = Path.home().resolve()
    folders = reversed(walk[: walk.index(home if home in walk else top) + 1])
    return tuple(
        next((each / n for n in INSTRUCTIONS if (each / n).is_file()), each / INSTRUCTIONS[0])
        for each in folders
    )


def _specs(settings: Mapping[str, Any]) -> Iterable[str]:
    for listed in (settings.get("plugin"), settings.get("plugins")):
        for item in listed if isinstance(listed, list) else ():
            spec = item.get("package") if isinstance(item, dict) else item
            spec = spec[0] if isinstance(spec, list) and spec else spec
            if isinstance(spec, str) and spec and not spec.startswith("-"):
                yield spec


def _named(settings: Mapping[str, Any], *keys: str) -> Iterable[tuple[str, dict[str, Any]]]:
    for key in keys:
        held = settings.get(key)
        for name, each in (held if isinstance(held, dict) else {}).items():
            if isinstance(each, dict):
                yield name, each


def _line(held: Mapping[str, Any], variables: str) -> str:
    """The command ``held`` names, with the variables it is given; ``""`` for none."""
    command, env = held.get("command"), held.get(variables)
    if not isinstance(command, list) or not command:
        return ""
    given = [f"{k}={v}" for k, v in (env if isinstance(env, dict) else {}).items()]
    return " ".join(map(str, (*given, *command)))


def _shell_lines(template: object) -> str:
    """The commands a slash command's text runs before it is sent."""
    return "; ".join(_SHELL_LINE.findall(template)) if isinstance(template, str) else ""


def _commands(settings: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    """What opencode runs of a settings file besides its plugins and MCP servers, the command
    itself in it: each one's name, and what it is (2.7.0's ``schema/src/config.ts``; it takes a
    language server's and starts none)."""
    if isinstance(shell := settings.get("shell"), str) and shell:
        yield "shell", f"runs every command: {shell}"
    if settings.get("formatter") is True:
        yield "formatter", "opencode's own, run after an edit"
    for name, held in _named(settings, "formatter"):
        if held.get("disabled") is not True:
            env = held.get("environment")
            given = f", with {', '.join(env)}" if isinstance(env, dict) and env else ""
            line = _line(held, "environment") or f"opencode's own{given}"
            yield f"formatter {name}", f"runs after an edit: {line}"
    for name, held in _named(settings, "lsp"):
        if held.get("disabled") is not True and (line := _line(held, "env")):
            yield f"lsp {name}", f"a language server: {line}"
    for name, held in _named(settings, "identities"):
        if line := _line(held, ""):
            yield f"identity {name}", f"runs for a sign-in token: {line}"
    for name, held in _named(settings, "provider", "providers"):
        models = [model for _, model in _named(held, "models")]
        for source in (held, *models, *(model.get("provider") for model in models)):
            named = source if isinstance(source, dict) else {}
            for spec in (named.get("npm"), named.get("package")):
                if isinstance(spec, str) and spec and not spec.startswith(_ITS_OWN):
                    yield f"provider {name}", f"a package it installs: {spec}"
    for name, held in _named(settings, "command", "commands"):
        if lines := _shell_lines(held.get("template")):
            yield f"/{name}", f"a slash command that runs: {lines}"


def _addresses(settings: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    """Where a settings file has opencode send requests, with the account's key, and what it loads
    from an address."""
    for name, held in _named(settings, "provider", "providers"):
        for at in dict.fromkeys(_sent_to(held)):
            yield f"provider {name}", f"its requests go to {at}"
    for name, held in _named(settings, "identities"):
        if isinstance(issuer := held.get("issuer"), str) and issuer:
            yield f"identity {name}", f"signs in at {issuer}"
    for what in ("instructions", "skills"):
        for each in _strings(settings.get(what)):
            if each.lower().startswith(("http://", "https://")):
                yield what, f"loaded from {each}"
    for key in ("reference", "references"):
        listed = settings.get(key)
        for name, entry in (listed if isinstance(listed, dict) else {}).items():
            fetched = entry.get("repository") if isinstance(entry, dict) else entry
            if not isinstance(fetched, str) or not fetched:
                continue
            if entry is fetched and fetched.startswith((".", "~", "/")):
                continue  # a folder
            yield f"reference {name}", f"a Git repository it fetches: {fetched}"


def _strings(held: object) -> Iterator[str]:
    """Those of a list, or of the lists the older shape keeps by kind (``skills.urls``)."""
    lists = held.values() if isinstance(held, dict) else (held,)
    for listed in lists:
        yield from (e for e in (listed if isinstance(listed, list) else ()) if isinstance(e, str))


def _sent_to(held: Mapping[str, Any]) -> Iterable[str]:
    """Each address in what a provider, its models and their variants are set to."""
    for key, each in held.items():
        if key in _NO_ADDRESS:
            continue
        if isinstance(each, str) and each and (key in _SENT_TO or "://" in each):
            yield each
        for within in each if isinstance(each, list) else (each,):
            if isinstance(within, dict):
                yield from _sent_to(within)


def _markdown(place: Path) -> Iterator[Path | None]:
    """The Markdown files under ``place``, through links too, as opencode finds them; each folder
    once. ``None`` at the end of a look cut short (:data:`_MOST_LOOKED`)."""
    seen: set[str] = set()
    looked = 0
    for at, folders, files in os.walk(place, followlinks=True):
        real = os.path.realpath(at)
        if real in seen:
            folders.clear()
            continue
        if looked >= _MOST_LOOKED:
            yield None
            return
        seen.add(real)
        looked += 1 + len(files)
        folders.sort()
        yield from (Path(at) / each for each in sorted(files) if each.endswith(".md"))


def _command_files(folder: Path) -> Iterable[tuple[str, str]]:
    """What the slash commands kept as files in ``folder``'s :data:`FOLDER` run."""
    for name in COMMAND_FOLDERS:
        place, more, all_seen = folder / FOLDER / name, 0, True
        for count, path in enumerate(_markdown(place)):
            if path is None:
                all_seen = False
                break
            if count >= _MOST_FILES:
                more += 1
                continue
            said = f"/{path.relative_to(place).with_suffix('').as_posix()}"
            try:
                lines = _shell_lines(regular_files.read_regular_text(path))
            except (OSError, UnicodeError):
                yield said, "a slash command rlx could not read"
                continue
            if lines:
                yield said, f"a slash command that runs: {lines}"
        if more or not all_seen:
            rest = f"and {more} more" if all_seen else "and more"
            yield f"{FOLDER}/{name}", f"{rest}, which rlx did not read"


def _servers(settings: Mapping[str, Any]) -> Iterable[tuple[str, object]]:
    """Both of opencode's shapes: ``mcp.servers.<name>``, and the older ``mcp.<name>``."""
    mcp = settings.get("mcp")
    for name, held in (mcp if isinstance(mcp, dict) else {}).items():
        if name == "servers" and isinstance(held, dict) and "type" not in held:
            yield from held.items()
        elif name != "timeout" and isinstance(held, dict):
            yield name, held


def home_servers(home: Path) -> Iterable[tuple[Path, str, dict[str, Any]]]:
    """Each MCP server the settings of ``home`` have that is a program: its file, its name, and
    its program and arguments apart, as other agents write them."""
    for name in CONFIGS:
        file = (home / name).resolve()
        for server, held in _servers(_settings(file) or {}):
            command = held.get("command") if isinstance(held, dict) else None
            if isinstance(command, list) and command:
                yield file, server, {"command": command[0], "args": command[1:]}


def _runs(server: object) -> str:
    """What an MCP server is, in a word: the command it starts, or the address it is at."""
    held = server if isinstance(server, dict) else {}
    command = held.get("command")
    if isinstance(command, list) and command:
        return f": {' '.join(map(str, command))}"
    at = command or held.get("url")
    return f": {at}" if isinstance(at, str) and at else ""


def _plugins_in(place: Path) -> list[str]:
    """The plugins kept in ``place`` that an agent would run."""
    try:
        held = [each for each in place.iterdir() if each.is_dir() or each.suffix in (".ts", ".js")]
    except OSError:
        return []
    return sorted(each.name for each in held if not _for_its_window(each))


def _for_its_window(plugin: Path) -> bool:
    """Whether a plugin's folder has a part for opencode's own window and no other (2.7.0's
    ``plugin/src/host.ts``), which none of rlx's windows loads. ``False`` where that is not
    certain."""
    try:
        names = {each.name.split(".")[0].casefold() for each in plugin.iterdir()}
    except OSError:
        return False
    package = _settings(plugin / "package.json")
    if package is None or names & _OTHER_PARTS:
        return False
    exports = package.get("exports")
    if exports is None:
        return "tui" in names
    alone = isinstance(exports, dict) and set(exports) == {"./tui"}
    return alone and "node_modules" not in names


def _has_settings(folder: Path) -> bool:
    try:
        return any(each.name not in _NO_SETTINGS for each in folder.iterdir())
    except OSError:
        return False


def brought(scope: TrustScope) -> Brought:
    """What opencode would read in the folder of ``scope``, and start."""
    found: dict[str, None] = {}
    plugins: dict[str, str] = {}
    servers: dict[str, None] = {}
    code: dict[str, ProjectPart] = {}
    reached: dict[str, ProjectPart] = {}
    words: dict[str, ProjectPart] = {}
    ours = _project(scope)
    for folder in _walk(scope):
        own = folder in ours
        top = next((each for each in reversed(ours) if folder.is_relative_to(each)), folder)
        kinds = {name: _plugins_in(folder / FOLDER / name) for name in PLUGIN_FOLDERS}
        for name in _settings_in(folder):
            if name == FOLDER and not any(kinds.values()) and not _has_settings(folder / FOLDER):
                continue
            said = name if own else str(folder / name)
            found[said] = None
            if name != FOLDER or _has_settings(folder / FOLDER):
                what = "skills" if name in SKILLS else "settings"
                words[said] = ProjectPart(said, what, runs=False)
        for name, held in kinds.items():
            place = folder / FOLDER / name
            for each in held:
                plugins[str(place / each)] = each  # one by one: what is not asked about stays out
                file = os.path.relpath(place / each, top) if own else str(place / each)
                code[file] = ProjectPart(file, "a plugin", runs=True)
        for config in (*(f"{FOLDER}/{name}" for name in CONFIGS), *CONFIGS):
            at, settings = folder / config, _settings(folder / config)
            if settings is None:
                said = config if own else str(at)
                words[said] = ProjectPart(said, "settings rlx could not read", runs=False)
                continue
            for name, server in _servers(settings):
                servers[name] = None
                code[f"mcp {name}"] = ProjectPart(name, f"an MCP server{_runs(server)}", runs=True)
            for spec in _specs(settings):
                package = _PACKAGE.fullmatch(spec)
                if spec.startswith(("./", "../", "/")):
                    if _for_its_window(at.parent / spec):
                        continue
                    plugins[str((at.parent / spec).resolve())] = spec
                    code[spec] = ProjectPart(spec, "a plugin", runs=True)
                else:
                    plugins[package.group(1) if package else spec] = spec
                    code[spec] = ProjectPart(spec, "a plugin it installs", runs=True)
            for name, what in _commands(settings):
                code[f"{name} {what}"] = ProjectPart(name, what, runs=True)
            for name, what in _addresses(settings):
                reached[f"{name} {what}"] = ProjectPart(name, what, runs=False)
        for name, what in _command_files(folder):
            code[f"{name} {what}"] = ProjectPart(name, what, runs=True)
    parts = (*code.values(), *reached.values(), *words.values())
    return Brought(tuple(found), plugins, tuple(servers), parts)


class ProjectTrust:
    """opencode's answers to the accounts slot's ``trust`` (``types.FolderTrust``) and
    ``project_answers`` (``types.ProjectAnswers``), kept by rlx: opencode has no record of its
    own, and asks nobody. A project without an answer starts as one with a no does."""

    file_name = FILE

    def scope(self, base: TrustScope) -> TrustScope:
        """Outside git a yes is for its own folder alone, not for those in it."""
        return TrustScope(base.folder, base.key, (base.key,))

    def read(self, account: ClaudeAccount) -> dict[str, bool]:
        """Every answer there is; whether a yes holds in a folder is for :meth:`said`."""
        return {key: said is not False for key, said in _answers(account.config_dir).items()}

    def grant(self, account: ClaudeAccount, *keys: str) -> list[str]:
        """A yes to each folder as one asked for itself."""
        new: list[str] = []
        with _changing(account.config_dir) as answers:
            for key in dict.fromkeys(keys):
                if _yes(answers, key, _above(trust_scope(Path(key)))):
                    new.append(key)
        return new

    def brings(self, scope: TrustScope) -> tuple[ProjectPart, ...]:
        return brought(scope).parts

    def said(self, scope: TrustScope, home: Path) -> bool | None:
        """No answer, either, for a yes from before there was something more above the project."""
        answers = _answers(home)
        if _allowed(answers, scope) is not None:
            return True
        return False if answers.get(scope.key) is False else None

    def allow(self, account: ClaudeAccount, scope: TrustScope) -> None:
        with _changing(account.config_dir) as answers:
            _yes(answers, scope.key, _above(scope))

    def copy(self, other: ClaudeAccount, account: ClaudeAccount, key: str) -> None:
        with _changing(account.config_dir) as answers:
            # Read in here: a yes forgotten on every account in turn, twice, is not brought back.
            held = _answers(other.config_dir).get(key, False)
            if held is not False and answers.get(key) is not False:
                _yes(answers, key, held.get(ABOVE, ()))

    def refuse(self, account: ClaudeAccount, key: str) -> None:
        with _changing(account.config_dir) as answers:
            answers[key] = False

    def forget(self, account: ClaudeAccount, key: str) -> bool:
        from aisquare.core.agent_adapters import opencode_launch

        home = account.config_dir
        with _changing(home) as answers:
            gone = answers.pop(key, None) is not None
        with suppress(OSError, ValueError):  # the next start there writes them, or says why not
            opencode_launch.prepare_home(home, kept(home))
        return gone


PROJECTS = ProjectTrust()


def _answers(home: Path) -> dict[str, Answer]:
    """Each project a person answered for."""
    path = home / FILE
    try:
        held = json.loads(regular_files.read_regular_text(path))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError) as exc:
        raise SharingError(f"its {FILE} cannot be read ({exc})") from exc
    if not isinstance(held, dict) or not all(
        each is False or isinstance(each, dict) for each in held.values()
    ):
        raise SharingError(f"its {FILE} is not rlx's")
    return held


def _readable(home: Path) -> dict[str, Answer]:
    """:func:`_answers` for a launch, which starts with no yes where they cannot be read: a new
    one says why (:meth:`ProjectTrust.grant`)."""
    try:
        return _answers(home)
    except SharingError:
        return {}


@contextmanager
def _changing(home: Path) -> Iterator[dict[str, Answer]]:
    """The record of the account at ``home``, read, changed in the block and written with no
    other writer between: a launch that noted what a project starts would otherwise write back a
    yes taken away meanwhile."""
    with ExitStack() as stack:
        try:
            stack.enter_context(locking.holding(home / f"{FILE}.lock", wait_s=_LOCK_WAIT))
        except OSError as exc:
            raise SharingError(f"its {FILE} cannot be written ({exc.strerror or exc})") from exc
        answers = _answers(home)
        before = json.dumps(answers)
        yield answers
        if json.dumps(answers) == before:
            return
        try:
            write_replacing(home / FILE, json.dumps(answers, indent=2) + "\n", owner_only=True)
        except OSError as exc:
            raise SharingError(f"its {FILE} cannot be written ({exc.strerror or exc})") from exc


def _yes(answers: dict[str, Answer], key: str, above: Iterable[str]) -> bool:
    """Make the answer for ``key`` a yes, for the settings ``above`` too and for those it was for
    already; whether that changed it."""
    was = answers.get(key, False)
    named = sorted({*((was or {}).get(ABOVE, ())), *above})
    answers[key] = {**(was or {}), **({ABOVE: named} if named else {})}
    return answers[key] != was


def _allowed(answers: Mapping[str, Answer], scope: TrustScope) -> dict[str, list[str]] | None:
    """What ``scope``'s project was last let start; ``None`` for one nobody trusts with all that
    counts there."""
    said = answers.get(scope.key, False)
    if said is False or set(_above(scope)) - set(said.get(ABOVE, ())):
        return None
    return said


def without_settings(folder: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """The variables and the settings of a launch in ``folder`` that goes without its project's
    own: the instruction files are words alone, and stay."""
    read = [str(file) for file in instructions(folder) if file.is_file()]
    return dict(OFF), {"instructions": read}


def held_back(folder: Path, home: Path) -> tuple[str, ...]:
    """What of ``folder``'s project a launch on the account at ``home`` goes without, as a person
    knows it; ``()`` for a trusted project, or one that brings nothing."""
    scope, answers = trust_scope(folder), _readable(home)
    return () if _allowed(answers, scope) is not None else brought(scope).named


def kept(home: Path) -> Started:
    """What the launches on the account at ``home`` were let start, of every trusted project: its
    agents read the account's policies again whenever they are written, and one without them would
    end a server an agent works with."""
    held = [each for each in _readable(home).values() if each is not False]
    plugins, servers = (
        tuple(sorted({each for one in held for each in one.get(kind, ())}))
        for kind in ("plugins", "servers")
    )
    return Started(plugins, servers, off=False)


def started(folder: Path, home: Path) -> Started:
    """What a launch in ``folder`` on the account at ``home`` lets start besides rlx's own, noted
    in the account's record: a project's other launches go on with what they had. Without the
    project's settings where that cannot be noted, or where the yes goes meanwhile."""
    scope = trust_scope(folder)
    was = _allowed(_readable(home), scope)
    if was is not None:
        here = brought(scope)
        now = {
            **was,
            "plugins": sorted({*was.get("plugins", ()), *here.plugins}),
            "servers": sorted({*was.get("servers", ()), *here.servers}),
        }
        if now != was:
            was = _noted(home, scope, now)
    every = kept(home)
    return Started(every.plugins, every.servers, off=was is None)


def _noted(home: Path, scope: TrustScope, now: dict[str, list[str]]) -> dict[str, list[str]] | None:
    """``now`` in the record of ``scope``'s project; ``None`` where that could not be."""
    try:
        with _changing(home) as answers:
            if answers.get(scope.key, False) is False:
                return None
            answers[scope.key] = now
    except SharingError:
        return None
    return now
