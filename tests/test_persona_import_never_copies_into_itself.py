"""``persona import`` never copies into itself or fills a disk (SL-1).

A folder that holds rlx's home, with a SKILL.md in it (``~`` with a ``~/SKILL.md``), was read as
a plain skill and copied whole into ``~/.rlx/personas/.<name>.new-<hex>``: inside the folder
being copied, so ``copytree`` walked into its own output, again and again, five levels deep,
1.19 million files and 91 GB, until the copy failed. Its cleanup, ``rmtree(...,
ignore_errors=True)``, then left all of it behind and said nothing.

Now: a source that is or holds a home (the person's, or rlx's, in use or not) is refused; so is
a copy written inside the folder it copies, and one that would replace the folder its source
lies in; a copy past ``COPY_MAX_FILES`` files and folders or ``COPY_MAX_BYTES`` bytes is refused,
saying which, before anything is written, and at copy time should the tree grow after it was
counted. A copy that fails anyway is removed deepest first, read-only folders and paths past
the system's limit included, and what could not be removed is named. ``rlx tidy`` frees a
staging folder left an hour, never a live one.

Every home here is the test's own scratch folder (the suite's ``HOME`` and ``AISQUARE_HOME``, or
folders under ``tmp_path``): no real home is ever read or copied.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.core import paths
from aisquare.core.personas import PersonaError
from aisquare.services import personas as service
from aisquare.services import tidy
from tests import test_persona_cli as cli_suite
from tests.fsperms import can_symlink

# The CLI suite's fixture, bound here so pytest finds it for this module's tests: no test reads
# the developer's Claude skills, and each runs in a folder of its own.
claude_dir = cli_suite.claude_dir

HOUR = timedelta(hours=1)


def _skill_md(name: str) -> str:
    return f"---\nname: {name}\ndescription: A skill for tests.\n---\nWork carefully.\n"


def _folder_with_a_skill_md(folder: Path, name: str = "box") -> Path:
    """``folder`` holding a valid SKILL.md, as a home with a ``~/SKILL.md`` in it does."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(_skill_md(name), encoding="utf-8")
    (folder / "notes.txt").write_text("not a skill's file\n", encoding="utf-8")
    return folder


def _user_layer() -> Path:
    return paths.personas_dir()


def _import(source: Path, *, name: str | None = None, force: bool = False) -> Any:
    return service.import_source(
        str(source),
        layer="user",
        root=None,
        name=name,
        force=force,
        llm="never",
        condense=False,
        engine=None,
        model=None,
        confirm=lambda _draft: False,
    )


def _staged(folder: Path) -> list[str]:
    """The staging folders a copy left in ``folder``."""
    if not folder.is_dir():
        return []
    return sorted(entry.name for entry in folder.iterdir() if ".new-" in entry.name)


def _nothing_written() -> bool:
    user = _user_layer()
    return not user.exists() or not any(user.iterdir())


# --- 1. a source that is or holds a home ----------------------------------------------------


def test_your_home_folder_with_a_skill_md_is_refused_and_nothing_is_written() -> None:
    home = _folder_with_a_skill_md(Path.home())  # the test's own HOME, a scratch folder

    with pytest.raises(PersonaError) as caught:
        _import(home)

    assert caught.value.code == "source_is_a_home"
    assert caught.value.rule.startswith("this is your home folder, not a skill")
    assert _nothing_written()


def test_a_folder_that_holds_your_home_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = _folder_with_a_skill_md(tmp_path / "box")
    home = box / "me"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    with pytest.raises(PersonaError) as caught:
        _import(box)

    assert caught.value.code == "source_is_a_home"
    assert f"this folder holds your home folder ({home.resolve()})" in caught.value.rule
    assert _nothing_written()


