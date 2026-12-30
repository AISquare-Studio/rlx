"""Claude Code's file tools kept off a provider's key on every Claude Code account here.

An Amazon Ergo account's settings deny Claude Code's file tools on its own key file and its
bridge's folder (``claude_provider.ERGO_DENIED``). The same rules go into every other account's
``settings.json`` too, the plain claude's among them: :func:`keep_denied`, at an add and a
re-key (``provider_slots.write_slot``) and at every launch of Claude Code through rlx
(``account_provider.on_provider``), which is how an account made before has them.
:func:`take_denies_back` takes them out again when the account they guard is removed, when its
add fails, and when an uninstall deletes rlx's home with its keys.

**What is written.** Nothing is read or written where no account has a key file to guard (Kimi
Code's row denies none), nothing is written where the rules are there, and everything else in a
file is kept as it is. A file rlx could not write back as it reads it (:data:`INEXACT`) is left
alone, and said. The plain claude's own link is the person's arrangement, written through as
rlx's hooks are (``agents.write_settings_text``); another account's link is not rlx's to write,
and is said only where the file it leads to lacks a rule.

**What is remembered.** The guarded account's folder keeps :data:`RECORD`: every rule given for
its key, as each was spelled (a moved home spells its folder another way), and what rlx itself
made in each file, so taking the rules back leaves each file with what the person had.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from aisquare.core import agents, atomic, paths, regular_files
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider
from aisquare.models import ClaudeAccount

Settings = dict[str, Any]

RECORD: Final = ".aisquare-key-denies.json"
"""In a guarded account's folder, so it moves with the home and goes with the account: the rules
given for its key (``rules``) and, for each settings file given them, what rlx made there
(``files``: any of :data:`FILE`, ``permissions`` and ``deny``)."""

FILE: Final = "file"
INEXACT: Final = "it holds a number or nesting that rlx cannot write back as it is"
TRIES: Final = 3
"""How often a settings file that changed while its rules were worked out is read again."""


@dataclass(frozen=True)
class Guard:
    """One guarded account: the rules given for its key, and where (:data:`RECORD`)."""

    rules: tuple[str, ...] = ()
    files: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Left:
    """An account whose settings lack a rule rlx could not give them."""

    account: ClaudeAccount
    why: str
    shared: bool = False
    """Whether its file is the plain claude's, whose own entry says the same."""


@dataclass(frozen=True)
class Kept:
    """What :func:`keep_denied` did."""

    written: tuple[ClaudeAccount, ...] = ()
    """The accounts whose settings gained a rule now."""
    left: tuple[Left, ...] = ()


def keep_denied() -> Kept:
    """Make sure every Claude Code account's settings deny the file tools on every key file
    there is to guard, idempotently. A file's trouble is that account's (:attr:`Kept.left`),
    never raised."""
    plain = core.default_account()
    managed = core.managed_accounts()
    guarded = {each.slot: found for each in managed if (found := rules_for(each))}
    rules = _each_once(rule for found in guarded.values() for rule in found)
    if not rules:
        return Kept()

    def note_given(path: Path, made: Sequence[str]) -> None:
        _record_given([each for each in managed if each.slot in guarded], path, made)

    written: list[ClaudeAccount] = []
    left: list[Left] = []
    own = [each for each in managed if not _settings_linked(each)]
    for account in (plain, *own):
        if not os.path.isdir(account.config_dir):
            continue  # no Claude Code has run there: no folder is made for it
        try:
            if _give_rules(sharing.settings_path(account), rules, note_given):
                written.append(account)
        except _TROUBLE as exc:
            left.append(Left(account, _trouble(exc)))
    plain_why = next((each.why for each in left if each.account is plain), None)
    for account in managed:  # read last: a link may lead to a file written above
        if not _settings_linked(account):
            continue
        shared = sharing.settings_state(account, sharing.settings_path(plain)) == "shared"
        try:
            _bytes_of(sharing.settings_path(account))  # no file there is said in the same words
            read = agents.settings_for_write(sharing.settings_path(account))
            why = "it is a link, not a file of its own"
            if set(rules) <= set(_denied(read)):
                continue
        except _TROUBLE as exc:
            why = _trouble(exc)
        if shared and plain_why is not None:
            why = f"it is the {core.label(plain)}'s: {plain_why}"
        left.append(Left(account, why, shared=shared))
    return Kept(tuple(written), tuple(left))


