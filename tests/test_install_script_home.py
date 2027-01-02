"""install.sh asks where rlx keeps its files: once, on a machine rlx has never set up (0.10.8).

The whole script runs here as ``curl … | sh`` runs it, at a terminal of the test's own, against a
machine of stubs (``tests/test_install_script_functions.py``'s kit). The stub ``aisquare`` writes
down each call, so a test reads which folder reached rlx, and that it did before ``init``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

if sys.platform == "win32":  # pragma: no cover - the POSIX installer's own tests
    pytest.skip("install.sh is a POSIX shell script", allow_module_level=True)

from tests.test_install_script_functions import (
    _DOCTOR_PAYLOAD,
    SCRIPT,
    SH,
    _piped_into_sh_with_a_terminal,
    base_path,
    stub_dir,
)

FLAGS = ["--no-project", "--no-agent", "--no-system-deps", "--no-service", "--offline", "--force"]
QUESTION = "Where should rlx keep its files?"
REFUSED = "this disk cannot keep your sign-ins private. It is formatted as exFAT."


@dataclass
class Fresh:
    """A machine of stubs with no rlx home."""

    home: Path
    path: str
    calls_file: Path
    disks: Path
    """A folder that stands for the place where disks are attached."""
    refuses: Path
    """rlx refuses the folders named here, one a line, as it does a disk that will not do."""

    def calls(self, word: str) -> list[str]:
        if not self.calls_file.exists():
            return []
        lines = self.calls_file.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if word in line and "--help" not in line]

    def typed(self, answer: str, *flags: str) -> str:
        """The installer's words, with ``answer`` typed at its terminal."""
        return _piped_into_sh_with_a_terminal(
            answer, path=self.path, home=self.home, extra=[*FLAGS, *flags]
        )

    def unattended(self, *flags: str) -> subprocess.CompletedProcess[str]:
        """The installer with no terminal at all, as a setup script runs it."""
        environment = {
            **os.environ,
            "PATH": self.path,
            "HOME": str(self.home),
            "NO_COLOR": "1",
            "AISQUARE_INSTALL_LIB": "0",
            "AISQUARE_INSTALL_VERSION": "",
            "AISQUARE_INSTALL_NO_HANDOFF": "1",
        }
        return subprocess.run(
            [SH, "-s", "--", *FLAGS, *flags],
            input=SCRIPT.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            env=environment,
            timeout=120,
            start_new_session=True,
        )


@pytest.fixture
def fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fresh:
    for name in ("RLX_HOME", "AISQUARE_HOME"):
        monkeypatch.delenv(name, raising=False)
    calls, refuses = tmp_path / "calls", tmp_path / "refuses"
    refuses.write_text("", encoding="utf-8")
    bin_dir = stub_dir(tmp_path, "bin", "curl", "asq")
    stub_dir(tmp_path, "bin", "uv", body='[ "$1" = --version ] && echo "uv 0.12.3 (stub)"\nexit 0')
    stub_dir(
        tmp_path,
        "bin",
        "aisquare",
        body=f'''printf '%s\\n' "$*" >> "{calls}"
case "$1 $2" in
  "--version ") echo "aisquare 0.10.8" ;;
  "--json doctor") printf '%s' '{_DOCTOR_PAYLOAD}' ;;
  "--json init") printf '%s' '{{"first_run":false}}' ;;
  "move-home --to")
    case "$*" in *--help) exit 0 ;; esac
    if grep -qxF -e "$3" "{refuses}"; then echo "✗ {REFUSED}" >&2; exit 1; fi
    echo "rlx keeps its files in $3/rlx-home. ~/.rlx leads there."
    ;;
esac
exit 0''',
    )
    home, disks = tmp_path / "home", tmp_path / "disks"
    home.mkdir()
    (disks / "my ssd").mkdir(parents=True)
    return Fresh(home, f"{bin_dir}:{base_path(tmp_path)}", calls, disks, refuses)


# --- the question ---------------------------------------------------------------------------------


def test_enter_keeps_the_default(fresh: Fresh) -> None:
    said = fresh.typed("\nn\n")

    assert said.count(QUESTION) == 1, said
    assert "Folder [~/.rlx]: " in said
    assert fresh.calls("move-home") == [], "nothing to tell rlx: ~/.rlx is where it goes"
    assert "ask      where" not in said, "it has asked: the plan does not say that it will"
    assert len(fresh.calls("init")) == 1, said


