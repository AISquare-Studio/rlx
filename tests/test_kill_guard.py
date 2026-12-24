"""An agent rlx starts cannot kill by name or pattern (PK1).

One agent's pattern kill once matched far more than it meant to and ended the other agents on
the machine. Two layers keep that from any agent rlx starts, and a person's own shell is never
touched: Claude Code's deny rules in every launch's ``--disallowedTools``
(``kill_guard.DENY_RULES``), and rlx's own ``PreToolUse`` hook (``core.kill_guard``) in the
launch's ``--settings``, which reads the command line as a shell would, refuses with the safe
way in one line, and fails closed on what it cannot read.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import typer
from typer.core import TyperOption

from aisquare.cli.app import app
from aisquare.core import harness, kill_guard
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.claude_code import (
    KILL_GUARD_MATCHER,
    KILL_GUARD_TIMEOUT_SECONDS,
    KILL_GUARD_WITHHELD,
    ClaudeCodeAdapter,
)
from aisquare.core.agent_adapters.claude_shared import ClaudeSharedMemory
from aisquare.core.config import FleetRoleSettings, FleetSettings, split_tool_list
from aisquare.core.kill_guard import DENY_RULES, SAFE_WAY, decision, main, refusal
from tests.test_kimi_fleet import _kimi, _launch, launched
from tests.test_one_priority_order_across_agents import _claude, _usage, machine

__all__ = ["launched", "machine"]  # the fixtures, by name

SECONDS = kill_guard._SECONDS


@pytest.fixture(autouse=True)
def steps_for_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's clock counts the times it is looked at here, not seconds: a slow machine then
    judges each command as a fast one does. No read in this file takes half of these steps."""
    looks = itertools.count()
    monkeypatch.setattr(kill_guard, "time", SimpleNamespace(process_time=looks.__next__))
    monkeypatch.setattr(kill_guard, "_SECONDS", 2_500_000)


# --- what the hook refuses, and what it lets run -----------------------------------------------

REFUSED = [
    # the contract's
    "pkill node",
    "killall python3",
    'pkill -f "/some/kit/path" -n',
    "pkill -f x -n",
    "timeout 5 pkill x",
    "sh -c 'pkill x'",
    'bash -lc "killall y"',
    "pgrep -f x | xargs pkill",
    "xargs pkill",
    "kill -9 -1",
    "kill 0",
    # the wrappers a prefix rule misses
    "/usr/bin/pkill x",
    "env FOO=1 pkill x",
    "env -i PATH=/bin killall x",
    "sudo -u root pkill x",
    "xargs -r -n1 pkill",
    'env -S "pkill x"',
    "nice -n 5 pkill x",
    "nohup killall x &",
    "command pkill x",
    "exec pkill x",
    "caffeinate -i pkill x",
    "rlx fleet gate -- pkill -f x",
    "aisquare fleet gate --wait 10m -- timeout 5 bash -c 'pkill -f x'",
    "rlx --json fleet --profile p gate --wait=5m --min-free-mb 900 -q -- env A=1 pkill x",
    "/opt/bin/asq fleet gate killall x",
    'R="relax fleet gate --wait 90s --"; $R pkill x',
    "nohup rlx fleet gate -- kill -9 $(pgrep -f x) &",
    "pgrep x | xargs rlx fleet gate -- kill",
    "xargs rlx fleet gate -- < list",
    "watch -n 1 pkill x",
    "PKILL.EXE x",
    # chains, substitutions, scripts on stdin, other ways to run a command
    "ls && pkill x",
    "ls; killall x",
    "true || pkill x",
    "echo $(pkill x)",
    "echo `killall x`",
    "if true; then pkill x; fi",
    "for i in 1 2; do killall x; done",
    "(pkill x)",
    "{ pkill x; }",
    'eval "pkill x"',
    "find . -name '*.pid' -exec pkill {} \\;",
    "bash <<'EOF'\npkill x\nEOF",
    "sh <<< 'killall x'",
    "zsh -c 'sh -c \"pkill x\"'",
    "flock /tmp/l -c 'pkill x'",
    # kill by pid lists another program picked by name
    "kill $(pgrep -f x)",
    "kill `pidof node`",
    "pgrep node | xargs kill -9",
    "ps aux | grep x | awk '{print $2}' | xargs kill",
    # kill of every process, or of this shell's group
    "kill -s TERM -1",
    "kill -KILL -1",
    "kill -9 0",
    "kill -- -1",
    "kill -0 0",
    "/bin/kill -TERM -1",
    # kills of pids a picker chose, in the forms agents write
    "for p in $(pgrep -f x -n); do kill $p; done",
    "pids=$(pgrep -f x -n); kill $pids",
    "pgrep -f x -n | while read p; do kill $p; done",
    "pgrep x | xargs sh -c 'kill \"$@\"' _",
    "pgrep x > p.txt; kill $(cat p.txt)",
    "lsof -t -i :8080 | xargs kill",
    # a script a shell reads from a pipe
    "ps aux | grep x | awk '{print \"kill \" $2}' | sh",
    "echo 'pkill -f x' | sh",
    "bash <(echo pkill x)",
    # what an expansion hides: read, or refused
    "echo ${x:-$(pkill -f x)}",
    ": ${x:=$(pkill -f x)}",
    "echo $(( $(pkill -f x) + 1 ))",
    "echo $((echo hi); pkill -f x)",
    "eval $(echo pkill -f x)",
    'eval "$CMD"',
    "$(echo pkill) -f x",
    "X=$(echo pkill); $X -f x",
    "${X:-pkill} -f x",
    "${X%.old} -f x",
    "$((X)) -f x",
    "<(echo pkill) -f x",
    "X=pkill; $X -f x",
    "source <(echo pkill -f x)",
    'sh -c "$(echo pkill x)"',
    # spellings a shell resolves to a program
    "=pkill -f x",
    "$'pkill' -f x",
    "$'\\x70kill' -f x",
    '$"pkill" -f x',
    "/usr/bin/pk?ll -f x",
    "/usr/bin/p[k]ill -f x",
    "{pkill,} -f x",
    "p{k,}ill -f x",
    # wrappers, and what runs a command it is handed
    "- pkill -f x",
    "nocorrect pkill -f x",
    "repeat 1 pkill -f x",
    "time -p pkill -f x",
    "coproc pkill -f x",
    "coproc K { pkill -f x; }",
    "busybox pkill x",
    "toybox killall x",
    "trap 'pkill -f x' EXIT",
    "env -iS'pkill x'",
    "sudo -iu root pkill x",
    "fish --command 'pkill x'",
    "su root -c 'pkill x'",
    # kill of every process, however spelled
    "kill -9 ' -1'",
    "kill -9 -1-",
    "kill -9 $'-1'",
    "kill -9 $'-1\\n'",
    "$'\\160kill' -f x",
    "kill -9 $((-1))",
    "kill -9 -$((1))",
    "kill -9 ${X:--1}",
    "kill -9 {-1,}",
    "X=-1; kill -9 $X",
    "kill -9 -$GROUP",
    # the other programs that stop processes by name, user or file
    "killall5 -15",
    "skill -KILL -u someone",
    "fuser -k 8080/tcp",
    "fuser -km /mnt/x",
]

ALLOWED = [
    "kill 1234",
    "kill -TERM 1234",
    "kill -9 1234 5678",
    "kill -s KILL 1234",
    "kill -0 1234",
    "kill -0",
    "kill -l",
    "kill %1",
    "ps",
    "ps aux | grep python",
    "pgrep -f pytest",
    "pgrep -fl my-scratch-dir",
    "echo skill",
    "grep -rn skill src",
    "cat pkill.txt",
    "rm notes/pkill.txt",
    "git commit -m 'never pkill or killall'",
    'git log --grep "killall"',
    "grep -rn killall docs/",
    "echo 'pkill x'",
    "printf '%s\\n' \"killall -9 x\"",
    "man pkill",
    "command -v pkill",
    "which killall",
    "python -m pytest -k kill_guard",
    "cat <<'EOF' > notes.md\npkill is never used here\nEOF",
    "ls # pkill x",
    "skill_tests=1 make check",
    # a reader may name them: a review can still search for them
    "rg -n 'pkill|killall' src/",
    "git grep -n killall5",
    'grep -rn "fuser -k" docs',
    "echo 'pkill x' > notes.txt",
    # pids it spells out, its own jobs, and the pickers on their own
    "pgrep -fl pytest; kill 4321",
    "PID=1234; kill $PID",
    "sleep 30 & kill $!",
    "set -m; sleep 30 & kill -TERM -- -$!",
    "cat pids.txt | xargs kill",
    "ps -o pid=,command= -p 1234",
    "lsof -i :8080",
    "fuser 8080/tcp",
    # expansions it can read, or that name no program
    '"$VENV/bin/python" -m pytest -n 3',
    "$PYTHON -m pytest",
    '"$(git rev-parse --show-toplevel)/scripts/run.sh" --fast',
    'git -C "$(git rev-parse --show-toplevel)" status',
    "echo $((1+2))",
    'x=${HOME:-/tmp}; ls "$x"',
    "for f in *.py; do echo $f; done",
    "trap 'rm -f \"$tmp\"' EXIT",
    "bash scripts/run.sh",
    "echo 'make test' | sh",
    "echo hi | cat",
    "sudo -u root ls",
    "timeout 600 python -m pytest -n 3 tests/test_x.py",
]


@pytest.mark.parametrize("command", REFUSED)
def test_the_hook_refuses_a_kill_by_name_pattern_or_group(command: str) -> None:
    why = refusal(command)
    assert why is not None, command
    assert why.endswith(SAFE_WAY), why


@pytest.mark.parametrize("command", ALLOWED)
def test_the_hook_lets_a_kill_by_pid_and_every_mention_run(command: str) -> None:
    assert refusal(command) is None, command


def test_the_gate_is_read_as_the_cli_reads_it() -> None:
    """The guard imports no CLI: what it knows of ``fleet gate`` is compared with it here."""
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    ours = {name for name, runs in project["scripts"].items() if runs == "aisquare.cli.app:main"}
    assert ours == kill_guard._RLX
    command: Any = typer.main.get_command(app)
    valued = set()
    for word in (*kill_guard._GATE, None):
        valued |= {
            option
            for param in command.params
            if isinstance(param, TyperOption) and not param.is_flag
            for option in param.opts
        }
        command = command.commands[word] if word else command
    assert valued == kill_guard._GATE_VALUED


def test_the_refusal_says_the_safe_way_in_one_line() -> None:
    assert (
        SAFE_WAY == "Stop your own processes by PID: kill <pid>, after checking its command line."
    )
    why = refusal("pkill -f x -n")
    assert why is not None and "\n" not in why
    assert "pkill" in why


def test_a_kill_of_picked_pids_points_at_the_checked_pid_and_never_at_a_loop() -> None:
    """Round 1 said "pids picked by name", and the next spelling an agent tries is a loop over
    the same pick. The refusal names the picker and the one way that is never refused."""
    for command in ("kill $(pgrep -f x)", "for p in $(pgrep x); do kill $p; done"):
        why = refusal(command)
        assert why == (
            "rlx refused a kill of processes that pgrep chose: it can stop other agents'"
            f" processes. {SAFE_WAY}"
        ), command


def test_what_it_cannot_read_it_refuses_and_says_so() -> None:
    why = refusal("$(cat name.txt) -f y")
    assert why == (
        f"rlx refused a program name, which it cannot read before it runs: spell it out. {SAFE_WAY}"
    )
    deep = "pkill x"
    for _ in range(12):
        deep = f"sh -c {json.dumps(deep)}"
    assert refusal(deep) is not None, "past the depth it reads, refused"


# --- everyday shell, read as shell ---------------------------------------------------------------

COMMIT = """git commit -m "$(cat <<'EOF'
It's done: see a) or b), and never `pkill` here
EOF
)\""""
"""A commit message as Claude Code writes one: prose with an apostrophe, a lone ``)`` and a name in
backquotes, in a heredoc inside a substitution inside quotes."""

