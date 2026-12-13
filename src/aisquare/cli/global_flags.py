"""The six global output flags, accepted anywhere on the command line.

The root callback (``aisquare.cli.app.main_callback``) defines the canonical
``--json``, ``--verbose/-v``, ``--quiet/-q``, ``--no-color``, ``--profile`` and
``--schema-version`` and *replaces* the runtime state from them. This module makes
their placement irrelevant (issue #24): the root group is a ``TyperGroup`` subclass
that walks the finished click tree once and injects the same six flags into every
group and leaf command that does not already define them. Because the injection
happens while the tree is built, every entry path behaves identically —
``app()`` via ``main``, ``CliRunner.invoke(app)`` in tests and
``typer.main.get_command(app)``.

Injected flags never reach command functions (``expose_value=False``); their
callbacks *merge* into the state the root callback installed, exactly like the
root callback they only touch :mod:`aisquare.core.state`. Booleans OR across
positions (duplicates are idempotent); ``--profile``'s last occurrence wins
(the leaf parses after the root, so leaf overrides root). ``--version`` stays
root-only deliberately.

``--schema-version`` (#7, :mod:`aisquare.cli.envelope`) is checked once the command it
goes with is parsed, wherever it was placed: the walk that injects the flags also wraps
each leaf command's callback (:func:`require_versioned_form`), so it takes ``--json``, a
version this rlx prints, and a command with a v1 form, before the command runs. Every
usage error below is then one v1 envelope (exit 2); a leading ``--schema-version`` is read
from the raw argv for the two root-level failures, as ``--json`` is (:func:`_leading`).

The root group is also where usage errors from the whole dispatch tree
surface (issue #21): an unknown subcommand gains a did-you-mean over the
failing group's real verbs, and when ``--json`` was already parsed (the same
``get_state()`` every error path reads) the usage error is emitted as ONE
JSON object on stdout with exit code 2. A ``--json`` placed after the typo
is never parsed by click, so it deliberately falls back to the human path —
lead with ``--json`` for a guaranteed machine-readable error.

Two root-level failures happen before ``get_state()`` has anything to read,
though (issue #5): click's ``resolve_command`` rejects an unknown top-level
subcommand (``aisquare --json nosuchcmd``), and an unrecognised root option
(``aisquare --json --badopt``) dies inside ``parse_args`` — both before
``main_callback`` (``cli/app.py``) ever runs ``set_state``. For those two
spots only, :func:`_json_led` reads the raw argv directly (everywhere else
stays on ``get_state()``) so a leading ``--json`` still wins.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import re
import sqlite3
from difflib import get_close_matches
from typing import Annotated, Any

import typer
from typer.core import TyperGroup, TyperOption

from aisquare.cli import envelope
from aisquare.cli.common import USAGE_ERROR, expected_home_creation_errors, fail
from aisquare.cli.native_args import PassthroughCommand
from aisquare.core.names import undecodable_argument
from aisquare.core.state import get_state
from aisquare.core.store import (
    StoreUnopenable,
    damaged_data_message,
    damaged_store_message,
    damaged_store_recovery,
    is_corrupt_error,
    store_recovery,
)
from aisquare.core.stubs import EXIT_NOT_IMPLEMENTED

DISPATCHED_WORDS = "aisquare.dispatched_words"
"""``ctx.meta`` key under which the root group leaves the words after its own options."""

INJECTED_MARK = "aisquare_injected_global_flag"
"""Attribute stamped on injected params so tests can tell them from locals."""

SHARED_FLAG_DECLARATIONS: tuple[str, ...] = (
    "--json",
    "--verbose",
    "-v",
    "--quiet",
    "-q",
    "--no-color",
    "--profile",
    "--schema-version",
)
"""Every declaration the six shared flags claim on each command."""

VERB_SYNONYMS: dict[str, tuple[str, ...]] = {
    "del": ("drop", "remove", "delete"),
    "get": ("show", "list"),
    "ls": ("list",),
    "rm": ("drop", "remove", "delete"),
}
"""Classic verb synonyms edit-similarity cannot reach (zero shared letters):
``task get`` must still point at ``show``. Only verbs the failing group
really has are ever suggested."""

_NO_SUCH_COMMAND = re.compile(r"No such command '([^']+)'")

_JSON_HELP = (
    "Emit machine-readable JSON on stdout. Put --json before the subcommand "
    "to also get usage errors (unknown command/option) as JSON."
)

SCHEMA_VERSION_HELP = (
    "With --json: print schema version N's envelope, {schema_version, ok, data | error}, "
    "one document whatever happens (N: 1), and exit 0 when ok (doctor too, its failing "
    "checks in data). accounts list, board, doctor, fleet ls and upgrade --check have one; "
    "any other command exits 70."
)
"""``--schema-version``'s help, the root callback's and every command's."""