def test_a_folder_that_holds_rlx_home_in_use_is_refused_before_a_byte_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reported shape: the copy's own destination, rlx's home, inside the source."""
    box = _folder_with_a_skill_md(tmp_path / "box")
    home = box / "rlx-home"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(home))

    with pytest.raises(PersonaError) as caught:
        _import(box)

    assert caught.value.code == "source_is_a_home"
    assert f"this folder holds rlx's home ({home})" in caught.value.rule
    assert not home.exists(), "nothing was made, not even the personas folder"


def test_rlx_default_home_is_refused_while_another_home_is_in_use() -> None:
    """``~/.rlx`` is a home rlx can see even while ``AISQUARE_HOME`` names another (the suite's)."""
    default = _folder_with_a_skill_md(Path.home() / paths.HOME_NAME)

    with pytest.raises(PersonaError) as caught:
        _import(default)

    assert caught.value.code == "source_is_a_home"
    assert caught.value.rule.startswith("this is rlx's home, not a skill")
    assert _nothing_written()


def test_the_cli_says_so_in_one_line_under_json(runner: CliRunner) -> None:
    home = _folder_with_a_skill_md(Path.home())

    code, payload = cli_suite._json(runner, "import", str(home))

    assert code == 1
    assert payload["error"] == "source_is_a_home"
    assert "Import the skill's own folder" in payload["detail"]
    assert _nothing_written()


# --- 2. a copy written inside what it copies -------------------------------------------------


def test_a_personas_folder_linked_inside_the_source_is_refused_naming_both(
    tmp_path: Path,
) -> None:
    """No home is in the source, but your personas folder, a link to your dotfiles, resolves
    inside it: the copy would be written inside what it copies."""
    kit = _folder_with_a_skill_md(tmp_path / "dotfiles" / "kit")
    (kit / "personas").mkdir()
    user = _user_layer()
    user.parent.mkdir(parents=True, exist_ok=True)
    try:
        user.symlink_to(kit / "personas", target_is_directory=True)
    except (OSError, NotImplementedError):
        if can_symlink():
            raise
        pytest.skip("this machine cannot create a symbolic link")

    with pytest.raises(PersonaError) as caught:
        _import(kit)

    assert caught.value.code == "copy_into_itself"
    assert str(caught.value).startswith(f"{kit}: the copy would be written inside the folder")
    assert f"({user}, which is {(kit / 'personas').resolve()}, is inside it)" in caught.value.rule
    assert list((kit / "personas").iterdir()) == []


def test_an_export_into_the_persona_itself_is_refused(tmp_path: Path) -> None:
    _import(cli_suite._skill(tmp_path / "skills", "helper"))
    persona = _user_layer() / "helper"
    before = cli_suite._tree(persona)

    with pytest.raises(PersonaError) as caught:
        service.export("helper", root=None, to=persona, skill=None, force=False)

    assert caught.value.code == "copy_into_itself"
    assert f"({persona} is inside it)" in caught.value.rule
    assert cli_suite._tree(persona) == before
    assert _staged(persona) == []


def test_a_source_inside_the_persona_it_would_replace_is_refused(tmp_path: Path) -> None:
    _import(cli_suite._skill(tmp_path / "skills", "helper"))
    persona = _user_layer() / "helper"
    inner = cli_suite._skill(persona, "inner")
    before = cli_suite._tree(persona)

    with pytest.raises(PersonaError) as caught:
        _import(inner, name="helper", force=True)

    assert caught.value.code == "copy_into_itself"
    assert (
        caught.value.rule
        == f"it lies inside {persona}, which this would replace: copy it out of there first"
    )
    assert cli_suite._tree(persona) == before


def test_a_persona_imported_onto_itself_is_no_such_case(tmp_path: Path) -> None:
    """The refusals are exact: the same folder, under ``--force``, is copied as before."""
    _import(cli_suite._skill(tmp_path / "skills", "helper", files={"refs/a.md": b"a\n"}))
    persona = _user_layer() / "helper"
    before = cli_suite._tree(persona)

    result = _import(persona, force=True)

    assert result.replaced and cli_suite._tree(persona) == before
    assert set(before) == {"SKILL.md", "refs/a.md"}


# --- 3. the caps ------------------------------------------------------------------------------


def test_a_copy_past_the_file_cap_is_refused_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "COPY_MAX_FILES", 3)
    source = cli_suite._skill(
        tmp_path / "skills", "helper", files={f"refs/{n}.md": b"x\n" for n in range(3)}
    )

    with pytest.raises(PersonaError) as caught:
        _import(source)

    assert caught.value.code == "source_too_large"
    assert caught.value.rule.startswith("it holds more than 3 files and folders")
    assert _nothing_written()