def rules_for(account: ClaudeAccount) -> list[str]:
    """The file-tool rules that guard ``account``'s key where it is now, none for an account
    with none."""
    provider = claude_provider.provider_of(account)
    return claude_provider.file_rules(provider) if provider is not None else []


def guard_of(account: ClaudeAccount) -> Guard:
    """What guards ``account``'s key: today's rules and every one its :data:`RECORD` holds.
    Read before the account's folder goes; empty for an account with no key to guard."""
    rules = rules_for(account)
    if not rules:
        return Guard()
    record = _record_of(account)
    return Guard(tuple(_each_once((*rules, *record.rules))), record.files)


def every_guard() -> list[Guard]:
    """:func:`guard_of` each guarded account: what an uninstall that deletes the keys takes."""
    return [guard for each in core.managed_accounts() if (guard := guard_of(each)).rules]


def take_denies_back(*guards: Guard) -> list[Path]:
    """Take the rules of ``guards``, and no other, out of every settings file that has them
    (:func:`files_with`); the files they left. What rlx made and is left empty goes with them;
    a file rlx made that holds more is noted as the hooks' to remove
    (``agents.note_settings_file_made``). One that cannot be written keeps rules that name a
    file which is gone."""
    gone = {rule for guard in guards for rule in guard.rules}
    made: dict[str, set[str]] = {}
    for guard in guards:
        for name, parts in guard.files.items():
            made.setdefault(os.path.realpath(_recorded_path(name)), set()).update(parts)
    taken: list[Path] = []
    for path in files_with(*guards):
        with contextlib.suppress(*_TROUBLE):
            _take_rules(path, gone, made.get(os.path.realpath(path), set()))
            taken.append(path)
    return taken


def files_with(*guards: Guard) -> list[Path]:
    """The settings files that hold a rule of ``guards`` and are rlx's to write: each account's
    here now, and each a guard remembers (another plain home's)."""
    gone = {rule for guard in guards for rule in guard.rules}
    if not gone:
        return []
    linked = {sharing.settings_path(account) for account in _managed_links()}
    places = [
        sharing.settings_path(core.default_account()),
        *(sharing.settings_path(account) for account in core.managed_accounts()),
        *(_recorded_path(name) for guard in guards for name in guard.files),
    ]
    seen: set[str] = set()
    found: list[Path] = []
    for path in places:
        real = os.path.realpath(path)
        if path in linked or real in seen or not os.path.isfile(path):
            continue
        seen.add(real)
        with contextlib.suppress(*_TROUBLE):
            if gone & set(_denied(agents.settings_for_write(path))):
                found.append(path)
    return found


def left_notes(kept: Kept) -> list[str]:
    """What an add or a re-key says could not be done, a file accounts share said once."""
    return [_left_note(each) for each in kept.left if not each.shared]


def launch_notes(config_dir: str | None) -> list[str]:
    """:func:`keep_denied` at a launch of Claude Code on ``config_dir`` (its home variable's
    value, ``None`` for the plain claude's): what was written, once, and why the account it
    runs on could not be, at each launch until that is fixed. Another account's is said at
    its own launch. Never stops a launch."""
    kept = keep_denied()
    plain = core.default_account().config_dir
    on = os.path.realpath(paths.expand_user(Path(config_dir)) if config_dir else plain)
    return [
        *written_note(kept),
        *(
            _left_note(each)
            for each in kept.left
            if os.path.realpath(each.account.config_dir) == on
        ),
    ]


