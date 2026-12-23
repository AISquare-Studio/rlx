"""A placeholder Codex's Linux sandbox mounts where the checkout has no file is no source file.

bwrap 0.11.1 (ubuntu-26.04) keeps a read-only path that does not exist by binding a deleted
file from a tmpfs over it: inside the sandbox, ``.claude``, ``.mcp.json``, ``.aisquare`` and
``.aisquare-worktrees`` read as empty files no directory holds (``st_nlink`` 0), on another
filesystem than the checkout, and git lists each as untracked. A report ``asq exec`` saved
there named them, the broker outside found none, and ``brief evidence --report`` refused it
as changed since it ran (CI 42842656612; probe 42849938305 on #114). The identity reads a
placeholder as the host does, as no file, and every real file as it always did.

A unit test cannot mount one, so it stands in through ``os.lstat`` (what
``source_revision.placeholder`` reads); the real one is
``tests/test_codex_native.py::test_real_codex_reads_the_code_index_and_records_evidence_from_its_sandbox``
on the ubuntu Codex legs."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core.source_revision import changed_paths, source_file_hashes, source_state

POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="Codex's Linux sandbox; Windows has no such mount"
)


def _commit(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    for name, text in files.items():
        (root / name).write_text(text)
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "one"]):
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t.invalid",
                "-c",
                "user.name=t",
                "-c",
                "commit.gpgsign=false",
                "-C",
                str(root),
                *args,
            ],
            check=True,
            capture_output=True,
        )
    return root


def _mounted_as_placeholder(
    monkeypatch: pytest.MonkeyPatch,
    *paths: Path,
    links: int = 0,
    other_disk: bool = True,
    size: int | None = None,
) -> None:
    """``paths`` read through ``os.lstat`` as bwrap's placeholder reads in its sandbox."""
    real = os.lstat
    targets = {os.fspath(path) for path in paths}

    def lstat(path: str | os.PathLike[str], *args: object, **kwargs: object) -> os.stat_result:
        status = real(path, *args, **kwargs)  # type: ignore[arg-type]
        if os.fspath(path) not in targets:
            return status
        fields = list(status[:10])
        fields[2] = status.st_dev + 1 if other_disk else status.st_dev
        fields[3] = links
        fields[6] = status.st_size if size is None else size
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)


@POSIX_ONLY
def test_an_untracked_placeholder_is_no_source_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = _commit(
        tmp_path.resolve() / "checkout", {"app.py": "def answer():\n    return 42\n"}
    )
    on_the_host = source_state(checkout)
    for name in (".claude", ".mcp.json", ".aisquare", ".aisquare-worktrees"):
        (checkout / name).write_bytes(b"")
    _mounted_as_placeholder(
        monkeypatch,
        *(checkout / n for n in (".claude", ".mcp.json", ".aisquare", ".aisquare-worktrees")),
    )
    in_the_sandbox = source_state(checkout)
    assert in_the_sandbox == on_the_host
    assert changed_paths(in_the_sandbox[0], on_the_host[0]) == []


@POSIX_ONLY
def test_a_placeholder_over_a_tracked_file_reads_as_its_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n", ".mcp.json": "{}\n"})
    (checkout / ".mcp.json").unlink()
    on_the_host = source_file_hashes(checkout)
    assert ".mcp.json" in on_the_host, "a tracked file deleted from the disk still counts"
    (checkout / ".mcp.json").write_bytes(b"")
    _mounted_as_placeholder(monkeypatch, checkout / ".mcp.json")
    assert source_file_hashes(checkout) == on_the_host


@POSIX_ONLY
def test_a_placeholder_in_a_checkout_without_git_is_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path.resolve() / "plain"
    checkout.mkdir()
    (checkout / "app.py").write_text("x = 1\n")
    on_the_host = source_file_hashes(checkout)
    (checkout / ".claude").write_bytes(b"")
    _mounted_as_placeholder(monkeypatch, checkout / ".claude")
    assert source_file_hashes(checkout) == on_the_host