def test_a_copy_past_the_byte_cap_is_refused_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "COPY_MAX_BYTES", 1024 * 1024)
    source = cli_suite._skill(
        tmp_path / "skills", "helper", files={"assets/big.bin": b"\0" * (1024 * 1024 + 1)}
    )

    with pytest.raises(PersonaError) as caught:
        _import(source)

    assert caught.value.code == "source_too_large"
    assert caught.value.rule.startswith("its files come to more than 1 MB")
    assert _nothing_written()


def test_a_tree_that_grows_past_the_cap_after_its_count_is_stopped_mid_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count before the copy is passed (stood in for here); the copy keeps its own count,
    stops at the cap, and its staging folder is gone."""
    monkeypatch.setattr(service, "COPY_MAX_FILES", 3)
    monkeypatch.setattr(service._Budget, "of", classmethod(lambda cls, origin, **_: None))
    source = cli_suite._skill(
        tmp_path / "skills", "helper", files={f"refs/{n}.md": b"x\n" for n in range(3)}
    )

    with pytest.raises(PersonaError) as caught:
        _import(source)

    assert caught.value.code == "source_too_large"
    assert _staged(_user_layer()) == [] and not (_user_layer() / "helper").exists()


# --- 4. a copy that fails midway --------------------------------------------------------------


def _read_only_refs(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """A skill whose ``refs`` folder is read-only, as a home's module caches are: a copy keeps
    its source's modes, and ``rmtree(..., ignore_errors=True)`` stopped there, silently."""
    source = cli_suite._skill(tmp_path / "skills", "helper", files=files)
    os.chmod(source / "refs", stat.S_IRUSR | stat.S_IXUSR)
    return source