def _merge_flag(field: str) -> Any:
    """A click-style callback that ORs a boolean flag into the runtime state."""

    def merge(ctx: Any, param: Any, value: Any) -> Any:
        if value:
            setattr(get_state(), field, True)
        return value

    return merge


def _merge_profile(ctx: Any, param: Any, value: Any) -> Any:
    """Adopt ``--profile`` wherever it appears; the last occurrence parses last."""
    if value is not None:
        get_state().profile = value
    return value


def _merge_schema_version(ctx: Any, param: Any, value: Any) -> Any:
    """Adopt ``--schema-version`` wherever it appears, as given: it is checked once the
    command is parsed (:func:`require_versioned_form`), when ``--json`` is known too."""
    if value is not None:
        get_state().schema_version = value
    return value


_SHARED = typer.Typer(add_completion=False)
"""The six shared flags, declared as any command declares its options, for typer to build.

Built by hand as ``TyperOption(...)`` they broke on typer 0.29.0, whose constructor added a
required ``type_descriptor`` that only typer's own builder makes (every command of a fresh
0.9.2 install failed, ``--version`` included). ``typer.main.get_command`` builds them the
same way on 0.28 and 0.29."""


@_SHARED.command()
def _shared_flags(
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            expose_value=False,
            callback=_merge_flag("verbose"),
            show_default=False,
            help="Enable verbose output.",
        ),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option(
            "--quiet",
            "-q",
            expose_value=False,
            callback=_merge_flag("quiet"),
            show_default=False,
            help="Suppress non-essential output.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            expose_value=False,
            callback=_merge_flag("json_output"),
            show_default=False,
            help=_JSON_HELP,
        ),
    ] = False,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile",
            metavar="NAME",
            expose_value=False,
            callback=_merge_profile,
            show_default=False,
            help="Configuration profile to use.",
        ),
    ] = None,
    no_color: Annotated[
        bool,
        typer.Option(
            "--no-color",
            expose_value=False,
            callback=_merge_flag("no_color"),
            show_default=False,
            help="Disable coloured output.",
        ),
    ] = False,
    schema_version: Annotated[
        str | None,
        typer.Option(
            "--schema-version",
            metavar="N",
            expose_value=False,
            callback=_merge_schema_version,
            show_default=False,
            help=SCHEMA_VERSION_HELP,
        ),
    ] = None,
) -> None:
    """Never runs: only its options are taken (:func:`_shared_options`)."""


def _shared_options() -> list[TyperOption]:
    """Fresh per-command instances of the six shared flags.

    Fresh instances (never shared across commands) so no click state leaks
    between nodes; help texts mirror the root callback's so ``-h`` reads the
    same everywhere.
    """
    options = [copy.copy(option) for option in _shared_templates()]
    for option in options:
        setattr(option, INJECTED_MARK, True)
    return options


@functools.cache
def _shared_templates() -> tuple[TyperOption, ...]:
    """The six as typer built them, once: building them is most of the tree's build time
    (0.7 ms, against ~300 commands), and a shallow copy of each is a fresh instance."""
    params = typer.main.get_command(_SHARED).params
    return tuple(param for param in params if isinstance(param, TyperOption))


def _declared(command: Any) -> set[str]:
    """Every option declaration the command already claims."""
    declared: set[str] = set()
    for param in getattr(command, "params", []):
        declared |= set(getattr(param, "opts", ()))
        declared |= set(getattr(param, "secondary_opts", ()))
    return declared