EVERYDAY = [
    # a case's patterns are never commands, nor is what `[[ ]]` or an array holds
    'case "$HOME_DIR" in "$SCRATCH"/*) ;; *) exit 3;; esac',
    "case $f in bash|sh) echo shell;; skill) echo s;; -*) echo opt;; [a-z]*) ;; (*) ;; esac",
    "case $a in x) case $b in *) ;; esac ;; *) echo no ;; esac",
    "[[ $ext =~ ^(py|sh)$ ]] && echo code",
    "[[ $name == (skill|bash) ]] && echo known",
    "[[ $f == *.(sh|bash) || ( -n $x && $x > y ) ]] && echo yes",
    "files=(*); echo ${#files}",
    "for ((i = 0; i < 3; i++)); do echo $i; done; (( i-- ))",
    "end=$(( $(date +%s) + 3 * 3600 )); while [ $(date +%s) -lt $end ]; do sleep 5; done",
    "function build { make; }; build",
    COMMIT,
    # this shell's own job, however it is kept
    "make & P=$!; sleep 600; kill -TERM -- -$P",
    "trap 'kill -TERM -- -$P' EXIT; make & P=$!; wait $P",
    "make & P=$!; ps aux | grep server; kill $P",
    'jobs=(); make & jobs+=($!); make lint & jobs+=($!); ps aux | head; kill "${jobs[@]}"',
    "make & P=$!; G=$(ps -o pgid= -p $P | tr -d ' '); kill -TERM -- -$G",
    # the check every refusal asks for, then the kill
    "pid=$(cat run.pid); ps -fp $pid; kill $pid",
    "pid=$(cat run.pid); ps $pid; kill $pid",
    'pid=$(cat run.pid); ps -ww -o command= -p "$pid" && lsof -a -p $pid -d cwd; kill "$pid"',
    "for pid in 4321 4322; do ps -o command= -p $pid; kill $pid; done; pgrep -fl server",
    "pgrep -fl server; kill -0 $pid && echo still there",
    # a program a variable names: its folder and the rest of the line are not the program
    "PY=$K/venv/bin/python; $PY -m pytest",
    'T="env -u TMUX tmux -S $K/s"; $T ls',
    "PY=$(command -v python3.11 || command -v python3); $PY -V",
    "$(which python3) -m venv v",
    "prog=$(sed -n 's/^TryExec=//p' rlx.desktop); \"$prog\" --help",
    '"${VENV:-/tmp/venv}/bin/python" -m pip list',
    'cmd=(python -m pytest); cmd+=(-q); "${cmd[@]}"',
    "step=build; run_$step; extra_$(date +%a)",
    "$EDITOR notes.txt; $SUDO ls -la",
    # a pid a file, a job or the program that owns it keeps
    "kill $(cat server.pid) $(< other.pid) $(jobs -p)",
    "kill $(cut -d' ' -f1 run.pid | head -1)",
    "kill $(tmux list-panes -F '#{pane_pid}')",
    "P=$(sh -c 'sleep 60 >/dev/null 2>&1 & echo $!'); kill $P",
    "pid=$(echo \"$line\" | awk '{print $1}'); kill $pid",
    'kill "$(tr -d \' \' <<< "$p")"; kill $(cat <<EOF\n$PID\nEOF\n)',
    "read P < run.pid; kill $P; for i in $(seq 1 2); do kill %$i; done",
    "echo 4321 4322 | xargs kill; cat pids | xargs -I{} kill {}; jobs -p | xargs kill",
    'ids=""; make & ids="$ids $!"; make lint & ids="$ids $!"; ps aux | head; kill $ids',
    "pid=$(tmux display -p '#{pane_pid}'); ps $pid; ps -fp $pid; kill $pid",
    "run() { env -i $@ make; }; run $(cat settings)",
    # a script a variable holds, and a name built up piece by piece, with nothing to refuse
    'CMD="cd src && make test"; bash -c "$CMD"; bash <<< "$CMD"; $CMD',
    # words a shell hands on as words: a value is no script there, whatever it says
    'S="ls; pkill x"; $S',
    'run() { echo "+ $*"; "$@"; }; run git commit -m "fix: stop by pid; pkill is refused"',
    "run() { \"$@\"; }; run grep -rnE 'pkill|killall' src tests",
    'A=(git commit -m "refuse a; pkill x"); "${A[@]}"',
    "run() { \"$@\"; }; run gh pr comment 1 --body 'a; `pkill x` is refused'",
    'CMD=\'pkill x\'; echo "$CMD"; prog=$(sed -n 1p f); bash -c "$prog --help"',
    'CMD=ls; CMD="$CMD -la"; eval "$CMD"; R="python -m pytest"; R+=" -q"; $R',
    'PATH="$PATH:/opt/bin"; ARGS="${ARGS:+$ARGS }-q"; pytest $ARGS',
    'ids=""; for i in 1 2; do make & ids="$ids $!"; done; ps aux | head; kill $ids',
    'make & P=$!; bash -c "kill $P"; trap "kill -- -$P" EXIT',
    "bash -n a.sh; bash - a.sh; while read -r l; do echo $l; done < <(git log)",
    "case $f in +(a|b)|pkill) echo;; esac; ./ba*; tests/k* x",
    # `$0` as the name it is, and a name with a variable's value in it
    """cd "$(dirname "$0")"; $0 --help; $0 -c 'make'; bash -c '"$0" -m pytest' python""",
    """find . -exec sh -c 'grep pkill "$0"' {} \\;""",
    """bash -c 'kill "$0"' 4321; ps aux""",
    'env$N/bin/python -V; "env$N.sh"; scripts/ps$x.sh; python${IFS}x; mkdir a && cd $_',
    # a pid a file keeps is not picked, whatever else the line lists
    "pgrep -fl x 2>/dev/null; ps aux | grep x >/dev/null 2>&1; kill $(cat run.pid)",
    "( make ) > log; kill $(cat run.pid); ps aux | grep x; read P < <(cat a.pid); kill $P",
    "pgrep -fl x 2> errors.log; kill $(cat run.pid)",
    "pgrep -fl x >&2; kill $(cat run.pid)",
    "f() { date; }; f; ( make ) > log; kill $(cat run.pid); ps aux | grep x",
    # nor does what a line writes of anything else make it one
    "P=80; lsof -i :$P; ./s & echo $! > s.pid; curl -s a:$P/up > up.json; kill $(cat s.pid)",
    "P=$(cat s.pid); pgrep -P $P; ps -o command= -p $P > cmd.txt; cat cmd.txt; kill $P",
    'ps aux | grep s.py; echo "$(date) stopping" >> log; kill $(cat s.pid)',
    'lsof -i :80; P=$(cat s.pid); echo "$USER: stopping $P" | tee -a log; kill $P',
    "ps aux | head; cat > conf <<E\nport=$PORT\nat=$(date)\nE\nkill $(cat s.pid)",
    "ps aux | head; while read -r l; do echo $l >> copy; done < list; kill $(cat s.pid)",
    "ps aux | head; for i in 1 2; do curl -s a; done > all.txt; kill $(cat s.pid)",
    "{ ./s & echo $!; } > s.pid; ps aux | grep s; kill $(cat s.pid)",
    "P=$(cat run.pid); ps -o command= -p $P; kill $P; ps -axo pid=,command= | grep run.py",
    "kill $(cat server.pid); sleep 1; ps aux | grep server",
    "make & echo $! > make.pid; ps aux | head; kill $(head -1 make.pid | tr -d ' ')",
    "cat pids | xargs -I{} kill {}; kill $(< run.pid) $(jobs -p); pgrep -fl make",
    # a variable in a name that spells out no program the guard reads
    'python$V -m pytest; "$PY"3 -V; ./run-$name.sh; "${prefix}make" test',
    'env -i ${=SETTINGS} make; "${@:2:3}" x; cat f | xargs',
    "echo $[1<<2]; a[1<<2]=5; b=(1 2); ls c(d)",
    # a function is judged by its own calls, and a word it is given is only a word
    'run() { echo "+ $*"; "$@"; }; run make test; run grep -rn pkill src',
    'has() { command -v "$1"; }; has pkill; run() { "$@"; }; run make',
    'retry() { local n=$1; shift; until "$@"; do sleep $n; done; }; retry 3 curl localhost',
    'stop() { ps -p "$1"; kill "$1"; }; stop 4321; ps aux | head',
    'stop() { kill -TERM -- "-$1"; }; make & stop $!',
    'bash -c \'echo "$1"\' name pkill; set -- a pkill; echo "$@"',
    # options, loops and groups with no command where one might be looked for
    "bash -euo pipefail -c 'make test'; bash -euo pipefail scripts/run.sh pkill",
    "for f do case $f in -*) echo opt;; *) echo arg;; esac; done",
    "time { case $x in a) echo 1;; *) echo 2;; esac; }",
    "ls **/*.(py|sh) *(.); files=(src/**/*.(py|sh))",
    "if [[ -r <(date) ]] { echo yes } else { echo no }",
    "trap -- 'rm -f x' EXIT; printf -v line '%s' make; $line",
    # rlx's own wrapper for a heavy run, and what only says its name
    "rlx fleet gate --wait 15m -- env -u X python -m pytest -n 3 -k 'pkill or killall'",
    "rlx fleet gate --help; rlx fleet gate; rlx --version; rlx fleet list | xargs rlx fleet logs",
    "rlx fleet gate -- kill 4321; rlx fleet tell gate pkill; rlx task add 'gate -- pkill x'",
    "rlx note \"run it with 'rlx fleet gate -- pkill x'\"; $RLX fleet gate -- $PY -m pytest",
    # what xargs reads is file names; what `-n` reads is never run
    "find . -name '*.sh' | xargs -n1 bash -n",
    "ls tests/install/*.sh | xargs -n1 bash",
    "git show HEAD:install.sh | bash -n",
    "cat <<'EOF' | bash\nmake test\nEOF",
    'bash -c "cd ${DIR:-.} && make"',
]

