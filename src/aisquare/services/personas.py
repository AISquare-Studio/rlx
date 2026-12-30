"""The file operations behind ``aisquare persona`` — every persona write goes through here.

Import copies bytes (docs/plans/spawn-personas.md §3.3, §3.9): aisquare never
rewrites a file it did not author, and the one file it does author beside a
skill — the provenance sidecar — is ``.persona.json``, a dotfile Claude Code
ignores. Every write lands in a dot-named staging directory inside the target's
parent and is renamed into place, so a reader never sees half a persona and a
failed write leaves the old one untouched.

A copy never follows a symbolic link. Import and export leave every link out, link and
target both, and say which (``skipped_links``, :func:`link_warning`); a SKILL.md that is
itself a link is refused, since there is no persona without it.

A copy never reaches its own output, nor fills a disk (SL-1): a source folder that is or holds
a home, the person's or rlx's, is refused (:func:`_refuse_a_home`); so is a copy written inside
the folder it copies (:func:`_refuse_a_copy_into_itself`), and one past :data:`COPY_MAX_FILES`
or :data:`COPY_MAX_BYTES` (:class:`_Budget`). A copy that fails anyway is removed deepest first,
and what could not be is named (:func:`_clear_away`).

A source that is already a skill takes the RECOGNISED path — bytes copied. Anything
else (or ``--llm``/``--condense``) takes the LLM path: an engine from
``services.persona_import`` drafts a skill, the same validator as the recognised path
checks it (one retry with the rule), the draft is kept under ``.drafts`` before
anyone is asked, and only a confirmed draft becomes a persona (§3.9).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel

from aisquare.core import agents as agents_core
from aisquare.core import claude_accounts, paths
from aisquare.core import personas as core
from aisquare.core import program as prog
from aisquare.core.agent_adapters import DEFAULT_AGENT, adapters, default_adapter, get_adapter
from aisquare.core.agent_adapters.types import AgentAdapter, SkillDirs
from aisquare.core.atomic import write_replacing
from aisquare.core.config import PersonaImportSettings, load_config
from aisquare.core.editor import edit_text
from aisquare.core.personas import Layer, Persona, PersonaError, Provenance
from aisquare.core.workspace import _resolved_or_spelled, _spelled

SkillScope = Literal["user", "project"]

_TEMPLATE_DESCRIPTION = (
    "One line on how this persona works — persona list and the Spawn dialog show it."
)
_TEMPLATE_BODY = """\
You are … — say, in the second person, how this agent works and communicates.

- What it always does first.
- What it refuses to skip.
- How it reports what it did, and what it did not do.
"""
_PROBE_NAME = "persona"
"""A valid name to run the recognised test under before the real name is known."""
DRAFTS_DIR = ".drafts"
"""Under the user layer: every LLM draft, kept before anyone is asked (§3.7)."""
_RETRY_DIR = "retry"
"""Under ``DRAFTS_DIR``: the draft of a kept draft, beside its source (:func:`_keep_draft`)."""
_ENGINES = ("auto", "manager", "api", "off")
_FETCH_TIMEOUT_SECONDS = 20.0
_FETCH_MAX_BYTES = 2 * 1024 * 1024
COPY_MAX_FILES = 5_000
"""The most files and folders one copy of a skill directory makes (import, export, the move of
project personas): past it the copy is refused (SL-1). A skill is its SKILL.md and a few files
beside it. A home with a SKILL.md in it was read as one, and its copy filled a disk."""
COPY_MAX_BYTES = 100 * 1024 * 1024
"""The most bytes the files of one copy may come to; past it, refused as :data:`COPY_MAX_FILES`."""
_LEFT_NAMED = 3
"""How many of the paths a failed copy could not remove its error names (:func:`_clear_away`)."""


class SkillRoot(BaseModel):
    """A directory of skills a coding agent reads (``AgentAdapter.skill_dirs``)."""

    path: Path
    scope: SkillScope
    agents: list[str] = []
    """The agents that read it, by id."""


class SkillRef(BaseModel):
    """A skill in one of the coding agents' own skill directories — an import source
    (§3.4)."""

    name: str
    description: str
    path: Path
    scope: SkillScope
    agents: list[str] = []
    """The agents that read the skill's directory (``AgentAdapter.skill_dirs``), by id: a
    directory more than one reads (``~/.agents/skills``) is listed once."""
    recognised: bool
    reason: str | None = None
    imported: bool = False
    """A user or project persona's ``.persona.json`` names this skill as its source."""
    taken_by: Layer | None = None
    """The layer of a persona that holds this skill's name without having come from it —
    why importing the skill needs ``--name``."""


class PersonaDraftView(BaseModel):
    """What a confirmation shows before an LLM-made persona is saved (§3.9, §4.3).

    Built by the LLM path (P5); the CLI's y/N and the UI's ConfirmDraftScreen
    render it, and ``draft_path`` is where a refused draft was kept.
    """

    name: str
    description: str
    body: str
    skill_md: str
    engine: str
    model: str | None = None
    notes: list[str] = []
    draft_path: Path | None = None


class ImportResult(BaseModel):
    """A saved import."""

    persona: Persona
    engine: str
    model: str | None = None
    source: str
    replaced: bool = False
    warnings: list[str] = []
    skipped_links: list[str] = []
    """The symbolic links the copy left out, relative to the skill directory: never
    followed, never copied. :func:`link_warning` is the sentence for them."""


class ExportResult(BaseModel):
    """A written export: where it landed, and the symbolic links the copy left out."""

    path: Path
    skipped_links: list[str] = []


class DraftKept(PersonaError):
    """An LLM import that did not become a persona — but its draft is on disk.

    ``code`` says why: ``import_invalid`` (failed validation twice), ``not_confirmed``
    (the confirmation said no, or could not be asked) or ``persona_exists``.
    ``draft_path`` is the kept SKILL.md; ``aisquare persona import <draft_path>``
    finishes it on the recognised path.
    """

    def __init__(self, rule: str, *, draft_path: Path, code: str) -> None:
        super().__init__(rule, code=code)
        self.draft_path = draft_path


@dataclass(frozen=True)
class _Source:
    origin: str
    """What ``.persona.json`` records: an absolute path, or ``stdin``."""
    skill_bytes: bytes
    directory: Path | None
    """Copied whole when the source is a skill directory."""
    stem: str | None
    """A bare file's stem, the last resort for a name."""


