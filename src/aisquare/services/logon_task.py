"""The Windows logon task's text (#19, SP3; handoff addendum 7.2): the task XML rlx gives
``schtasks /Create /XML``, and what ``schtasks /Query /XML`` says read back. Text alone: which
home, which user and every ``schtasks`` run are ``services.service_login``'s.

The task is this user's own: it starts ``rlxd serve --at-login`` as they sign in, only while
they are signed in (``InteractiveToken``: no password is stored), with no elevation, and is
hidden in Task Scheduler's list. What it says that ``schtasks``'s options cannot:

- it starts and goes on running on battery;
- an rlxd that ends in failure is started again, 3 times, a minute apart (launchd's
  ``KeepAlive`` and systemd's ``Restart=``); one that ends well is not;
- it runs for as long as it likes (``PT0S``; a task is ended after 3 days otherwise);
- a second start while it runs is ignored;
- at normal priority. A task runs below normal (7) unless told, and so would every agent and
  run rlxd starts, as a process is started at its starter's.
"""

from __future__ import annotations

import re
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape

NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
DESCRIPTION = "Starts rlx when you sign in. rlx's Settings turns it on and off."
RESTARTS = 3
RESTART_EVERY = "PT1M"
NORMAL_PRIORITY = 5
"""Task Scheduler's 4 to 6 are the normal priority class; its own default, 7, is below it."""


_TOP_FOLDERS = re.compile(r'^"\\([^"\\]+)"', re.MULTILINE)
"""A line of ``schtasks``'s CSV for a task in the top folder: its first field is ``\\name``, and no
task's name holds a quote or a backslash, as it is a file's."""


@dataclass(frozen=True)
class LogonTask:
    """A task as Task Scheduler has it: what it runs, and whether it will."""

    command: str
    arguments: str
    enabled: bool
    """``False`` once it, or its one trigger, is turned off in Task Scheduler."""


def task_xml(argv: Sequence[str], *, user: str, enabled: bool = True) -> bytes:
    """The task that runs ``argv`` as ``user`` (``DOMAIN\\name``) signs in, as the file
    ``schtasks /Create /XML`` reads: UTF-16 with its mark, which it takes for any path.
    ``enabled`` off for one the person turned off in Task Scheduler, which a rewrite keeps off.

    The trigger names the user too: one for whoever signs in is an administrator's to make."""
    program, *words = argv
    who, command = escape(user), escape(program)
    arguments = escape(subprocess.list2cmdline(words))
    text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{NAMESPACE}">
  <RegistrationInfo>
    <Description>{escape(DESCRIPTION)}</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{who}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{who}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>{"true" if enabled else "false"}</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>{NORMAL_PRIORITY}</Priority>
    <RestartOnFailure>
      <Interval>{RESTART_EVERY}</Interval>
      <Count>{RESTARTS}</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""
    return text.replace("\n", "\r\n").encode("utf-16")


def read_task(said: str | bytes) -> LogonTask | None:
    """The task in ``said``, a file :func:`task_xml` wrote or what ``schtasks /Query /XML``
    printed; ``None`` for anything else, a task with no program of its own included. An
    ``Enabled`` it does not name is on, as Task Scheduler reads it."""
    try:
        text = said.decode("utf-16") if isinstance(said, bytes) else said
        # The declaration names the file's encoding, and this is text already.
        start = text.index("<Task")
        root = ET.fromstring(text[start:])
    except (ET.ParseError, UnicodeDecodeError, ValueError):
        return None

    def found(path: str) -> str | None:
        element = root.find("/".join(f"{{{NAMESPACE}}}{name}" for name in path.split("/")))
        return None if element is None else (element.text or "").strip()

    command = found("Actions/Exec/Command")
    if not command:
        return None
    switches = (found("Settings/Enabled"), found("Triggers/LogonTrigger/Enabled"))
    enabled = all(said is None or said.lower() in ("true", "1") for said in switches)
    return LogonTask(command, found("Actions/Exec/Arguments") or "", enabled)


def words(arguments: str) -> list[str]:
    """The arguments a Windows program reads from the line ``arguments``, as the C runtime
    splits them: what :func:`subprocess.list2cmdline` wrote, read back. A quote opens or closes
    a quoted part; ``2n`` backslashes before one are ``n``, and one more makes it a letter."""
    found: list[str] = []
    word, started, quoted, slashes = "", False, False, 0
    for letter in arguments:
        if letter == "\\":
            slashes, started = slashes + 1, True
            continue
        if letter == '"':
            word += "\\" * (slashes // 2)
            if slashes % 2:
                word += '"'
            else:
                quoted = not quoted
            slashes, started = 0, True
            continue
        word, slashes = word + "\\" * slashes, 0
        if letter in " \t" and not quoted:
            if started:
                found.append(word)
            word, started = "", False
            continue
        word, started = word + letter, True
    word += "\\" * slashes
    return [*found, word] if started else found


def task_names(listing: str) -> list[str]:
    """The tasks in the top folder that ``schtasks /Query /FO CSV /NH`` lists, by name."""
    return _TOP_FOLDERS.findall(listing)


__all__ = ["LogonTask", "read_task", "task_names", "task_xml", "words"]