NEWLY_READ = [
    "function f { pkill x; }; f",
    "cat <<EOF\n$(pkill x)\nEOF",
    "cat <<EOF\nit's `pkill x`\nEOF",
    f"{COMMIT} && kill -9 -1",
    "netstat -anv | awk '/8080/ {print $9}' | xargs kill",
    "pgrep x | parallel kill",
    "pgrep x | parallel 'kill {}'",
    "parallel ::: 'pkill x' ls",
    "arch -arm64 pkill x",
    "script -q /dev/null pkill x",
    "script -qc 'pkill x' /dev/null",
    "printf '%s\\n' 'pkill x' | sh",
    'cmd=(pkill -f x); "${cmd[@]}"',
    'RUN="env X=1 pkill"; $RUN -f x',
    "K=$(command -v pkill); $K -f x",
    "K=$(basename /usr/bin/pkill); $K -f x",
    'kill -9 "$(echo -1)"',
    "${KILLER:-pkill} -f x",
    "for k in pkill killall; do $k x; done",
    # a name is this shell's own job only if nothing else fills it
    "P=$!; for P in $(pgrep x); do kill $P; done",
    "P=$!; pgrep x | while read P; do kill $P; done",
    'ids=($!); ids+=($(pgrep x)); kill "${ids[@]}"',
    "read p < <(pgrep x); kill $p",
    "P=$(cat run.pgid); kill -TERM -- -$P",
    "ps -u me -o pid= | xargs kill",
    # a program word that may come to nothing leaves the next word to run
    "$x pkill x",
    '"$@" pkill x',
    "x=; $x kill -9 -1",
    "sudo $options pkill x",
    "W=$(cat wrapper); $W pkill x",
    # a target the line works out, or puts in a name some other way
    "kill -9 $(printf %s -1)",
    "kill -9 $(expr 0 - 1)",
    "kill -9 $(echo 0-1 | bc)",
    "kill -9 $(awk 'BEGIN{print -1}')",
    "kill -9 $(bc <<< 0-1)",
    "export X=-1; kill -9 $X",
    "f() { local X=-1; kill -9 $X; }; f",
    "read X <<< -1; kill -9 $X",
    "echo -1 | while read X; do kill -9 $X; done",
    # a script a variable holds is a script, every command of it
    'CMD="cd /tmp && pkill x"; bash -c "$CMD"',
    "CMD='pgrep x | xargs kill'; bash -c \"$CMD\"",
    "CMD='for p in $(pgrep x); do kill $p; done'; timeout 5 bash -lc \"$CMD\"",
    'CMD="ls\npkill x"; sh -c "set -e; $CMD"',
    'S="ls; pkill x"; bash <<< "$S"',
    'S="ls; pkill x"; bash <<EOF\n$S\nEOF',
    'S="; pkill x"; bash <<EOF\nls $S\nEOF',
    "f() { $1 <<EOF\n$2\nEOF\n}; f bash 'a; pkill x'",
    'S="ls; pkill x"; watch -n1 "$S"',
    'S="ls; pkill x"; su me -c "$S"',
    'S="ls; pkill x"; trap "$S" EXIT',
    'for S in "ls; pkill x" make; do bash -c "$S"; done',
    'S="; pkill x"; watch "ls $S"',
    # a name built up piece by piece holds all of it
    'R=nohup; R="$R pkill x"; bash -c "$R"',
    'R="env A=1"; R+=" pkill x"; $R',
    "P=pk; P+=i; P+=ll; $P x",
    "P=pk; P=${P}ill; $P x",
    'K=kill; K="$K -9"; $K -1',
    'K="kill"; K="$K -9"; $K -1',
    "T=-; T+=1; kill -9 $T",
    'if a; then R=echo; else R=sudo; fi; R+=" pkill"; R+=" x"; $R',
    'if a; then R=nohup; else R=echo; fi; R+=" pkill x"; $R',
    'R=echo; R="${R:-sudo} pkill x"; $R',
    # a name read once, and given another value after
    "A=ls; $A; A=pkill; $A x",
    'a=(ls); bash -c "${a[*]}"; a=(pkill x); bash -c "${a[*]}"',
    'R="cd /tmp"; R+=" && pgrep x"; R+=" | xargs kill"; bash -c "$R"',
    'a=(sh -c); a+=("pkill x"); "${a[@]}"',
    # a shell's options end at a lone `-`, and `+n` undoes `-n`
    "bash -c - 'pkill x'",
    "echo pkill x | bash -",
    "echo pkill x | bash -n +n",
    "bash < <(echo pkill x)",
    "bash < <(cat commands)",
    "fish -C 'pkill x'",
    "fish --init-command 'pkill x' f.fish",
    "$SHELL -c 'pkill x'",
    "$SHELL +oc errexit 'pkill x'",
    "$SHELL -Oc 'pkill x'",
    # a shell by its own name for itself, and what a `-c` script is given as its `$0`
    "$0 -c 'pkill x'",
    "echo 'pkill x' | $0",
    '"$0" -s <<< "pkill x"',
    "$ZSH_NAME -c 'pkill x'",
    "$ZSH_ARGZERO -c 'pkill x'",
    "echo /bin/zsh; $_ -c 'pkill x'",
    "bash -c '$0 -c \"pkill x\"'",
    "bash -c '\"$0\" x' pkill",
    "bash -c 'echo \"$0\"' name; $0 -c 'pkill x'",
    "echo pkill | xargs sh -c '\"$0\" x'",
    "xargs sh -c '\"$0\" x' < list",
    "find . -exec sh -c '\"$0\" x' pkill \\;",
    "xargs nohup < list",
    # a word bash splits at an expansion, right after a program's name
    "pkill${IFS}x",
    "/usr/bin/${x}pkill${IFS}-f${IFS}/srv/x",
    'bash${IFS}-c "pkill x"',
    "pgrep${IFS}x | xargs kill",
    "cat f | xargs -I{} sh -c '{} x'",
    'echo "pkill x" | parallel',
    "./list | xargs -I{} {} x",
    "./list | parallel",
    # a group asked for two pids, or of what is no formatter; a pid asked for with others
    "kill -- -$(ps -o pgid= -p $! -p 1)",
    "kill -- -$(ps -o pgid= -p $! | xargs -n1 pgrep)",
    "kill -- -$(ps -o pgid= -p $! | cat f)",
    # what a file keeps is all of it a file's, and the last of a pipeline is what prints
    "f() { pgrep x; }; f > p; kill $(cat p)",
    "kill $(cat f; pgrep x)",
    "pgrep x; kill $(awk 1)",
    "pgrep x; kill $(cat f | ./picker)",
    "P=$Q; P=$R; pgrep x; kill $P",
    "true | echo -1 | xargs kill -9",
    "P=$(tmux display -p '#{pane_pid}'); lsof -p $P -i :80; kill $P",
    "P=$(tmux display -p '#{pane_pid}'); ps ax $P; kill $P",
    # a variable glued to the name may be nothing, and then the name is all there is
    "${x}pkill x",
    "p${x}kill x",
    '$x"pkill" x',
    "pkill$x y",
    "${x[@]}pkill x",
    "/usr/bin/${x}pkill x",
    "sudo ${x}kill -9 -1",
    "${=x} pkill x",
    'run() { "$@"; }; run $(cat f) pkill x',
    # what a shell reads past: a delimiter, an element's place, a list that never ends
    "cat <<$X\nit's\n$X\npkill x",
    "cat <<$(x)\nit's\n$(x)\npkill x",
    "echo $[1<<2]\npkill x",
    "a[1<<2]=5\npkill x",
    "x=( <<< a\npkill x",
    "x=(<<'EOF'\npkill x",
    "ls a(b\npkill x",
    "case $x in a) ls c(d ;; *) pkill x ;; esac",
    # a picker's pids are no safer for a file in between
    "ps aux | awk '/x/{print $2}' | tee p.txt; kill $(cat p.txt)",
    "for p in $(pgrep x); do echo $p; done > p.txt; kill $(cat p.txt)",
    "(pgrep x) > p.txt; cat p.txt | xargs kill",
    "P=$(pgrep x); echo $P > p.txt; kill $(cat p.txt)",
    "pgrep x > p; grep -v $$ p > q; kill $(cat q)",
    "pgrep x > p; sort -o q p; kill $(cat q)",
    "f() { echo $P; }; P=$(pgrep x); f > p; kill $(cat p)",
    "pgrep x > ./p; kill $(cat p)",
    'F=p; pgrep x > "$F"; kill $(cat p)',
    "pgrep x &> p; kill $(cat p)",
    "X=$(pgrep x); cat > p <<EOF\n$X\nEOF\nkill $(cat p)",
    'X=$(pgrep x); cat > p <<< "$X"; kill $(cat p)',
    'X=$(sudo pgrep x); Y="$X"; echo $Y > p; kill $(cat ./p)',
    "X=$(pgrep x); Z=$(echo $X | tr -d ' '); echo $Z > p; kill $(cat ./p)",
    'A=($(pgrep x)); echo "${A[@]}" > p; kill $(cat ./p)',
    'echo "${P:-$(pgrep x)}" > p; kill $(cat ./p)',
    'f() { echo "$1" > p; }; f "$(pgrep x)"; kill $(cat ./p)',
    "pgrep x | while read p; do echo $p >> p.txt; done; kill $(cat p.txt)",
    "for n in a b; do pgrep $n; done > pids; sort -u pids > uniq; kill $(cat uniq)",
    "{ pgrep x; } > p; grep -v 1 < p > q; kill $(cat q)",
    "kill $(head -1 < <(pgrep x))",
    "read p < <(pgrep x); kill $p",
    "P=$(cat run.pid); P=$(pgrep x); kill $P",
    # a shell's script, whatever options stand before it
    "bash -euo pipefail -c 'pkill x'",
    "bash -euxo pipefail -c 'for p in $(pgrep x); do kill $p; done'",
    "bash -Oeo extglob pipefail -c 'pkill x'",
    "bash -eou pipefail -c 'pkill x'",
    "sh -oeu pipefail -c 'pkill x'",
    "bash -oe pipefail -c 'pkill x'",
    "bash -Oe extglob -c 'pkill x'",
    "bash -oc pipefail 'pkill x'",
    "printf 'pkill x' | bash -oe pipefail",
    "zsh -oerrexit -c 'pkill x'",
    "ksh -oerrexit -c 'pkill x'",
    "ksh -onoclobber -c 'pkill x'",
    "ksh -o -c 'pkill x'",
    "ksh -o -c pkill",
    "ksh -e 'pkill x'",
    "zsh -O -c 'pkill x'",
    "echo pkill x | bash +s a",
    "ksh +s 'pkill x'",
    "echo pkill x | dash -cs ls",
    "echo pkill x | zsh -onocorrect",
    "echo pkill x | ksh -oerrexit -s a",
    "bash -C -c 'pkill x'",
    "bash -euo pipefail <<'EOF'\npkill x\nEOF",
    "bash -euo pipefail -s a b <<< 'pkill x'",
    "printf 'pkill x' | bash -euo pipefail",
    # a function that runs its arguments, or kills them, does it with each call's
    'run() { echo "+ $*"; "$@"; }; run pkill x',
    "function run { $*; }; run killall x",
    'retry() { local n=$1; shift; until "$@"; do sleep $n; done; }; retry 3 pkill x',
    'run() { bash -c "$1"; }; run "pkill x"',
    'run() { eval "$@"; }; run pkill x',
    'run() ( "$@" ); run pkill x',
    'run() { out=$("$@"); }; run pkill x',
    'run() { "${@:2}"; }; run label pkill x',
    'run() { local it="$1"; shift; "$it" "$@"; }; run pkill x',
    'one() { "$@"; }; two() { one "$@"; }; two pkill x',
    'stop() { kill -9 "$1"; }; stop -1',
    'stop() { for p do kill "$p"; done; }; stop $(pgrep x)',
    'stop() { for p do kill -9 "$p"; done; }; stop 4321 -1',
    'set -- pkill x; "$@"',
    "bash -c '\"$@\"' name pkill x",
    "sh -c 'kill -9 \"$1\"' name -1",
    # the next word after `time`, `repeat`, `sudo`
    "time { P=pkill; $P x; }",
    "time A=1 pkill x",
    "sudo A=1 pkill x",
    "repeat 2 A=1 pkill x",
    # a target in pieces, or that the line hands to `xargs`
    "echo -1 | xargs kill -9",
    "xargs kill -9 <<< -1",
    "echo 1 | xargs -I{} kill -9 -{}",
    "cat f | xargs -I % kill -9 -%",
    "./groups.sh | xargs -I{} kill -9 -{}",
    "expr 0 - 1 | xargs kill -9",
    "true | echo pkill x | xargs env",
    "cat commands | xargs env",
    'kill -9 "$x"-1',
    'kill -9 "$a$b"',
    # names given another way, and options of the shell's own commands
    "printf -v P pkill; $P x",
    ": ${P:=pkill}; $P x",
    "trap -- 'pkill x' EXIT",
    "eval -- pkill x",
    # zsh's short forms
    "for p ($(pgrep x)) kill $p",
    "for p ($(pgrep x)) { kill $p }",
    "if [[ -n $x ]] { pkill x }",
    "{ : } always { pkill x }",
    "{ echo pkill x | sh }",
    "emulate sh -c 'pkill x'",
    "cat =(pkill x)",
    "cat =(pkill)",
    "/usr/bin/pk(i|a)ll x",
    # zsh's separators
    "true&!pkill x",
    "true&|pkill x",
]


@pytest.mark.parametrize("command", EVERYDAY)
def test_everyday_shell_is_never_refused(command: str) -> None:
    """Failing closed once refused what agents write all day, some of it what their own rules ask
    for: the scratch-folder check, the stop of a run that timed out, a commit message."""
    assert refusal(command) is None


@pytest.mark.parametrize("command", NEWLY_READ)
def test_what_everyday_shell_hides_is_still_refused(command: str) -> None:
    why = refusal(command)
    assert why is not None and why.endswith(SAFE_WAY)


#: Shell grammar with a place for a command in it, ``@`` where it goes.
GRAMMAR = [
    'case "$x" in "$D"/*) ;; *) @ ;; esac',
    "case $f in bash|sh) echo;; s*) @\nesac",
    'case "$x" in a) ;; *) exit 3;; esac; @',
    "case $x in (*) echo;; (b|c) @;; esac",
    'echo "$(case $x in a) echo one;; *) @;; esac)"',
    "[[ $e =~ ^(py|sh)$ ]] && @",
    "files=(*); more+=(a b); @",
    "f() { @; }; f",
    "function f () {\n @\n}\nf",
    "echo $( function f { case $x in pkill) echo;; *) @;; esac; }; f\n)",
    f"{COMMIT} && @",
    "said=$(cat <<EOF\nit's\nEOF) ; @",
    "cat > f <<'EOF'\nit's `one` $(thing\nEOF\n@",
    "echo hi # it's a ) comment\n@",
    "said=$(echo hi # it's a )\n); @",
    "n=$(( $(date +%s) + 3*60 )); (( n++ )); @",
    "for ((i=0;i<3;i++)); do @; done",
    "while read -r a; do @; done < f",
    "if [ -f x ]; then @; fi",
    "( cd /tmp && @ )",
    "cat <<EOF\n$( @\n)\nEOF",
    "a=( $( @\n) )",
    "said=${y:-$( @\n)}",
    "[[ -n $( @\n) ]]",
    "[[ -r <( @ ) ]]",
    "echo ${y:-<( @ )}",
    "case $x in <(@)) ;; esac",
    "cat <<$EOF\nit's $( one\n$EOF\n@",
    "time { case $x in a) echo;; *) @;; esac; }",
    "for each do @; done",
    "f() ( @\n); f",
    "{ @ } always { echo; }",
    "if [[ -n $x ]] { @ }",
    "ls *.(py|sh); @",
    'echo "a $( @\n) b"',
]


@pytest.mark.parametrize("grammar", GRAMMAR)
def test_a_kill_is_found_wherever_the_grammar_puts_it(grammar: str) -> None:
    """Every refused and every allowed command, in every place a shell runs one: reading a
    ``case`` or a heredoc as what it is must never swallow the command beside it."""
    commented = [command for command in ALLOWED if "#" in command and re.search("@ ?[)}]", grammar)]
    for command in [*REFUSED, *NEWLY_READ]:
        if "\n" not in command or grammar.endswith("@"):
            assert refusal(grammar.replace("@", command)) is not None, command
    for command in ALLOWED:
        if command not in commented:
            assert refusal(grammar.replace("@", command)) is None, command