def test_a_folder_named_goes_to_rlx_before_anything_is_written_into_a_home(fresh: Fresh) -> None:
    folder = fresh.disks / "my ssd"

    said = fresh.typed(f"{folder}\nn\n".replace(" ", "\\ "))

    assert said.count(QUESTION) == 1, said
    assert fresh.calls("move-home") == [f"move-home --to {folder}"], said
    every = [line for line in fresh.calls("") if line.startswith(("move-home", "--json init"))]
    assert every[0].startswith("move-home") and every[1].startswith("--json init"), every
    assert f"keep     rlx's files in {folder}/rlx-home (~/.rlx leads there)" in said
    assert f"rlx keeps its files in {folder}/rlx-home. ~/.rlx leads there." in said


@pytest.mark.parametrize(
    "spell",
    [
        lambda folder: str(folder).replace(" ", "\\ "),
        lambda folder: f"'{folder}'",
        lambda folder: f'"{folder}"',
        lambda folder: str(folder),
        lambda folder: f"{folder}/",
    ],
    ids=["dropped", "quoted", "double-quoted", "plain", "a-slash-after"],
)
def test_a_folder_is_read_as_a_person_or_a_terminal_writes_it(
    fresh: Fresh, spell: Callable[[Path], str]
) -> None:
    folder = fresh.disks / "my ssd"

    said = fresh.typed(f"{spell(folder)}\nn\n")

    assert fresh.calls("move-home") == [f"move-home --to {folder}"], said


def test_a_tilde_is_the_person_s_own_folder(fresh: Fresh) -> None:
    said = fresh.typed("~/big\nn\n")

    assert fresh.calls("move-home") == [f"move-home --to {fresh.home}/big"], said


def test_what_cannot_be_a_folder_is_said_and_asked_again(fresh: Fresh) -> None:
    (fresh.disks / "notes.txt").write_text("x", encoding="utf-8")
    answers = ["big", f"{fresh.disks}/gone/rlx", f"{fresh.disks}/notes.txt", ""]

    said = fresh.typed("".join(f"{answer}\n" for answer in answers) + "n\n")

    assert "big is not a whole path: start it with / or ~." in said
    assert f"{fresh.disks}/gone is not there. Is the disk connected?" in said
    assert f"{fresh.disks}/notes.txt is a file, not a folder." in said
    assert said.count("Folder [~/.rlx]: ") == 4, said
    assert fresh.calls("move-home") == [], "Enter at last: the default"


def test_a_disk_rlx_refuses_is_asked_again_with_its_reason(fresh: Fresh) -> None:
    folder = fresh.disks / "my ssd"
    fresh.refuses.write_text(f"{folder}\n", encoding="utf-8")

    said = fresh.typed(f"'{folder}'\n{fresh.disks}\nn\n")

    assert REFUSED in said
    assert fresh.calls("move-home") == [f"move-home --to {folder}", f"move-home --to {fresh.disks}"]
    assert len(fresh.calls("init")) == 1, said


# --- no question ----------------------------------------------------------------------------------


@pytest.mark.parametrize("there", [".rlx", ".aisquare"])
def test_a_machine_with_a_home_is_not_asked(fresh: Fresh, there: str) -> None:
    (fresh.home / there).mkdir()

    said = fresh.typed("n\n")

    assert QUESTION not in said, said
    assert fresh.calls("move-home") == []


@pytest.mark.parametrize("variable", ["RLX_HOME", "AISQUARE_HOME"])
def test_a_variable_that_names_the_home_is_not_asked_about(
    fresh: Fresh, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, str(fresh.home / "mine"))

    assert QUESTION not in fresh.typed("n\n")


def test_yes_and_a_dry_run_ask_nothing(fresh: Fresh) -> None:
    assert QUESTION not in fresh.typed("", "--yes")
    dry = fresh.typed("", "--dry-run")
    assert QUESTION not in dry
    assert "ask      where rlx keeps its files (default: ~/.rlx)" in dry, dry