@pytest.mark.parametrize(
    ("links", "other_disk", "size"),
    [
        (1, True, None),  # a real file bound from elsewhere: it has a link
        (0, False, None),  # no link, but on the checkout's own disk
        (0, True, 7),  # not empty
        (1, False, None),  # the plain empty file it is on the disk
    ],
    ids=["linked-elsewhere", "same-disk", "not-empty", "plain-empty-file"],
)
def test_an_empty_file_that_is_no_placeholder_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, links: int, other_disk: bool, size: int | None
) -> None:
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    (checkout / ".claude").write_bytes(b"")
    _mounted_as_placeholder(
        monkeypatch, checkout / ".claude", links=links, other_disk=other_disk, size=size
    )
    assert ".claude" in source_file_hashes(checkout)


# --- the mount targets bwrap leaves in the checkout while a sandboxed command runs ------------

#: What bwrap 0.11.1 made at the top of the tree for a Codex launch's missing read-only paths
#: while its command ran (probe 42866990895 on #114): an empty file, mode 0444.
STUBS = (".aisquare", ".aisquare-worktrees", ".claude", ".mcp.json")


def _stubbed(checkout: Path, names: tuple[str, ...] = STUBS, mode: int = 0o444) -> list[Path]:
    made = []
    for name in names:
        path = checkout / name
        path.write_bytes(b"")
        path.chmod(mode)
        made.append(path)
    return made


@POSIX_ONLY
def test_a_named_mount_target_is_no_source_file(tmp_path: Path) -> None:
    from aisquare.core.source_revision import mount_targets

    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    on_the_disk = source_state(checkout)
    stubs = _stubbed(checkout)
    assert sorted(source_file_hashes(checkout)) == sorted([*on_the_disk[0], *STUBS]), (
        "unnamed, they count"
    )
    with mount_targets(stubs):
        assert source_state(checkout) == on_the_disk


@POSIX_ONLY
def test_a_mount_target_over_a_tracked_file_reads_as_its_deletion(tmp_path: Path) -> None:
    from aisquare.core.source_revision import mount_targets

    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n", ".mcp.json": "{}\n"})
    (checkout / ".mcp.json").unlink()
    on_the_disk = source_file_hashes(checkout)
    with mount_targets(_stubbed(checkout, (".mcp.json",))):
        assert source_file_hashes(checkout) == on_the_disk


@POSIX_ONLY
@pytest.mark.parametrize(
    ("mode", "text"),
    [(0o644, b""), (0o444, b"{}")],
    ids=["writable", "not-empty"],
)
def test_a_named_file_that_is_no_mount_target_still_counts(
    tmp_path: Path, mode: int, text: bytes
) -> None:
    from aisquare.core.source_revision import mount_targets

    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    path = checkout / ".claude"
    path.write_bytes(text)
    path.chmod(mode)
    with mount_targets([path]):
        assert ".claude" in source_file_hashes(checkout)


@POSIX_ONLY
def test_only_a_brokered_call_reads_its_sandboxs_mount_targets_as_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import store_broker

    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    on_the_disk = source_file_hashes(checkout)
    _stubbed(checkout)
    with store_broker.sandbox_mount_targets(checkout):
        assert sorted(source_file_hashes(checkout)) == sorted([*on_the_disk, *STUBS])
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    with store_broker.sandbox_mount_targets(checkout):
        assert source_file_hashes(checkout) == on_the_disk
    (checkout / "added.py").write_text("y = 2\n")
    with store_broker.sandbox_mount_targets(checkout):
        assert "added.py" in source_file_hashes(checkout), "a real new file still counts"


# --- an agent that does not sandbox reads its checkout exactly as before ---------------------

#: ``source_fingerprint`` of :func:`_a_plain_checkout`, as 10a69773 (before the placeholder and
#: mount-target rules) computed it, with its own source_revision.py: a Claude Code launch,
#: which has no broker, must hash its checkout byte for byte the same.
BEFORE_THE_RULES = "sha256:c4c546e4742266a44ea1e6b9ae7eeed2eed5c8a0741a89a5dacee1513f329006"