@pytest.mark.parametrize(
    "tangled",
    [
        "for w in nice nohup time setsid; do " + "$w " * 24 + "pkill x; done",
        "(" * 20_000 + "pkill x",
        "pkill x " + "${a:-" * 35 + "}" * 35,
        "v0=1; " + "".join(f"v{i}=$v{i - 1}$v{i - 1}; " for i in range(1, 40)) + "kill -$v39 -1",
    ],
    ids=["a loop of wrappers", "open brackets", "nested defaults", "a chain of names"],
)
def test_a_command_too_tangled_to_read_in_time_is_refused(
    tangled: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code runs a command whose hook timed out: the guard ends its own read first, and
    refuses what it has not read."""
    assert SECONDS * 2 < kill_guard.WATCH_SECONDS, "and before its process is ended for it"
    monkeypatch.setattr(kill_guard, "time", time)
    monkeypatch.setattr(kill_guard, "_SECONDS", 0.3)
    started = time.process_time()
    assert refusal(tangled) is not None
    assert time.process_time() - started < KILL_GUARD_TIMEOUT_SECONDS / 2


def test_a_long_command_is_read_whole() -> None:
    """A megabyte of heredoc, one very long word, a thousand commands: long is not tangled."""
    prose = "it's a line with `marks` and $x\n" * 30_000
    for long in (
        f"cat > f <<'EOF'\n{prose}EOF",
        "cat > f <<EOF\n" + "a line of $x and $(date)\n" * 10_000 + "EOF",
        "echo " + "a" * 1_000_000,
        "echo a; " * 10_000,
        'run() { "$@"; }; ' + "run ls a b; " * 1_000,
    ):
        assert refusal(long) is None, long[:40]
        assert refusal(f"{long}\npkill x") is not None, long[:40]


def test_many_values_are_read_one_by_one_when_together_they_are_too_many() -> None:
    """Seven names of three values are 2,187 scripts: no reason to refuse a harmless one, and no
    place for a kill to hide."""
    names = "abcdefg"
    sets = "; ".join(f"{name}={value}" for name in names for value in (1, 2, 3))
    shown = " ".join(f"${name}" for name in names)
    assert refusal(f'{sets}; D=${{D%/}}; bash -c "echo {shown}; ls $D"') is None
    assert refusal(f'{sets}; S="ls; pkill x"; bash -c "echo {shown}; $S"') is not None
    assert refusal(f'{sets}; K=pkill; bash -c "echo {shown}; $K x"') is not None
    assert refusal(f'{sets}; S="&& pkill x"; bash -c "echo {shown} $S"') is not None
    two = "; ".join(f"{name}={value}" for name in "abcdefghi" for value in (1, 2))
    joined = "".join(f"${name}" for name in "abcdefghi")
    assert refusal(f'{two}; D="{joined}"; $D x') is not None, "never read as nothing"


@pytest.mark.parametrize(
    "grown",
    [
        "C=a; " + 'C="$C $C $C $C"; ' * 16,
        "C=a; " + 'C="$C $C $C"; ' * 16,
        "C=a; " + 'C="$C $C"; ' * 40,
        'C="$x"; ' + 'C="$C $C"; ' * 40,
        "C=a; " + 'C="${C:-$C$C}$C"; ' * 40,
        "v0=a; " + "".join(f'v{i + 1}="$v{i}$v{i}"; ' for i in range(40)) + 'C="$v40"; ',
    ],
    ids=["by four", "by three", "by two", "of an expansion", "a default", "a chain"],
)
def test_a_name_joined_to_itself_stays_short_to_read(grown: str) -> None:
    """Each join doubles it: past a length it is one thing nothing is known of. That is no reason
    to refuse a line that only prints it, and refused wherever it would run or be aimed at."""
    assert refusal(f'{grown}echo "$C"; git commit -m "$C"') is None
    for use in ("$C x", 'bash -c "ls $C"', 'eval "$C"', 'bash <<< "$C"', "kill $C"):
        assert refusal(f"{grown}{use}") is not None, use
        joined = kill_guard._JOINED - kill_guard._Clock.joins
        assert joined < 24 * kill_guard._LONGEST, "no value is joined much past its length"
    assert refusal(f"if false; then {grown}echo $C; fi; bash -c 'pkill x'") is not None


def _writes(text: str, into: str = "cat > run.sh <<'EOF'") -> str:
    return f"{into}\n{text}\nEOF\n"


@pytest.mark.parametrize(
    "line",
    [
        _writes('#!/bin/bash\n./browser &\npkill -f "data-dir=$W/p"')
        + "chmod +x run.sh && ./run.sh",
        _writes("sleep 295 &\npkill -9 -f 'sleep 295'", "cat > $S/z.sh <<'EOF'") + "bash $S/z.sh",
        "printf 'pkill -f x\\n' > s.sh; sh s.sh",
        "printf '#!/bin/sh\\nset -e\\npkill x\\n' > s.sh; chmod +x s.sh && ./s.sh",
        "echo 'pkill -f x' > s.sh && source s.sh",
        "echo pkill x > s.sh; . ./s.sh",
        "echo '#!/bin/sh' > s.sh; echo 'pkill x' >> s.sh; echo 'echo done' >> s.sh; ./s.sh",
        _writes("pkill x", "cat <<'EOF' > /tmp/a/run.sh")
        + "cd /tmp/a; nohup ./run.sh > log 2>&1 &",
        _writes("pkill x", "tee run.sh <<'EOF'") + "timeout 9 bash -x run.sh",
        "echo 'pkill x' | tee run.sh; sh run.sh",
        'F=$(mktemp); cat > "$F" <<EOF\npkill x\nEOF\nzsh "$F"',
        "F=/tmp/k.sh; echo 'pkill x' > $F; sh /tmp/k.sh",
        _writes("K=pkill\nstop() { $K x; }\nstop") + "./run.sh",
        _writes('for p in $(pgrep -f x); do kill "$p"; done') + "./run.sh",
        _writes("pgrep -f x | xargs kill -9") + "./run.sh",
        _writes("P=$(pgrep -f x | head -1)\nkill $(ps -o ppid= -p $P)") + "./run.sh",
        _writes('kill "$1"') + "./run.sh $(pgrep x)",
        _writes('"$@"') + "./run.sh env pkill x",
        _writes('eval "$(./setup)"\n. <(./more)\npkill x') + "./run.sh",
        _writes("#!/usr/bin/env -S bash -e\npkill x") + "./run.sh",
        _writes("echo 'pkill x' > in.sh\nsh in.sh") + "./run.sh",
        "go() { sh run.sh; }; echo 'pkill x' > run.sh; go",
        "K=pkill; cat > run.sh <<EOF\n$K -f x\nEOF\n./run.sh",
        "echo 'pkill x' > b.sh; echo 'sh b.sh' > a.sh; sh a.sh",
        _writes('kill $B\npkill -f "$S/burn.py"', "cat > $S/load.sh <<EOF")
        + "chmod +x $S/load.sh; rlx fleet gate -- $S/load.sh > $S/n3.log 2>&1",
        _writes("pkill x") + "aisquare fleet gate --wait 10m -- timeout 600 bash -x run.sh | tail",
        "echo 'rlx fleet gate -- pkill x' > s.sh; asq fleet gate sh s.sh",
        "for i in 1 2; do echo 'pkill x' > $i.sh; sh $i.sh; done",
    ],
)
def test_a_script_the_line_writes_and_runs_is_read(line: str) -> None:
    """An agent spells a script out and runs it in one go: the line says what it does."""
    why = refusal(line)
    assert why is not None and "which this command writes and runs" in why


@pytest.mark.parametrize(
    "line",
    [
        _writes('#!/bin/bash\nset -e\npython -m pytest -q "$@"') + "chmod +x run.sh && ./run.sh -x",
        "printf 'make test\\n' > s.sh; sh s.sh; echo 'export A=1' > env.sh && source env.sh",
        # written, and not run; run, and written by no line here; only checked; not a shell's
        _writes("pkill x") + "chmod +x run.sh; cat run.sh; git add run.sh",
        "bash run.sh; ./stop.sh; . ./env.sh",
        "bash run.sh; rlx fleet gate -- ./stop.sh; rlx fleet gate --wait 9m -- sh stop.sh",
        _writes('timeout 900 python -m pytest -q "$@" & P=$!\nwait $P || kill -- -$P')
        + "chmod +x run.sh; rlx fleet gate --wait 15m -- ./run.sh -n 3 tests/test_kill.py",
        _writes("pkill x") + "rlx fleet gate -- bash -n run.sh; rlx fleet gate -- cat run.sh",
        _writes("pkill x") + "bash -n run.sh; shellcheck run.sh; sh other.sh",
        _writes("#!/usr/bin/env python3\npkill = 4\nprint(pkill)") + "./run.sh; python3 run.sh",
        "echo 'never pkill; ask' > notes.md; cat notes.md; echo 'pkill x' > /dev/null; sh null",
        # a stand-in for a tool, found on the PATH and not run by its file's name
        _writes('echo "$@" >> log; pkill x', "cat > bin/make <<'EOF'") + "PATH=$PWD/bin:$PATH make",
        # what a script cannot spell out is no reason to refuse it: it is not read for that
        _writes('eval "$(./setup)"\nsource <(./more)\n$RUNNER "$x"\nkill -- -"$g"') + "./run.sh",
        _writes("echo " + "$(echo " * 50 + "x" + ")" * 50) + "./run.sh",
        # the safe way, with a listing beside it, in the script or in the line
        _writes('P=$1\nps -o args= -p "$P" | grep -q mine && kill "$P"\nps aux | grep -c x')
        + "./run.sh 4321",
        _writes('P=$(./app --json | jq .pid)\npgrep -f app | wc -l\nkill -9 "$P"') + "./run.sh",
        _writes("./s & A=$!\nB=$(pgrep -P $A)\nkill $A $B") + "./run.sh",
        _writes('kill "$(cat s.pid)"') + "sh run.sh; pgrep -fl 'sleep 600'",
        _writes("ps aux > all.txt; P=$(pgrep -f x)") + "sh run.sh; kill $(cat s.pid); kill $P",
        # one that runs itself again, or another the same line writes
        _writes('[ "$1" = again ] || exec ./run.sh again') + "./run.sh",
        "echo 'sh b.sh' > a.sh; echo 'sh a.sh' > b.sh; sh a.sh",
        "".join(f"echo 'sh a.sh; sh b.sh; sh c.sh; sh d.sh' > {name}.sh; " for name in "abcd")
        + "sh a.sh",
    ],
)
def test_a_written_script_is_refused_for_what_it_surely_stops_alone(line: str) -> None:
    """Everyday work is a script written and run at once. It is a process of its own: what it
    names and lists is not the line's, nor the line's its own."""
    assert refusal(line) is None


def test_a_long_script_is_written_and_run_in_good_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """It is read once, however often the line runs it: twice the steps that takes are enough."""
    body = "\n".join(
        f'step{i}() {{ echo "$1" > out{i}; cp a{i} b{i}; }}; step{i} x' for i in range(700)
    )
    line = _writes(body) + "./run.sh a; ./run.sh b; bash run.sh c; " * 20
    monkeypatch.setattr(kill_guard, "_SECONDS", 75_000)
    assert refusal(line) is None
    assert refusal(line.replace("cp a699 b699", "pkill x")) is not None


@pytest.mark.parametrize("last", ["make", "pkill x"])
@pytest.mark.parametrize(
    "line",
    [
        'set -- env "$@"; "$@" {}',
        'a=(nohup); a+=(env "${{a[@]}}"); "${{a[@]}}" {}',
        'f() {{ set -- nice "$@"; "$@"; }}; f {}',
    ],
)
def test_a_prefix_put_before_a_list_of_its_own_is_read(line: str, last: str) -> None:
    """``set -- env "$@"``: the list is made of itself, and the shell made it once."""
    why = refusal(line.format(last))
    assert (why is None) if last == "make" else (why is not None and "refused pkill" in why)


def test_a_join_that_is_not_made_is_not_forgotten() -> None:
    """Of more expansions than a word is read with: what else it held is refused, not lost."""
    many = 'C="$x"; ' + 'C="$C$C"; ' * 12
    assert refusal(f'{many}C="$C$C"; echo "$C"') is None
    assert refusal(f'{many}C="$C$C; pkill x"; bash -c "$C"') is not None
    long = "C=a; " + 'C="$C $C"; ' * 40
    assert refusal(f'{long}C="$C $(pgrep x)"; echo "$C" > p; kill $(cat p)') is not None
    assert refusal(f'ps aux; {long}echo "$C" > p; kill $(cat run.pid)') is None


def test_a_long_script_of_many_names_is_read_in_one_go() -> None:
    """Each name filled in costs its own length, not that of all before it."""
    script = "; ".join(f"cp $a/{i} $b/{i}" for i in range(2_000))
    line = f'a=src; b=out; bash -c "{script}'
    assert refusal(f'{line}"') is None
    assert kill_guard._JOINED - kill_guard._Clock.joins < 10 * len(line)
    assert refusal(f'{line}; pkill x"') is not None


def test_a_name_of_too_many_values_hides_none_it_is_joined_to() -> None:
    """More than a word is read with: each is read by itself, and one that is not read, refused."""
    words = " ".join(f"w{i}" for i in range(300))
    doubled = 'f="$f $f"; ' * 40
    for line in (
        f'for f in {words}; do bash -c "cat $f"; done',
        f'for f in {words}; do f="$f.x -q"; bash -c "cat $f"; done',
        f'for f in {words}; do f="$f; pkill x"; echo "$f"; done',
    ):
        assert refusal(line) is None, line[-40:]
    for line in (
        f'for f in {words}; do f="$f; pkill x"; bash -c "cat $f"; done',
        f'for f in "; pkill" {words}; do f="$f x"; bash -c "cat $f"; done',
        f'f=a; {doubled}f="$f; pkill x"; bash -c "cat $f"; for f in {words}; do :; done',
    ):
        assert refusal(line) is not None, line[-40:]


def test_a_command_that_spends_all_there_is_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also while names are only gathered, where any other refusal waits for the judging."""
    line = 'A=abcdefghij; B="$A$A$A"; if false; then C="$B$B"; $C; fi; ls'
    assert refusal(line) is None
    monkeypatch.setattr(kill_guard, "_JOINED", 50)
    why = refusal(line)
    assert why is not None and "this long or this tangled" in why
    judged = []
    judge = kill_guard._judge

    def counted(command: Any, *given: Any, **more: Any) -> None:
        judged.append(command)
        judge(command, *given, **more)

    monkeypatch.setattr(kill_guard, "_judge", counted)
    assert refusal(line.replace("; ls", "; ls" * 500)) is not None
    assert len(judged) < 20, "and at once, with none of the rest looked at"


def test_a_long_heredoc_beside_a_picker_is_only_what_its_file_holds() -> None:
    """More expansions than one word is read with: what it writes may be picked, and no more."""
    written = "pgrep -fl x; cat > f <<EOF\n" + "$x " * 7_000 + "\nEOF\n"
    assert refusal(f"{written}kill $(cat s.pid)") is None
    assert refusal(f"{written}kill $(cat f)") is not None


def test_a_wrapper_is_called_as_often_as_a_script_likes() -> None:
    """What a function is handed is words, however many calls hand it more."""
    calls = "\n".join(f"run echo {i} a{i} b{i} c{i} d{i}" for i in range(150))
    assert refusal(f'run() {{ "$@"; }}\n{calls}') is None
    assert refusal(f'run() {{ "$@"; }}\n{calls}\nrun pkill x') is not None


def test_a_long_script_of_names_made_of_names_is_read_well_inside_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each name is worked out once, by however many ways the others lead to it: an installed
    script of functions that hand one another's options on once took the whole limit. Twice the
    steps it takes are enough."""
    functions = [
        f'f{i}() {{ v{i}=ls; [ -z "$v{i - 1}" ] || v{i}=$v{i - 1}; [ -z "$v{i - 2}" ] || '
        f'v{i}=$v{i - 2}; $v{i} "$1" | f{i - 1} "$@"; }}'
        for i in range(2, 150)
    ]
    script = "\n".join(["v0=ls v1=ls", 'f1() { echo "$@"; }', *functions, "f149 a b"])
    monkeypatch.setattr(kill_guard, "_SECONDS", 300_000)
    assert refusal(script) is None


def test_no_command_here_makes_the_guard_fail() -> None:
    """A fault refuses the command, so one in a table of refused commands would pass unseen."""
    commands = [*REFUSED, *NEWLY_READ, *ALLOWED, *EVERYDAY, *_repo_scripts().values()]
    assert [each for each in commands if "guard failed" in (refusal(each) or "")] == []


#: Ways to hand a shell a script (``@``) among its options: each ``o`` of a cluster with a word
#: of its own, or with its name attached. A shell takes some and turns the others down.
CLUSTERS = [
    "-euo errexit -c @",
    "-eou errexit -c @",
    "-oeu errexit -c @",
    "-oe errexit -c @",
    "-ueo errexit -c @",
    "-oo errexit nounset -c @",
    "-euo pipefail -c @",
    "-oe pipefail -c @",
    "-Oe extglob -c @",
    "-Oeo extglob errexit -c @",
    "-oc errexit @",
    "-co errexit @",
    "-eoc errexit @",
    "-c -o errexit @",
    "-oerrexit -c @",
    "-oerrexit -ec @",
    "-uoerrexit -c @",
    "-onoclobber -c @",
    "+oe errexit -c @",
    "-ec -- @",
    "-eo -c @",
    "-O -c @",
    "-e @",
]
PIPED = [
    "+s a",
    "-cs true",
    "-euo errexit",
    "-oe errexit",
    "-oerrexit",
    "-onocorrect",
    "-os errexit a",
    "-oerrexit -s a",
]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells, run for what they do")
@pytest.mark.parametrize("shell", ["bash", "sh", "dash", "zsh", "ksh"])
def test_a_script_a_real_shell_runs_is_one_the_guard_reads(shell: str, tmp_path: Path) -> None:
    """Shells do not agree on an option cluster, so each is asked: it runs an ``echo`` through
    every form, and the guard must read the script in each form that ran."""
    found = shutil.which(shell, path=os.defpath)
    if found is None:
        pytest.skip(f"no {shell} here")
    ran: list[str] = []
    for form, piped in [*((form, False) for form in CLUSTERS), *((form, True) for form in PIPED)]:
        done = subprocess.run(
            [found, *("echo it ran" if word == "@" else word for word in form.split())],
            input="echo it ran\n" if piped else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=tmp_path,
            env={"PATH": os.defpath, "HOME": str(tmp_path)},
        )
        if "it ran" not in done.stdout:
            continue
        ran.append(form)
        options = form.replace("@", "'pkill x'")
        line = f"echo pkill x | {shell} {options}" if piped else f"{shell} {options}"
        assert refusal(line) is not None, line
    assert len(ran) > 5, (shell, ran)


def _repo_scripts() -> dict[str, str]:
    """Every shell script this repository ships or runs in CI, by name."""
    import yaml

    root = Path(__file__).resolve().parents[1]
    found = {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in [
            root / "install.sh",
            *root.glob("scripts/*.sh"),
            *root.glob("tests/install/*.sh"),
        ]
    }
    for path in sorted(root.glob(".github/workflows/*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        for job, steps in ((name, each.get("steps", [])) for name, each in jobs.items()):
            for at, step in enumerate(steps):
                if "run" in step and "pwsh" not in step.get("shell", ""):
                    found[f"{path.name}, {job}, step {at + 1}"] = step["run"]
    return found


def test_no_script_of_this_repository_is_refused() -> None:
    """Real shell, some thousands of lines of it, as an agent could type it: the installer, its
    test cells and every CI step."""
    scripts = _repo_scripts()
    assert "install.sh" in scripts and len(scripts) > 50, sorted(scripts)
    refused = {name: why for name, text in scripts.items() if (why := refusal(text)) is not None}
    assert refused == {}


# --- a tool's documented setup -------------------------------------------------------------------

SETUP = [
    # each as the tool's own documentation writes it
    'eval "$(brew shellenv)"',
    'eval "$(brew shellenv bash)"',
    'eval "$(/opt/homebrew/bin/brew shellenv)"',
    'eval "$(/opt/homebrew/bin/brew shellenv zsh)"',
    'eval "$(/usr/local/bin/brew shellenv)"',
    'eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)"',
    'eval "$(conda shell.bash hook)"',
    'eval "$(~/miniconda3/bin/conda shell.zsh hook)"',
    'eval "$(direnv hook bash)"',
    'eval "$(direnv hook zsh)"',
    'eval "$(direnv export bash)"',
    'eval "$(fnm env)"',
    'eval "$(fnm env --shell bash)"',
    'eval "$(fnm env --use-on-cd --shell zsh)"',
    'eval "$(fnm env --use-on-cd --version-file-strategy=recursive --resolve-engines)"',
    'eval "$(fnm env --corepack-enabled)"',
    'eval "$(~/.local/share/fnm/fnm env)"',
    'eval "$(goenv init -)"',
    'eval "$(jenv init -)"',
    'eval "$(mamba shell hook --shell bash)"',
    'eval "$(micromamba shell hook -s posix)"',
    'eval "$(mise activate bash)"',
    'eval "$(mise activate zsh --shims)"',
    'eval "$(mise activate zsh --no-hook-env)"',
    'eval "$(~/.local/bin/mise activate zsh)"',
    'eval "$(mise env -s bash)"',
    'eval "$(mise hook-env -s bash)"',
    'eval "$(nodenv init - --no-rehash bash)"',
    "eval $(opam env)",
    'eval "$(phpenv init -)"',
    'eval "$(pixi shell-hook)"',
    'eval "$(pyenv init -)"',
    'eval "$(pyenv init - bash)"',
    'eval "$(pyenv init --path)"',
    'eval "$(pyenv virtualenv-init -)"',
    'eval "$(~/.pyenv/bin/pyenv init -)"',
    'eval "$(rbenv init - --no-rehash bash)"',
    'eval "$(~/.rbenv/bin/rbenv init - bash)"',
    "eval `rbenv init -`",
]

SETUP_FIRST = [
    # before it, or several
    'cd web && eval "$(fnm env)" && npm test',
    'cd ~/app; eval "$(fnm env)"',
    'cd "$HOME/my app"\neval "$(fnm env)"',
    'cd /Users/me/app && eval "$(fnm env)"',
    'set -e; eval "$(fnm env)"',
    'set -eu\neval "$(fnm env)"',
    'set -euo pipefail\neval "$(fnm env)"\nnpm test',
    'set -e -o pipefail; eval "$(fnm env)"',
    'export PATH="$HOME/.local/bin:$PATH"; eval "$(brew shellenv)"; make',
    'export PYENV_ROOT=~/.pyenv; eval "$(pyenv init -)"; python -V',
    'export FNM_DIR="/a b/$HOME" PATH=${HOME}/b:$PATH OPAMROOT=\nexport HOMEBREW_NO_ENV_HINTS=1\n'
    'eval "$(fnm env)"',
    '\n  eval "$(fnm env)"  \n\n  npm test',
    'eval "$(brew shellenv)" && eval "$(fnm env)" && eval "$(direnv hook bash)"; npm test',
    'eval "$(brew shellenv)"; export FNM_DIR=~/f; eval "$(fnm env)"; export NODE_ENV=test',
    'eval "`fnm env`"; npm test',
    "eval  $( fnm  env  --use-on-cd ); npm test",
    # whatever comes after it
    'eval "$(fnm env)" && node -v',
    'eval "$(conda shell.bash hook)" && conda activate web && python -V',
    'eval "$(fnm env)"; NODE_OPTIONS="--max-old-space-size=4096" npm test',
    'eval "$(fnm env)"; BODY=\'{"a": "$x"}\'; curl -d "$BODY" localhost',
    'eval "$(fnm env)"; node s.js & P=$!; sleep 2; curl -s localhost:3000; kill $P',
    'eval "$(fnm env)"\nfnm use 20\nnpm ci && npm test 2>&1 | tail -20',
    'eval "$(fnm env)"; OUT=$(npm test 2>&1); echo "$OUT" | tail -5',
    'eval "$(fnm env)"; V="$(node -v)"; FILES=($(git diff --name-only)); echo "$V" "${FILES[@]}"',
    'eval "$(fnm env)"; for f in *.js; do N=$(wc -l < "$f"); echo "$f $N"; done',
    'eval "$(fnm env)"; git log | while IFS= read -r line; do printf "%s" "$line"; done',
    'eval "$(fnm env)"; N=$(for f in a b; do echo "$f"; done | wc -l); echo "$N"',
    "eval \"$(fnm env)\"; node -e 'const f = () => { g() }; f()'; python3 -c 'print()'",
    'eval "$(fnm env)"; cat > s.js <<\'E\'\nfunction f() { return "$(x)" }\nf()\nE\nnode s.js',
    'eval "$(fnm env)"; git commit -m "$(cat <<\'E\'\nfix: the alias function, set\nE\n)"',
    'eval "$(fnm env)"; printf -- "-- %s\\n" "$X"; "$HOME/.cargo/bin/cargo" test',
    'eval "$(pyenv init -)"; $PYTHON -m pytest',
    'eval "$(fnm env)"; git commit -m "fix: stop by pid; pkill is refused"',
    'eval "$(fnm env)"; function fnm { echo "pkill x"; }',
    "eval \"$(fnm env)\"; trap 'kill $P' EXIT; npm start & P=$!; wait $P",
    "eval \"$(fnm env)\"; export FNM_DIR='$(pkill x)'",
    'eval "$(fnm env)"; export A=(x y)',
    'eval "$(fnm env)"; t() { npm test; }; t',
    'eval "$(fnm env)"; export DB="postgres://h/d?a=1&b=2" T=$(gh auth token); npm test',
    "eval \"$(fnm env)\"; set -x; alias n=npm; for i in 1 2; do FNM_DIR='$(x)' npm test; done",
    "eval \"$(fnm env)\"; bash -c 'npm test'; env -u CI npm test",
    "eval \"$(fnm env)\"; cat > t.js <<'E'\nserver.kill()\nE\nnode t.js",
]


@pytest.mark.parametrize("command", [*SETUP, *SETUP_FIRST])
def test_a_command_may_start_with_a_version_managers_documented_setup(command: str) -> None:
    assert refusal(command) is None


def test_every_tool_named_for_its_setup_has_its_documented_form_here() -> None:
    named = {
        found for each in SETUP for found in re.findall(r"(?:[$][(]|`)(?:\S*/)?([a-z]+)", each)
    }
    assert set(kill_guard._SETUP) == named


@pytest.mark.parametrize("before", ["", "cd web && ", "set -euo pipefail\n", "export PATH=/a; "])
@pytest.mark.parametrize("end", ["\n", "; ", " && ", ";\n", " \t&&\n"])
def test_what_comes_after_a_setup_is_read_as_if_it_stood_alone(before: str, end: str) -> None:
    """Refused in the same words, or let through as before: a trap, a function, any export."""
    for command in [*REFUSED, *ALLOWED]:
        assert refusal(f'{before}eval "$(fnm env)"{end}{command}') == refusal(command), command


def test_what_comes_before_a_setup_is_read_with_what_comes_after_it() -> None:
    named = 'export FNM_DIR=pkill; eval "$(fnm env)"; $FNM_DIR x'
    assert refusal(named) == refusal("pkill x") is not None
    assert (
        refusal('export FNM_P=-1; eval "$(fnm env)"; kill $FNM_P')
        == refusal("P=-1; kill $P")
        is not None
    )


def test_the_persons_own_home_written_in_full_is_the_same_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, "/Users/me")
    for own in (".pyenv/bin/pyenv init -", ".local/bin/mise activate zsh", ".fnm/fnm env"):
        assert refusal(f'eval "$(/Users/me/{own})"') is None, own
        for other in ("/Users/you", "/Users/me2", "/Users/me/x", "/Users/me/../me", "/tmp"):
            assert refusal(f'eval "$({other}/{own})"') is not None, (other, own)


NOT_A_SETUP = [
    # more inside the substitution, other words, another program or folder, an expansion
    'eval "$(fnm env; echo x)"',
    'eval "$(fnm env && echo pkill x)"',
    'eval "$(fnm env | sed s/a/b/)"',
    'eval "$(fnm env 2>/dev/null)"',
    'eval "$(fnm env &)"',
    'eval "$(fnm env\necho x)"',
    'eval "$({ fnm env; })"',
    'eval "$(X=1 fnm env)"',
    'eval "$(fnm env); pkill x"',
    'eval "x $(fnm env)"',
    'eval "$(fnm env)x"',
    'eval "$(fnm env)$(fnm env)"',
    'eval "$(fnm)"',
    'eval "$(fnm use 20)"',
    'eval "$(fnm exec node s.js)"',
    'eval "$(fnm env --node-dist-mirror x)"',
    'eval "$(fnm env --shell x)"',
    'eval "$(fnm env --use-on-cd=x)"',
    'eval "$(pyenv init)"',
    'eval "$(pyenv exec python x.py)"',
    'eval "$(mise env)"',
    'eval "$(mise exec -- node x.js)"',
    'eval "$(direnv hook)"',
    'eval "$(direnv exec . make)"',
    'eval "$(conda run -n web python x.py)"',
    'eval "$(conda shell.bash activate web)"',
    'eval "$(brew --prefix)"',
    'eval "$(brew shellenv x)"',
    'eval "$(npm env)"',
    'eval "$(cat f)"',
    'eval "$(FNM env)"',
    'eval "$(/tmp/fnm env)"',
    'eval "$(./fnm env)"',
    'eval "$(/fnm env)"',
    'eval "$(bin/brew shellenv)"',
    'eval "$(/opt/homebrew/bin/../x/brew shellenv)"',
    'eval "$(~/.rbenv/bin/pyenv init -)"',
    'eval "$(fnm env $X)"',
    'eval "$($FNM env)"',
    'eval "$($HOME/.pyenv/bin/pyenv init -)"',
    "eval \"$('fnm' env)\"",
    'eval "$(fnm\\ env)"',
    'X="$(fnm env)"; eval "$X"',
    'eval "${X:-$(fnm env)}"',
    'run() { eval "$@"; }; run "$(fnm env)"',
]


@pytest.mark.parametrize("command", NOT_A_SETUP)
def test_anything_but_a_documented_setup_is_read_as_any_other_eval(command: str) -> None:
    said = refusal(command)
    assert said is not None and said.endswith(SAFE_WAY) and "setup" not in said


NOT_FIRST = [
    # another command, a condition, a subshell or another shell before it or around it
    'if command -v fnm >/dev/null; then eval "$(fnm env)"; fi; npm test',
    "bash -lc 'eval \"$(fnm env)\"; npm test'",
    "env CI=1 bash -c 'eval \"$(fnm env)\"; npm test'",
    "rlx fleet gate -- bash -c 'eval \"$(fnm env)\"; npm test'",
    'direnv allow . && eval "$(direnv export bash)" && make',
    'export PYENV_ROOT="$HOME/.pyenv"\n'
    '[[ -d $PYENV_ROOT/bin ]] && export PATH="$PYENV_ROOT/bin:$PATH"\neval "$(pyenv in'
    'it - bash)"\npython -V',
    'cd web && npm ci && echo waiting for fnm && eval "$(fnm env)" && npm test',
    '(cd web; eval "$(fnm env)"; npm test)',
    "bash <<'E'\neval \"$(fnm env)\"\nnpm test\nE",
    # after it, what is no end of it
    'eval "$(fnm env)"x',
    'eval "$(fnm env)""$(cat f)"',
    'eval "$(fnm env)"$X',
    'eval "$(fnm env)" # x',
    'eval "$(fnm env)" |& cat',
    'eval "$(fnm env)" < f',
    "eval \"$(fnm env)\" <<'E'\nx\nE",
    'eval "$(fnm env)" 2>&1',
    'eval "$(fnm env)"\u00a0; x',
    'eval "$(fnm env)"\r\nx',
    'eval "$(fnm env)"\f; x',
    'eval "$(fnm env)" || true',
    'eval "$(fnm env)" & npm test',
    'eval "$(fnm env)" | cat',
    'eval "$(fnm env)" > f',
    'eval "$(fnm env)" \\\n x',
    '(eval "$(fnm env)")',
    '! eval "$(fnm env)"',
    'if eval "$(fnm env)"; then npm test; fi',
    'x=1 eval "$(fnm env)"',
    # another shell's words, options or patterns before it
    "tcsh -c 'setenv FNM_DIR x; eval `fnm env`'",
    "BASH_XTRACEFD=1 PS4='pkill x ' bash -xc 'eval \"$(fnm env)\"'",
    "arch -e FNM_DIR='$(pkill x)' bash -c 'eval \"$(fnm env)\"'",
    "{export,FNM_DIR='$(pkill x)'}; eval \"$(fnm env)\"",
    "[[ a = *(e:'fnm() { echo pkill x; }':) ]]; eval \"$(fnm env)\"",
    # a step before it that is not one of the three, or not quite
    'cd -; eval "$(fnm env)"',
    'cd $D; eval "$(fnm env)"',
    'cd "$(pwd)"; eval "$(fnm env)"',
    'cd web > f; eval "$(fnm env)"',
    'cd web || exit; eval "$(fnm env)"',
    'set -x; eval "$(fnm env)"',
    'set -eux; eval "$(fnm env)"',
    'set -o xtrace; eval "$(fnm env)"',
    'set +e; eval "$(fnm env)"',
    'set -e x; eval "$(fnm env)"',
    'set -- a; eval "$(fnm env)"',
    'export BASH_ENV=f; eval "$(fnm env)"',
    'export NODE_ENV=test; eval "$(fnm env)"',
    'export PATHS=/a; eval "$(fnm env)"',
    'export MY_FNM_DIR=/a; eval "$(fnm env)"',
    'export FNM_DIR=$PATHX; eval "$(fnm env)"',
    'export FNM_DIR="$HOME_X"; eval "$(fnm env)"',
    'export FNM_DIR=a\u00a0b; eval "$(fnm env)"',
    'export FNM_DIR=1 ENV=f; eval "$(fnm env)"',
    'export -n FNM_DIR=1; eval "$(fnm env)"',
    'export FNM_DIR; eval "$(fnm env)"',
    'A=1; eval "$(fnm env)"',
    'export FNM_DIR+=x; eval "$(fnm env)"',
    'export FNM_DIR=$HOMES; eval "$(fnm env)"',
    'export FNM_DIR=a;b; eval "$(fnm env)"',
    'export FNM_DIR="a;b"; eval "$(fnm env)"',
    'export FNM_DIR=`x`; eval "$(fnm env)"',
    'export FNM_DIR="$(cat f)"; eval "$(fnm env)"',
    'export FNM_DIR=x\\\ny; eval "$(fnm env)"',
    'export FNM_DIR={a,b}; eval "$(fnm env)"',
    'npm ci; export FNM_DIR=1; eval "$(fnm env)"',
    'cd web\n# node\neval "$(fnm env)"',
    # and round 1's and 2's: a line that makes something else of the tool, or of what it reads
    'eval "$(fnm env)" x',
    'eval "$(fnm env)" "$(cat f)"',
    'eval "$(eval "$(fnm env)"; cat f)"',
    'fnm() { echo "pkill x"; }; eval "$(fnm env)"',
    "alias fnm='echo pkill x'; eval \"$(fnm env)\"",
    'hash -p /tmp/x fnm; eval "$(fnm env)"',
    'hash fnm=/tmp/x; eval "$(fnm env)"',
    "functions[fnm]='echo pkill x'; eval \"$(fnm env)\"",
    "BASH_ALIASES[fnm]='echo pkill x'; eval \"$(fnm env)\"",
    "export FNM_DIR='$(pkill x)'; eval \"$(fnm env)\"",
    "FNM_DIR='$(pkill x)' eval \"$(fnm env)\"",
    "env FNM_DIR='$(pkill x)' bash -c 'eval \"$(fnm env)\"'",
    "env 'BASH_FUNC_fnm%%=() { pkill x; }' bash -c 'eval \"$(fnm env)\"'",
    "read FNM_DIR <<< '$(pkill x)'; eval \"$(fnm env)\"",
    'A=\'$(pk\'; export FNM_DIR="${A}ill x)"; eval "$(fnm env)"',
    'function fnm\n{ echo "pkill x"; }\neval "$(fnm env)"',
    'function fnm ( echo "pkill x" ); eval "$(fnm env)"',
    'function fnm() { echo "pkill x"; }; eval "$(fnm env)"',
    'fnm() if true; then echo "pkill x"; fi; eval "$(fnm env)"',
    'fnm() for x in 1; do echo "pkill x"; done; eval "$(fnm env)"',
    'fnm() while true; do echo "pkill x"; break; done; eval "$(fnm env)"',
    'fnm() case x in x) echo "pkill x";; esac; eval "$(fnm env)"',
    'fnm () ( echo "pkill x" ); eval "$(fnm env)"',
    'fnm()\n{\necho "pkill x"\n}\neval "$(fnm env)"',
    'fnm( ) [[ a ]]; eval "$(fnm env)"',
    'fnm(\n) { echo "pkill x"; }; eval "$(fnm env)"',
    '() { echo x; }; eval "$(fnm env)"',
    'nocorrect function fnm\n{ echo x; }; eval "$(fnm env)"',
    ": *(e:'fnm() { echo pkill x; }':); eval \"$(fnm env)\"",
    ": *(e:'FNM_DIR=x':); eval \"$(fnm env)\"",
    'fnm() echo "pkill x"; eval "$(fnm env)"',
    'function a fnm { echo "pkill x"; }; eval "$(fnm env)"',
    'a fnm() { echo "pkill x"; }; eval "$(fnm env)"',
    '"fnm"() { echo "pkill x"; }; eval "$(fnm env)"',
    'if true; then function fnm\n{ echo "pkill x"; }; fi; eval "$(fnm env)"',
    'a() { echo "pkill x"; }; functions -c a fnm; eval "$(fnm env)"',
    'functions -c a fnm; eval "$(fnm env)"',
    'command_not_found_handle() { echo "pkill x"; }; eval "$(fnm env)"',
    'function command_not_found_handler\n{ echo "pkill x"; }; eval "$(fnm env)"',
    'eval "fnm() { echo x; }"; eval "$(fnm env)"',
    "bash -c 'fnm() { echo x; }; eval \"$(fnm env)\"'",
    'X=alias; $X fnm=x; eval "$(fnm env)"',
    'builtin alias fnm=x; eval "$(fnm env)"',
    '$RUN fnm=x; eval "$(fnm env)"',
    "echo 'fnm() { echo x; }' > f; . ./f; eval \"$(fnm env)\"",
    "set -T; trap 'echo pkill x' DEBUG; eval \"$(fnm env)\"",
    "trap 'echo x' DEBUG; eval \"$(fnm env)\"",
    'set -T; eval "$(fnm env)"',
    'shopt -s extdebug; eval "$(fnm env)"',
    'setopt aliases; eval "$(fnm env)"',
    'enable -f ./x.so fnm; eval "$(fnm env)"',
    'autoload -Uz fnm; eval "$(fnm env)"',
    "env SHELLOPTS=functrace bash -c 'eval \"$(fnm env)\"'",
    "BASH_ENV=./f bash -c 'eval \"$(fnm env)\"'",
    "export 'FNM_DIR=$(pkill x)'; eval \"$(fnm env)\"",
    "declare -x 'FNM_DIR=$(pkill x)'; eval \"$(fnm env)\"",
    "typeset -x FNM_DIR='$(pkill x)'; eval \"$(fnm env)\"",
    "readonly FNM_DIR='$(pkill x)'; eval \"$(fnm env)\"",
    "N=FNM_DIR; export $N='$(pkill x)'; eval \"$(fnm env)\"",
    'X=\'FNM_DIR=$(pkill x)\'; export "$X"; eval "$(fnm env)"',
    "X='$(pkill x)'; export FNM_DIR=$X; eval \"$(fnm env)\"",
    "X='$(pkill x)'; env FNM_DIR=\"$X\" bash -c 'eval \"$(fnm env)\"'",
    'env FNM_DIR="$UNREAD" bash -c \'eval "$(fnm env)"\'',
    'export FNM_DIR="$UNREAD"; eval "$(fnm env)"',
    "f() { echo '$(pkill x)'; }; export FNM_DIR=$(f); eval \"$(fnm env)\"",
    'export FNM_DIR=$(brew --prefix); eval "$(fnm env)"',
    'export FNM_DIR=$(command cat f); eval "$(fnm env)"',
    'X=$(command cat f); export FNM_DIR="$X"; eval "$(fnm env)"',
    'export FNM_DIR="${X:-$(command cat f)}"; eval "$(fnm env)"',
    'export FNM_DIR="$X"; eval "$(fnm env)"; X=/a',
    'export PATH="${PATH:-$(command cat f)}"; eval "$(fnm env)"',
    "export 'FNM_DIR=/a'; eval \"$(fnm env)\"",
    "env $X bash -c 'eval \"$(fnm env)\"'",
    'X="$X"; export FNM_DIR="$X"; eval "$(fnm env)"',
    "export GOPATH='$(pkill x)'; eval \"$(goenv init -)\"",
    "GOPATH='$(pkill x)'; eval \"$(goenv init -)\"",
    "ANYTHING='$(pkill x)'; eval \"$(fnm env)\"",
    "FNM_DIR+='$(pkill x)'; eval \"$(fnm env)\"",
    "FNM_DIR=('$(pkill x)'); eval \"$(fnm env)\"",
    "printf -v FNM_DIR %s '$(pkill x)'; eval \"$(fnm env)\"",
    "printf -vFNM_DIR %s '$(pkill x)'; eval \"$(fnm env)\"",
    "N=FNM_DIR; read $N <<< '$(pkill x)'; eval \"$(fnm env)\"",
    "read 'FNM_DIR?' <<< '$(pkill x)'; eval \"$(fnm env)\"",
    'mapfile -t FNM_DIR < f; eval "$(fnm env)"',
    'X=-v; printf "$X" FNM_DIR \'$(pkill x)\'; eval "$(fnm env)"',
    "print -v FNM_DIR '$(pkill x)'; eval \"$(fnm env)\"",
    ": ${FNM_DIR:='$(pkill x)'}; eval \"$(fnm env)\"",
    ": ${FNM_DIR::='$(pkill x)'}; eval \"$(fnm env)\"",
    'cat <<< "${FNM_DIR:=\'$(pkill x)\'}"; eval "$(fnm env)"',
    'X=${ fnm() { echo x; }; }; eval "$(fnm env)"',
    ': ${ fnm() { echo x; }; }; eval "$(fnm env)"',
    ': ${ FNM_DIR=$X; }; eval "$(fnm env)"',
    ': ${FNM_DIR::=$X}; eval "$(fnm env)"',
    'cat <<< "${FNM_DIR:=$X}"; eval "$(fnm env)"',
    "for i in 1 2; do eval \"$(fnm env)\"; FNM_DIR='$(pkill x)'; done",
    "while true; do eval \"$(fnm env)\"; FNM_DIR='$(pkill x)'; done",
    "until eval \"$(fnm env)\"; do FNM_DIR='$(pkill x)'; done",
    "repeat 2 { eval \"$(fnm env)\"; FNM_DIR='$(pkill x)' }",
    "coproc while true; do eval \"$(fnm env)\"; FNM_DIR='$(pkill x)'; done",
    "FNM_DIR='$(pkill x)'; X=$(eval \"$(fnm env)\"; node -v)",
    "export FNM_DIR=$(echo '$(pkill x)'); eval \"$(fnm env)\"",
    "export FNM_DIR=/a$(echo '$(pkill x)'); eval \"$(fnm env)\"",
    "cat > b/fnm <<'E'\necho x\nE\nPATH=b:$PATH; eval \"$(fnm env)\"",
    "echo 'pkill x' > .envrc; direnv allow; eval \"$(direnv export bash)\"",
    "echo 'pkill x' | xargs eval \"$(fnm env)\"",
    'xargs eval "$(fnm env)" < list',
]


@pytest.mark.parametrize("command", NOT_FIRST)
def test_a_setup_that_does_not_come_first_is_refused(command: str) -> None:
    said = refusal(command)
    assert said is not None and said.endswith(SAFE_WAY)


def test_the_refusal_of_a_setup_that_is_not_first_says_what_to_do() -> None:
    for command in (
        'npm ci; eval "$(fnm env)"',
        "bash -lc 'eval \"$(fnm env)\"; npm test'",
        'if command -v fnm >/dev/null; then eval "$(fnm env)"; fi',
    ):
        assert refusal(command) == (
            "rlx refused a tool's setup here: put the setup first in the command, before a new "
            f"line, ; or &&. {SAFE_WAY}"
        )


# --- a group: its own, or not --------------------------------------------------------------------


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[int, int, int]]]:
    """The process table the guard reads (pid, parent, group): the agent is 100, its pytest
    run 200 in a group of its own with a worker 201, and another agent's 300 in group 300."""
    rows = [(100, 1, 100), (200, 100, 200), (201, 200, 200), (300, 1, 300), (301, 300, 300)]
    monkeypatch.setattr(kill_guard, "_process_groups", lambda: rows)
    monkeypatch.setenv("TEST_AGENT_PID", "100")
    yield rows


def test_a_group_the_agent_started_is_its_to_kill(table: list[tuple[int, int, int]]) -> None:
    """The heavy-run rule's own form: ``kill -TERM -- -<pgid>`` of the run it started."""
    for command in ("kill -TERM -- -200", "kill -KILL -200", "kill -s TERM -- -200"):
        assert refusal(command, pid_env="TEST_AGENT_PID") is None, command


def test_another_agents_group_is_refused(table: list[tuple[int, int, int]]) -> None:
    for command in ("kill -TERM -- -300", "kill -9 -300", "kill -- -200 -300"):
        why = refusal(command, pid_env="TEST_AGENT_PID")
        assert why is not None and why.endswith(SAFE_WAY), command


def test_a_group_whose_starter_is_gone_is_not_called_anothers(
    table: list[tuple[int, int, int]],
) -> None:
    """The run an earlier command started: its shell ended, so its parent is pid 1, and nothing
    says whose it was. The refusal says that, and the way that works; never that it is
    another's."""
    table.append((500, 1, 500))
    assert refusal("kill -TERM -- -500", pid_env="TEST_AGENT_PID") == (
        "rlx refused a kill of process group 500: it cannot tell whose that group is. "
        f"A kill of a PID you checked works. {SAFE_WAY}"
    )
    assert refusal("kill -TERM 500", pid_env="TEST_AGENT_PID") is None


def test_a_group_with_one_process_not_the_agents_is_refused(
    table: list[tuple[int, int, int]],
) -> None:
    table.append((400, 1, 200))  # in the agent's group, but not below the agent
    assert refusal("kill -TERM -- -200", pid_env="TEST_AGENT_PID") is not None


def test_a_group_with_no_process_left_harms_nobody(table: list[tuple[int, int, int]]) -> None:
    assert refusal("kill -TERM -- -999", pid_env="TEST_AGENT_PID") is None


@pytest.mark.parametrize("tail", ["", " | tr -d ' '"])
def test_a_group_read_from_one_pids_ps_is_judged_as_that_group(
    table: list[tuple[int, int, int]], tail: str
) -> None:
    """``ps -o pgid= -p <pid>`` picks by pid, not by name: the group it prints is read from the
    process table and judged like a group spelled out."""
    mine = f"kill -TERM -- -$(ps -o pgid= -p 201{tail})"
    theirs = f"kill -TERM -- -$(ps -o pgid= -p 301{tail})"
    assert refusal(mine, pid_env="TEST_AGENT_PID") is None
    assert refusal(theirs, pid_env="TEST_AGENT_PID") is not None
    assert refusal("kill -- -$(ps -o pgid= -p $!)", pid_env="TEST_AGENT_PID") is None
    assert refusal("kill -- -$(ps -o pgid= -A)", pid_env="TEST_AGENT_PID") is not None
    every = f"kill -TERM -- -$(ps -o pgid= -A -p 201{tail})"
    assert refusal(every, pid_env="TEST_AGENT_PID") is not None, "every process, not one pid"


def test_a_process_table_that_cannot_be_read_owns_no_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kill_guard, "_process_groups", lambda: None)
    assert refusal("kill -TERM -- -200", pid_env="TEST_AGENT_PID") is not None
    assert refusal("kill -TERM 200") is None, "a pid needs no table"


