"""#19, SP3: the Windows logon task's XML, and what ``schtasks /Query /XML`` says read back."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET

import pytest

from aisquare.services.logon_task import (
    NAMESPACE,
    LogonTask,
    read_task,
    task_names,
    task_xml,
    words,
)

RLXD = r"C:\Users\Ana & Zoë\.local\bin\rlxd.exe"
USER = r"DESK\Ana & Zoë"


def _said(body: bytes) -> ET.Element:
    text = body.decode("utf-16")
    return ET.fromstring(text[text.index("<Task") :])


def _at(root: ET.Element, path: str) -> str | None:
    return root.findtext("/".join(f"{{{NAMESPACE}}}{name}" for name in path.split("/")))


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("Triggers/LogonTrigger/UserId", USER),
        ("Principals/Principal/UserId", USER),
        ("Principals/Principal/LogonType", "InteractiveToken"),
        ("Principals/Principal/RunLevel", "LeastPrivilege"),
        ("Settings/Hidden", "true"),
        ("Settings/Enabled", "true"),
        ("Settings/AllowStartOnDemand", "true"),
        ("Settings/DisallowStartIfOnBatteries", "false"),
        ("Settings/StopIfGoingOnBatteries", "false"),
        ("Settings/RestartOnFailure/Interval", "PT1M"),
        ("Settings/RestartOnFailure/Count", "3"),
        ("Settings/ExecutionTimeLimit", "PT0S"),
        ("Settings/MultipleInstancesPolicy", "IgnoreNew"),
        ("Settings/Priority", "5"),
        ("Actions/Exec/Command", RLXD),
        ("Actions/Exec/Arguments", "serve --at-login"),
    ],
)
def test_the_task_says_what_the_contract_asks(path: str, value: str) -> None:
    """For this user alone, while signed in, with no password, no elevation and no window in the
    list; on battery too, started again after a failure, with no time limit and no second copy;
    and at normal priority, which rlxd's agents are started at."""
    assert _at(_said(task_xml([RLXD, "serve", "--at-login"], user=USER)), path) == value


def test_the_file_is_utf_16_as_it_says_it_is() -> None:
    body = task_xml([RLXD, "serve"], user=USER)
    assert body[:2] in (b"\xff\xfe", b"\xfe\xff")
    assert body.decode("utf-16").startswith('<?xml version="1.0" encoding="UTF-16"?>\r\n')


def test_a_task_reads_back_from_its_file_and_from_what_schtasks_prints() -> None:
    body = task_xml([RLXD, "serve", "--at-login"], user=USER)
    task = LogonTask(RLXD, "serve --at-login", enabled=True)
    assert read_task(body) == task
    printed = body.decode("utf-16").replace("\r\n", "\n")
    assert read_task("\n" + printed + "\n") == task


@pytest.mark.parametrize("which", ["the task", "its trigger"])
def test_a_task_turned_off_in_task_scheduler_reads_as_off(which: str) -> None:
    text = task_xml([RLXD, "serve"], user=USER).decode("utf-16")
    on = "<Enabled>true</Enabled>"
    trigger = text.index(on)
    at = trigger if which == "its trigger" else text.index(on, trigger + 1)
    off = text[:at] + "<Enabled>false</Enabled>" + text[at + len(on) :]
    task = read_task(off)
    assert task is not None and task.enabled is False


def test_a_task_that_names_no_enabled_is_on() -> None:
    text = task_xml([RLXD, "serve"], user=USER).decode("utf-16")
    task = read_task(text.replace("<Enabled>true</Enabled>", ""))
    assert task is not None and task.enabled is True


@pytest.mark.parametrize(
    "said",
    ["", "ERROR: The system cannot find the file specified.", "<Task>", "<Task/>", b"\x00"],
)
def test_anything_else_is_no_task(said: str | bytes) -> None:
    assert read_task(said) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["serve", "--at-login"],
        ["serve", "--env", r"RLX_HOME=C:\Users\Ana B\.rlx", "--env", "CODEX_HOME=D:\\c\\"],
        ["a b", "", 'say "hi"', "back\\", 'x\\"y', "tab\tbed", "end\\\\ "],
    ],
)
def test_the_arguments_read_back_as_they_were_written(argv: list[str]) -> None:
    assert words(subprocess.list2cmdline(argv)) == argv


def test_the_tasks_of_the_top_folder_are_listed_by_name() -> None:
    listing = (
        '"\\rlx","N/A","Ready"\n'
        '"\\Microsoft\\Windows\\Defrag\\ScheduledDefrag","N/A","Ready"\n'
        '"\\rlx-0a1b2c3d","13/12/2026 09:00:00","Disabled"\n'
        "INFO: something else\n"
    )
    assert task_names(listing) == ["rlx", "rlx-0a1b2c3d"]


def test_a_task_can_be_written_turned_off() -> None:
    task = read_task(task_xml([RLXD, "serve"], user=USER, enabled=False))
    assert task is not None and task.enabled is False