def _a_plain_checkout(root: Path) -> Path:
    """Tracked, untracked, ignored, a link, an executable, a ``.gitignore``, and an empty file
    no one may write at ``.claude``, as a mount target reads: every mode and byte fixed."""
    root.mkdir(parents=True)
    git = ["git", "-c", "user.email=t@t.invalid", "-c", "user.name=t", "-c",
           "commit.gpgsign=false", "-C", str(root)]  # fmt: skip
    subprocess.run([*git, "init", "-q"], check=True, capture_output=True)
    tracked = {
        "app.py": ("def answer():\n    return 42\n", 0o644),
        "pkg/run.sh": ("#!/bin/sh\necho ok\n", 0o755),
        ".gitignore": ("build/\n", 0o644),
        ".mcp.json": ("{}\n", 0o644),
    }
    for name, (text, mode) in tracked.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
        (root / name).chmod(mode)
    subprocess.run([*git, "add", "."], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "one"], check=True, capture_output=True)
    (root / "notes.txt").write_text("untracked\n")
    (root / "notes.txt").chmod(0o644)
    (root / ".claude").write_bytes(b"")
    (root / ".claude").chmod(0o444)
    (root / "build").mkdir()
    (root / "build" / "out.txt").write_text("ignored\n")
    os.symlink("app.py", root / "link")
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("# fixed\n")
    exclude.chmod(0o644)
    return root


@POSIX_ONLY
def test_a_checkout_outside_any_broker_hashes_as_it_did_before_the_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core.source_revision import source_fingerprint
    from aisquare.services import store_broker

    monkeypatch.delenv(store_broker.CALLER_ENV, raising=False)
    checkout = _a_plain_checkout(tmp_path.resolve() / "checkout")
    assert ".claude" in source_file_hashes(checkout), "an empty file no one may write is source"
    assert source_fingerprint(checkout) == BEFORE_THE_RULES
    with store_broker.sandbox_mount_targets(checkout):
        assert source_fingerprint(checkout) == BEFORE_THE_RULES


# --- the mount points Codex 0.180.0 makes itself, writable by its owner, and records ---------

#: From 0.180.0 Codex makes each missing read-only path's mount point itself before bwrap
#: starts, an empty file its owner may write (``O_CREAT | O_EXCL``, 0600), and enters it in its
#: registry until the last command using it ends (openai/codex #68890): the Codex latest leg
#: refused the report its sandbox saved as changed since it ran (run 51236868045).
CODEX_MADE = 0o600

#: A process id no system hands out: above Linux's largest (4194304) and macOS's (99999).
NO_SUCH_PID = 2**22 + 1


def codex_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry of Codex's own in ``tmp_path``, read as the real one is, on a Linux host
    (``codex_mounts``): none of the suite's runs may write the real ``/tmp``."""
    from aisquare.core.agent_adapters import codex_mounts

    root = tmp_path / "registry"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    monkeypatch.setattr(codex_mounts, "registry_root", lambda uid: root)
    monkeypatch.setattr(codex_mounts, "sys", SimpleNamespace(platform="linux"))
    return root