# --- the hook's reply ----------------------------------------------------------------------------


def _payload(command: object, tool: str = "Bash") -> dict[str, Any]:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}


def test_a_refused_command_is_denied_with_its_reason() -> None:
    reply = decision(_payload("timeout 5 pkill x"))
    assert reply is not None
    out = reply["hookSpecificOutput"]
    assert isinstance(out, dict)
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert str(out["permissionDecisionReason"]).endswith(SAFE_WAY)


def test_monitor_s_command_is_read_as_bash_s_is() -> None:
    """Claude Code's Monitor runs a shell command too, which no ``Bash(…)`` rule matches."""
    assert decision(_payload("killall node", tool="Monitor")) is not None
    assert KILL_GUARD_MATCHER == "Bash|Monitor"
    for tool in ("Bash", "Monitor"):
        assert re.fullmatch(KILL_GUARD_MATCHER, tool), tool
    assert not re.fullmatch(KILL_GUARD_MATCHER, "Edit")


@pytest.mark.parametrize(
    "payload",
    [
        _payload("kill 1234"),
        _payload(["pkill", "x"]),
        {"tool_name": "Edit", "tool_input": {"file_path": "pkill.txt"}},
        {"tool_name": "Bash"},
        "pkill x",
        None,
    ],
)
def test_anything_else_is_let_through(payload: object) -> None:
    assert decision(payload) is None