def forwards_arguments(command: Any) -> bool:
    """Whether ``command`` hands the words after it to the program it runs (``launch``,
    ``accounts run``, ``exec``): it takes unknown options and extra arguments both.

    ``ignore_unknown_options`` alone is not that. The ``accounts`` commands that take a slot
    (``cli.accounts.SLOT_ARGS``) set it so that a negative slot (``-2``) reads as one, and a
    ``--json`` after them is aisquare's own, as in 0.9.2: read as their slot, ``accounts
    usage --json`` said "no Claude account is called '--json'" and exited 1."""
    settings = getattr(command, "context_settings", None) or {}
    return bool(settings.get("ignore_unknown_options") and settings.get("allow_extra_args"))


def _inject(command: Any) -> None:
    if forwards_arguments(command):
        # An arg-forwarding command (`launch`): everything after it belongs to
        # the program it execs. Injecting parseable flags would make click
        # consume --verbose/--json/-q (and --profile plus its value) OUT of
        # the forwarded argv. Put the flags before the subcommand instead —
        # the root callback's canonical five still apply there.
        return
    declared = _declared(command)
    for option in _shared_options():
        # A node's own definition wins — the root callback's five stay the
        # canonical ones there, and a (test-guarded) local collision is never
        # silently shadowed.
        if declared & set(option.opts):
            continue
        command.params.append(option)


def _inject_tree(command: Any) -> None:
    _inject(command)
    subcommands = getattr(command, "commands", None)
    if subcommands is None:
        _check_before_it_runs(command)
    for sub in (subcommands or {}).values():
        _inject_tree(sub)


CHECKED_MARK = "aisquare_checked_schema_version"
"""Attribute of a leaf command once :func:`_check_before_it_runs` wrapped its ``invoke``."""


def _check_before_it_runs(command: Any) -> None:
    """Wraps a leaf command's ``invoke`` so that :func:`require_versioned_form` runs once its
    params are parsed, before its callback: every flag is known by then, wherever it was
    placed. A forwarding command's too (``launch``), which takes no injected flag but a root
    one. ``invoke`` is handed its context, which typer 0.29's own click and the click of the
    releases before it both pass; neither shares the other's current-context stack."""
    if getattr(command, CHECKED_MARK, False):
        return
    invoke = command.invoke

    def checked(ctx: Any) -> Any:
        require_versioned_form(ctx)
        return invoke(ctx)

    command.invoke = checked
    setattr(command, CHECKED_MARK, True)


class UnsupportedSchemaVersion(USAGE_ERROR):  # type: ignore[misc, valid-type]
    """A ``--schema-version`` this rlx doesn't print: a usage error (exit 2), whose envelope
    names its code and the versions there are (:data:`envelope.UNSUPPORTED`)."""

    envelope_code = envelope.UNSUPPORTED

    def __init__(self, given: str, ctx: Any = None) -> None:
        supported = ", ".join(str(version) for version in envelope.SUPPORTED)
        super().__init__(
            f"{envelope.FLAG} {given} is not a schema version this rlx prints: it prints "
            f"{supported}",
            ctx,
        )
        self.envelope_detail = {"given": given, "supported": list(envelope.SUPPORTED)}


def require_versioned_form(ctx: Any) -> None:
    """``--schema-version``'s rules, for the command ``ctx`` is about to run (#7):

    - without ``--json`` it is a usage error, as it versions ``--json``'s document;
    - a version this rlx doesn't print is :class:`UnsupportedSchemaVersion`;
    - a command with no v1 form is refused before it runs, ``no_versioned_form``, as one
      envelope with exit 70 (not implemented yet), but for one that refuses ``--json``
      itself (``envelope.refuses_json``).
    """
    state = get_state()
    if state.schema_version is None:
        return
    if not state.json_output:
        raise USAGE_ERROR(
            f"{envelope.FLAG} goes with --json: it versions --json's document "
            f"(`--json {envelope.FLAG} {envelope.SCHEMA_VERSION}`)",
            ctx,
        )
    if state.schema_version not in {str(version) for version in envelope.SUPPORTED}:
        raise UnsupportedSchemaVersion(state.schema_version, ctx)
    callback = getattr(ctx.command, "callback", None)
    params = dict(getattr(ctx, "params", None) or {})
    if envelope.has_versioned_form(callback, params) or envelope.refuses_json_itself(callback):
        return
    words = str(getattr(ctx, "command_path", "") or "").split()[1:]
    command = " ".join(words) or "this command"
    fail(
        f"`{command}` has no {envelope.FLAG} {envelope.SCHEMA_VERSION} form yet; "
        f"these do: {', '.join(envelope.VERSIONED)}",
        error=envelope.NO_VERSIONED_FORM,
        hint=f"leave out {envelope.FLAG} for its bare --json",
        detail={"command": command, "versioned": list(envelope.VERSIONED)},
        exit_code=EXIT_NOT_IMPLEMENTED,
    )