def made_by_codex(
    registry: Path,
    path: Path,
    *,
    owner: str | None = None,
    marker: bytes = b"synthetic\n",
    name: bytes | None = None,
) -> Path:
    """``path`` as Codex 0.180.0 makes a mount point: an empty file, mode 0600, with its
    record in ``registry`` (:func:`codex_records`); the record's entry."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, CODEX_MADE))
    path.chmod(CODEX_MADE)
    return codex_records(registry, path, owner=owner, marker=marker, name=name)


def codex_records(
    registry: Path,
    path: Path,
    *,
    owner: str | None = None,
    marker: bytes = b"synthetic\n",
    name: bytes | None = None,
) -> Path:
    """Codex 0.180.0's record of ``path`` in ``registry``: the entry
    ``object-<dev>-<inode>-<dev>-<inode>`` (the directory's, then the file's), holding ``name``
    (the file's name by default) and its owner's marker. The marker is named by the owner's
    process id (``owner``: this process by default, one that runs) and is a hard link of the
    one Codex keeps for the path in a folder of its own."""
    parent, leaf = os.stat(path.parent), os.lstat(path)
    entry = registry / f"object-{parent.st_dev}-{parent.st_ino}-{leaf.st_dev}-{leaf.st_ino}"
    entry.mkdir(mode=0o700)
    entry.chmod(0o700)
    (entry / "name").write_bytes(os.fsencode(path.name) if name is None else name)
    per_path = registry / hashlib.blake2b(os.fsencode(path), digest_size=8).hexdigest()
    per_path.mkdir(mode=0o700, exist_ok=True)
    who = str(os.getpid()) if owner is None else owner
    (per_path / who).write_bytes(marker)
    os.link(per_path / who, entry / who)
    return entry


class _AnotherUsers:
    """``codex_mounts``' ``os``, reading the paths named as another user's: those it looks up
    (``os.lstat``) and those it opens (``os.fstat``). A test cannot give a file away."""

    def __init__(self, looked_up: Iterable[Path] = (), opened: Iterable[Path] = ()) -> None:
        self._looked_up = {os.path.realpath(path) for path in looked_up}
        self._opened = {os.path.realpath(path) for path in opened}
        self._descriptors: dict[int, str] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)

    def lstat(self, path: str | os.PathLike[str]) -> os.stat_result:
        status = os.lstat(path)
        return _theirs(status) if os.path.realpath(path) in self._looked_up else status

    def open(self, path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        descriptor = os.open(path, flags, mode)
        self._descriptors[descriptor] = os.path.realpath(path)
        return descriptor

    def fstat(self, descriptor: int) -> os.stat_result:
        status = os.fstat(descriptor)
        return _theirs(status) if self._descriptors.get(descriptor) in self._opened else status


def _theirs(status: os.stat_result) -> os.stat_result:
    fields = list(status[:10])
    fields[4] = status.st_uid + 1
    return os.stat_result(fields)


def _fifo(path: Path) -> None:
    """A FIFO at ``path``: POSIX's, and the tests that make one skip on Windows."""
    if sys.platform != "win32":
        os.mkfifo(path, 0o600)


@POSIX_ONLY
def test_a_mount_point_codex_made_and_recorded_is_no_source_file_in_a_brokered_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services import store_broker

    registry = codex_registry(tmp_path, monkeypatch)
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    on_the_disk = source_file_hashes(checkout)
    for name in STUBS:
        made_by_codex(registry, checkout / name)
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    with store_broker.sandbox_mount_targets(checkout):
        assert source_file_hashes(checkout) == on_the_disk
    monkeypatch.delenv(store_broker.CALLER_ENV)
    with store_broker.sandbox_mount_targets(checkout):
        assert sorted(source_file_hashes(checkout)) == sorted([*on_the_disk, *STUBS]), (
            "outside a brokered call they are files"
        )


@dataclass
class _Scene:
    """A checkout's ``.claude`` (``path``) and Codex's registry, before one case's change."""

    registry: Path
    path: Path
    tmp_path: Path
    monkeypatch: pytest.MonkeyPatch
    held: ExitStack

    def made(self, **record: Any) -> Path:
        return made_by_codex(self.registry, self.path, **record)


def _no_record(scene: _Scene) -> None:
    scene.path.write_bytes(b"")
    scene.path.chmod(CODEX_MADE)


def _replaced(scene: _Scene) -> None:
    """Another file now has the name. Codex keeps the file it made open while it is entered
    (``Placeholder`` in its ``linux-sandbox`` crate), so the new one cannot have its inode
    number: Linux hands a freed number on at once."""
    scene.made()
    recorded = os.lstat(scene.path).st_ino
    held = os.open(scene.path, os.O_RDONLY)
    scene.held.callback(os.close, held)
    scene.path.unlink()
    os.close(os.open(scene.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, CODEX_MADE))
    scene.path.chmod(CODEX_MADE)
    assert os.lstat(scene.path).st_ino != recorded


def _moved_here(scene: _Scene) -> None:
    """Codex made it in another folder: its entry is that folder's."""
    elsewhere = scene.tmp_path / "elsewhere"
    elsewhere.mkdir()
    made_by_codex(scene.registry, elsewhere / scene.path.name)
    os.rename(elsewhere / scene.path.name, scene.path)


def _two_links(scene: _Scene) -> None:
    scene.made()
    os.link(scene.path, scene.tmp_path / "a-second-name")


def _not_empty(scene: _Scene) -> None:
    scene.made()
    scene.path.write_bytes(b"{}")


def _not_linux(scene: _Scene) -> None:
    from aisquare.core.agent_adapters import codex_mounts

    scene.made()
    scene.monkeypatch.setattr(codex_mounts, "sys", SimpleNamespace(platform="darwin"))


def _a_link_to_itself(path: Path, moved: Path) -> None:
    path.rename(moved)
    path.symlink_to(moved)


def _a_link_to_a_copy(path: Path, copy: Path) -> None:
    copy.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(copy)


def _theirs_in_codex_mounts(scene: _Scene, **paths: Iterable[Path]) -> None:
    from aisquare.core.agent_adapters import codex_mounts

    scene.monkeypatch.setattr(codex_mounts, "os", _AnotherUsers(**paths))


def _marker(entry: Path) -> Path:
    return entry / str(os.getpid())


def _in_other_digits(number: int) -> str:
    """``number`` in Arabic-Indic digits, which Python's ``int`` reads too."""
    return "".join(chr(0x0660 + int(digit)) for digit in str(number))


def _registry_group_writes(scene: _Scene) -> None:
    scene.made()
    scene.registry.chmod(0o770)


def _registry_others_write(scene: _Scene) -> None:
    scene.made()
    scene.registry.chmod(0o707)


def _registry_a_link(scene: _Scene) -> None:
    scene.made()
    _a_link_to_itself(scene.registry, scene.tmp_path / "registry-itself")


def _registry_another_users(scene: _Scene) -> None:
    scene.made()
    _theirs_in_codex_mounts(scene, looked_up=[scene.registry])


def _file_another_users(scene: _Scene) -> None:
    scene.made()
    _theirs_in_codex_mounts(scene, looked_up=[scene.path])


#: One change each to a mount point Codex made and recorded: after any one, the file counts.
_NO_LIVE_RECORD: dict[str, Callable[[_Scene], object]] = {
    "no-record": _no_record,
    "owner-gone": lambda scene: scene.made(owner=str(NO_SUCH_PID)),
    "owner-zero": lambda scene: scene.made(owner="0"),
    "owner-in-other-digits": lambda scene: scene.made(owner=_in_other_digits(os.getpid())),
    "found-not-made": lambda scene: scene.made(marker=b"existing\n"),
    "marker-without-its-newline": lambda scene: scene.made(marker=b"synthetic"),
    "another-name": lambda scene: scene.made(name=b".mcp.json"),
    "name-in-another-case": lambda scene: scene.made(name=b".Claude"),
    "name-with-a-newline": lambda scene: scene.made(name=b".claude\n"),
    "replaced": _replaced,
    "moved-here": _moved_here,
    "two-links": _two_links,
    "not-empty": _not_empty,
    "not-linux": _not_linux,
    "registry-group-writes": _registry_group_writes,
    "registry-others-write": _registry_others_write,
    "entry-group-writes": lambda scene: scene.made().chmod(0o770),
    "entry-others-write": lambda scene: scene.made().chmod(0o707),
    "registry-a-link": _registry_a_link,
    "entry-a-link": lambda scene: _a_link_to_itself(scene.made(), scene.registry / "entry-itself"),
    "name-a-link": lambda scene: _a_link_to_a_copy(
        scene.made() / "name", scene.registry / "a-name"
    ),
    "marker-a-link": lambda scene: _a_link_to_a_copy(
        _marker(scene.made()), scene.registry / "a-marker"
    ),
    "registry-another-users": _registry_another_users,
    "entry-another-users": lambda scene: _theirs_in_codex_mounts(scene, looked_up=[scene.made()]),
    "file-another-users": _file_another_users,
    "name-another-users": lambda scene: _theirs_in_codex_mounts(
        scene, opened=[scene.made() / "name"]
    ),
    "marker-another-users": lambda scene: _theirs_in_codex_mounts(
        scene, opened=[_marker(scene.made())]
    ),
}


@POSIX_ONLY
@pytest.mark.parametrize("case", list(_NO_LIVE_RECORD))
def test_an_empty_file_its_owner_may_write_that_codex_has_no_live_record_of_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from aisquare.services import store_broker

    registry = codex_registry(tmp_path, monkeypatch)
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    with ExitStack() as held:
        _NO_LIVE_RECORD[case](_Scene(registry, checkout / ".claude", tmp_path, monkeypatch, held))
        monkeypatch.setenv(store_broker.CALLER_ENV, "1")
        with store_broker.sandbox_mount_targets(checkout):
            assert ".claude" in source_file_hashes(checkout)


@POSIX_ONLY
@pytest.mark.parametrize("part", ["name", "marker"])
def test_a_fifo_in_codexs_record_is_turned_away_without_waiting_for_a_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    """A FIFO where Codex keeps a file's name or its owner's marker is no record of Codex's,
    and the brokered call goes on at once: it never waits for something to write it."""
    from aisquare.services import store_broker

    registry = codex_registry(tmp_path, monkeypatch)
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    entry = made_by_codex(registry, checkout / ".claude")
    fifo = entry / "name" if part == "name" else _marker(entry)
    fifo.unlink()
    _fifo(fifo)
    finished, waited = threading.Event(), threading.Event()

    def write_to_a_waiting_reader() -> None:
        if finished.wait(10):
            return
        waited.set()
        with suppress(OSError):
            writer = os.open(fifo, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0))
            finished.wait(60)
            os.close(writer)

    writing = threading.Thread(target=write_to_a_waiting_reader, daemon=True)
    writing.start()
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    try:
        with store_broker.sandbox_mount_targets(checkout):
            hashes = source_file_hashes(checkout)
    finally:
        finished.set()
        writing.join()
    assert not waited.is_set(), "the call waited 10 s on the FIFO"
    assert ".claude" in hashes


