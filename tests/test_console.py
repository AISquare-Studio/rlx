"""Console factories — stream encoding for redirected Windows output."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from aisquare.core import console

# The symbols `doctor` prints; none of them survive cp1252.
SYMBOLS = "✓ ⚠ ✗ →"


def _cp1252_stream() -> io.TextIOWrapper:
    """A stream like a redirected Windows pipe: ANSI codepage, not UTF-8."""
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252")


def test_a_cp1252_stream_cannot_carry_the_output_symbols() -> None:
    """The failure this fix exists to prevent, pinned so it stays real."""
    stream = _cp1252_stream()
    with pytest.raises(UnicodeEncodeError):
        stream.write(SYMBOLS)
        stream.flush()


def test_redirected_windows_stream_is_promoted_to_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("aisquare.core.console.sys.platform", "win32")
    stream = _cp1252_stream()

    console._ensure_utf8(stream)

    assert (stream.encoding or "").lower().replace("-", "") == "utf8"
    stream.write(SYMBOLS)  # would raise UnicodeEncodeError before the fix
    stream.flush()


def test_a_utf8_windows_stream_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attached to a console the stream is already UTF-8 — don't touch it."""
    monkeypatch.setattr("aisquare.core.console.sys.platform", "win32")
    stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")

    console._ensure_utf8(stream)

    assert (stream.encoding or "").lower().replace("-", "") == "utf8"


def test_posix_streams_are_never_reconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX terminals honour the locale; reconfiguring would override it."""
    monkeypatch.setattr("aisquare.core.console.sys.platform", "linux")
    stream = _cp1252_stream()

    console._ensure_utf8(stream)

    assert (stream.encoding or "").lower() == "cp1252"


def test_a_non_wrapper_stream_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Captured/replaced stdout (pytest, Typer's runner) has no reconfigure."""
    monkeypatch.setattr("aisquare.core.console.sys.platform", "win32")

    console._ensure_utf8(io.StringIO())  # must not raise


def test_the_entry_point_makes_a_windows_pipe_utf8_before_anything_prints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#74: a command printing with ``typer.echo`` builds no console, so nothing reconfigured
    its stream, and on a Windows pipe its first ``✓`` raised; so did what the sandbox's broker
    hands back. ``cli.app.main`` reconfigures stdout and stderr first, before the broker is
    even asked. Windows is stood in for inside ``console`` alone (its ``sys``), not for the
    process, which the rest of ``main`` reads."""
    from aisquare.cli import app as cli_app
    from aisquare.services import store_broker

    pipes = SimpleNamespace(
        platform="win32", stdin=None, stdout=_cp1252_stream(), stderr=_cp1252_stream()
    )
    monkeypatch.setattr(console, "sys", pipes)
    seen: list[tuple[str, str]] = []

    def forward(_argv: object) -> int:
        seen.append((pipes.stdout.encoding, pipes.stderr.encoding))
        return 0

    monkeypatch.setattr(store_broker, "forward", forward)

    with pytest.raises(SystemExit):
        cli_app.main()

    assert [(out.lower(), err.lower()) for out, err in seen] == [("utf-8", "utf-8")]
    for stream in (pipes.stdout, pipes.stderr):
        stream.write(SYMBOLS)  # raised UnicodeEncodeError before the fix
        stream.flush()


def test_a_hooks_pipes_speak_utf8_on_every_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent reads a hook's reply, and writes its payload, in UTF-8 whatever this
    machine's locale, so unlike every other stream these are reconfigured on POSIX too."""
    stdin = io.TextIOWrapper(io.BytesIO(SYMBOLS.encode("utf-8")), encoding="cp1252")
    stdout, stderr = _cp1252_stream(), _cp1252_stream()
    monkeypatch.setattr(
        console, "sys", SimpleNamespace(platform="linux", stdin=stdin, stdout=stdout, stderr=stderr)
    )

    console.speak_utf8_to_the_agent()

    assert [s.encoding.lower() for s in (stdin, stdout, stderr)] == ["utf-8"] * 3
    assert stdin.read() == SYMBOLS


def _gone(how: str) -> io.TextIOWrapper | None:
    """A standard stream that cannot be written: none at all (``pythonw``, or a parent that
    closed the descriptor), closed, or detached from its buffer."""
    if how == "none":
        return None
    stream = _cp1252_stream()
    if how == "closed":
        stream.close()
    else:
        stream.detach()
    return stream


@pytest.mark.parametrize("how", ["none", "closed", "detached"])
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_missing_or_closed_stream_is_left_alone_and_nothing_raises(
    monkeypatch: pytest.MonkeyPatch, how: str, platform: str
) -> None:
    """The manager on #679 (#4605): the entry point now touches every stream before anything
    else runs, so a stream that is None or closed must not be what fails. On every platform,
    and through ``cli.app.main`` itself: it goes on to the broker as before."""
    from aisquare.cli import app as cli_app
    from aisquare.services import store_broker

    pipes = SimpleNamespace(
        platform=platform, stdin=_gone(how), stdout=_gone(how), stderr=_gone(how)
    )
    monkeypatch.setattr(console, "sys", pipes)
    asked: list[object] = []

    def forward(argv: object) -> int:
        asked.append(argv)
        return 0

    monkeypatch.setattr(store_broker, "forward", forward)

    console.ensure_utf8_output()
    console.speak_utf8_to_the_agent()
    with pytest.raises(SystemExit) as ended:
        cli_app.main()

    assert ended.value.code == 0 and len(asked) == 1, "main went on to the broker"