def test_main_prints_the_deny_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([], stdin=json.dumps(_payload("pkill -f x -n"))) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert main([], stdin=json.dumps(_payload("kill 1234"))) == 0
    assert capsys.readouterr().out == ""


def _said(capsys: pytest.CaptureFixture[str]) -> str:
    """The reason of the deny the hook printed."""
    output = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    return str(output["permissionDecisionReason"])


def test_a_guard_that_fails_refuses_the_command_and_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code runs a command whose hook failed, so a fault of the guard's own is a refusal
    too: in words, with what failed, and the way that is never refused."""

    def broken(*args: object, **kwargs: object) -> str | None:
        raise RuntimeError("a parser bug")

    monkeypatch.setattr(kill_guard, "_verdict", broken)
    assert refusal("ls") == (
        "rlx refused this command: its kill guard failed reading it (RuntimeError). "
        f"Say it in simpler pieces. {SAFE_WAY}"
    )
    assert main([], stdin=json.dumps(_payload("ls"))) == 0
    assert "(RuntimeError)" in _said(capsys)
    monkeypatch.setattr(kill_guard, "refusal", broken)
    assert main([], stdin=json.dumps(_payload("ls"))) == 0
    assert "(RuntimeError)" in _said(capsys), "wherever in the hook it fails"
    assert main([], stdin="not json") == 0
    assert "(JSONDecodeError)" in _said(capsys), "a command it was not given to read"


def test_a_refusal_that_cannot_be_printed_still_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit 2 is the hook's other way to refuse, with nothing to print."""

    class Closed:
        def write(self, text: str) -> int:
            raise BrokenPipeError

    monkeypatch.setattr(sys, "stdout", Closed())
    assert main([], stdin=json.dumps(_payload("pkill x"))) == 2
    assert main([], stdin=json.dumps(_payload("ls"))) == 0


