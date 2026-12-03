"""Rich console factories that honour the global output flags.

These two functions are the ONLY place a ``Console`` is built, which is what
makes ``markup=False`` below a property of the CLI rather than of ninety call
sites. ``tests/test_console_markup.py`` walks the package AST and fails if a
``Console`` is constructed anywhere else.

THE INVENTORY the markup sweep asked for, and how to re-derive it: an AST scan
for ``.print`` / ``.add_row`` / ``.add_column`` calls whose arguments carry an
f-string, a ``.format`` or a bare name found **87 sites that interpolate
external data** — paths, git refs, role names, config values, binary names,
URLs, and remembered context text. All 87 are safe by construction here rather
than one at a time. Two groups needed direct handling: the six sites in
``cli/launch`` that deliberately styled text now carry that styling as
``style=`` or a ``rich.text.Text``, neither of which reaches the parser; and
``emit_doctor`` stopped calling ``rich.markup.escape``, which would otherwise
print the backslash it exists to hide now that nothing parses markup.
"""

from __future__ import annotations

import contextlib
import io
import sys

from rich.console import Console

from aisquare.core.state import get_state


def _ensure_utf8(stream: object, *, everywhere: bool = False) -> None:
    """Make a redirected Windows stream able to carry non-ASCII output.

    Attached to a console, Windows streams are already UTF-8. Redirected to a
    file or a pipe they fall back to the ANSI codepage (cp1252 in most
    installs), which cannot encode the ``✓``/``⚠``/``→`` this CLI prints — so
    ``aisquare doctor > out.txt`` dies with ``UnicodeEncodeError`` while the
    same command run interactively is fine. Reconfiguring the stream keeps the
    intended symbols rather than degrading them to ASCII.

    ``everywhere`` does it on every platform, for a stream another program reads
    as UTF-8 whatever this one's locale says (:func:`speak_utf8_to_the_agent`).
    """
    if not isinstance(stream, io.TextIOWrapper):
        return
    if sys.platform != "win32" and not everywhere:
        return
    if (stream.encoding or "").lower().replace("-", "") == "utf8":
        return
    # A detached or already-closed stream cannot be reconfigured; printing is
    # about to fail anyway, and this must not be what raises.
    with contextlib.suppress(OSError, ValueError):
        stream.reconfigure(encoding="utf-8", errors="replace")


def ensure_utf8_output() -> None:
    """stdout and stderr able to carry what any command prints, from its first line.

    :func:`stdout_console` and :func:`stderr_console` reconfigure their stream when
    they are built, but a command that prints with ``typer.echo`` builds neither: on a
    Windows pipe its first ``✓`` raised. Called once by the entry point
    (``cli.app.main``), so every command is covered, the ones that print before a
    console, through the sandbox's broker, or with no console at all."""
    _ensure_utf8(sys.stdout)
    _ensure_utf8(sys.stderr)


def speak_utf8_to_the_agent() -> None:
    """stdin, stdout and stderr in UTF-8 on every platform, for a command an agent runs
    and reads: its hooks (``cli.hook``).

    The agent writes the payload and reads the reply in UTF-8 (Claude Code and Codex
    alike). On native Windows a hook's pipes open in the ANSI code page instead (cp1252
    in most installs): the team block's ``✓`` raised ``UnicodeEncodeError``, the hook
    failed open, and every session started with no rlx context at all (#74, hub note
    #4415); and a prompt in a script cp1252 lacks was misread or refused. Like
    ``asq-statusline`` (``statusline._utf8_pipes``), a byte or character that does not
    fit is replaced, never raised."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        _ensure_utf8(stream, everywhere=True)


#: ``markup=False`` is the load-bearing default, not a preference. Rich reads
#: ``[...]`` as a style tag and DELETES it, and almost everything this CLI
#: prints interpolates data it does not control — paths, git refs, role names,
#: config values, binary names, URLs, remembered text. Two independent lanes
#: shipped the same silent bug in one night: the install hint reached users as
#: ``pip install 'aisquare-cli'`` with the extra name gone, and the doctor's
#: detail column ate ``[present]`` so a configured key read as a missing one.
#: Neither raised; both printed a confident wrong answer.
#:
#: Set HERE rather than at ~90 call sites because the default is what the next
#: call site inherits. It covers Rich tables too — cells are parsed the same
#: way, which is how ``context list`` was mangling remembered entries.
#:
#: Deliberate styling is unaffected: ``style=`` arguments, ``Column(style=…)``,
#: table ``header_style`` and ``rich.text.Text`` all bypass the markup parser.
#: Anything that genuinely needs inline tags passes ``markup=True`` and escapes
#: its own data — there is exactly one such place, and it uses ``Text`` instead.
_MARKUP = False


def stdout_console() -> Console:
    """Console for regular program output."""
    _ensure_utf8(sys.stdout)
    return Console(no_color=get_state().no_color, highlight=False, soft_wrap=True, markup=_MARKUP)


def stderr_console() -> Console:
    """Console for diagnostics and errors."""
    _ensure_utf8(sys.stderr)
    return Console(
        stderr=True,
        no_color=get_state().no_color,
        highlight=False,
        soft_wrap=True,
        markup=_MARKUP,
    )