def _suggestions(given: str, verbs: list[str]) -> list[str]:
    """Nearest real verbs for a typo: synonym hits first, then edit-similar."""
    near = [verb for verb in VERB_SYNONYMS.get(given, ()) if verb in verbs]
    for match in get_close_matches(given, verbs, n=3):
        if match not in near:
            near.append(match)
    return near


def _value_taking_root_options(command: Any) -> set[str]:
    """Declarations among the root's own options that consume a following
    token (``--profile NAME``), as opposed to a bare flag like ``--json``.

    Derived from the live params instead of a hardcoded name so a future
    value-taking root option is picked up automatically.
    """
    opts: set[str] = set()
    for param in getattr(command, "params", []):
        if getattr(param, "is_flag", False) or getattr(param, "count", False):
            continue
        opts |= set(getattr(param, "opts", ()))
    return opts


def passes_through(command: Any) -> bool:
    """Whether ``command`` hands what follows its ``--`` to another program as given
    (``cli.native_args.PassthroughCommand``), which then asks its own parameters itself."""
    return isinstance(command, PassthroughCommand)


def _named_command(root: Any, words: list[str]) -> Any:
    """The command ``words`` name below ``root``, walked by name past each group's options
    (and the value of one that takes a value); ``None`` when they name no command."""
    group, skip = root, False
    for word in words:
        if skip:
            skip = False
        elif word.startswith("-"):
            skip = "=" not in word and word in _value_taking_root_options(group)
        else:
            group = getattr(group, "commands", {}).get(word)
            if group is None or not isinstance(group, TyperGroup):
                return group
    return None


def checked_arguments(root: Any, args: list[str]) -> list[str]:
    """What of ``args`` must be text: all of it, but what follows the ``--`` after a command
    that hands it to another program (:func:`passes_through`), which never reaches the
    store, the log or the screen as aisquare's own text (manager's ruling on r39's
    reopen): ``asq exec -- grep $'\\xff' f`` runs. Before the ``--``, and after one of any
    other command (``task add -- -x``, a title), each argument is still asked."""
    if "--" not in args:
        return args
    cut = args.index("--")
    command = _named_command(root, args[:cut])
    return args[:cut] if command is not None and passes_through(command) else args


def _leading(args: Any, value_taking: frozenset[str] = frozenset()) -> dict[str, str]:
    """The root's own options before the first non-flag token, the attempted subcommand
    (``value_taking`` as :func:`_json_led` says): ``{"--json": ""}`` when ``--json`` is
    among them, and ``{"--schema-version": N}`` for ``--schema-version N`` or
    ``--schema-version=N`` (#7)."""
    found: dict[str, str] = {}
    tokens = [str(token) for token in args]
    skip_next = False
    for at, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        if token == "--json":
            found["--json"] = ""
            continue
        if token.startswith(f"{envelope.FLAG}="):
            found[envelope.FLAG] = token.partition("=")[2]
            continue
        if not token.startswith("-"):
            break
        if token in value_taking:
            skip_next = True
            if token == envelope.FLAG and at + 1 < len(tokens):
                found[envelope.FLAG] = tokens[at + 1]
    return found


def _json_led(args: Any, value_taking: frozenset[str] = frozenset()) -> bool:
    """True when ``--json`` appears among the root's own options before the
    first non-flag token (the attempted subcommand name).

    Only called where ``get_state()`` cannot yet answer — a root option or
    subcommand failing before ``main_callback`` runs (see module docstring,
    issue #5) — so this, not ``get_state()``, is what decides those two
    spots. A trailing ``--json`` stops the scan same as everywhere else:
    click never parses past the unknown token either, so the two agree.

    ``value_taking`` lists the root's own value-taking option declarations
    (``--profile``): the token right after one of those is that option's
    value, not the attempted subcommand, even though it does not itself
    start with ``-`` (``--profile default --json --badopt``).
    """
    return "--json" in _leading(args, value_taking)