# --- one settings file -----------------------------------------------------------------------


_TROUBLE = (ValueError, RecursionError, OSError, sharing.SharingError)
"""What one settings file can raise as it is read, worked on and written: text that is not JSON
or UTF-8, a number or nesting past what Python reads or writes (``ValueError``,
``RecursionError``), a file that cannot be opened or replaced."""


def _trouble(exc: BaseException) -> str:
    if isinstance(exc, agents.AgentSettingsError | sharing.SharingError):
        return str(exc)
    if isinstance(exc, UnicodeError):
        return "it is not UTF-8 text"
    if isinstance(exc, OSError):
        return exc.strerror or str(exc)
    return INEXACT


def _give_rules(
    path: Path, rules: Sequence[str], note_given: Callable[[Path, Sequence[str]], None]
) -> bool:
    """``path`` made to deny ``rules``, and whether that wrote it; ``note_given`` hears what rlx
    makes there first, so a record is never short of what a file holds."""

    def with_rules_given(settings: Settings) -> Settings | None:
        denied = claude_provider.with_denied(settings, rules)
        if not set(rules) <= set(_denied(denied)):
            raise sharing.SharingError("its permissions are not rules Claude Code reads")
        if denied == settings:
            return None
        made = []
        if not os.path.lexists(path) or agents.settings_file_was_made(path):
            made.append(FILE)
        if "permissions" not in settings:
            made.append("permissions")
        if "deny" not in settings.get("permissions", {}):
            made.append("deny")
        note_given(path, made)
        return denied

    return _rewritten(path, with_rules_given)


def _take_rules(path: Path, gone: set[str], made: set[str]) -> None:
    """The rules in ``gone`` out of ``path``, and what rlx ``made`` there and is empty now."""

    def with_rules_gone(settings: Settings) -> Settings | None:
        if not gone & set(_denied(settings)):
            return None
        permissions = dict(settings["permissions"])
        kept = [r for r in permissions["deny"] if not (isinstance(r, str) and r in gone)]
        permissions["deny"] = kept
        if not kept and "deny" in made:
            del permissions["deny"]
        if permissions or "permissions" not in made:
            return {**settings, "permissions": permissions}
        return {name: value for name, value in settings.items() if name != "permissions"}

    if not _rewritten(path, with_rules_gone) or FILE not in made:
        return
    if agents.settings_for_write(path):
        agents.note_settings_file_made(path)
    elif not path.is_symlink():
        path.unlink()
        agents.note_settings_file_made(path, made=False)  # the next one there is another's


def _rewritten(path: Path, deny_edit: Callable[[Settings], Settings | None]) -> bool:
    """``deny_edit`` made to the settings in ``path`` (``None``: nothing to write), and whether that
    wrote it. The file is read again just before it is replaced, and worked on afresh where
    another program wrote it meanwhile; one that keeps changing is left for the next launch."""
    for _ in range(TRIES):
        before = _bytes_of(path)
        edited = deny_edit(agents.settings_for_write(path))
        if edited is None:
            return False
        body = _as_laid_out(agents.settings_text(edited, allow_nan=False), edited, before)
        if _bytes_of(path) == before:
            agents.write_settings_text(path, body)
            return True
    raise sharing.SharingError("another program kept writing it")


def _as_laid_out(text: str, settings: Settings, before: bytes | None) -> str | bytes:
    """``text`` (``settings``, as rlx writes a new file) laid out as the person's file was:
    its indent, its line ends and its last line break, or all on one line."""
    if before is None or not before.strip():
        return text
    was = before.decode("utf-8")
    indent = _INDENT.match(was)
    if indent is not None:
        text = agents.settings_text(settings, allow_nan=False, indent=indent.group(1))
    elif "\n" not in was.strip():
        text = agents.settings_text(settings, allow_nan=False, indent=None)
    if not was.endswith("\n"):
        text = text.removesuffix("\n")
    if "\r\n" in was:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


