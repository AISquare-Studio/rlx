"""A Kimi Code CLI session carried to another Kimi slot and resumed there (KB4 of #119,
decision 115): ``AgentAccounts.carry`` of Kimi's slots.

A Kimi session lives in its slot's home (``KIMI_CODE_HOME/sessions/<workspace>/<id>/``), so a
switch between two slots used to start the replacement fresh with the hand-off brief.
Measured on 2.9.0 (loopback model, a fake key per home): the session's folder copied whole
into the other home and resumed there with ``kimi -S <id>``,

- the next request carries the whole conversation, its tool calls and its subagents' results,
  on the target's own key; the copied subagents resume with their own context;
- the target's journal (``agents/main/wire.jsonl``) is the source's bytes, then the new turn's
  records; the source's home is not written at all;
- nothing of the source's credentials is in the folder. Its ``state.json`` names the source's
  folders as each agent's ``homedir`` (which 2.9.0 reads for blobs, cron jobs and background
  output) until a subagent's turn rewrites them: :meth:`KimiCarry.copy` rewrites them to the
  target's;
- the session binds the model alias it ran under (its last ``profile.bind``). A target whose
  ``config.toml`` defines no such alias refuses the resume before any request (``model … does
  not resolve to a configured provider``); ``--model <its default>`` beside ``-S`` rebinds it,
  the conversation kept (:attr:`CarriedSession.model`);
- Kimi's own lock is no guard: it is kept per home (``locks/sessions/<id>.lock``), and an idle
  session holds none. The switch copies only once the old agent's process is gone, and a live
  holder in the source's lock refuses the copy.

The source's copy stays where it is until the target has run a turn on the session and the
target's journal begins with the source's, byte for byte (:meth:`KimiCarry.settle`, at a Stop
in the target): then it is moved (a rename in its own home) to
``<source home>/.rlx-handed-over/<id>/``, which Kimi never lists, so it can be neither resumed
nor forked, and pruned :data:`KEEP` later. Only in slot homes rlx made (:func:`rlx_made`):
never the owner's ``~/.kimi-code``, nor a plain home taken on.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import tomllib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import procs
from aisquare.core.agent_adapters.types import CarriedSession, CarryRefused

AGENT = "kimi"
SESSIONS = "sessions"
"""Where a home keeps its sessions, one folder per workspace (``wd_<slug>_<hash>``)."""
MAIN_JOURNAL = Path("agents") / "main" / "wire.jsonl"
"""The session's main agent's journal, under its folder."""
AGENTS = "agents"
STATE = "state.json"
LOCKS = Path("locks") / "sessions"
"""Kimi's session locks, under the home: ``<id>.lock``, JSON naming its ``pid`` and
``hostname`` (2.9.0's ``SessionLockService``)."""
HANDED_OVER = ".rlx-handed-over"
"""Where a home keeps the sessions carried out of it, one folder each, out of Kimi's sight."""
HANDED_OVER_NOTE = ".rlx-handed-over.json"
"""In a retired session's folder: when rlx moved it there and where it went."""
KEEP = timedelta(days=7)
"""How long a retired copy is kept."""
ENV_MODEL = "__kimi_env_model__"
"""The alias a session binds when its model came from the ``KIMI_MODEL_*`` variables
(measured on 2.9.0): resolved in any home whose launch sets ``KIMI_MODEL_NAME``."""
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
"""A session id as a single folder name: Kimi's ``session_<uuid>`` (and an imported
``ses_<id>``), never a path."""
_BINDS = ("profile.bind", "config.update")
_BIND = b'"profile.bind"'
_UPDATE = b'"config.update"'
_PROMPT = b'"turn.prompt"'


def rlx_made(home: Path) -> bool:
    """Whether ``home`` is a Kimi slot rlx made: a numbered folder under Kimi's slots folder
    (``core.claude_accounts.accounts_root``) holding rlx's marker, and no part of the plain
    home (``~/.kimi-code``, or the shell's ``KIMI_CODE_HOME``)."""
    try:
        real = Path(os.path.realpath(home))
        root = Path(os.path.realpath(accounts_core.accounts_root(AGENT)))
        plain = Path(os.path.realpath(accounts_core.plain_home(AGENT)))
    except (OSError, ValueError):
        return False
    if real.parent != root or not real.name.isdigit():
        return False
    if int(real.name) < accounts_core.FIRST_MANAGED_SLOT:
        return False
    if real == plain or plain in real.parents or real in plain.parents:
        return False
    return os.path.isfile(real / accounts_core.MARKER)


def _guarded(home: Path, which: str) -> Path:
    """``home`` as given (absolute), the name its launch gives Kimi and its files are read
    under, once :func:`rlx_made`; compared with another by :func:`_same`."""
    if not rlx_made(home):
        raise CarryRefused(f"the {which} home {home} is not a Kimi slot rlx made")
    return Path(os.path.abspath(home))


def _same(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _valid_id(native_id: str) -> str:
    if not _ID.fullmatch(native_id or ""):
        raise CarryRefused(f"{native_id!r} is not a Kimi session id")
    return native_id


def session_dirs(home: Path, native_id: str) -> list[Path]:
    """The folders of session ``native_id`` in ``home``: one per workspace that holds it (a
    real folder, never a link), normally one."""
    root = home / SESSIONS
    found: list[Path] = []
    with contextlib.suppress(OSError):
        for workspace in sorted(root.iterdir()):
            if workspace.name.startswith(".") or workspace.is_symlink() or not workspace.is_dir():
                continue
            candidate = workspace / native_id
            if candidate.is_dir() and not candidate.is_symlink():
                found.append(candidate)
    return found


def bound_alias(session: Path) -> str | None:
    """The model alias the session's main agent is bound to, as 2.9.0's reducer reads its
    journal: the last ``modelAlias`` of a ``profile.bind`` (its start) or a ``config.update``
    (a ``/model`` since); ``None`` with none read."""
    found: str | None = None
    with contextlib.suppress(OSError), open(session / MAIN_JOURNAL, "rb") as journal:
        for line in journal:
            if _BIND not in line and _UPDATE not in line:
                continue
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict) or record.get("type") not in _BINDS:
                continue
            if record.get("agentId", "main") != "main":
                continue
            alias = record.get("modelAlias")
            if isinstance(alias, str) and alias.strip():
                found = alias.strip()
    return found


def configured_models(home: Path) -> tuple[frozenset[str], str | None]:
    """The model aliases ``home``'s ``config.toml`` defines, and its ``default_model``."""
    try:
        data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset(), None
    models = data.get("models")
    aliases = frozenset(models) if isinstance(models, dict) else frozenset()
    default = data.get("default_model")
    return aliases, default.strip() if isinstance(default, str) and default.strip() else None


def _model_for(session: Path, target_home: Path, env: dict[str, str]) -> str | None:
    """The ``--model`` to resume ``session`` on in ``target_home``: ``None`` where the alias
    it is bound to resolves there (or it is bound to none), else the target's default; a
    target with neither is :class:`CarryRefused`."""
    alias = bound_alias(session)
    if alias is None:
        return None
    if alias == ENV_MODEL and env.get("KIMI_MODEL_NAME", "").strip():
        return None
    aliases, default = configured_models(target_home)
    if alias in aliases:
        return None
    if default is not None and default in aliases:
        return default
    raise CarryRefused(
        f"its session runs on model {alias!r}, which {target_home / 'config.toml'} does not "
        "define, and that home names no default model to resume it on"
    )


def held_by_a_live_process(home: Path, native_id: str) -> bool:
    """Whether Kimi's lock on the session in ``home`` names a process alive on this machine
    (``locks/sessions/<id>.lock``): a session in use is never copied, nor retired."""
    try:
        holder = json.loads((home / LOCKS / f"{native_id}.lock").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(holder, dict):
        return False
    pid, host = holder.get("pid"), holder.get("hostname")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return False
    if isinstance(host, str) and host and host != socket.gethostname():
        return True  # another machine's process: alive as far as this one can tell
    return procs.alive(pid)


def _rewrite_homes(state: Path, source: Path, target: Path) -> None:
    """``state.json``'s ``agents.*.homedir`` under ``source`` moved under ``target``; every
    other byte of meaning as it was. A file that does not parse is left alone (Kimi rewrites
    the paths itself at the next change of its agents)."""
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, dict):
        return
    changed = False
    for entry in agents.values():
        homedir = entry.get("homedir") if isinstance(entry, dict) else None
        if not isinstance(homedir, str):
            continue
        moved = _moved_path(homedir, source, target)
        if moved is not None:
            entry["homedir"] = moved
            changed = True
    if changed:
        state.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _moved_path(value: str, source: Path, target: Path) -> str | None:
    """``value`` with the session folder ``source`` at its start replaced by ``target``, or
    ``None`` when it does not start with it. Kimi writes the home as its launch named it,
    which may reach ``source`` another way (through a link): the start that names the same
    workspace and session folders and resolves to the same folder is the one replaced."""
    tail = f"{SESSIONS}/{source.parent.name}/{source.name}"
    for sep in dict.fromkeys((os.sep, "/")):
        marker = sep + tail.replace("/", sep)
        at = value.find(marker)
        while at != -1:
            end = at + len(marker)
            ends = end == len(value) or value[end] in (os.sep, "/")
            if ends and _same(Path(value[:end]), source):
                return str(target) + value[end:]
            at = value.find(marker, at + 1)
    return None


def _journals(session: Path) -> list[Path]:
    """Each journal of the session (main first, then its subagents'), relative to it."""
    found = [MAIN_JOURNAL]
    with contextlib.suppress(OSError):
        for agent in sorted((session / AGENTS).iterdir()):
            if agent.name != "main" and (agent / "wire.jsonl").is_file():
                found.append(Path(AGENTS) / agent.name / "wire.jsonl")
    return found


def _begins_with(longer: Path, prefix: Path) -> int | None:
    """``prefix``'s length when ``longer`` begins with every byte of it, else ``None``."""
    try:
        with open(prefix, "rb") as a, open(longer, "rb") as b:
            size = 0
            while chunk := a.read(1 << 16):
                if b.read(len(chunk)) != chunk:
                    return None
                size += len(chunk)
            return size
    except OSError:
        return None


def _ran_a_turn_after(journal: Path, offset: int) -> bool:
    """Whether ``journal`` holds a ``turn.prompt`` past its first ``offset`` bytes: a turn the
    target ran on the session after the copy."""
    try:
        with open(journal, "rb") as handle:
            handle.seek(offset)
            return any(_PROMPT in line for line in handle)
    except OSError:
        return False


def _remove(folder: Path) -> None:
    if folder.is_symlink():
        folder.unlink(missing_ok=True)
    else:
        shutil.rmtree(folder, ignore_errors=True)


def prune(home: Path, *, now: datetime) -> list[str]:
    """Remove the retired copies of ``home`` (:data:`HANDED_OVER`) older than :data:`KEEP`, by
    the time rlx wrote in each when it retired it; one without that note is kept. Their ids."""
    removed: list[str] = []
    with contextlib.suppress(OSError):
        for child in sorted((home / HANDED_OVER).iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            try:
                note = json.loads((child / HANDED_OVER_NOTE).read_text(encoding="utf-8"))
                at = datetime.fromisoformat(str(note["at"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            if now - at > KEEP:
                shutil.rmtree(child, ignore_errors=True)
                removed.append(child.name)
    return removed


def _retire(session: Path, home: Path, native_id: str, *, to: Path, now: datetime) -> Path:
    """Move ``session`` (in ``home``) out of Kimi's sight, under :data:`HANDED_OVER`, with a
    note of when and where it went."""
    shelf = home / HANDED_OVER
    shelf.mkdir(mode=0o700, exist_ok=True)
    destination = shelf / native_id
    n = 1
    while destination.exists() or destination.is_symlink():
        n += 1
        destination = shelf / f"{native_id}-{n}"
    os.rename(session, destination)
    note = {"at": now.isoformat(), "to": str(to)}
    with contextlib.suppress(OSError):  # moved all the same: kept, unpruned, without it
        (destination / HANDED_OVER_NOTE).write_text(json.dumps(note), encoding="utf-8")
    return destination


class KimiCarry:
    """:class:`~aisquare.core.agent_adapters.types.SessionCarry` for Kimi Code CLI's slots
    (module docstring)."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self._env = env

    def _launch_env(self) -> dict[str, str]:
        return dict(os.environ) if self._env is None else self._env

    def plan(self, source_home: Path, target_home: Path, native_id: str) -> CarriedSession:
        source_home = _guarded(source_home, "source")
        target_home = _guarded(target_home, "target")
        native_id = _valid_id(native_id)
        if _same(source_home, target_home):
            raise CarryRefused("it runs in that home already")
        found = session_dirs(source_home, native_id)
        if not found:
            raise CarryRefused(f"its session {native_id} is not in {source_home}")
        if len(found) > 1:
            raise CarryRefused(f"its session {native_id} is in {len(found)} workspaces there")
        [source] = found
        if not (source / MAIN_JOURNAL).is_file():
            raise CarryRefused(f"its session {native_id} has no journal in {source_home}")
        if session_dirs(target_home, native_id):
            raise CarryRefused(f"{target_home} already holds a session {native_id}")
        target = target_home / SESSIONS / source.parent.name / native_id
        model = _model_for(source, target_home, self._launch_env())
        return CarriedSession(native_id, source, target, target_home, target / MAIN_JOURNAL, model)

    def copy(self, plan: CarriedSession) -> CarriedSession:
        source_home = _guarded(plan.source.parents[2], "source")
        target_home = _guarded(plan.target.parents[2], "target")
        if held_by_a_live_process(source_home, plan.native_id):
            raise CarryRefused(f"a Kimi process still holds its session in {source_home}")
        if not plan.source.is_dir() or plan.source.is_symlink():
            raise CarryRefused(f"its session is gone from {source_home}")
        if session_dirs(target_home, plan.native_id) or plan.target.exists():
            raise CarryRefused(f"{target_home} already holds a session {plan.native_id}")
        staging = plan.target.parent / f".{plan.native_id}.rlx-carry-{uuid.uuid4().hex[:8]}"
        try:
            plan.target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(plan.source, staging, symlinks=True)
            _rewrite_homes(staging / STATE, plan.source, plan.target)
            os.rename(staging, plan.target)
        except OSError as exc:
            _remove(staging)
            raise CarryRefused(f"copying its session to {target_home} failed: {exc}") from exc
        return plan

    def undo(self, carried: CarriedSession) -> None:
        target_home = carried.target.parents[2]
        if not rlx_made(target_home) or carried.target.parent.parent != target_home / SESSIONS:
            return
        if carried.target.name == carried.native_id:
            _remove(carried.target)

    def settle(self, home: Path, native_id: str, *, now: datetime) -> str | None:
        if not rlx_made(home) or not _ID.fullmatch(native_id or ""):
            return None
        home = Path(os.path.abspath(home))
        others = [
            Path(os.path.abspath(other.config_dir))
            for other in accounts_core.managed_accounts(AGENT)
            if not _same(other.config_dir, home) and rlx_made(other.config_dir)
        ]
        for each in (home, *others):
            prune(each, now=now)
        here = session_dirs(home, native_id)
        if len(here) != 1:
            return None
        [mine] = here
        for source_home in others:
            for source in session_dirs(source_home, native_id):
                note = self._settle_one(source, source_home, mine, home, native_id, now=now)
                if note is not None:
                    return note
        return None

    def _settle_one(
        self,
        source: Path,
        source_home: Path,
        mine: Path,
        home: Path,
        native_id: str,
        *,
        now: datetime,
    ) -> str | None:
        offset = None
        for journal in _journals(source):
            began = _begins_with(mine / journal, source / journal)  # None for one not there
            if began is None:
                return None
            if journal == MAIN_JOURNAL:
                offset = began
        if offset is None or not _ran_a_turn_after(mine / MAIN_JOURNAL, offset):
            return None
        if held_by_a_live_process(source_home, native_id):
            return None
        try:
            kept = _retire(source, source_home, native_id, to=home, now=now)
        except OSError:
            return None
        return f"its copy in {source_home} was moved to {kept}"