def _handle_usage_error(error: Any) -> None:
    """The #21 contract for a usage error bubbling out of dispatch.

    Either raises ``typer.Exit(2)`` after printing ONE JSON object to stdout
    (only when the already-parsed runtime state says ``--json`` — the same
    source :func:`aisquare.cli.common.fail` reads), or returns so the caller
    re-raises for typer's normal stderr rendering — appending a did-you-mean
    when typer's built-in matcher found nothing (synonym-only typos).
    Every other usage error — an unknown option, a bad or missing parameter,
    two options that conflict — is the same object under ``--json``: a caller
    that asked for JSON gets JSON or nothing. This rendered ``NoSuchOption``
    alone and let ``BadParameter`` fall through to typer's stderr prose, so
    ``--json fleet shutdown --project x --all`` printed nothing on stdout
    (round 7 of #203). Without ``--json`` it returns so the caller re-raises
    for typer's normal rendering.
    """
    message = str(getattr(error, "message", error))
    unknown = _NO_SUCH_COMMAND.search(message)
    versioned = get_state().json_output and envelope.given()
    if unknown is None:
        if get_state().json_output:
            # `message` is EMPTY on click's `MissingParameter` (its text lives in
            # `format_message()`) and lacks the `Invalid value for --all:` prefix
            # on `BadParameter`, so `--json fleet stop` printed
            # `{"error": "usage", "message": ""}` — the information lost for
            # both audiences at once (round 8 of #203). `format_message()` is
            # what typer would have rendered on stderr, so JSON says the same.
            rendered = message
            formatter = getattr(error, "format_message", None)
            if callable(formatter):
                with contextlib.suppress(Exception):
                    rendered = str(formatter())
            said = rendered or message or str(error)
            if versioned:
                code = str(getattr(error, "envelope_code", "usage"))
                detail = getattr(error, "envelope_detail", None)
                envelope.echo(envelope.refused(code, said, detail=detail))
            else:
                typer.echo(json.dumps({"error": "usage", "message": said}))
            raise typer.Exit(code=2)
        return
    given = unknown.group(1)
    context = getattr(error, "ctx", None)
    group = getattr(context, "command", None)
    verbs = [
        name
        for name, command in getattr(group, "commands", {}).items()
        if not getattr(command, "hidden", False)
    ]
    suggested = _suggestions(given, verbs)
    if versioned:
        path = str(getattr(context, "command_path", "") or "")
        quoted = ", ".join(f"'{verb}'" for verb in suggested)
        envelope.echo(
            envelope.refused(
                "unknown_command",
                message,
                hint=f"Did you mean {quoted}?" if suggested else None,
                detail={
                    "group": " ".join(path.split()[1:]),
                    "given": given,
                    "did_you_mean": suggested,
                },
            )
        )
        raise typer.Exit(code=2)
    if get_state().json_output:
        path = str(getattr(context, "command_path", "") or "")
        typer.echo(
            json.dumps(
                {
                    "error": "unknown_command",
                    "group": " ".join(path.split()[1:]),
                    "given": given,
                    "did_you_mean": suggested,
                }
            )
        )
        raise typer.Exit(code=2)
    if suggested and "Did you mean" not in message:
        quoted = ", ".join(f"'{verb}'" for verb in suggested)
        error.message = f"{message.rstrip('.')}. Did you mean {quoted}?"