_INDENT = re.compile(r"\s*\{[ \t]*\r?\n([ \t]+)\S")
"""A settings file whose first key is on a line of its own, and how far in it is."""


def _bytes_of(path: Path) -> bytes | None:
    """What ``path`` holds, ``None`` where nothing is; never waited on (``read_regular``)."""
    try:
        return regular_files.read_regular(path)
    except FileNotFoundError:
        return None


def _denied(settings: Mapping[str, Any]) -> list[str]:
    permissions = settings.get("permissions")
    deny = permissions.get("deny") if isinstance(permissions, dict) else None
    return [rule for rule in deny if isinstance(rule, str)] if isinstance(deny, list) else []


def _settings_linked(account: ClaudeAccount) -> bool:
    return os.path.islink(sharing.settings_path(account))


def _managed_links() -> list[ClaudeAccount]:
    return [account for account in core.managed_accounts() if _settings_linked(account)]


def _each_once(rules: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(rules))


# --- the record ------------------------------------------------------------------------------


def _record_of(account: ClaudeAccount) -> Guard:
    """What ``account``'s :data:`RECORD` holds; nothing where there is none, or none that
    reads."""
    try:
        loaded: Any = json.loads(regular_files.read_regular(account.config_dir / RECORD))
    except (OSError, ValueError, RecursionError):
        return Guard()
    if not isinstance(loaded, dict):
        return Guard()
    rules, files = loaded.get("rules"), loaded.get("files")
    return Guard(
        tuple(r for r in rules if isinstance(r, str)) if isinstance(rules, list) else (),
        {
            name: tuple(p for p in parts if isinstance(p, str))
            for name, parts in files.items()
            if isinstance(parts, list)
        }
        if isinstance(files, dict)
        else {},
    )


def _recorded_name(path: Path) -> str:
    """``path`` as a record names it: below the accounts' folder where it is there, which a
    home's move renames, and whole anywhere else."""
    try:
        return path.relative_to(core.accounts_root()).as_posix()
    except ValueError:
        return str(path)


def _recorded_path(name: str) -> Path:
    """Where the file a record names (:func:`_recorded_name`) is now."""
    return core.accounts_root() / name  # a whole path stays itself


def _record_given(guarded: Sequence[ClaudeAccount], path: Path, made: Sequence[str]) -> None:
    """Each of ``guarded``'s record with its rules of today, and with ``path`` among the files,
    what rlx ``made`` there added. Every record holds every file, so whichever account goes
    last still knows what rlx made. Best effort: the rules matter more than their record."""
    records = {account.slot: _record_of(account) for account in guarded}
    files: dict[str, list[str]] = {_recorded_name(path): list(made)}
    for record in records.values():
        for name, parts in record.files.items():
            files[name] = _each_once((*files.get(name, ()), *parts))
    for account in guarded:
        rules = _each_once((*records[account.slot].rules, *rules_for(account)))
        body = json.dumps({"rules": rules, "files": files}, indent=2) + "\n"
        with contextlib.suppress(OSError, ValueError):
            atomic.write_replacing(account.config_dir / RECORD, body)


# --- what is said ----------------------------------------------------------------------------


def written_note(kept: Kept, *, but: ClaudeAccount | None = None) -> list[str]:
    """Where the rules went now, in one line, ``but`` the account being added left out."""
    names = [core.label(each) for each in kept.written if but is None or each.slot != but.slot]
    if not names:
        return []
    where = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return [f"Claude Code's file tools now stay off your {_LABEL} key on {where} too"]


def _left_note(left: Left) -> str:
    return (
        f"{core.label(left.account)}'s settings.json could not be given the rule that keeps "
        f"Claude Code's file tools off your {_LABEL} key ({left.why})"
    )


_LABEL = claude_provider.ERGO_LABEL