@POSIX_ONLY
def test_codex_reads_only_an_empty_regular_file_it_recorded_as_its_mount_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Codex adapter's answer holds on its own, whatever its caller has checked."""
    from aisquare.core.agent_adapters import codex_mounts

    registry = codex_registry(tmp_path, monkeypatch)
    made, with_content, fifo = (tmp_path / name for name in ("made", "with-content", "fifo"))
    for folder in (made, with_content, fifo):
        folder.mkdir()
    made_by_codex(registry, made / ".claude")
    made_by_codex(registry, with_content / ".claude")
    (with_content / ".claude").write_bytes(b"{}")
    _fifo(fifo / ".claude")
    codex_records(registry, fifo / ".claude")
    assert codex_mounts.mount_point(made / ".claude")
    assert not codex_mounts.mount_point(with_content / ".claude")
    assert not codex_mounts.mount_point(fifo / ".claude")


@POSIX_ONLY
def test_codexs_registry_is_read_under_the_real_tmp_whatever_tmpdir_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex keeps one registry for each user under the real ``/tmp``, so that sandboxes with
    temp folders of their own share it; rlx reads it there too."""
    from aisquare.core.agent_adapters import codex_mounts

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert codex_mounts.registry_root(1234) == (
        Path(os.path.realpath("/tmp")) / "codex-bwrap-synthetic-mount-targets-1234"
    )


@POSIX_ONLY
def test_codexs_record_of_a_path_its_sandbox_does_not_hold_read_only_makes_it_no_mount_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the paths a launch's sandbox holds read-only are read so (``launch_paths``):
    a recorded empty file anywhere else in the checkout is source."""
    from aisquare.services import store_broker

    registry = codex_registry(tmp_path, monkeypatch)
    checkout = _commit(tmp_path.resolve() / "checkout", {"app.py": "x = 1\n"})
    made_by_codex(registry, checkout / "notes.txt")
    monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    with store_broker.sandbox_mount_targets(checkout):
        assert "notes.txt" in source_file_hashes(checkout)