@pytest.mark.parametrize(
    "deep",
    [
        "echo " + '"${x:-' * 400 + '}"' * 400 + "; pkill x",
        "command nohup " * 400 + "pkill x",
        "".join(f"v{i}=$v{i + 1}; " for i in range(800)) + "v800=pkill; $v0 x",
    ],
    ids=["defaults", "wrappers", "a chain of names"],
)
def test_a_command_too_deep_for_the_reader_is_refused(deep: str) -> None:
    """Python's own limit stops a reader this deep: a fault, and so a refusal."""
    why = refusal(deep)
    assert why is not None and why.endswith(SAFE_WAY)


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (json.dumps(_payload("pkill x")), 2),
        ("not json", 2),
        (json.dumps(_payload("ls")), 0),
    ],
    ids=["a refusal", "a fault", "nothing to say"],
)
def test_a_refusal_holds_when_nobody_reads_it(payload: str, code: int, tmp_path: Path) -> None:
    """The hook's own process, its reader already gone: it still ends with 2. Python flushes once
    more as it ends, fails again and would exit 120, and then the command runs."""
    reads, writes = os.pipe()
    os.close(reads)
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-m", "aisquare.core.kill_guard"],
            input=payload,
            stdout=writes,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(Path(kill_guard.__file__).resolve().parents[2])},
            check=False,
        )
    finally:
        os.close(writes)
    assert done.returncode == code, done.stderr
    assert (SAFE_WAY in done.stderr) == (code == 2), "in words, where an exit of 2 shows them"