class GlobalFlagsGroup(TyperGroup):
    """Root group of the CLI: the click tree is complete when it constructs,
    so it is the one place a single walk reaches every node on every entry
    path — and the one place every usage error in the tree passes through."""

    def __init__(self, **attrs: Any) -> None:
        super().__init__(**attrs)
        _inject_tree(self)

    def resolve_command(self, ctx: Any, args: list[str]) -> Any:
        """Resolve as click does, having noted the words that follow the root's options.

        Click empties ``ctx.args`` before the root callback runs, so the callback cannot see
        which command it is dispatching: the feature counters (``core.feature_use``) read the
        words from here, and walk them against the command tree by NAME — see
        ``aisquare.cli.app.command_path``, which uses nothing else of them."""
        ctx.meta[DISPATCHED_WORDS] = list(args)
        return super().resolve_command(ctx, args)

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        """Catch a bad root option (``--json --badopt``) before it reaches
        :meth:`invoke`.

        This is the one usage error the whole dispatch tree raises before
        ``main_callback`` ever runs: an unrecognised option dies inside
        click's own option parser, so ``ctx.params`` is still empty and
        ``get_state()`` has nothing from this invocation yet (issue #5).
        :func:`_json_led` reads ``args`` — the raw, as-yet-unparsed argv —
        instead. Snapshotted first: click's parser consumes ``args`` in
        place, so by the time the ``except`` below runs it has already been
        emptied out from under us.

        An argument holding a byte that is not UTF-8 is a usage error here, for every
        command, before any of it runs (``core.names.undecodable_argument``): the store, the
        log and the board hold only text, and each command that met one raised the codec's
        error as a traceback or as its reason (review r39 of #113, finding 6, reopened).
        What follows a ``--`` that another program takes is not asked
        (:func:`checked_arguments`).
        """
        original_args = list(args)
        try:
            words = [str(token) for token in original_args]
            undecodable = undecodable_argument(checked_arguments(self, words))
            if undecodable is not None:
                raise USAGE_ERROR(undecodable, ctx)
            return super().parse_args(ctx, args)
        except USAGE_ERROR as error:
            led = _leading(original_args, frozenset(_value_taking_root_options(self)))
            if "--json" in led:
                get_state().json_output = True
            if envelope.FLAG in led:
                get_state().schema_version = led[envelope.FLAG]
            _handle_usage_error(error)
            raise

    def invoke(self, ctx: Any) -> Any:
        """Dispatch, translating usage errors per the #21 contract.

                ``StoreUnopenable`` is translated here for the same reason the flags are
                injected here: every command in the tree passes through this one place,
                on every entry path. Eleven commands were measured printing 59-75 lines
                of traceback against a damaged store — they all die in ``open_store``,
                so wrapping each call site would be eleven chances to miss one and a
                twelfth defect the day someone adds a command.

        ``expected_home_creation_errors`` sits here for the same reason: ``open_store``
                calls ``ensure_home()`` unconditionally, so a home that CANNOT exist (an
                ``AISQUARE_HOME`` pointing at a file) kills every command that touches
                the store — measured at ~90 lines of traceback with empty stdout, under
                ``--json`` included. Wrapping the one dispatch point translates all of
                them; the alternative was the same three lines in forty commands.

                Narrow on purpose, and not a general tidier: ONE exception type whose
                entire meaning is "the store would not open", raised from one function.
                Every other error — including a ``DatabaseError`` from a later query,
                which may be a bug in our SQL against a healthy store — keeps its
                traceback, because burying one of those costs whoever debugs it far
                more than a buried message costs an operator.
        """
        try:
            with expected_home_creation_errors():
                return super().invoke(ctx)
        except StoreUnopenable as damaged:
            fail(
                damaged_store_message(damaged),
                error="store_unopenable",
                hint=store_recovery(damaged),
                detail=str(damaged),
            )
        except sqlite3.DatabaseError as damaged:
            # Damage a QUERY found: the file opened, so StoreUnopenable never
            # fired. Keyed on the error rather than on where it came from,
            # because by here the frame is long gone — and narrowed to
            # corruption, since OperationalError is also a DatabaseError and
            # "database is locked" must keep meaning "try again", not "your
            # board is damaged".
            if not is_corrupt_error(damaged):
                raise
            fail(
                damaged_data_message(damaged),
                error="store_damaged",
                hint=damaged_store_recovery(),
                detail=str(damaged),
            )
        except USAGE_ERROR as error:
            # An unknown top-level subcommand (``aisquare --json nosuchcmd``):
            # click's ``resolve_command`` rejects it before ``main_callback``
            # runs, so ``get_state().json_output`` is still the pre-call
            # default even though ``--json`` already parsed clean into
            # ``ctx.params`` (issue #5).
            if ctx.params.get("json_output"):
                get_state().json_output = True
            if ctx.params.get("schema_version") is not None:
                get_state().schema_version = ctx.params["schema_version"]
            _handle_usage_error(error)
            raise