def import_source(
    source: str,
    *,
    layer: Layer,
    root: Path | None,
    name: str | None,
    force: bool,
    llm: Literal["auto", "always", "never"],
    condense: bool,
    engine: str | None,
    model: str | None,
    confirm: Callable[[PersonaDraftView], bool],
    progress: Callable[[str], None] | None = None,
    stdin: bytes | None = None,
    cancelled: Callable[[], bool] | None = None,
    cancel: threading.Event | None = None,
) -> ImportResult:
    """Import ``source`` into ``layer``: ``-`` (stdin — or ``stdin``'s bytes, for a UI
    that has no stdin to hand over), a skill directory, a SKILL.md or other file, an
    ``https://`` URL, or the name of a skill in Claude Code's skill directories.

    A recognised skill is copied. Anything else — or ``llm="always"``, or
    ``condense`` — goes through an engine (``engine``/``model`` default to
    ``[persona.import]``); ``llm="never"`` refuses instead. ``confirm`` and
    ``progress`` are the UI's seam (§4.3): the CLI passes y/N and a stderr printer,
    the TUI passes modals.

    A symbolic link in a skill directory is never followed: the copy leaves it out and
    the result names it (``skipped_links``). A SKILL.md that is itself a link is refused
    (``symlink_refused``) before it is read, whichever path the import would take.

    ``cancelled`` is the recognised path's LAST question (review of #240): asked
    once, after every refusal and right before the copy is published, with nothing
    written yet. ``True`` ends the import there (``PersonaError``, code
    ``cancelled``); ``False`` means the publish is next and can no longer be
    stopped. The TUI passes it because its user can leave the dialog while this
    runs; without it nothing is asked. The LLM path's last question is ``confirm``.

    ``cancel`` stops a running engine (#211): once it is set, the manager engine's
    ``claude -p`` is ended within two seconds, an api answer is dropped, and the import
    ends as ``cancelled``, with nothing written. Set, it is a yes to ``cancelled`` too.

    A source directory that is or holds a home, or holds your personas, is refused before
    anything else (SL-1), and a copy past :data:`COPY_MAX_FILES` or :data:`COPY_MAX_BYTES`
    before anything is written or any engine runs.
    """
    base = _layer_dir(layer, root)
    if engine is not None and engine not in _ENGINES:
        raise PersonaError(
            f"unknown engine {engine!r} — one of: {', '.join(_ENGINES)}", code="usage"
        )
    src = _read_source(source, root, stdin=stdin)
    if src.directory is not None:
        _refuse_a_home(src.directory)
        _refuse_a_copy_into_itself(src.directory, base)
    where: Path | str = src.directory or (src.origin if src.origin != "stdin" else "stdin")
    text: str | None
    try:
        text = src.skill_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    probe: Persona | None = None
    refusal: PersonaError | None = None
    if text is None:
        refusal = PersonaError("not UTF-8 text", code="not_recognised")
    else:
        try:
            probe = core.parse_skill(text, name=_PROBE_NAME, path=base / _PROBE_NAME, layer=layer)
        except PersonaError as exc:
            # A skill over the hard cap is exactly what --condense is for.
            if exc.code != "not_recognised" and not (condense and exc.code == "too_large"):
                raise PersonaError(exc.rule, path=where, line=exc.line, code=exc.code) from None
            refusal = exc
    if probe is None or condense or llm == "always":
        if llm == "never":
            if refusal is None:
                raise PersonaError(
                    "--llm and --condense need the LLM path, and --no-llm forbids it",
                    path=where,
                    code="no_import_engine",
                )
            raise _not_recognised(where, refusal.rule, refusal.line)
        if text is None:
            raise PersonaError(
                "not UTF-8 text — an import engine reads text", path=where, code="not_recognised"
            )
        original = probe or _over_the_cap(text, refusal, base=base, layer=layer)
        if original is not None and src.directory is not None:
            # Its supporting files are copied: counted before an engine spends a token.
            _Budget.of(src.directory, leave_out=(core.SKILL_FILE, core.PROVENANCE_FILE))
        return _import_with_llm(
            src,
            text,
            original=original,
            where=where,
            base=base,
            layer=layer,
            name=_import_name(src, name, original, where=where),
            force=force,
            condense=condense,
            engine=engine,
            model=model,
            confirm=confirm,
            progress=progress,
            cancel=cancel,
        )
    assert text is not None

    chosen = _import_name(src, name, probe, where=where)
    if chosen is None:
        raise PersonaError(
            "stdin carries no usable frontmatter name — pass --name", code="invalid_name"
        )
    dest = base / chosen
    if _occupied(dest) and not force:
        raise PersonaError(
            f"a {layer} persona named '{chosen}' already exists at {dest} — --force replaces "
            "it, --name picks another",
            code="persona_exists",
        )
    if src.directory is not None:
        _refuse_replacing_its_source(src.directory, dest)
        _Budget.of(src.directory, leave_out=(core.PROVENANCE_FILE,))
    if progress is not None:
        progress("recognised skill — copying")

    skipped: list[str] = []

    def fill(staged: Path) -> None:
        if src.directory is not None:
            skipped.extend(
                _copy_without_links(src.directory, staged, leave_out=(core.PROVENANCE_FILE,))
            )
        (staged / core.SKILL_FILE).write_bytes(src.skill_bytes)
        carried = _engine_provenance(src)
        if carried is not None:
            # A kept LLM draft finished here still says which engine wrote it.
            (staged / core.PROVENANCE_FILE).write_text(
                carried.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        else:
            _write_provenance(staged, source=src.origin, skill_bytes=src.skill_bytes)

    if (cancelled is not None and cancelled()) or (cancel is not None and cancel.is_set()):
        # A recognised skill needs no confirmation, so nothing else stood between a
        # user who had backed out and the copy — or, under --force, the replacement.
        raise PersonaError("the import was cancelled — nothing was written", code="cancelled")
    replaced = _publish(dest, fill)
    persona = core.load(dest, layer=layer)
    return ImportResult(
        persona=persona,
        engine="copy",
        source=src.origin,
        replaced=replaced,
        warnings=core.warnings(persona),
        skipped_links=skipped,
    )


def _import_name(
    src: _Source, name: str | None, recognised: Persona | None, *, where: Path | str
) -> str | None:
    """The name an import saves under, resolved once for both paths, before anything is
    copied or drafted (review of #201, R2-F4: the recognised path and the LLM path each
    worked it out, and differed).

    ``name`` (``--name``); else a skill directory's own name, whether its SKILL.md is
    recognised or not (R2-F1: an unrecognised one was named by the engine); else, for a
    recognised file (``recognised``, a probe or a skill over the cap), the name a copy
    takes (:func:`_implied_name`). ``None`` is a source with no name of its own (text, a
    page, stdin whose frontmatter names nothing usable), which the engine names.

    Every name is held to the skill-name rule here, ``--name``'s too (R2-F2): the engine
    cannot fix a name it is not asked for, so a bad one spent two drafts and ended
    ``import_invalid``.
    """
    chosen = name
    if chosen is None and src.directory is not None:
        chosen = src.directory.name
    elif chosen is None and recognised is not None:
        try:
            chosen = _implied_name(src, recognised)
        except PersonaError:
            return None  # stdin with no usable frontmatter name: there is no name to keep
    if chosen is None:
        return None
    try:
        core.check_name(chosen, where)
    except PersonaError as exc:
        hint = "" if name is not None else " — pass --name"
        raise PersonaError(f"{exc.rule}{hint}", path=where, code=exc.code) from None
    return chosen


def _over_the_cap(
    text: str, refusal: PersonaError | None, *, base: Path, layer: Layer
) -> Persona | None:
    """A skill refused ONLY for its body's size, read with a stand-in body; else ``None``.

    The size is what ``--condense`` exists for, and such a skill is a skill in every other
    respect: its frontmatter and its supporting files are kept like a parsed one's
    (``_import_with_llm``'s ``original``). Without it, the keep applied only between the
    soft and the hard cap, and a body over the hard cap lost everything else again
    (review of #201, F5). The frontmatter is parsed by the same rules; one they refuse
    keeps nothing.
    """
    if refusal is None or refusal.code != "too_large":
        return None
    try:
        raw, _body = core.split_frontmatter(text.replace("\r\n", "\n"))
        return core.parse_skill(
            f"---\n{raw}---\nstand-in\n", name=_PROBE_NAME, path=base / _PROBE_NAME, layer=layer
        )
    except PersonaError:
        return None


def _not_recognised(where: Path | str, rule: str, line: int | None) -> PersonaError:
    return PersonaError(
        f"not a recognised skill: {rule}; converting it takes the LLM import path, and "
        "--no-llm forbids it",
        path=where,
        line=line,
        code="not_recognised",
    )


def _import_with_llm(
    src: _Source,
    text: str,
    *,
    original: Persona | None,
    where: Path | str,
    base: Path,
    layer: Layer,
    name: str | None,
    force: bool,
    condense: bool,
    engine: str | None,
    model: str | None,
    confirm: Callable[[PersonaDraftView], bool],
    progress: Callable[[str], None] | None,
    cancel: threading.Event | None = None,
) -> ImportResult:
    """§3.9's LLM path: draft → render → the recognised path's validator (one retry
    with its rule) → keep the draft → confirm → save with provenance.

    ``original`` is the source when it already was a recognised skill (``--condense``,
    ``--llm``): the engine rewrites its description and body, and the rest of it is
    kept — every other frontmatter key (``core.render``'s ``keep``) and, from a skill
    directory, its supporting files, copied without links as the recognised path copies
    them. Both were dropped (review of #240, "also confirmed").

    ``name`` is the source's own, resolved and checked before any engine runs
    (:func:`_import_name`): the draft's own ``name`` renamed the skill, so no persona of
    its name existed, and under ``--force`` the invented name could replace an unrelated
    persona (review of #201, R1-F1). ``None`` only for a source with no name of its own,
    which the engine names."""
    from aisquare.services import persona_import

    if name is not None and _occupied(base / name) and not force:
        raise PersonaError(
            f"a {layer} persona named '{name}' already exists at {base / name} — --force "
            "replaces it, --name picks another",
            code="persona_exists",
        )
    if name is not None and src.directory is not None:
        _refuse_replacing_its_source(src.directory, base / name)
    settings, unreadable = _import_settings()
    if unreadable is not None:
        if engine is None:
            raise PersonaError(
                f"config.toml could not be read ({unreadable}), so [persona.import] cannot "
                'be honoured, and it may say engine = "off"; fix the config, or pass '
                "--engine to choose an engine for this import",
                code="config_unreadable",
            )
        if progress is not None:
            progress(
                f"config.toml could not be read ({unreadable}); using --engine {engine} "
                "with the default [persona.import] settings"
            )
    chosen_engine = cast(persona_import.Engine, engine or settings.engine)
    api_model = model or settings.api_model
    feedback: str | None = None
    attempt = 0
    while True:
        attempt += 1
        try:
            drafted, ran, ran_model = persona_import.draft(
                text,
                engine=chosen_engine,
                condense=condense,
                model=api_model,
                feedback=feedback,
                progress=progress,
                cancel=cancel,
            )
        except persona_import.ImportCancelled:
            raise PersonaError(
                "the import was cancelled — nothing was written", path=where, code="cancelled"
            ) from None
        except persona_import.ImportRefused as exc:
            raise PersonaError(exc.message, path=where, code=exc.code) from None
        skill_name = name or drafted.name.strip()
        rendered = core.render(
            skill_name,
            drafted.description,
            drafted.body,
            metadata={"persona-source": src.origin},
            keep=None if original is None else original.frontmatter,
        )
        kept = _keep_draft(
            skill_name, rendered, src=src, engine=ran, model=ran_model, condensed=condense
        )
        problem = _draft_problem(rendered, skill_name, base=base, layer=layer, condense=condense)
        if problem is None:
            break
        if attempt == 2:
            raise DraftKept(
                f"the {ran} engine's draft failed validation twice ({problem}) — the draft is "
                f"kept at {kept}",
                draft_path=kept,
                code="import_invalid",
            )
        feedback = problem

    dest = base / skill_name
    if _occupied(dest) and not force:
        raise DraftKept(
            f"a {layer} persona named '{skill_name}' already exists at {dest} — --force "
            f"replaces it, --name picks another; the draft is kept at {kept}",
            draft_path=kept,
            code="persona_exists",
        )
    view = PersonaDraftView(
        name=skill_name,
        description=drafted.description.strip(),
        body=drafted.body.strip(),
        skill_md=rendered,
        engine=ran,
        model=ran_model,
        notes=drafted.notes,
        draft_path=kept,
    )
    if not confirm(view):
        raise DraftKept(
            f"not saved — the draft is kept at {kept}"
            + prog.shell_advice(f"; `{prog.word()} persona import {kept}` saves it"),
            draft_path=kept,
            code="not_confirmed",
        )

    skipped: list[str] = []

    def fill(staged: Path) -> None:
        if original is not None and src.directory is not None:
            skipped.extend(
                _copy_without_links(
                    src.directory, staged, leave_out=(core.SKILL_FILE, core.PROVENANCE_FILE)
                )
            )
        (staged / core.SKILL_FILE).write_text(rendered, encoding="utf-8")
        _write_provenance(
            staged,
            source=src.origin,
            skill_bytes=src.skill_bytes,
            engine=ran,
            model=ran_model,
            condensed=condense,
        )

    replaced = _publish(dest, fill)
    _discard(kept.parent)
    persona = core.load(dest, layer=layer)
    return ImportResult(
        persona=persona,
        engine=ran,
        model=ran_model,
        source=src.origin,
        replaced=replaced,
        warnings=core.warnings(persona),
        skipped_links=skipped,
    )


def _draft_problem(
    rendered: str, name: str, *, base: Path, layer: Layer, condense: bool
) -> str | None:
    """The recognised path's rules, plus ``--condense``'s promise of a short body."""
    try:
        persona = core.parse_skill(rendered, name=name, path=base / name, layer=layer)
    except PersonaError as exc:
        return exc.rule
    if condense and len(persona.body) > core.BODY_SOFT_CAP:
        return (
            f"the condensed body is {len(persona.body):,} characters, over the "
            f"{core.BODY_SOFT_CAP:,} asked for"
        )
    return None


def _keep_draft(
    name: str,
    rendered: str,
    *,
    src: _Source,
    engine: Literal["manager", "api"],
    model: str | None,
    condensed: bool,
) -> Path:
    """``$AISQUARE_HOME/personas/.drafts/<name>/SKILL.md`` — written before anyone is
    asked, so nothing an engine produced is lost (§3.7). Returns the SKILL.md.

    A kept draft drafted again (``persona import .drafts/<name> --condense``, the retry
    after ``import_invalid``) is the source, and keeps its name: its new draft goes to
    ``.drafts/retry/<name>/``, never over it. Written in place, it replaced the earlier
    engine output it was read from (review of #201, R2-F3).
    """
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[: core.SKILL_NAME_MAX].rstrip("-")
    drafts = dict(core.layer_dirs(None))["user"] / DRAFTS_DIR
    dest = drafts / (slug or "draft")
    if src.directory is not None and dest.resolve() == src.directory.resolve():
        dest = drafts / _RETRY_DIR / dest.name

    def fill(staged: Path) -> None:
        (staged / core.SKILL_FILE).write_text(rendered, encoding="utf-8")
        _write_provenance(
            staged,
            source=src.origin,
            skill_bytes=src.skill_bytes,
            engine=engine,
            model=model,
            condensed=condensed,
        )

    _publish(dest, fill)
    return dest / core.SKILL_FILE


def _engine_provenance(src: _Source) -> Provenance | None:
    """An engine's sidecar on a source directory — a kept draft being finished."""
    if src.directory is None:
        return None
    sidecar = src.directory / core.PROVENANCE_FILE
    if sidecar.is_symlink():
        return None  # never followed: the copy leaves a link out, this one included
    try:
        carried = Provenance.model_validate_json(sidecar.read_bytes())
    except (OSError, ValueError):
        return None
    return carried if carried.engine != "copy" else None


def _import_settings() -> tuple[PersonaImportSettings, str | None]:
    """``[persona.import]``, plus the reason when the config would not load.

    The reason is RETURNED, never swallowed (``harness._team_settings``'s rule).
    The file that will not load may be the one saying ``engine = "off"``, so the
    caller refuses the LLM path on it rather than quietly applying the defaults,
    which could start an engine the operator switched off. The reason names only
    the exception class: a config that fails to parse can echo its own values.
    """
    try:
        return load_config().persona.import_, None
    except Exception as exc:
        return PersonaImportSettings(), type(exc).__name__


def _read_source(source: str, root: Path | None, *, stdin: bytes | None = None) -> _Source:
    """Resolved in §3.9's order: stdin, an existing path, a URL, a skill name."""
    if source == "-":
        data = stdin if stdin is not None else sys.stdin.buffer.read()
        if not data.strip():
            raise PersonaError("stdin is empty", code="source_empty")
        return _Source(origin="stdin", skill_bytes=data, directory=None, stem=None)
    path = Path(source).expanduser()
    if path.is_file() and path.name == core.SKILL_FILE:
        path = path.parent
    if path.is_dir():
        directory = path.resolve()
        skill = directory / core.SKILL_FILE
        if not skill.is_file():
            raise PersonaError(
                f"no {core.SKILL_FILE} — a skill is a directory holding <name>/{core.SKILL_FILE}; "
                "to convert something else, import the file itself",
                path=directory,
                code="not_recognised",
            )
        _refuse_a_linked_skill_md(directory, "import")  # before a byte of it is read
        return _Source(
            origin=str(directory), skill_bytes=skill.read_bytes(), directory=directory, stem=None
        )
    if path.is_file():
        resolved = path.resolve()
        return _Source(
            origin=str(resolved), skill_bytes=resolved.read_bytes(), directory=None, stem=path.stem
        )
    if source.startswith("http://"):
        raise PersonaError(
            "http:// is refused — a persona is always-injected context; import it over https://",
            path=source,
            code="unsupported_source",
        )
    if source.startswith("https://"):
        return _fetch(source)
    for ref in importable_skills(root):
        if ref.name == source:
            return _read_source(str(ref.path), root)
    raise PersonaError(
        f"no such file, directory or agent skill: {source}"
        + prog.shell_advice(f" (`{prog.word()} persona import --list` shows the skills)"),
        code="source_not_found",
    )


def _fetch(url: str) -> _Source:
    """An ``https://`` source, with the stdlib, inside this function only (the CLI's
    startup never pays for it): 20 s, 2 MB, refused past either."""
    from urllib.error import URLError
    from urllib.parse import urlsplit
    from urllib.request import Request

    from aisquare.core.tls import urlopen

    request = Request(url, headers={"User-Agent": "aisquare-cli persona import"})
    try:
        with urlopen(request, timeout=_FETCH_TIMEOUT_SECONDS) as response:
            data = response.read(_FETCH_MAX_BYTES + 1)
    except (URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise PersonaError(
            f"could not fetch it ({reason})", path=url, code="source_unreadable"
        ) from None
    if len(data) > _FETCH_MAX_BYTES:
        raise PersonaError(
            f"the response is over {_FETCH_MAX_BYTES // (1024 * 1024)} MB",
            path=url,
            code="source_too_large",
        )
    if not data.strip():
        raise PersonaError("the response is empty", path=url, code="source_empty")
    stem = Path(urlsplit(url).path).stem or None
    return _Source(origin=url, skill_bytes=data, directory=None, stem=stem)


def _implied_name(src: _Source, probe: Persona) -> str:
    """§3.5: a directory's own name; for a bare file the frontmatter ``name`` when
    it satisfies the rule, else the file's stem slugified."""
    if src.directory is not None:
        return src.directory.name
    label = probe.frontmatter.get("name")
    if isinstance(label, str) and _is_skill_name(label):
        return label
    if src.stem is not None:
        slug = re.sub(r"[^a-z0-9]+", "-", src.stem.lower()).strip("-")
        return slug[: core.SKILL_NAME_MAX].rstrip("-") or src.stem
    raise PersonaError(
        "stdin carries no usable frontmatter name — pass --name", code="invalid_name"
    )


def _is_skill_name(name: str) -> bool:
    return (
        len(name) <= core.SKILL_NAME_MAX
        and core.SKILL_NAME.fullmatch(name) is not None
        and name.lower() not in core.RESERVED_NAMES
    )


def skill_agent(agent: str | None) -> AgentAdapter:
    """The coding agent whose skill directories ``export --skill`` writes into: ``agent``,
    else the one a launch in this directory picks with no binding (the project's, then the
    user's default, then :data:`DEFAULT_AGENT`)."""
    if agent is None:
        try:
            from aisquare.services import agent_launch

            agent = agent_launch.project_default() or load_config().agents.default
        except Exception:  # a damaged board or config costs the preference, never the export
            agent = None
    try:
        return get_adapter(agent or DEFAULT_AGENT)
    except ValueError as exc:
        raise PersonaError(str(exc), code="unknown_agent") from None


def skill_dirs(adapter: AgentAdapter, root: Path | None) -> SkillDirs:
    """Where ``adapter`` reads skills for this user's config dir (its home variable, else
    its default) and, with ``root``, in that repository."""
    home = adapter.config_dir(agents_core.home(), os.environ)
    return adapter.skill_dirs(home, root)


def skill_target(adapter: AgentAdapter, scope: SkillScope, root: Path | None) -> Path:
    """The directory ``export --skill`` writes into for ``adapter``: the first of its user
    or project skill directories. ``no_project`` outside a project (a git repository, or a
    folder marked as one), and ``no_skill_dir`` for an agent that reads none of that
    scope."""
    if scope == "project" and root is None:
        raise PersonaError(
            "--skill --project needs a project around the working directory: a git "
            "repository, or a folder marked as one",
            code="no_project",
        )
    dirs = skill_dirs(adapter, root)
    found = dirs.user if scope == "user" else dirs.project
    if not found:
        raise PersonaError(
            f"{adapter.label} reads no {scope} skills", code="no_skill_dir", path=adapter.id
        )
    return found[0]


def skill_homes(adapter: AgentAdapter) -> list[Path]:
    """Every config dir of ``adapter`` the accounts layer knows: this
    environment's (:func:`skill_dirs`'), then the plain home's and each account slot's
    (``AgentAccounts.config_dir``), whose own skills dir a session there reads (Codex's
    ``$CODEX_HOME/skills`` on a slot). Slots that cannot be listed cost only the slots."""
    homes = [adapter.config_dir(agents_core.home(), os.environ)]
    accounts = adapter.accounts
    if accounts is not None:
        try:
            known = [
                claude_accounts.default_account(agent=adapter.id),
                *claude_accounts.managed_accounts(adapter.id),
            ]
        except OSError:
            known = []
        homes.extend(accounts.config_dir(account.config_dir) for account in known)
    return homes


def skill_roots(root: Path | None) -> list[SkillRoot]:
    """Every skill directory of every coding agent under every home it has
    (:func:`skill_homes`), a directory two agents or two homes read (``~/.agents/skills``)
    once with its agents. Import by name takes the first match, so 0.9.2's two places come
    first, in 0.9.2's order: the default agent's user skills in this environment's config
    dir, then its project's (Claude Code's ``~/.claude/skills``, then ``<repo>/.claude/
    skills``). Then the rest, the user's before the project's and each agent's in its own
    order within: a Claude Code user's first match by name is 0.9.2's, where another agent's
    folder holding a skill of that name came first (review r40 of #113, finding 5, as the
    owner ruled)."""
    found: dict[Path, SkillRoot] = {}

    def add(adapter: AgentAdapter, base: Path, scope: SkillScope) -> None:
        where = found.setdefault(_dir_key(base), SkillRoot(path=base, scope=scope))
        if adapter.id not in where.agents:
            where.agents.append(adapter.id)

    every = [
        (adapter, [adapter.skill_dirs(home, root) for home in skill_homes(adapter)])
        for adapter in adapters()
    ]
    first = default_adapter()
    own = first.skill_dirs(skill_homes(first)[0], root)
    for base in own.user:
        add(first, base, "user")
    for base in own.project:
        add(first, base, "project")
    for scope in ("user", "project"):
        for adapter, per_home in every:
            for dirs in per_home:
                for base in dirs.user if scope == "user" else dirs.project:
                    add(adapter, base, scope)
    return list(found.values())


def resume_seam_note(agent: str, persona: str | None, began_as: str | None = None) -> str | None:
    """The receipt line for a launch that RESUMES a session of ``agent`` as ``persona``
    when the agent's resumed thread keeps the system prompt it began with
    (``capabilities.resume_keeps_system_prompt``: Codex's, measured on 0.162.1 — ``codex
    resume`` ignores a new ``developer_instructions``): the persona passed now reaches the
    agent through the session-start briefing alone. With no persona passed, the thread
    still holds ``began_as``, the one it began with, which no briefing takes back (review
    r17 of #113, finding 10). ``None`` for an agent that takes its system prompt again at
    every launch (Claude Code), an unknown agent, or neither persona. The caller asks it
    for a row whose persona changed since the thread began (``persona attach``, a
    take-over's, one dropped)."""
    try:
        adapter = get_adapter(agent)
    except ValueError:
        return None
    if not adapter.capabilities.resume_keeps_system_prompt:
        return None
    if not persona:
        if not began_as:
            return None
        # In the app and on the phone, each one's own way to a new conversation, never the
        # flag (R13; reviewer #5774 on #86): asq's Restart has no fresh, the phone's has Fresh.
        return (
            f"no persona: {adapter.label} resumes the thread with the system prompt it began "
            f"with, so its system seam keeps {began_as}"
            + prog.shell_advice(
                " — restart it with --fresh to drop it",
                app=". To drop it, stop it and spawn it again (that starts a new conversation)",
                phone=". To drop it, restart it with Fresh ticked (that starts a new conversation)",
            )
        )
    return (
        f"persona {persona}: {adapter.label} resumes the thread with the system prompt it "
        "began with, so its system seam keeps its first persona — "
        f"{persona} reaches it through the session-start briefing"
    )


def importable_skills(root: Path | None) -> list[SkillRef]:
    """Every skill in every coding agent's skill directories
    (``AgentAdapter.skill_dirs``) — personal first, as the agents rank them, each
    directory once with the agents that read it. ``imported`` is provenance, not a
    name match: some user or project persona — shadowed or not, under any name — was
    copied from the skill. ``taken_by`` names the layer whose persona holds the skill's
    name without having come from it."""
    holders = {persona.name: persona for persona in core.catalogue(root)[0]}
    sources: set[Path] = set()
    for layer, layer_base in core.layer_dirs(root):
        if layer == "bundled":
            continue
        for directory in _skill_dirs(layer_base):
            try:
                source = _source_dir(core.load(directory, layer=layer))
            except PersonaError:
                continue
            if source is not None:
                sources.add(source)
    refs: list[SkillRef] = []
    for where in skill_roots(root):
        scope, readers = where.scope, where.agents
        for directory in _skill_dirs(where.path):
            origin = directory.resolve()
            try:
                persona = core.load(directory, layer="user")
            except PersonaError as exc:
                refs.append(
                    SkillRef(
                        name=directory.name,
                        description="",
                        path=directory,
                        scope=scope,
                        agents=readers,
                        recognised=False,
                        reason=exc.rule,
                        imported=origin in sources,
                        taken_by=_taken_by(holders.get(directory.name), origin),
                    )
                )
                continue
            refs.append(
                SkillRef(
                    name=persona.name,
                    description=persona.description,
                    path=directory,
                    scope=scope,
                    agents=readers,
                    recognised=True,
                    imported=origin in sources,
                    taken_by=_taken_by(holders.get(persona.name), origin),
                )
            )
    return refs


def _dir_key(path: Path) -> Path:
    """``path`` as a key two spellings of one directory share, as written where it cannot
    be resolved (a loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _source_dir(persona: Persona) -> Path | None:
    """The directory a persona was copied from, when its provenance names one."""
    if persona.provenance is None:
        return None
    source = Path(persona.provenance.source)
    return source.resolve() if source.is_absolute() else None  # not stdin, not a URL


def _taken_by(holder: Persona | None, origin: Path) -> Layer | None:
    """The layer whose persona holds a skill's name without having come from it."""
    if holder is None or _source_dir(holder) == origin:
        return None
    return holder.layer


def _skill_dirs(base: Path) -> list[Path]:
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return []
    return [
        entry
        for entry in entries
        if not entry.name.startswith(".")
        and entry.name.lower() not in core.RESERVED_NAMES
        and (entry / core.SKILL_FILE).is_file()
    ]


def new(name: str, *, layer: Layer, root: Path | None) -> Path:
    """Scaffold ``<layer>/<name>/SKILL.md`` from the template; the caller opens
    the editor."""
    base = _layer_dir(layer, root)
    text = core.render(name, _TEMPLATE_DESCRIPTION, _TEMPLATE_BODY, metadata={})
    core.parse_skill(text, name=name, path=base / name, layer=layer)
    dest = base / name
    if _occupied(dest):
        raise PersonaError(
            f"a {layer} persona named '{name}' already exists at {dest}", code="persona_exists"
        )
    _publish(dest, lambda staged: (staged / core.SKILL_FILE).write_text(text, encoding="utf-8"))
    return dest


def locate(name: str, root: Path | None) -> tuple[Layer, Path]:
    """The first directory called ``name`` in precedence order, loadable or not —
    the one that wins once it is valid, and so the one to edit or remove."""
    if _is_skill_name(name):
        for layer, base in core.layer_dirs(root):
            if (base / name).is_dir() and not core.hidden(layer, name):
                return layer, base / name
    core.resolve(name, root)  # raises, listing the known names
    raise AssertionError("unreachable: resolve found a directory locate did not")


def shadows(persona: Persona, root: Path | None) -> list[Layer]:
    """The lower layers that also hold a directory of this persona's name."""
    below = False
    found: list[Layer] = []
    for layer, base in core.layer_dirs(root):
        if below and (base / persona.name).is_dir() and not core.hidden(layer, persona.name):
            found.append(layer)
        below = below or layer == persona.layer
    return found


def _target(name: str, root: Path | None, layer: Layer | None) -> tuple[Layer, Path]:
    """The directory an edit acts on: ``layer``'s copy, or by default the winner's."""
    if layer is None:
        found, directory = locate(name, root)
        if found == "project":
            raise _project_refusal(directory)
        return found, directory
    if layer == "bundled":
        return layer, core.BUNDLED_DIR / name
    if layer == "user":
        return layer, _yours(name)
    return layer, _layer_dir(layer, root) / name


def _yours(name: str) -> Path:
    """Your persona ``name``'s directory, or a plain refusal: a name no persona can have (so
    nothing outside your personas folder is ever read, ``../x`` included), or one you have
    none of, with how to get one (the review of #21, round 3). A bundled name is rlx's, not a
    project's: yours of that name is started with ``persona new``, and wins over it (round 4)."""
    core.check_name(name, name)
    directory = dict(core.layer_dirs(None))["user"] / name
    if not directory.is_dir():
        # In asq, the Personas page's buttons, not a command (R13; the full matrix of #21 r6).
        if (core.BUNDLED_DIR / name / core.SKILL_FILE).is_file():
            said = (
                f"you have no persona named '{name}', only rlx's bundled one"
                + prog.shell_advice(
                    f"; start yours with `{prog.word()} persona new {name}`, which then wins over "
                    "the bundled one",
                    app="; start yours with + New, which then wins over the bundled one",
                )
            )
        else:
            said = f"you have no persona named '{name}'" + prog.shell_advice(
                f"; copy a project's with `{prog.word()} persona import "
                f"<project>/.aisquare/personas/{name} --user`, or start one with "
                f"`{prog.word()} persona new {name}`",
                app="; copy a project's with + Import…, or start one with + New",
            )
        raise PersonaError(said, code="unknown_persona")
    return directory


def save(name: str, text: str, *, root: Path | None, layer: Layer | None = None) -> Persona:
    """Write ``text`` as the persona's SKILL.md — the one writer behind
    ``persona edit`` and the UI's editor (§4.4).

    The text is held to the recognised test and the caps first: a
    :class:`PersonaError` leaves the old file byte-identical. Bundled personas
    are refused. The write is staged beside the file and renamed over it.
    """
    layer, directory = _target(name, root, layer)
    if layer == "bundled":
        raise _bundled_refusal(name, "edited")
    if not (_is_skill_name(name) and directory.is_dir()):
        raise PersonaError(
            f"no {layer} persona named '{name}' ({directory.parent})", code="unknown_persona"
        )
    check(name, text, root=root, layer=layer)
    _replace_file(directory / core.SKILL_FILE, text.encode("utf-8"))
    return core.load(directory, layer=layer)


def check(name: str, text: str, *, root: Path | None, layer: Layer | None = None) -> Persona:
    """``text`` held to the recognised test and the caps as ``name``'s SKILL.md, as
    :func:`save` holds it, with nothing written. A :class:`PersonaError` says the file is
    unchanged."""
    layer, directory = _target(name, root, layer)
    skill = directory / core.SKILL_FILE
    try:
        return core.parse_skill(text, name=name, path=directory, layer=layer)
    except PersonaError as exc:
        raise PersonaError(
            f"{exc.rule} — not saved; {skill} is unchanged",
            path=skill,
            line=exc.line,
            code=exc.code,
        ) from None


def finish_edit(
    name: str, before: str, after: str, *, root: Path | None, layer: Layer | None = None
) -> Persona | None:
    """The end of an edit made in an editor outside this process (the fleet UI's
    ``$EDITOR`` pane, #212): ``after`` is checked (:func:`check`) and then saved through
    :func:`save`, the one writer. Text that is still ``before`` is checked and nothing is
    written, so neither the SKILL.md nor its provenance sidecar changes; ``None`` then.
    """
    if after == before:
        check(name, after, root=root, layer=layer)
        return None
    return save(name, after, root=root, layer=layer)


def edit(name: str, *, root: Path | None, layer: Layer | None = None) -> Persona | None:
    """Open the persona's SKILL.md in ``$EDITOR`` via ``core.editor.edit_text``,
    then :func:`save` the result.

    ``None`` when nothing changed (or the editor exited non-zero). Text that
    fails the recognised test or a cap raises :class:`PersonaError` and the old
    file stays byte-identical. ``layer`` picks a layer's copy; by default, the
    winner's.
    """
    layer, directory = _target(name, root, layer)
    if layer == "bundled":
        raise _bundled_refusal(name, "edited")
    skill = directory / core.SKILL_FILE
    try:
        before = skill.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise PersonaError("not UTF-8 text", path=skill, code="not_recognised") from None
    after = edit_text(before)
    if after is None or after == before:
        return None
    return save(name, after, root=root, layer=layer)


def remove(name: str, *, layer: Layer, root: Path | None) -> Path:
    """Delete ``<layer>/<name>/``. Bundled personas cannot be removed."""
    if layer == "bundled":
        raise _bundled_refusal(name, "removed")
    if layer == "project":
        raise _project_refusal(dict(core.layer_dirs(root)).get("project", Path()) / name, "rm")
    directory = _yours(name)  # the user layer is the one left: refused plainly otherwise
    _discard(directory)
    return directory


def export(
    name: str,
    *,
    root: Path | None,
    to: Path | None,
    skill: Literal["user", "project"] | None,
    force: bool,
    agent: str | None = None,
) -> ExportResult | str:
    """The SKILL.md text (no destination), or the directory written — ``to/<name>/``, or
    ``<name>/`` in the first user or project skill directory of ``agent``
    (:func:`skill_agent`, :func:`skill_target`: Claude Code's ``<config dir>/skills``,
    Codex's ``~/.agents/skills``, which every Codex home reads) — with the symbolic links
    the copy left out: a link is never followed. A persona whose SKILL.md is itself a link
    is not written anywhere (``symlink_refused``).
    """
    persona = core.resolve(name, root)
    if to is not None and skill is not None:
        raise PersonaError("choose one destination: --to DIR or --skill", code="usage")
    if to is None and skill is None:
        return (persona.path / core.SKILL_FILE).read_bytes().decode("utf-8")
    # Before the destination's parent is made:
    _refuse_a_linked_skill_md(persona.path, "export")
    if skill is not None:
        base = skill_target(skill_agent(agent), skill, root)
    else:
        assert to is not None
        base = to.expanduser()
        _refuse_a_project_layer(base)
    dest = base / persona.name
    if _occupied(dest) and not force:
        raise PersonaError(f"{dest} already exists — --force replaces it", code="target_exists")
    _refuse_a_copy_into_itself(persona.path, base)
    _refuse_replacing_its_source(persona.path, dest)

    skipped: list[str] = []

    def fill(staged: Path) -> None:
        skipped.extend(_copy_without_links(persona.path, staged))
        if not (staged / core.PROVENANCE_FILE).exists():
            # A bundled or hand-authored persona has no sidecar; the exported copy
            # still says where it came from (§7: DIR/<name>/ is SKILL.md + .persona.json).
            _write_provenance(
                staged,
                source=str(persona.path),
                skill_bytes=(staged / core.SKILL_FILE).read_bytes(),
            )

    _publish(dest, fill)
    return ExportResult(path=dest, skipped_links=skipped)


def link_warning(skipped: list[str]) -> str | None:
    """The one sentence for the symbolic links a copy left out — the CLI's warning line
    and the dialogs' toast — or ``None`` when it left none."""
    if not skipped:
        return None
    links = "1 symbolic link" if len(skipped) == 1 else f"{len(skipped)} symbolic links"
    return f"skipped {links}, never followed and not copied: {', '.join(skipped)}"


def validate(path: Path) -> tuple[Persona, list[str]]:
    """Load one directory (or its SKILL.md) as a persona, with its warnings.

    The layer reported is where the directory sits: bundled, user, or — for
    anywhere else — project.
    """
    directory = path.parent if path.name == core.SKILL_FILE and path.is_file() else path
    if not directory.is_dir():
        raise PersonaError("no such persona directory", path=path, code="source_not_found")
    persona = core.load(directory, layer=_layer_of(directory))
    return persona, core.warnings(persona)


def _layer_of(directory: Path) -> Layer:
    parent = directory.resolve().parent
    if parent == core.BUNDLED_DIR:
        return "bundled"
    if parent == dict(core.layer_dirs(None))["user"].resolve():
        return "user"
    return "project"


def _layer_dir(layer: Layer, root: Path | None) -> Path:
    """The directory a write goes to: the user layer's. The bundled layer is read-only, and
    since 0.10.2 nothing writes a persona into a project's layer (:func:`_project_refusal`)."""
    if layer == "bundled":
        raise PersonaError(
            "the bundled layer ships with rlx and is read-only — your personas are the ones "
            "you can change",
            code="bundled_read_only",
        )
    if layer == "project":
        raise _project_refusal(None)
    return dict(core.layer_dirs(root))["user"]


_LINK_HOPS = 40
"""Links followed one by one before a chain is called a loop (Linux's ``SYMLOOP_MAX``)."""


def _names_a_project_layer(path: Path) -> bool:
    """``…/.aisquare/personas`` by name, case-insensitively: macOS's and Windows' file systems
    are, so ``.AISQUARE/Personas`` IS a project's layer there (the tester of #21, round 3)."""
    return path.name.casefold() == "personas" and path.parent.name.casefold() == ".aisquare"


def _spellings(base: Path) -> list[Path]:
    """Every name the destination ``base`` goes by: as written (absolute, no link followed),
    each symbolic link on the way to it, its folder resolved, and last what it resolves to.
    A project's layer that is a link (``.aisquare/personas -> ../../shared``) resolves to a
    folder named otherwise; by that name alone, an export overwrote the project's persona
    (the tester of #21, round 5). A link to that link, or a written folder through a linked
    ``.aisquare``, is named so on the way."""
    here = _spelled(base)
    names = [here]
    for _ in range(_LINK_HOPS):
        here = _resolved_or_spelled(here.parent) / here.name
        names.append(here)
        try:
            if not here.is_symlink():
                break
            here = here.parent / os.readlink(here)  # not normalised: its ``..`` is resolved next
        except OSError:  # gone or unreadable meanwhile: nothing more can be written through it
            break
        names.append(here)
    names.append(_resolved_or_spelled(base))
    return names


def _refuse_a_project_layer(base: Path) -> None:
    """Refuse a destination that is a project's own persona layer (``<root>/.aisquare/personas``,
    the user layer aside): an export there wrote what ``_layer_dir`` refuses, by a path
    (the review of #561: *Save as… into: project*). It is one when any name it goes by is
    (:func:`_spellings`), and what it resolves to is not your own layer: yours may be named
    ``~/.rlx/personas`` and be a link to your dotfiles, or be reached by an alias."""
    user = dict(core.layer_dirs(None))["user"]
    names = _spellings(base)
    if not any(_names_a_project_layer(name) for name in names):
        return
    # Through a symlink loop, judged by the path as written: the one rule for that fallback
    # (the review of #21, round 4: a second spelling of it failed the package's guard).
    where = names[-1]
    try:
        mine = user.resolve()
        both = where.exists() and mine.exists()
        yours = where == mine or (both and os.path.samefile(where, mine))
    except OSError:
        yours = False  # it cannot be told from yours: refused (fails closed, the review of #21 r3)
    if not yours:
        raise _project_refusal(base, "export")


def _project_refusal(
    directory: Path | None, verb: Literal["edit", "rm", "export"] = "edit"
) -> PersonaError:
    """A write that would change a project's own persona layer. Personas are the user's since
    0.10.1, and a project's are copied to them once (:func:`migrate_once`); rlx leaves the
    project's files as they are. ``directory`` is the project's persona (``edit``, ``rm``), or
    the layer an export was pointed at (``export``), which names no persona."""
    where = "" if directory is None else f" ({directory})"
    if verb == "export":
        # An export changes no persona: where else it can go is the advice (round 4).
        return PersonaError(
            f"personas are yours (the user level) since 0.10.1: rlx no longer writes into a "
            f"project's personas folder{where}; export it to any other folder",
            code="project_layer_retired",
        )
    yours = (
        ""
        if directory is None
        else prog.shell_advice(f": `{prog.word()} persona {verb} {directory.name} --user`")
    )
    return PersonaError(
        f"personas are yours (the user level) since 0.10.1: rlx no longer writes, edits or "
        f"removes a project's persona{where}; change your own instead{yours}",
        code="project_layer_retired",
    )


def _bundled_refusal(name: str, verb: Literal["edited", "removed"]) -> PersonaError:
    if verb == "removed":
        rule = (
            f"'{name}' is a bundled persona — it ships with rlx and cannot be removed; a "
            "persona of yours with the same name shadows it instead"
        )
    else:
        rule = (
            f"'{name}' is a bundled persona and cannot be edited in place — copy it into "
            "your personas first"
            + prog.shell_advice(
                f": `{prog.word()} persona export {name} --to DIR`, then "
                f"`{prog.word()} persona import DIR/{name} --user` (or `persona new NAME`)"
            )
        )
    return PersonaError(rule, code="bundled_read_only")


def _refuse_a_linked_skill_md(directory: Path, action: Literal["import", "export"]) -> None:
    """Refuse a skill directory whose SKILL.md is a symbolic link: the one link a copy
    cannot leave out, since there is no persona without it, and following it would read
    a file outside the skill. Both callers run this first: import before a byte of the
    source is read, export before the destination's parent is made."""
    if (directory / core.SKILL_FILE).is_symlink():
        raise PersonaError(
            f"'{core.SKILL_FILE}' is a symbolic link — {action} never follows a link, and "
            f"there is no persona without its {core.SKILL_FILE}; replace it with a real file",
            path=directory,
            code="symlink_refused",
        )


def _copy_without_links(
    origin: Path, staged: Path, *, leave_out: tuple[str, ...] = ()
) -> list[str]:
    """Copy the tree at ``origin`` into ``staged`` without its symbolic links, and return
    the links left out, relative to ``origin``.

    ``shutil.copytree`` follows a link and writes what it points at as a regular
    file, so a cloned repository's ``.claude/skills/helper/env.txt ->
    /proc/self/environ`` or ``refs -> ../../../../.ssh`` reached
    ``<repo>/.aisquare/personas``, the layer that is committed, and an export wrote it
    out again (review of #240, finding 15). The owner's ruling is to skip and say so: a
    link, to a file or a directory, at any depth and wherever it points, is never
    followed, its target never copied and the link itself not recreated. A Windows junction
    is such a link (``paths.is_link_or_junction``): ``is_symlink`` says it is none, and
    ``copytree`` goes into one on purpose, so the copy took in a folder that was not the
    persona's (JF2). Everything else is copied as before; ``leave_out`` names what the top
    level also leaves behind.

    Each caller refuses a copy into itself and counts the copy first; this is the belt under
    both (SL-1): a ``staged`` inside ``origin`` is refused here too, and the copy stops at the
    first file or byte past its :class:`_Budget`, should the tree grow after it was counted.
    """
    _refuse_a_copy_into_itself(origin, staged.parent)
    skipped: list[str] = []
    budget = _Budget(origin)

    def ignore(folder: str, names: list[str]) -> list[str]:
        here = Path(folder)
        links = [name for name in names if _a_link(here / name)]
        skipped.extend((here / name).relative_to(origin).as_posix() for name in links)
        left = [*links, *leave_out] if here == origin else links
        budget.take(entries=sum(1 for name in names if name not in left))
        return left

    def copy(source: str, target: str, *, follow_symlinks: bool = True) -> object:
        budget.take(size=os.lstat(source).st_size)
        return shutil.copy2(source, target, follow_symlinks=follow_symlinks)

    shutil.copytree(origin, staged, dirs_exist_ok=True, ignore=ignore, copy_function=copy)
    return sorted(skipped)


@dataclass
class _Budget:
    """What one copy of ``origin`` has made so far, refused past :data:`COPY_MAX_FILES` files and
    folders or :data:`COPY_MAX_BYTES` bytes, saying which (SL-1)."""

    origin: Path
    entries: int = 0
    size: int = 0

    def take(self, *, entries: int = 0, size: int = 0) -> None:
        self.entries += entries
        self.size += size
        if self.entries > COPY_MAX_FILES:
            raise PersonaError(
                f"it holds more than {COPY_MAX_FILES:,} files and folders, the most a "
                f"persona's copy takes: a skill is its {core.SKILL_FILE} and a few files beside "
                "it",
                path=self.origin,
                code="source_too_large",
            )
        if self.size > COPY_MAX_BYTES:
            raise PersonaError(
                f"its files come to more than {COPY_MAX_BYTES // (1024 * 1024)} MB, the most a "
                f"persona's copy takes: a skill is its {core.SKILL_FILE} and a few files beside "
                "it",
                path=self.origin,
                code="source_too_large",
            )

    @classmethod
    def of(cls, origin: Path, *, leave_out: tuple[str, ...] = ()) -> None:
        """Count what a copy of ``origin`` would make, as :func:`_copy_without_links` copies (no
        link followed or counted, ``leave_out`` left out at the top), and refuse one past either
        cap before anything is written. The count stops at the first entry past it."""
        budget = cls(origin)
        pending = [origin]
        while pending:
            folder = pending.pop()
            skip = leave_out if folder == origin else ()
            try:
                with os.scandir(folder) as listing:
                    entries = [
                        e
                        for e in listing
                        if not paths.lists_a_link_or_junction(e) and e.name not in skip
                    ]
            except OSError:
                continue  # the copy itself says what it cannot read
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                    budget.take(entries=1)
                    continue
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                budget.take(entries=1, size=size)


def _within(inner: Path, outer: Path) -> bool:
    """Whether ``inner`` is ``outer`` or lies inside it, each as it resolves, links followed.
    Each folder up from ``inner`` is compared by path and by identity (its device and inode),
    so another spelling of ``outer`` is ``outer`` too: another case on macOS's and Windows' disks,
    or a bind mount. A folder not made yet is judged by the folders above it."""
    try:
        target = outer.resolve()
        mark = os.stat(target)
        here = inner.resolve()
    except (OSError, RuntimeError):
        return False
    for folder in (here, *here.parents):
        if folder == target:
            return True
        try:
            info = os.stat(folder)
        except OSError:
            continue
        if info.st_ino and (info.st_dev, info.st_ino) == (mark.st_dev, mark.st_ino):
            return True
    return False


def _refuse_a_home(origin: Path) -> None:
    """Refuse a source folder that is, or holds, a home (SL-1): the person's (``HOME``, and the
    account's own where ``HOME`` names another folder), or rlx's (the one in use, and every
    one the environment or either home names, ``paths.own_homes``). A home is no skill, and an
    import of one copies rlx's home, where the copy is written, into itself: one such import
    nested a home five levels deep, 1.19 million files, before the disk was full."""
    people: list[Path] = []
    with contextlib.suppress(RuntimeError):  # no HOME and no entry in the user database
        people.append(Path.home())
    account = paths.account_home()
    if account is not None:
        people.append(account)
    homes = [paths.aisquare_home(), *paths.own_homes()]
    if account is not None:
        homes.extend(paths.default_homes(user_home=account))
    for whose, found in [("your home folder", home) for home in people] + [
        ("rlx's home", home) for home in homes
    ]:
        if _within(found, origin):
            what = (
                f"this is {whose}"
                if _within(origin, found)
                else f"this folder holds {whose} ({found})"
            )
            raise PersonaError(
                f"{what}, not a skill: an import copies the whole folder. Import the skill's own "
                f"folder, the one holding its {core.SKILL_FILE}",
                path=origin,
                code="source_is_a_home",
            )


def _refuse_a_copy_into_itself(origin: Path, folder: Path) -> None:
    """Refuse a copy of ``origin`` written into ``folder``, where the staging folder is made and
    renamed into place, when ``folder`` is ``origin`` or lies inside it (SL-1): ``copytree``
    then walks into its own output, and copies the copy again and again until the disk is
    full."""
    if _within(folder, origin):
        try:
            real = folder.resolve()
        except (OSError, RuntimeError):
            real = folder
        where = f"{folder}" if real == folder else f"{folder}, which is {real},"
        raise PersonaError(
            f"the copy would be written inside the folder it copies ({where} is inside it), and "
            "would copy itself again and again",
            path=origin,
            code="copy_into_itself",
        )


def _refuse_replacing_its_source(origin: Path, dest: Path) -> None:
    """Refuse a copy of ``origin`` that would replace ``dest`` when ``origin`` lies inside it:
    the replacement would delete the source it was made from. The same folder is no such case
    (a persona imported or exported onto itself, under ``--force``)."""
    if _occupied(dest) and _within(origin, dest) and not _within(dest, origin):
        raise PersonaError(
            f"it lies inside {dest}, which this would replace: copy it out of there first",
            path=origin,
            code="copy_into_itself",
        )


def _write_provenance(
    directory: Path,
    *,
    source: str,
    skill_bytes: bytes,
    engine: Literal["copy", "manager", "api"] = "copy",
    model: str | None = None,
    condensed: bool = False,
) -> None:
    provenance = Provenance(
        source=source,
        source_sha256=hashlib.sha256(skill_bytes).hexdigest(),
        engine=engine,
        model=model,
        imported_at=datetime.now(UTC),
        condensed=condensed,
    )
    (directory / core.PROVENANCE_FILE).write_text(
        provenance.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def _a_link(path: Path | str) -> bool:
    """Whether ``path`` is a symbolic link or a Windows junction, by its own ``lstat``
    (``paths.is_link_or_junction``, JF2); ``False`` where it cannot be looked at, as
    ``is_symlink`` says."""
    try:
        return paths.is_link_or_junction(os.lstat(path))
    except (OSError, ValueError):
        return False


def _occupied(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _publish(dest: Path, fill: Callable[[Path], object]) -> bool:
    """Build ``dest`` in a staging directory beside it, then rename it into place,
    replacing what was there. Returns whether something was replaced.

    A replacement that fails at its last rename puts the old one back: left in its hidden
    ``.<name>.old-*`` directory, the persona was gone from every catalogue (review of
    #201, R1-F4).

    A failure removes the staging directory deepest first (:func:`_clear_away`); what it could
    not remove is named in the error (SL-1). ``rmtree(..., ignore_errors=True)`` said nothing,
    and left a failed copy of a home behind, 91 GB."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    staged = _staging_dir(dest.parent, f".{dest.name}.new-")
    try:
        fill(staged)
        replaced = _occupied(dest)
        if replaced:
            retired = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}.old-"))
            retired.rmdir()
            dest.rename(retired)
            try:
                staged.rename(dest)
            except BaseException:
                retired.rename(dest)
                raise
            _discard(retired)
        else:
            staged.rename(dest)
    except BaseException as exc:
        left = _clear_away(staged)
        if left and isinstance(exc, Exception):
            raise _left_behind(exc, staged, left) from exc
        raise
    return replaced


def _left_behind(exc: Exception, staged: Path, left: list[Path]) -> PersonaError:
    """``exc``, the failure, saying too what of its staging directory is still there: a
    refusal keeps its code; any other failure is ``staging_left``."""
    more = " and more" if len(left) > _LEFT_NAMED else ""
    said = f"{', '.join(str(path) for path in left[:_LEFT_NAMED])}{more}"
    tail = f"; and the copy it began could not all be removed from {staged}: still there: {said}"
    if isinstance(exc, PersonaError):
        return PersonaError(exc.rule + tail, path=exc.path, line=exc.line, code=exc.code)
    return PersonaError(_reason(exc) + tail, code="staging_left")


def _reason(exc: Exception) -> str:
    """``exc`` in one line: a copy's error list (``shutil.Error``, one entry per file it could
    not copy, a million of them in a copy of a home) by its count and its first entry."""
    if isinstance(exc, shutil.Error):
        errors = exc.args[0] if exc.args and isinstance(exc.args[0], list) else []
        if errors and isinstance(errors[0], tuple) and len(errors[0]) == 3:
            first = f"{errors[0][0]}: {errors[0][2]}"
            files = "1 file" if len(errors) == 1 else f"{len(errors):,} files"
            return f"{files} could not be copied (the first: {first})"
    if isinstance(exc, OSError):
        where = f"{exc.filename}: " if exc.filename else ""
        return f"{where}{exc.strerror or exc}"
    return str(exc) or type(exc).__name__


_BY_DESCRIPTOR = hasattr(os, "fwalk") and {os.unlink, os.rmdir} <= os.supports_dir_fd
"""Whether a folder's entries can be removed by their names in it, through its descriptor (not
on Windows)."""


def _clear_away(top: Path) -> list[Path]:
    """Remove the staging directory ``top`` and all it holds, deepest first, and return what is
    still there: up to one more than :data:`_LEFT_NAMED` paths in it (the last says there are
    more), or ``top`` alone; ``[]`` when it is gone.

    Each folder is made writable before its entries go: a copy keeps its source's modes, and a
    read-only folder (a home's module caches are) stopped ``rmtree``. Where the system can, an
    entry goes by its name in its folder, through the folder's descriptor, so no path is spelled
    whole and a copy nested past the system's path limit still goes; on Windows each path is
    spelled with the ``\\\\?\\`` prefix, which lifts its 260-character limit. A link or a
    Windows junction in it is removed, or named as left, itself: never gone into (JF2)."""
    if not _occupied(top):
        return []
    if sys.platform != "win32" and _BY_DESCRIPTOR:
        for _folder, folders, files, fd in os.fwalk(top, topdown=False, follow_symlinks=False):
            with contextlib.suppress(OSError):
                os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | stat.S_IRWXU)
            for name in files:
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=fd)
            for name in folders:
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=fd)
    else:
        _clear_by_path(_long_spelling(top))
    with contextlib.suppress(OSError):
        if _a_link(top):
            os.unlink(top)  # put in its place meanwhile: the link itself, as one in it
        else:
            os.rmdir(top)
    if not _occupied(top):
        return []
    found: list[Path] = []
    for folder, inside, files in os.walk(top):
        links = [name for name in inside if _a_link(os.path.join(folder, name))]
        inside[:] = [name for name in inside if name not in links]  # named, never gone into
        found.extend(Path(folder) / name for name in (*links, *files))
        if len(found) > _LEFT_NAMED:
            break
    return found[: _LEFT_NAMED + 1] or [top]


def _clear_by_path(top: str) -> None:
    """:func:`_clear_away` where no descriptor names an entry (Windows): each file made writable
    (a read-only one cannot be deleted there), then removed, and each folder after all it
    holds, by its whole path. A link or a Windows junction met is removed itself, never made
    writable nor gone into (JF2).

    A path says nothing of what it names a moment later, so before each entry goes the folder
    it is in is asked whether it is still the one whose names were read (:class:`_GoneInto`).
    A folder swapped for a junction while the walk was in it had the files where the junction
    leads deleted as the copy's (JF3); the junction is removed itself now, from the folder it
    is in."""
    start = _gone_into(top)
    way = [start] if start is not None else []
    while way:
        here = way[-1]
        if not here.names or not here.still():
            way.pop()
            if way and way[-1].still():
                _remove_alone(here.path)
            continue
        path = os.path.join(here.path, here.names.pop())
        inside = _gone_into(path)
        if not here.still():
            continue  # what was read may be another folder's: none of it is this copy's
        if inside is not None:
            way.append(inside)
        else:
            _remove_alone(path)


@dataclass
class _GoneInto:
    """A folder :func:`_clear_by_path` is removing the entries of."""

    path: str
    own: os.stat_result
    """Its own ``lstat`` from before its names were read: which folder they are the names of."""
    names: list[str]

    def still(self) -> bool:
        """Whether its path names that folder yet, and no link: neither it nor a folder above it
        was swapped for another."""
        try:
            now = os.lstat(self.path)
        except OSError:
            return False
        return paths.is_folder_of_its_own(now) and os.path.samestat(now, self.own)


def _gone_into(path: str) -> _GoneInto | None:
    """The folder at ``path``, made writable and its names read; ``None`` for anything else, a
    link or a junction, a folder that cannot be read, and one swapped as its names were."""
    try:
        own = os.lstat(path)
        if not paths.is_folder_of_its_own(own):
            return None
        _make_writable(path)
        found = _GoneInto(path, own, os.listdir(path))
    except OSError:
        return None
    return found if found.still() else None


def _remove_alone(path: str) -> None:
    """Remove the one entry at ``path``: a link or a junction itself, never where it leads, a
    file, or a folder with nothing in it."""
    with contextlib.suppress(OSError):
        info = os.lstat(path)
        if paths.is_folder_of_its_own(info):
            os.rmdir(path)
            return
        if not paths.is_link_or_junction(info):
            _make_writable(path)
        os.unlink(path)


def _make_writable(path: str) -> None:
    with contextlib.suppress(OSError):
        info = os.lstat(path)
        mode = stat.S_IMODE(info.st_mode)
        wanted = mode | (stat.S_IRWXU if stat.S_ISDIR(info.st_mode) else stat.S_IWUSR)
        if wanted != mode:
            os.chmod(path, wanted)


def _long_spelling(path: Path) -> str:
    """``path`` whole, and on Windows with the ``\\\\?\\`` prefix (``\\\\?\\UNC\\`` for a share)."""
    text = str(_spelled(path))  # absolute, ``..`` taken by its words: the prefix takes none
    if sys.platform != "win32" or text.startswith(paths._LONG_PREFIX):
        return text
    if text.startswith("\\\\"):
        return paths._LONG_UNC_PREFIX + text[2:]
    return paths._LONG_PREFIX + text


def _staging_dir(parent: Path, prefix: str) -> Path:
    """A new, empty directory in ``parent``, made as any directory the user makes: its mode
    is the umask's (review of #267, item (e); the owner's decision D6). ``mkdtemp`` made it
    0700, and the rename published the persona so: other accounts and tools that read the
    user's files could not read a persona the user had shared."""
    while True:
        staged = parent / f"{prefix}{os.urandom(6).hex()}"
        try:
            staged.mkdir()
        except FileExistsError:
            continue
        return staged


def _replace_file(path: Path, data: bytes) -> None:
    """Replace ``path`` in one rename. A new file takes the umask's mode, as any the user
    creates (``mkstemp`` made it 0600); an existing one keeps its own (item (e), D6)."""
    write_replacing(path, data)


def _discard(path: Path) -> None:
    """Remove the persona ``path`` a publish replaced: a link, or a Windows junction, as a
    link (``unlink`` removes a junction itself, never what it leads to). ``rmtree`` refuses a
    junction given it, so a replaced junction failed the publish after its rename (JF2)."""
    if _a_link(path) or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)


# --- the one-time move of project personas to the user layer -------------------------

MIGRATION_KEY = "personas_project_layer_migrated"
"""``state.json``: when the project personas were copied to the user layer, and what came of
each. Its presence is what makes :func:`migrate_once` run once."""

MigrationOutcome = Literal["copied", "kept_yours", "already_there", "name_taken", "skipped"]


class MigratedPersona(BaseModel):
    """One project persona directory, and what the move did with it. The directory itself is
    always left where it was."""

    name: str
    source: Path
    """The project persona's directory, left in place."""
    outcome: MigrationOutcome
    detail: str | None = None

    def sentence(self) -> str:
        where = f"{self.source} is left in place"
        if self.outcome == "copied":
            return f"copied {self.name} to your personas ({where})"
        if self.outcome == "kept_yours":
            return f"kept your own {self.name}; the project's differs and was not copied ({where})"
        if self.outcome == "already_there":
            return f"{self.name} is already in your personas, the same ({where})"
        return f"not copied {self.name}: {self.detail} ({where})"  # name_taken, skipped


class MigrationReport(BaseModel):
    """What :func:`migrate_project_personas` did. ``ran`` is ``False`` when it had already run
    (:func:`migrate_once`) and nothing was looked at."""

    ran: bool = True
    personas: list[MigratedPersona] = []

    @property
    def copied(self) -> list[MigratedPersona]:
        return [item for item in self.personas if item.outcome == "copied"]

    @property
    def kept_yours(self) -> list[MigratedPersona]:
        return [item for item in self.personas if item.outcome == "kept_yours"]

    def headline(self) -> str | None:
        """The counts in a few words, for the line the Personas page folds the detail behind
        (:meth:`summary`); ``None`` when there was nothing to say."""
        if self.summary() is None:
            return None
        copied = len(self.copied)
        kept = len(self.kept_yours)
        missed = sum(1 for item in self.personas if item.outcome in ("name_taken", "skipped"))
        parts = [
            *([f"{copied} copied"] if copied else []),
            *([f"{kept} kept"] if kept else []),
            *([f"{missed} skipped"] if missed else []),
        ]
        # Short enough for the fold's title at 80 columns, where 43 columns of it are drawn
        # (the tester of #21, rounds 3 and 4): 40 with a two-digit count of each, 43 with
        # three. Which were kept, and why, is the detail behind it.
        return "Projects: " + ", ".join(parts)

    def summary(self) -> str | None:
        """What it did, each persona's line after the copied ones' names, for a person; or
        ``None`` when there was nothing to say."""
        if not self.ran or not self.personas:
            return None
        said = [item for item in self.personas if item.outcome != "already_there"]
        if not said:
            return None
        parts = []
        if self.copied:
            names = ", ".join(item.name for item in self.copied)
            parts.append(f"Copied your project personas to your personas: {names}.")
        for item in said:
            if item.outcome != "copied":
                sentence = item.sentence()
                parts.append(sentence[:1].upper() + sentence[1:] + ".")
        parts.append("The project files are left where they were.")
        return "\n".join(parts)


def migrate_project_personas(roots: list[Path] | None = None) -> MigrationReport:
    """Copy the personas of every project's own layer (``<root>/.aisquare/personas``) into
    the user layer, where 0.10.1 on keeps them. ``roots`` defaults to every project added to
    rlx (``services.project.list_projects``).

    Nothing is deleted: a project's persona directories stay where they are. A persona of
    the same name already in the user layer is **kept**: an identical one is
    ``already_there``, a different one ``kept_yours``, and the report says which. When two
    projects hold the same name, the first one listed is copied and the other is
    ``name_taken``. A directory with no SKILL.md, a SKILL.md that is a symbolic link, or a
    name a persona cannot have is ``skipped`` and says why. Symbolic links inside a persona
    are never followed or copied (:func:`_copy_without_links`)."""
    if roots is None:
        from aisquare.services import project as project_service

        roots = [project.root for project in project_service.list_projects()]
    user = dict(core.layer_dirs(None))["user"]
    copied_from: dict[str, Path] = {}
    report = MigrationReport()
    seen: set[Path] = set()
    for root in roots:
        marker = root / ".aisquare"
        layer = marker / "personas"
        linked = next((path for path in (marker, layer) if path.is_symlink()), None)
        if linked is not None:
            # A cloned repository can commit `.aisquare -> ~/.ssh`: nothing under a link is
            # read, let alone copied (the review of #561, as #240 finding 15 for import).
            report.personas.append(
                MigratedPersona(
                    name=linked.name,
                    source=linked,
                    outcome="skipped",
                    detail="it is a symbolic link, never followed",
                )
            )
            continue
        try:
            if layer.resolve() == user.resolve() or layer.resolve() in seen:
                continue
            seen.add(layer.resolve())
        except OSError:
            continue
        for directory in core._candidates(layer):
            report.personas.append(_migrate_one(directory, layer, user, copied_from))
    return report


def _migrate_one(
    directory: Path, layer: Path, user: Path, copied_from: dict[str, Path]
) -> MigratedPersona:
    name = directory.name

    def outcome(kind: MigrationOutcome, detail: str | None = None) -> MigratedPersona:
        return MigratedPersona(name=name, source=directory, outcome=kind, detail=detail)

    # ``core._candidates`` keeps what ``is_dir()`` says is a directory, which follows a link:
    # a persona directory that is one is skipped whole, and one that resolves outside its
    # project's layer is too (the review of #561).
    if directory.is_symlink():
        return outcome("skipped", "it is a symbolic link, never followed")
    try:
        inside = directory.resolve().parent == layer.resolve()
    except OSError:
        inside = False
    if not inside:
        return outcome("skipped", "it is not inside the project's personas")
    if not _is_skill_name(name):
        return outcome("skipped", "its name is not one a persona can have")
    skill = directory / core.SKILL_FILE
    if skill.is_symlink():
        return outcome("skipped", f"its {core.SKILL_FILE} is a symbolic link")
    if not skill.is_file():
        return outcome("skipped", f"it has no {core.SKILL_FILE}")
    dest = user / name
    if name in copied_from:
        return outcome("name_taken", f"the one from {copied_from[name]} was copied first")
    if _occupied(dest):
        try:
            same = (dest / core.SKILL_FILE).read_bytes() == skill.read_bytes()
        except OSError:
            same = False
        return outcome("already_there" if same else "kept_yours")
    try:
        _publish(dest, lambda staged: _copy_without_links(directory, staged))
    except PersonaError as exc:  # past a copy's caps, or into itself (SL-1)
        return outcome("skipped", f"it could not be copied ({exc.rule})")
    except OSError as exc:
        return outcome("skipped", f"it could not be copied ({exc.strerror or exc})")
    copied_from[name] = directory
    return outcome("copied")


def migrate_once(roots: list[Path] | None = None) -> MigrationReport:
    """:func:`migrate_project_personas`, the first time it is asked on this machine; a report
    with ``ran=False`` every time after. What it did is kept in ``state.json``
    (:data:`MIGRATION_KEY`), so it does not run again: a persona it could not copy is reported
    ``skipped`` with its reason, and left where it is. Never raises; only a failure to read
    the projects or to record the result (nothing recorded) lets it run again next time."""
    from aisquare.core import state_file

    try:
        if state_file.read_state().get(MIGRATION_KEY) is not None:
            return MigrationReport(ran=False)
        report = migrate_project_personas(roots)
        state_file.update_state(
            MIGRATION_KEY,
            {
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
                "personas": [item.model_dump(mode="json") for item in report.personas],
            },
        )
        return report
    except Exception:
        return MigrationReport(ran=False)