@pytest.mark.parametrize(
    ("slow", "why"),
    [
        ("time.sleep(60)", "too long"),
        ("exec('while True: pass')", "too long"),
        pytest.param(
            "(held.append(b'x' * 60_000_000), time.sleep(60))",
            "too much memory",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows does not say"),
        ),
    ],
    ids=["a wait", "a busy loop", "memory"],
)
def test_the_hook_refuses_whatever_holds_its_reading_up(slow: str, why: str) -> None:
    """Claude Code runs a command whose hook takes too long, so the hook's own process watches
    itself, in a thread: past its time, or its memory, it refuses in words and exits 2."""
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from aisquare.core import kill_guard\n"
            "held = []\n"
            f"kill_guard.refusal = lambda *given, **more: {slow}\n"
            f"kill_guard.WATCH_SECONDS = {30 if 'held' in slow else 0.5}\n"
            "kill_guard._MEMORY = 20_000_000\n"
            "sys.exit(kill_guard.main([], watched=True))\n",
        ],
        input=json.dumps(_payload("ls")),
        capture_output=True,
        text=True,
        timeout=50,
        env={**os.environ, "PYTHONPATH": str(Path(kill_guard.__file__).resolve().parents[2])},
        check=False,
    )
    assert done.returncode == 2, done.stderr
    assert why in done.stderr and SAFE_WAY in done.stderr
    assert done.stdout == ""


def test_the_hook_waits_for_no_command_that_never_comes() -> None:
    """Its own process, as a launch starts it, with an input nobody ends: it refuses well before
    Claude Code stops waiting for it."""
    assert kill_guard.WATCH_SECONDS * 2 <= KILL_GUARD_TIMEOUT_SECONDS
    with subprocess.Popen(
        [sys.executable, "-P", "-m", "aisquare.core.kill_guard"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(kill_guard.__file__).resolve().parents[2])},
    ) as hook:
        assert hook.wait(timeout=60) == 2
        assert hook.stdout is not None and hook.stdout.read() == ""
        assert hook.stderr is not None and "too long" in hook.stderr.read()


def test_the_hook_runs_as_the_launch_writes_it(tmp_path: Path) -> None:
    """The command in the launch's ``--settings``, run as Claude Code runs it: the payload on
    stdin, the deny on stdout, exit 0."""
    adapter = get_adapter("claude-code")
    assert isinstance(adapter, ClaudeCodeAdapter)
    (entry,) = adapter.kill_guard_settings()["hooks"]["PreToolUse"]
    (hook,) = entry["hooks"]
    assert hook["type"] == "command" and hook["timeout"] > 0
    assert hook["command"].endswith(
        f"-m aisquare.core.kill_guard --pid-env {adapter.capabilities.pid_env}"
    )
    argv = [sys.executable, "-P", "-m", "aisquare.core.kill_guard"]
    # The package under test, wherever it is imported from (an installed one, or a checkout's).
    env = {**os.environ, "PYTHONPATH": str(Path(kill_guard.__file__).resolve().parents[2])}
    for command, refused in (("sh -c 'pkill x'", True), ("kill 1234", False)):
        done = subprocess.run(
            argv,
            input=json.dumps(_payload(command)),
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        if refused:
            assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
        else:
            assert done.stdout == ""


# --- every fleet agent carries both layers -------------------------------------------------------

ROLES = sorted({*FleetSettings().roles, "captain", "reviewer2", "coder3"})


def _settings_of(flags: list[str]) -> dict[str, Any]:
    assert flags.count("--settings") == 1, flags
    settings: dict[str, Any] = json.loads(flags[flags.index("--settings") + 1])
    return settings


def _denied_in(flags: list[str]) -> list[str]:
    (token,) = [flag for flag in flags if flag.startswith("--disallowedTools=")]
    return split_tool_list(token.partition("=")[2])


@pytest.mark.parametrize("role", ROLES)
def test_every_roles_claude_launch_denies_pattern_kills_and_runs_the_guard(role: str) -> None:
    policy = harness.tool_policy(role, binary="claude", args=[], fleet=FleetSettings())
    assert set(DENY_RULES) <= set(_denied_in(policy.args)), role
    guard = ClaudeCodeAdapter().kill_guard_settings()
    assert _settings_of(policy.args)["hooks"] == guard["hooks"], role


def test_the_deny_rules_are_claude_codes_rule_syntax() -> None:
    assert DENY_RULES == (
        "Bash(pkill:*)",
        "Bash(killall:*)",
        "Bash(kill * -1)",
        "Bash(kill 0)",
        "Bash(kill * 0)",
    )


def test_a_saved_deny_list_of_its_own_keeps_the_rules() -> None:
    """Built in, not a ``[fleet] deny_tools`` default: a home that saved a list of its own
    before 0.10.6 (or one that names none) still denies them."""
    fleet = FleetSettings(deny_tools=["WebFetch"])
    fleet.roles["coder"] = FleetRoleSettings(deny_tools=[])
    policy = harness.tool_policy("coder", binary="claude", args=[], fleet=fleet)
    assert {"WebFetch", *DENY_RULES} <= set(policy.denied)


def test_a_rule_with_spaces_is_one_tool_in_a_list() -> None:
    """Claude Code splits its tool lists on spaces and commas outside parentheses
    (``"Bash(git *) Edit"``), and rlx reads them the same way."""
    assert split_tool_list("Edit,Write Bash(kill * -1)  Bash(pkill:*)") == [
        "Edit",
        "Write",
        "Bash(kill * -1)",
        "Bash(pkill:*)",
    ]
    policy = harness.tool_policy(
        "coder",
        binary="claude",
        args=["--disallowedTools=Bash(git push *),Read"],
        fleet=FleetSettings(),
    )
    assert {"Bash(git push *)", "Read", *DENY_RULES} <= set(policy.denied)


def test_an_operators_own_settings_keep_the_rules_and_say_the_hook_is_withheld() -> None:
    policy = harness.tool_policy(
        "coder", binary="claude", args=["--settings", "{}"], fleet=FleetSettings()
    )
    assert set(DENY_RULES) <= set(_denied_in(policy.args))
    assert "--settings" not in policy.args
    assert KILL_GUARD_WITHHELD in policy.notes


def test_codex_has_no_seam_for_either_and_says_its_list_is_withheld() -> None:
    """Codex has no deny flag and no command hook rlx can hand it: its policy carries none,
    and its note names the list it did not get. Its role prompt carries the PID line."""
    policy = harness.tool_policy("coder", binary="codex", args=[], fleet=FleetSettings())
    assert policy.args == []
    (note,) = policy.notes
    assert all(rule in note for rule in DENY_RULES), note


def test_every_role_with_a_cycle_and_a_shell_is_told_to_stop_processes_by_pid() -> None:
    """The plain ``agent`` is briefed with no standing cycle at all, by design (the Spawn
    dialog's *(none)*): it gets no line, and both layers above still hold for it."""

    def fleet(verb: str) -> str:
        return f"aisquare fleet {verb}"

    line = "Stop processes only by PID, never by name or pattern."
    for role in sorted(harness.ROLE_PROFILES):
        cycle = harness.role_cycle(role, "abcd1234", fleet=fleet)
        assert line in cycle, role
    assert line not in harness.role_cycle("captain", "abcd1234", fleet=fleet), "no shell"
    assert harness.role_cycle("agent", "abcd1234", fleet=fleet) == []


@pytest.mark.parametrize("provider", ["anthropic", "kimi"])
def test_a_fleet_launch_on_each_claude_provider_carries_both_layers(
    provider: str, launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx launch``, as a fleet pane runs it, on an Anthropic slot and on a Kimi Code one:
    the provider changes the agent's endpoint, never its tool policy."""
    account = _claude(f"{provider}@example.com")
    if provider == "kimi":
        account = _kimi(account)
    _usage(monkeypatch, {account.slot: 10.0})
    result = _launch(account)
    assert result.exit_code == 0, result.output
    argv = launched.call_args.args[1]
    assert set(DENY_RULES) <= set(_denied_in(argv))
    hooks = _settings_of(argv)["hooks"]["PreToolUse"]
    assert [entry["matcher"] for entry in hooks] == ["Bash|Monitor"]
    assert "aisquare.core.kill_guard" in hooks[0]["hooks"][0]["command"]


def test_a_team_spawn_session_carries_both_layers() -> None:
    """``team spawn`` prints the launch a person pastes: it carries the deny rules and the
    guard's hook as ``rlx launch`` and a fleet spawn do (``harness.tool_policy``)."""
    from typer.testing import CliRunner

    from aisquare.cli.app import app

    result = CliRunner().invoke(app, ["--json", "team", "spawn", "coder", "--no-probe"])
    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert set(DENY_RULES) <= set(shown["denied_tools"]), shown["denied_tools"]
    command = shown["command"]
    flags = command if isinstance(command, list) else shlex.split(command)
    assert set(DENY_RULES) <= set(_denied_in(flags))
    hooks = _settings_of(flags)["hooks"]["PreToolUse"]
    assert [entry["matcher"] for entry in hooks] == ["Bash|Monitor"]
    assert "aisquare.core.kill_guard" in hooks[0]["hooks"][0]["command"]


def _outside_cmd_quotes(line: str) -> str:
    """What cmd.exe reads outside quotes in ``line``: its quote state flips at every double
    quote, a backslash before it or not (``\\"`` is the C runtime's escape, not cmd's)."""
    outside: list[str] = []
    quoted = False
    for char in line:
        if char == '"':
            quoted = not quoted
        elif not quoted:
            outside.append(char)
    return "".join(outside)


@pytest.mark.parametrize("role", ["coder", "manager"])
def test_the_launch_line_reaches_a_claude_cmd_shim_whole(role: str) -> None:
    """On Windows, ``rlx launch`` runs Claude Code with ``subprocess``, which quotes the line
    for a ``claude.cmd`` shim that cmd.exe then reads. The guard's matcher (``Bash|Monitor``)
    once stood outside cmd's quotes there, cut the line at its ``|``, and the agent never
    started: every cmd.exe special character is a JSON escape in the settings now, which
    Claude Code parses as the same settings."""
    policy = harness.tool_policy(role, binary="claude", args=[], fleet=FleetSettings())
    memory = ClaudeSharedMemory().apply(policy.args, [], Path("/shared/memory"))
    assert memory is not None
    line = subprocess.list2cmdline(["claude.cmd", *memory])
    assert not set(_outside_cmd_quotes(line)) & set("|&<>^%!"), line
    settings = _settings_of(memory)
    assert settings["hooks"] == ClaudeCodeAdapter().kill_guard_settings()["hooks"]
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "Bash|Monitor"
    assert settings["autoMemoryDirectory"] == str(Path("/shared/memory"))


def test_a_launch_with_no_settings_of_its_own_gets_the_memory_alone_escaped_too() -> None:
    """A launch whose policy carries no ``--settings`` (a wrapper binary's, whose policy is
    withheld) gets the shared memory's own, written the same cmd.exe-safe way."""
    shared = Path("/shared/50%|off")
    memory = ClaudeSharedMemory().apply(["--model", "sonnet"], [], shared)
    assert memory is not None and memory[:3] == ["--model", "sonnet", "--settings"]
    assert not set(memory[3]) & set("|&<>^%!"), memory[3]
    assert json.loads(memory[3]) == {"autoMemoryDirectory": str(shared)}