def test_with_no_terminal_nothing_is_asked_and_the_default_stays(fresh: Fresh) -> None:
    run = fresh.unattended()

    assert run.returncode == 0, run.stdout + run.stderr
    assert QUESTION not in run.stdout + run.stderr
    assert fresh.calls("move-home") == [] and len(fresh.calls("init")) == 1


def test_a_home_whose_disk_is_away_stops_the_run_before_it_changes_anything(fresh: Fresh) -> None:
    """A link that leads nowhere is a home, never a new machine."""
    (fresh.home / ".rlx").symlink_to(fresh.disks / "gone" / "rlx-home")

    run = fresh.unattended("--yes")

    assert run.returncode == 1
    assert (
        f"rlx keeps its files in {fresh.disks}/gone/rlx-home, which cannot be reached now. "
        "Connect that disk, then run this again. Nothing was changed." in run.stderr
    ), run.stderr
    assert fresh.calls("init") == [] and fresh.calls("move-home") == []


# --- --home ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("glued", [False, True], ids=["two-words", "one-word"])
def test_home_names_the_folder_with_no_question(fresh: Fresh, glued: bool) -> None:
    folder = fresh.disks / "my ssd"
    flags = [f"--home={folder}"] if glued else ["--home", str(folder)]

    run = fresh.unattended("--yes", *flags)

    assert run.returncode == 0, run.stdout + run.stderr
    assert fresh.calls("move-home") == [f"move-home --to {folder}"]
    assert QUESTION not in fresh.typed("n\n", *flags)


def test_home_that_will_not_do_stops_the_run(fresh: Fresh) -> None:
    gone = fresh.unattended("--home", f"{fresh.disks}/gone/rlx")
    assert gone.returncode == 1 and "Nothing was changed." in gone.stderr, gone.stderr
    assert fresh.calls("") == [], "refused before anything ran"

    fresh.refuses.write_text(f"{fresh.disks}\n", encoding="utf-8")
    refused = fresh.unattended("--home", str(fresh.disks))
    assert refused.returncode == 1 and REFUSED in refused.stdout, refused.stdout
    assert fresh.calls("init") == [], "no home in the default place the person did not ask for"


def test_home_is_refused_over_a_home_that_is_there_and_taken_again_for_the_same_place(
    fresh: Fresh,
) -> None:
    here = fresh.disks / "my ssd" / "rlx-home"
    here.mkdir()
    (fresh.home / ".rlx").symlink_to(here)

    other = fresh.unattended("--home", str(fresh.disks))
    same = fresh.unattended("--home", str(here.parent))

    assert other.returncode == 1 and "rlx's files are in ~/.rlx already." in other.stderr
    assert same.returncode == 0, same.stdout + same.stderr
    assert fresh.calls("move-home") == []


def test_home_with_an_rlx_that_cannot_do_it_says_so(fresh: Fresh) -> None:
    stub = Path(fresh.path.split(":", 1)[0]) / "aisquare"
    body = stub.read_text(encoding="utf-8")
    stub.write_text(body.replace("*--help) exit 0", "*--help) exit 2"), encoding="utf-8")

    run = fresh.unattended("--home", str(fresh.disks))

    assert run.returncode == 1 and "0.10.8 and newer can" in run.stderr, run.stderr
    assert fresh.calls("init") == []


def test_the_real_rlx_takes_the_folder_the_installer_hands_it(
    fresh: Fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two halves together: the option's name, its words and what it leaves."""
    stub = Path(fresh.path.split(":", 1)[0]) / "aisquare"
    real = (
        f'case "$1" in move-home) exec "{sys.executable}" -c '
        "'from aisquare.cli.app import main; main()' \"$@\" ;; esac\n"
    )
    body = stub.read_text(encoding="utf-8")
    stub.write_text(body.replace('case "$1 $2" in', real + 'case "$1 $2" in', 1), encoding="utf-8")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("AISQUARE_NO_TELEMETRY", "1")
    folder = fresh.disks / "my ssd"

    run = fresh.unattended("--yes", "--home", str(folder))

    assert run.returncode == 0, run.stdout + run.stderr
    link = fresh.home / ".rlx"
    assert link.is_symlink() and link.resolve() == (folder / "rlx-home").resolve()
    assert (fresh.home / ".rlx-place.json").is_file()