def _disk_full_after_the_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The import fails once its files are copied, before it is published: the disk full as
    its sidecar is written."""

    def full(directory: Path, **_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(directory))

    monkeypatch.setattr(service, "_write_provenance", full)


def test_a_copy_that_fails_midway_leaves_no_staging_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _read_only_refs(tmp_path, {f"refs/{n}.md": b"x\n" for n in range(4)})
    _disk_full_after_the_copy(monkeypatch)

    with pytest.raises(OSError, match="No space left on device"):
        _import(source)

    assert _staged(_user_layer()) == []
    assert not (_user_layer() / "helper").exists()


def test_what_a_failed_copy_could_not_remove_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _read_only_refs(tmp_path, {"refs/a.md": b"a\n", "stuck.md": b"x\n"})
    _disk_full_after_the_copy(monkeypatch)
    real_unlink = os.unlink

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.basename(os.fspath(path)) == "stuck.md":
            raise PermissionError(errno.EPERM, "Operation not permitted", os.fspath(path))
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)

    with pytest.raises(PersonaError) as caught:
        _import(source)

    monkeypatch.setattr(os, "unlink", real_unlink)
    (staged,) = _staged(_user_layer())
    where = _user_layer() / staged
    assert caught.value.code == "staging_left"
    assert caught.value.rule == (
        f"{where}: No space left on device; and the copy it began could not all be removed "
        f"from {where}: still there: {where / 'stuck.md'}"
    )
    assert not (where / "refs").exists(), "the read-only folder went"


def test_a_copys_error_list_is_said_in_one_line() -> None:
    """``copytree`` keeps one entry per file it could not copy: a million in a copy of a home."""
    errors = [(f"/src/{n}", f"/dst/{n}", "[Errno 63] File name too long") for n in range(3)]

    said = service._reason(shutil.Error(errors))

    assert said == "3 files could not be copied (the first: /src/0: [Errno 63] File name too long)"


@pytest.mark.skipif(sys.platform == "win32", reason="no descriptor-relative removal on Windows")
def test_a_failed_copy_nested_past_the_path_limit_is_removed_whole(tmp_path: Path) -> None:
    """The 91 GB copy nested past the system's path limit: such a path cannot be spelled whole,
    so it is removed by each entry's name in its folder. A read-only folder at the bottom too."""
    if sys.platform == "win32":  # mypy narrows on this, not on the skipif that keeps it off
        pytest.skip("no descriptor-relative removal on Windows")
    limit = max(os.pathconf(tmp_path, "PC_PATH_MAX"), 1024)
    segment = "nested-" + "n" * 24
    depth = limit // (len(segment) + 1) + 8

    def fill(staged: Path) -> None:
        fd = os.open(staged, os.O_RDONLY)
        try:
            for _ in range(depth):
                os.mkdir(segment, dir_fd=fd)
                inner = os.open(segment, os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = inner
            leaf = os.open("leaf.txt", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd)
            os.close(leaf)
            os.fchmod(fd, stat.S_IRUSR | stat.S_IXUSR)
        finally:
            os.close(fd)
        raise OSError(errno.ENAMETOOLONG, "File name too long")

    dest = _user_layer() / "helper"
    with pytest.raises(OSError, match="File name too long"):
        service._publish(dest, fill)

    assert len(str(dest)) + depth * (len(segment) + 1) > limit, "the tree went past the limit"
    assert _staged(_user_layer()) == []
    assert not dest.exists()


# --- 5. rlx tidy frees a staging folder left behind -----------------------------------------


def _aged(path: Path, ago: timedelta) -> None:
    when = time.time() - ago.total_seconds()
    for here, dirs, files in os.walk(path, topdown=False):
        for name in (*files, *dirs):
            os.utime(Path(here) / name, (when, when), follow_symlinks=False)
    os.utime(path, (when, when))


@pytest.mark.skipif(
    sys.platform == "win32", reason="rlx tidy deletes nothing on native Windows (tidy.DELETES)"
)
def test_tidy_frees_a_staging_folder_left_an_hour_and_keeps_a_live_one() -> None:
    user = _user_layer()
    drafts = user / service.DRAFTS_DIR
    retry = drafts / service._RETRY_DIR
    retry.mkdir(parents=True)
    left = [service._staging_dir(folder, ".helper.new-") for folder in (user, drafts, retry)]
    for staged in left:
        (staged / "refs").mkdir()
        (staged / "refs" / "half.md").write_text("half a copy\n", encoding="utf-8")
    live = service._staging_dir(user, ".other.new-")
    (live / "SKILL.md").write_text("a copy under way\n", encoding="utf-8")
    persona = user / "helper"
    persona.mkdir()
    (persona / "SKILL.md").write_text(_skill_md("helper"), encoding="utf-8")
    other_names = [user / ".helper.old-abcd1234", user / ".helper.new-notahexname"]
    for path in other_names:
        path.mkdir()
    clones = service._staging_dir(user, ".home.new-")  # a copy of a folder that held clones
    (clones / "code" / "repo" / ".git").mkdir(parents=True)
    for path in (*left, persona, *other_names, clones):
        _aged(path, 2 * HOUR)
    _aged(live, HOUR / 2)  # moved half an hour ago: a copy may still be under way

    made = tidy.plan()

    assert {item.path: item.rule for item in made.items} == {
        staged.resolve(): tidy.PERSONA_STAGING for staged in left
    }
    assert [(k.path, k.why) for k in made.kept] == [(clones.resolve(), tidy.STAGING_KEPT)]
    report = tidy.apply(made)
    assert sorted(item.path for item in report.freed) == sorted(s.resolve() for s in left)
    assert not any(staged.exists() for staged in left)
    assert live.is_dir() and persona.is_dir() and all(path.is_dir() for path in other_names)
    assert (clones / "code" / "repo" / ".git").is_dir()
    said = tidy.receipt_text(tidy._pass_report(datetime.now(UTC), report))
    assert said.endswith(": 3 persona copies left behind"), said
