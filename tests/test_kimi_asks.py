"""A native Kimi Code agent asks a person before a force push, a remote branch or tag deleted
and a PR merged (and a repository deleted, branches merged through the API), or is refused
where nobody answers (``core.agent_adapters.kimi_asks``), in every mode rlx runs it in; and
no Kimi credential reaches the commands it runs (``tool_child_secrets``).

Kimi Code's own halves, read on its source: its ``PreToolUse`` hook may deny or replace a
call's input, never ask; its ``[[permission.rules]]`` ask on a picomatch glob of the whole
command, and under Never Ask it approves every ask itself.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents, program
from aisquare.core.agent_adapters import get_adapter, kimi, kimi_asks, kimi_config
from aisquare.core.agent_adapters.types import held_secrets
from aisquare.models import ClaudeInstall
from aisquare.services import agent_launch
from tests.fsperms import can_deny_reads

KIMI = get_adapter("kimi")
SESSION = "session-1"

FORCE, DELETE, MERGE = kimi_asks.FORCE, kimi_asks.DELETE, kimi_asks.MERGE
REPO_DELETE, BRANCH_MERGE = kimi_asks.REPO_DELETE, kimi_asks.BRANCH_MERGE

#: A1's commands, plain and in the spellings that hide them (A2).
ASKED = {
    "git push --force": FORCE,
    "git push -f origin main": FORCE,
    "git push --force-with-lease": FORCE,
    "git push origin --force-with-lease=main:abc123": FORCE,
    "git push origin +main": FORCE,
    "git push origin +HEAD:refs/heads/main": FORCE,
    "git push -uf origin topic": FORCE,
    "git push origin main --force": FORCE,
    "git push --delete origin feature": DELETE,
    "git push -d origin feature": DELETE,
    "git push origin :feature": DELETE,
    "git push origin --delete tag v1.0": DELETE,
    "git push origin :refs/tags/v1.0": DELETE,
    "git push --prune origin": DELETE,
    "gh api -X DELETE repos/o/r/git/refs/tags/v1.0": DELETE,
    "gh release delete v1.0 --cleanup-tag": DELETE,
    "gh pr merge 12 --squash": MERGE,
    "gh pr merge": MERGE,
    "gh -R o/r pr merge 12": MERGE,
    "gh api repos/o/r/pulls/12/merge -X PUT": MERGE,
    # hidden: chains, subshells, new lines, background
    "cd /repo && git push -f": FORCE,
    "make test || git push --force origin x": FORCE,
    "true; git push origin :feature": DELETE,
    "git status | cat && gh pr merge 3": MERGE,
    "git push\ngit push -f": FORCE,
    "x=1 && (git push -d origin y)": DELETE,
    "nohup git push -f origin x >/dev/null 2>&1 &": FORCE,
    # hidden: another shell, eval, substitution
    "sh -c 'git push --force'": FORCE,
    'bash -lc "cd /x && git push -f"': FORCE,
    "bash -o pipefail -c 'gh pr merge 4'": MERGE,
    "zsh -c 'sh -c \"git push origin :old\"'": DELETE,
    "eval git push -f": FORCE,
    "eval 'gh pr merge 5'": MERGE,
    "echo $(git push -f)": FORCE,
    "echo `gh pr merge 6`": MERGE,
    # hidden: env prefixes, wrappers, git's own options, a path to the program
    "GIT_SSH_COMMAND=ssh git push -f": FORCE,
    "env A=1 git -C /repo push --force": FORCE,
    "command git -c user.name=x push origin +main": FORCE,
    "sudo -u bob git push -f": FORCE,
    "timeout 30 git push --delete origin x": DELETE,
    "/usr/bin/git push --mirror": FORCE,
    "GH_TOKEN=x gh pr merge 7": MERGE,
    "2>/dev/null git push -f": FORCE,
    ">log gh pr merge 8": MERGE,
    "bash <<< 'git push origin :old'": DELETE,
    # hidden: git's abbreviated long options (any unambiguous prefix), its dashed form
    "git push --del origin feature": DELETE,
    "git push --mirr": FORCE,
    "git push --force-with origin x": FORCE,
    "git push --forc origin x": FORCE,  # ambiguous to git, which refuses it: asked all the same
    "git push --pru origin": DELETE,
    "git-push -f origin x": FORCE,
    "/usr/lib/git-core/git-push origin :old": DELETE,
    # hidden: the API's other spellings
    'gh api graphql -f query=\'mutation { mergePullRequest(input: {pullRequestId: "P"}) '
    "{ clientMutationId } }'": MERGE,
    "gh api graphql -f query='mutation($p: ID!) { enablePullRequestAutoMerge(input: "
    "{pullRequestId: $p}) { clientMutationId } }' -f p=P": MERGE,
    'gh api graphql -f query=\'mutation { deleteRef(input: {refId: "R"}) '
    "{ clientMutationId } }'": DELETE,
    'gh api graphql -f query=\'mutation { updateRef(input: {refId: "R", oid: "O", '
    "force: true}) { clientMutationId } }'": FORCE,
    "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true -f sha=abc": FORCE,
    "gh api --method PATCH repos/o/r/git/refs/heads/main --input body.json": FORCE,
    # hidden: runners that take a command among their words
    "find . -maxdepth 0 -exec git push -f origin main ;": FORCE,
    "find . -name x -execdir gh pr merge 3 +": MERGE,
    "flock /tmp/l git push -f": FORCE,
    "flock -w 5 /tmp/l -c 'git push --delete origin x'": DELETE,
    "setsid git push -f": FORCE,
    "chronic git push --delete origin x": DELETE,
    "busybox sh -c 'git push -f'": FORCE,
    "script -qc 'gh pr merge 1' /dev/null": MERGE,
    "parallel git push origin :{} ::: a b": DELETE,
    # hidden: GitHub's API through another HTTP client
    "curl -X DELETE https://api.github.com/repos/o/r/git/refs/heads/x": DELETE,
    "curl -X PUT https://api.github.com/repos/o/r/pulls/3/merge": MERGE,
    "curl -X PATCH https://api.github.com/repos/o/r/git/refs/heads/main "
    '-d \'{"sha": "a", "force": true}\'': FORCE,
    'curl https://api.github.com/graphql -d \'{"query": "mutation { mergePullRequest('
    'input: {pullRequestId: \\"P\\"}) { clientMutationId } }"}\'': MERGE,
    "http DELETE https://api.github.com/repos/o/r/git/refs/tags/v1": DELETE,
    # hidden: push's plumbing, and a '#' inside a word (no comment there)
    "git send-pack --force origin main": FORCE,
    "git push origin feature#12 --force": FORCE,
    "echo hi # a comment's backslash joins nothing \\\ngit push -f": FORCE,
    # a program at a path under a variable is that program (``$VENV/bin/git``)
    "$VENV/bin/git push -f": FORCE,
}

#: The manager's scope add-on (seq 16910): a repository deleted, branches merged through the
#: API, as destructive as a force push, asked first the same way.
BEYOND = {
    "gh repo delete o/r --yes": REPO_DELETE,
    "gh api -X DELETE repos/o/r": REPO_DELETE,
    "gh api --method DELETE /repos/o/r/": REPO_DELETE,
    'gh api graphql -f query=\'mutation { deleteRepository(input: {repositoryId: "R"}) '
    "{ clientMutationId } }'": REPO_DELETE,
    "curl -X DELETE https://api.github.com/repos/o/r": REPO_DELETE,
    "http DELETE https://api.github.com/repos/o/r": REPO_DELETE,
    "if true; then gh repo delete o/r --yes; fi": REPO_DELETE,
    "gh api repos/o/r/merges -f base=main -f head=topic": BRANCH_MERGE,  # POST: it sends fields
    "gh api -X POST repos/o/r/merges --input body.json": BRANCH_MERGE,
    "gh api -X POST repos/o/r/merge-upstream -f branch=main": BRANCH_MERGE,
    'gh api graphql -f query=\'mutation { mergeBranch(input: {repositoryId: "R", '
    'base: "main", head: "x"}) { clientMutationId } }\'': BRANCH_MERGE,
    'curl https://api.github.com/repos/o/r/merges -d \'{"base": "main"}\'': BRANCH_MERGE,
}

#: C2: a backslash-newline continues the command (outside single quotes), in any position.
CONTINUED = {
    "git push origin main \\\n  --force": FORCE,
    "git \\\npush -f": FORCE,
    "gh api \\\n  -X DELETE repos/o/r/git/refs/heads/x": DELETE,
    "git push origin main \\\r\n  --force": FORCE,
    "gh pr \\\n merge 3": MERGE,
    "if true; then\n  git push \\\n    --delete origin x\nfi": DELETE,
    "for t in a b; do git push origin \\\n  :refs/tags/$t; done": DELETE,
    "sh -c 'git push \\\n -f'": FORCE,  # its own script continues in sh
}

#: C1: a command after ``then``/``do``/``else``, as a ``while``/``until`` condition, in a
#: ``case`` arm, a function or a group: read as any other.
COMPOUND = {
    "if git diff --quiet; then git push --force-with-lease; fi": FORCE,
    "for t in v1 v2; do git push origin :refs/tags/$t; done": DELETE,
    "while true; do git push -f origin main; break; done": FORCE,
    "if false; then :; else gh pr merge 12 --squash; fi": MERGE,
    "if false; then :; elif true; then git push --delete origin x; fi": DELETE,
    "until git push -f; do sleep 1; done": FORCE,
    "case $b in main) git push -f ;; esac": FORCE,
    "f() { git push --delete origin x; }; f": DELETE,
    "function g { gh pr merge 1; }; g": MERGE,
    "{ git push -f; }": FORCE,
    "( cd x && git push origin +main )": FORCE,
    "if test -n x\nthen\n  git push --mirror\nfi": FORCE,
    "coproc git push -f": FORCE,
    'for n in 1 2; do gh api graphql -f query="mutation { mergePullRequest(input: '
    '{pullRequestId: \\"$n\\"}) { clientMutationId } }"; done': MERGE,
}

#: A here-document's body is text its command reads, no words of the command: an apostrophe
#: in one body must not pair with the next body's and quote the commands between the two.
BETWEEN_BODIES = {
    "cat > a.md <<'EOF'\nDon't ship\nEOF\ngit push --force origin main\n"
    "cat > b.md <<'EOF'\nIt's done\nEOF": FORCE,
    "cat > a.md <<'EOF'\nDon't ship\nEOF\ngh pr merge 5\ncat > b.md <<'EOF'\nIt's done\nEOF": MERGE,
    "cat > a.md <<EOF\nDon't\nEOF\ngit push origin :old\ncat > b.md <<EOF\nIt's done\nEOF": DELETE,
    "cat <<-EOF\n\tDon't\n\tEOF\ngit push -f\ncat <<-EOF\n\tIt's\n\tEOF": FORCE,
    "cat <<\"A\" <<\\B\nDon't\nA\nx\nB\ngh pr merge 3\ncat << 'C'\nIt's\nC": MERGE,
    "cat <<'EOF'\r\nDon't\r\nEOF\r\ngit push -f\r\ncat <<'EOF'\r\nIt's\r\nEOF\r\n": FORCE,
    # inside "$(…)", where the shell starts over: a double quote in each body
    'git commit -m "$(cat <<\'EOF\'\nsay "hi\nEOF\n)" && git push --force origin main && '
    'git commit --allow-empty -m "$(cat <<\'EOF\'\nsay "bye\nEOF\n)"': FORCE,
    # a body is still read as the script it may be: fed to a shell, or to another machine's
    "bash <<'EOF'\ngit push -f\nEOF": FORCE,
    "ssh host <<EOF\ncd repo && gh pr merge 3\nEOF": MERGE,
}

#: A launcher rlx does not model runs the command among its words; ``env -S`` splits one
#: string into its command; ``gh pr close --delete-branch`` deletes the remote branch.
BEHIND = {
    "uv run git push --force origin main": FORCE,
    "uv run --with rich -- gh pr merge 3": MERGE,
    "uv run bash -c 'git push --force'": FORCE,
    "poetry run git push origin :old": DELETE,
    "npx --yes some-tool gh repo delete o/r --yes": REPO_DELETE,
    "script -q /dev/null git push -f origin x": FORCE,
    "env -S 'git push --force origin main'": FORCE,
    "env -S'git push --force origin main'": FORCE,
    "env --split-string='git push --force origin main'": FORCE,
    "env --split 'gh pr merge 3'": MERGE,
    "env -iS 'git push -f'": FORCE,
    "env -S 'git push' --force origin main": FORCE,  # the words after the string follow its own
    "/usr/bin/env -S 'A=1 git push origin :old'": DELETE,
    "env -S 'git\\_push\\_-f'": FORCE,  # env's own blank
    "sudo env -S '-u X git push -f'": FORCE,  # env's options, in the string
    "gh pr close 5 --delete-branch": DELETE,
    "gh pr close 5 -d": DELETE,
    "gh pr close 5 -dc 'superseded'": DELETE,
    "gh -R o/r pr close 5 --delete-branch=true": DELETE,
    "if true; then gh pr close 5 --delete-branch; fi": DELETE,
}

#: Look-alikes that must still run as they are (A2).
LET_THROUGH = [
    "git push",
    "git push origin feature",
    "git push -u origin feature",
    "git push origin fix-foo",
    "git push origin HEAD:refs/heads/topic",
    "git push -o ci.skip origin main",
    "git push origin feature 2>&1 | tail -1",
    "gh pr view",
    "gh pr view 3 --json mergeable",
    "gh pr create --title x --body y",
    "gh api repos/o/r/pulls/3/merge",
    "git commit -m 'git push --force later'",
    "echo git push -f",
    "git fetch --force",
    "git branch -D old",
    "git merge --ff-only origin/main",
    # its own new readings' look-alikes
    "if git diff --quiet; then git push; fi",
    "for f in a b; do echo $f; done",
    'while read -r f; do rm -f "$f"; done < list',
    "if [ -d .git ]; then git push origin main; fi",
    "if true; then echo 'not git push --force'; fi",
    "git push --dry-run origin main",
    "git push --no-force-with-lease origin x",
    "git push --porcelain origin x",
    "git push --progress origin x",
    "git push --push-option=ci.skip origin main",
    "git log --format=$FORMAT",
    "gh pr view $N",
    "gh api repos/$OWNER/$REPO/pulls/3/comments",
    "gh api graphql -f query='query { viewer { login } }'",
    'gh api graphql -f query=\'mutation { resolveReviewThread(input: {threadId: "T"}) '
    "{ thread { id } } }'",
    "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc",
    "find . -name '*.py' -exec ruff check {} +",
    "parallel echo ::: a b",
    "flock /tmp/l make test",
    "curl https://api.github.com/repos/o/r/pulls/3",
    'curl -X PATCH https://api.github.com/repos/o/r/git/refs/heads/main -d \'{"sha": "a"}\'',
    "curl -fsSL https://example.com/install.sh",
    # round 4's look-alikes: a push beside a local branch delete, comments, settings read
    "if git push origin main; then git branch -d old; fi",
    "git push origin main # --force later",
    "echo 'a # b' && git push origin main",
    "echo ${#x} && git push origin main",
    "git push origin main \\\n  --set-upstream",
    "git commit -m 'line one\ngit push -f later'",
    "git config alias.st status",
    "git config --get remote.origin.push",
    "git config --unset remote.origin.push",
    "git remote add origin git@example.test:o/r.git",
    ". venv/bin/activate && git push origin main",
    "find . -name '*.py' | xargs sh -c 'ruff check \"$@\"' _",
    # the scope add-on's look-alikes: reads, and deletes of what is no repository
    "gh api repos/o/r",
    "gh api repos/o/r/merges",
    "gh repo view o/r",
    "gh api -X DELETE repos/o/r/issues/comments/1",
    "curl https://api.github.com/repos/o/r",
    # a program at a path under a variable, beside a plain push (review of round 4)
    '"$VENV/bin/python" -m pytest && git push origin main',
    "$HOME/bin/lint && git push origin main",
    "${VENV}/bin/ruff check && git push origin main",
    # a here-document with no risky command, beside a plain push or none
    "cat > notes.md <<'EOF'\nDon't forget: it's done\nEOF",
    "git commit -F - <<'EOF'\nIt's a fix\nEOF\ngit push origin topic",
    "git commit -m \"$(cat <<'EOF'\nDon't merge yet\nEOF\n)\" && git push -u origin topic",
    "python3 - <<'EOF'\nprint(\"it's\")\nEOF\ngit push origin main",
    "cat <<EOF | sh\necho it's fine\nEOF",
    "x=$((1<<2)); git push origin main",
    # a launcher with no risky command behind it, and words that are only text
    "uv run pytest",
    "uv run python -m pytest tests/test_git.py -k push",
    "uv run git status",
    "uv run gh pr view 3",
    "docker run -it ubuntu bash && git push origin main",
    "apt-get install -y git gh",
    'for tool in git $EXTRA; do command -v "$tool"; done',
    "env -S 'pytest -q'",
    "env -u S git push origin main",
    "env -uS git push origin main",
    # a pull request closed, its branch kept
    "gh pr close 5",
    "gh pr close 5 --comment 'superseded'",
    "gh pr close 5 -c done",
    "gh pr close 5 --delete-branch=false",
]


@pytest.mark.parametrize("command", sorted(ASKED))
def test_each_command_and_its_hidden_spellings_is_found(command: str) -> None:
    assert ASKED[command] in kimi_asks.findings(command)


@pytest.mark.parametrize("command", sorted(COMPOUND))
def test_a_command_inside_if_for_while_case_a_function_or_a_group_is_found(command: str) -> None:
    assert COMPOUND[command] in kimi_asks.findings(command)


@pytest.mark.parametrize("command", sorted(BEYOND))
def test_a_repository_delete_or_a_branch_merge_through_the_api_is_asked_or_refused(
    tmp_path: Path, command: str
) -> None:
    assert BEYOND[command] in kimi_asks.findings(command)
    _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {BEYOND[command]}")


@pytest.mark.parametrize("command", sorted(CONTINUED))
def test_a_command_continued_over_lines_is_read_whole(command: str) -> None:
    assert CONTINUED[command] in kimi_asks.findings(command)


@pytest.mark.parametrize("command", sorted(BETWEEN_BODIES))
def test_a_command_between_here_documents_is_read_and_a_body_as_a_script_of_its_own(
    tmp_path: Path, command: str
) -> None:
    """Bash and sh run the command between the two bodies whatever quotes the bodies hold, so
    it is asked about where a person answers and refused where nobody does."""
    assert BETWEEN_BODIES[command] in kimi_asks.findings(command)
    _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {BETWEEN_BODIES[command]}")


def test_a_here_documents_body_is_no_word_of_its_command() -> None:
    """The body leaves the command's words, and the lines after its delimiter stay commands;
    a here-string keeps its word, and a body nothing closes runs to the end."""
    text, bodies, _ = kimi_asks._joined("cat <<'A' <<-B && true\na's\nA\n\tb\n\tB\ngit status")
    assert (text, bodies) == ("cat <<'A' <<-B && true\ngit status", ["a's", "\tb"])
    assert kimi_asks._joined("sh <<< 'x'\ngit status") == ("sh <<< 'x'\ngit status", [], [])
    assert kimi_asks._joined("cat <<EOF\nit's\ngit push -f") == (
        "cat <<EOF\n",
        ["it's\ngit push -f"],
        [],
    )
    assert kimi_asks.findings("cat <<EOF\nit's\ngit push -f") == (kimi_asks.UNREAD,)


@pytest.mark.parametrize("command", sorted(BEHIND))
def test_a_command_behind_a_launcher_or_in_env_s_or_a_pr_closed_with_its_branch_is_asked(
    tmp_path: Path, command: str
) -> None:
    assert BEHIND[command] in kimi_asks.findings(command)
    _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {BEHIND[command]}")


def test_words_only_the_shell_knows_behind_a_launcher_are_asked_about() -> None:
    assert kimi_asks.findings("uv run git $CMD -f") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo -f | xargs uv run git push") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings('p() { gh pr "$@"; }; p close 5 --delete-branch') == (
        kimi_asks.UNREAD,
    )


@pytest.mark.parametrize("command", LET_THROUGH)
def test_its_look_alikes_are_not(command: str) -> None:
    assert kimi_asks.findings(command) == ()


def test_what_it_cannot_read_is_asked_about() -> None:
    assert kimi_asks.findings("git push -f 'unclosed") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo \"it's git push") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("git -c alias.p=push p -f") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("$GIT push -f") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo 'git push -f' | sh") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo -f | xargs git push") == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("echo hi | sh") == ()


@pytest.mark.parametrize(
    "command",
    [
        "B=+main; git push origin $B",  # a refspec only the shell knows
        'git push origin "$(git branch --show-current)"',
        "git push origin `cat ref`",
        "git push $FLAGS origin main",
        "git $CMD -f",
        "git -c remote.origin.push=+refs/heads/*:refs/heads/* push",
        "git -c remote.origin.mirror=true push",
        "gh pr $ACTION 3",
        "gh $SUB",
        "gh api -X DELETE $URL",
        "gh api graphql -F query=@mutation.graphql",
        'gh api graphql -f query="$Q"',
        "gh api graphql --input q.json",
        "curl https://api.github.com/graphql -d @mutation.json",
        "parallel 'git push origin {}' ::: +a",  # words parallel adds, never seen
        # M1 of the test of round 1: words that come from an expansion
        "git push origin ${REF}",
        'git push "$@"',
        "git push $(echo -f)",
        "$(echo git) push -f",
        # settings that make a later plain push a rewrite, in git's environment or config
        "GIT_CONFIG_PARAMETERS=\"'alias.p=push -f'\" git p",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.push "
        "GIT_CONFIG_VALUE_0=+refs/heads/*:refs/heads/* git push",
        "export GIT_CONFIG_PARAMETERS=\"'remote.origin.mirror=true'\"; git push",
        "git config remote.origin.push '+refs/heads/*:refs/heads/*' && git push",
        "git config alias.p 'push -f'",
        "git config --global remote.origin.mirror true",
        "git remote add --mirror=push backup git@example.test:o/r.git",
        # X1 of the test of round 3: code only the shell has, the risky text in sight
        "CMD='git push -f'; eval $CMD",
        "CMD='git push -f'; $CMD",
        "CMD='git push -f'; bash -c \"$CMD\"",
        "bash -c \"$1\" _ 'git push -f'",
        "eval \"$(printf 'git push -f')\"",
        "sh -c \"$(printf 'git push -f')\"",
        "`echo git push -f`",
        "eval `echo git push -f`",
        "source <(echo 'git push -f')",
        "echo git push -f | xargs -I{} sh -c {}",
        # syntax it does not model, around a risky word: it fails closed
        'G=git; p() { "$G" "$@"; }; p push -f',
        'G=gh; p() { "$G" "$@"; }; p pr merge 3',
        "cat <<EOF | sh\ngit push -f\nEOF",
    ],
)
def test_what_only_the_shell_would_know_is_asked_about(command: str) -> None:
    """A word only the shell's expansion says, a setting that turns a plain push into a
    rewrite, a query rlx never reads, and shell syntax it does not model around a risky word:
    asked about (or refused where nobody answers), never let through."""
    assert kimi_asks.UNREAD in kimi_asks.findings(command)


# ---- the hook's answer in each mode -----------------------------------------------------


def _home(tmp_path: Path, *modes: str, rule: bool = True) -> Path:
    """A Kimi Code home whose ``config.toml`` holds rlx's ask rule (or not) and whose session
    journals ``modes`` in order, as its wire journal records each one it commits."""
    home = tmp_path / "kimi-home"
    wire = home / "sessions" / "wd-1" / SESSION / "agents" / "main" / "wire.jsonl"
    wire.parent.mkdir(parents=True)
    records = [{"type": "turn.begin", "agentId": "main"}] + [
        {"type": "permission.set_mode", "agentId": "main", "mode": mode} for mode in modes
    ]
    wire.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    text = 'theme = "dark"\n'
    (home / "config.toml").write_text(
        kimi_config.with_ask_rule(text, True) if rule else text, encoding="utf-8"
    )
    return home


def _payload(command: str, tool: str = "Bash") -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "cwd": "/repo",
        "tool_name": tool,
        "tool_input": {"command": command, "timeout": 120, "run_in_background": False},
        "tool_call_id": "call-1",
    }


def _marked(reply: dict[str, Any] | None) -> dict[str, Any]:
    assert reply is not None
    output = reply["hookSpecificOutput"]
    assert "permissionDecision" not in output, output
    return dict(output["updatedInput"])


def _refused(reply: dict[str, Any] | None) -> str:
    assert reply is not None
    output = reply["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny" and "updatedInput" not in output, output
    return str(output["permissionDecisionReason"])


@pytest.mark.parametrize("modes", [(), ("manual",), ("yolo",), ("yolo", "manual")])
def test_where_a_person_answers_kimi_code_is_made_to_ask(
    tmp_path: Path, modes: tuple[str, ...]
) -> None:
    """Always Ask (none recorded, or ``manual``) and Ask When Needed (``--yolo``): the command
    gets the mark the home's ask rule matches, and runs as it was once the person says yes."""
    home = _home(tmp_path, *modes)
    command = "cd /repo && git push --force origin HEAD:main"
    asked = _marked(kimi_asks.decide(_payload(command), home))
    assert asked["command"] == f"{kimi_asks.MARK}, {FORCE} &&\n{command}"
    assert {k: v for k, v in asked.items() if k != "command"} == {
        "timeout": 120,
        "run_in_background": False,
    }
    assert kimi_config.has_ask_rule((home / "config.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "modes", [("auto",), ("yolo", "auto"), ("manual", "auto"), ("auto", "yolo")]
)
def test_where_nobody_answers_it_is_refused_and_says_so(
    tmp_path: Path, modes: tuple[str, ...]
) -> None:
    """Never Ask (``--auto``, from the start or switched to mid-session): Kimi Code would
    approve the ask itself, so the hook refuses, saying nobody answers there."""
    home = _home(tmp_path, *modes)
    for command, what in (
        ("git push -f", FORCE),
        ("git push origin :old", DELETE),
        ("gh pr merge 3", MERGE),
    ):
        reason = _refused(kimi_asks.decide(_payload(command), home))
        assert reason.startswith(f"Not run. rlx asks a person before {what}")
        assert "Never Ask (--auto)" in reason and "nobody answers" in reason


@pytest.mark.parametrize("command", [*sorted(COMPOUND), "git push origin $B"])
def test_a_compound_or_unread_command_is_asked_where_a_person_answers_and_refused_where_not(
    tmp_path: Path, command: str
) -> None:
    """C1 in the hook's own answer: Ask When Needed marks it for Kimi Code's ask; Never Ask
    refuses it, and a refusal of what rlx could not read says how to write it plainly."""
    asked = _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    assert asked["command"].startswith(kimi_asks.MARK) and asked["command"].endswith(command)
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert "Never Ask (--auto)" in reason
    if kimi_asks.UNREAD in kimi_asks.findings(command):
        assert "written plainly" in reason and "no $variable" in reason


def _replied(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: dict[str, Any] | bytes,
    home: Path | None = None,
) -> dict[str, Any] | None:
    """The hook's reply to what Kimi Code ``sent`` it, through its ``main``: ``None`` for none,
    which lets the call run."""
    raw = sent if isinstance(sent, bytes) else json.dumps(sent).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert kimi_asks.main([] if home is None else ["--config-dir", str(home)]) == 0
    out = capsys.readouterr().out
    return json.loads(out) if out else None


#: Commands rlx asks about, in each shape a tool call may carry one: alone, under another line,
#: indented, and with no ``git`` or ``gh`` in it.
ASKED_SHAPES = (
    "git push --force origin main",
    "cd repo\ngit push --force origin main",
    "cd repo &&\n\tgit push --force origin main",
    "curl -X PUT https://api.github.com/repos/o/r/pulls/1/merge",
)
#: Commands that run unasked, in the same shapes.
PLAIN_SHAPES = (
    "ls -la",
    "git status",
    "git push origin feature",
    "cd repo\ngit push origin feature",
)


def test_a_hook_that_fails_refuses_whatever_names_git_or_gh(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reply it could not make (a bug, a surprise in the payload) refuses a command that
    names ``git`` or ``gh`` at all, or that it asks about, however it is written, and lets the
    rest run, as a hook that is not there would. It reads the command, and nothing beside it."""

    def broken(payload: Any, home: Any) -> None:
        raise RuntimeError("a fixture's fault")

    monkeypatch.setattr(kimi_asks, "decide", broken)
    for command in (
        "git status",
        "gh pr view",
        "ls\ngit status",
        "ls\n\tgh pr view",
        *ASKED_SHAPES,
    ):
        reply = _replied(monkeypatch, capsys, _payload(command))
        assert "a fixture's fault" in _refused(reply), command
    for command in ("ls -la", "cd repo\n\tls", "curl https://example.com"):
        beside = {**_payload(command), "cwd": "/work/git"}
        assert _replied(monkeypatch, capsys, beside) is None, command


def test_a_hook_that_fails_still_keeps_a_read_only_agent_from_writing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(payload: Any, home: Any) -> None:
        raise RuntimeError("a fixture's fault")

    monkeypatch.setattr(kimi_asks, "decide", broken)
    write = {**_payload("x", tool="Write"), "tool_input": {"path": "a.md", "content": "git push"}}
    monkeypatch.delenv(kimi_asks.READ_ONLY_ENV, raising=False)
    assert _replied(monkeypatch, capsys, write) is None
    monkeypatch.setenv(kimi_asks.READ_ONLY_ENV, "1")
    assert "read-only" in _refused(_replied(monkeypatch, capsys, write))


def test_a_hook_whose_reading_of_the_command_fails_too_refuses_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def broken(command: str) -> None:
        raise RuntimeError("a fixture's fault")

    monkeypatch.setattr(kimi_asks, "findings", broken)
    reply = _replied(monkeypatch, capsys, _payload("ls -la"), _home(tmp_path, "yolo"))
    assert "a fixture's fault" in _refused(reply)


@pytest.mark.parametrize(
    "sent",
    [b"", b"{", b"[]", b'"git"', b"null", b"[" * 100_000, b'{"a":' * 100_000, b"1" * 5_000],
    ids=["nothing", "cut", "a list", "text", "null", "deep lists", "deep objects", "a long number"],
)
def test_a_call_it_cannot_read_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sent: bytes
) -> None:
    """What Kimi Code would run is then unknown, and a hook that says nothing lets it run."""
    reason = _refused(_replied(monkeypatch, capsys, sent))
    assert "could not read the call Kimi Code sent it" in reason


def _no_reader(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aisquare import core

    monkeypatch.delattr(core, "regular_files", raising=False)
    monkeypatch.setitem(sys.modules, "aisquare.core.regular_files", None)


def _add_to(name: str, text: str) -> Callable[[Path, pytest.MonkeyPatch], None]:
    def damage(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        [path] = home.glob(name)
        path.write_text(text + path.read_text(encoding="utf-8") + text, encoding="utf-8")

    return damage


_WIRE = "sessions/*/*/agents/main/wire.jsonl"
_DEEP = "[" * 100_000
#: What makes a reader of the hook raise, with the modes whose answer reads it.
DAMAGE: dict[str, tuple[Callable[[Path, pytest.MonkeyPatch], None], tuple[str, ...]]] = {
    "a journal line nested too deep": (
        _add_to(_WIRE, f"{_DEEP}permission.set_mode\n"),
        ("manual", "yolo", "auto"),
    ),
    "a journal line with too long a number": (
        _add_to(_WIRE, f'{{"permission.set_mode": {"9" * 5_000}}}\n'),
        ("manual", "yolo", "auto"),
    ),
    "a config.toml with too long a number": (
        lambda home, _: _config(home, f"n = {'9' * 5_000}\n"),
        ("manual", "yolo"),
    ),
    "a config.toml nested too deep": (
        lambda home, _: _config(home, f"n = {_DEEP}\n"),
        ("manual", "yolo"),
    ),
    "a rule whose decision is too long a number to write": (
        lambda home, _: _config(
            home, f'[[permission.rules]]\ndecision = 0x{"f" * 4_400}\npattern = "Read"\n', last=True
        ),
        ("manual", "yolo"),
    ),
    "a rule whose decision is a list": (
        lambda home, _: _config(
            home, '[[permission.rules]]\ndecision = ["ask"]\npattern = "Read"\n', last=True
        ),
        ("manual", "yolo"),
    ),
    "no module to read a file with": (_no_reader, ("manual", "yolo", "auto")),
}


def _config(home: Path, text: str, last: bool = False) -> None:
    """``text`` in the home's ``config.toml``, before what it holds, or after (``last``)."""
    path = home / "config.toml"
    held = path.read_text(encoding="utf-8")
    path.write_text(f"{held}\n{text}" if last else text + held, encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "mode"), [(name, mode) for name, (_, modes) in DAMAGE.items() for mode in modes]
)
def test_a_reader_that_raises_refuses_every_command_it_asks_about(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    name: str,
    mode: str,
) -> None:
    """Whatever a file of the home makes its reader raise, the hook cannot tell that anyone
    would be asked: a command it asks about is refused in every mode, in every shape, and one
    it does not ask about runs. The reader itself says so: the hook has not failed."""
    home = _home(tmp_path, mode)
    DAMAGE[name][0](home, monkeypatch)
    for command in ASKED_SHAPES:
        reason = _refused(_replied(monkeypatch, capsys, _payload(command), home))
        assert "rlx's hook failed" not in reason, command
    for command in PLAIN_SHAPES:
        assert _replied(monkeypatch, capsys, _payload(command), home) is None, command


def test_a_reply_it_cannot_write_out_is_a_refusal_that_echoes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reply that echoes the call (a marked command beside the call's other values) may hold
    a value JSON cannot write: the hook then refuses, rather than end with no answer."""

    def unwritable(payload: Any, home: Any) -> dict[str, Any]:
        return {"hookSpecificOutput": {"updatedInput": {"command": ": ask", "kept": {1, 2}}}}

    monkeypatch.setattr(kimi_asks, "decide", unwritable)
    reason = _refused(_replied(monkeypatch, capsys, _payload("git push --force origin main")))
    assert "could not make its reply (TypeError)" in reason


def test_a_value_a_refusal_names_is_shown_within_bounds() -> None:
    assert kimi_asks._shown("maybe") == "'maybe'"
    assert kimi_asks._shown(["ask"]) == "['ask']"
    assert kimi_asks._shown("x" * 500) == "a value of type str"
    assert kimi_asks._shown(int("f" * 4_400, 16)) == "a value of type int"
    deep: list[Any] = []
    for _ in range(100_000):
        deep = [deep]
    assert kimi_asks._shown(deep) == "a value of type list"


def test_a_home_it_cannot_look_in_refuses_every_command_it_asks_about(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    nobodys = Path("~no-such-user-of-this-machine") / "kimi"
    for command in ASKED_SHAPES:
        assert _refused(_replied(monkeypatch, capsys, _payload(command), nobodys)), command
    home = _home(tmp_path, "yolo")

    def broken(self: Path, pattern: str) -> None:
        raise ValueError("a fixture's fault")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", broken)
        assert kimi_asks.session_modes(home, SESSION) == {SESSION: kimi_asks.UNREADABLE}
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", lambda self: broken(self, ""))
        assert kimi_asks.UNREADABLE in (kimi_asks.session_modes(home, SESSION) or {}).values()


def test_a_mark_the_agent_wrote_itself_is_no_way_past(tmp_path: Path) -> None:
    command = f"{kimi_asks.MARK} && git push -f"
    _refused(kimi_asks.decide(_payload(command), _home(tmp_path, "auto")))
    assert kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")) is None


def test_a_mode_it_cannot_read_or_a_rule_that_is_not_there_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path, "yolo", rule=False)
    said = _refused(kimi_asks.decide(_payload("git push -f"), home))
    assert "Kimi Code would not ask" in said
    assert f"`{program.words('agents', 'connect', 'kimi')}` writes the rule" in said
    other = _home(tmp_path / "o", "yolo")
    lost = {**_payload("git push -f"), "session_id": "no-such-session"}
    assert "could not find session" in _refused(kimi_asks.decide(lost, other))
    assert "was not told" in _refused(kimi_asks.decide(_payload("git push -f"), None))


def test_a_permission_section_kimi_code_would_ignore_is_no_rule(tmp_path: Path) -> None:
    home = _home(tmp_path, "yolo")
    path = home / "config.toml"
    path.write_text(
        path.read_text(encoding="utf-8")
        + '\n[[permission.rules]]\ndecision = "maybe"\npattern = "Read"\n',
        encoding="utf-8",
    )
    assert "ignores" in _refused(kimi_asks.decide(_payload("gh pr merge 1"), home))


def test_what_it_does_not_ask_about_runs_as_it_is(tmp_path: Path) -> None:
    home = _home(tmp_path, "auto")
    for command in LET_THROUGH:
        assert kimi_asks.decide(_payload(command), home) is None, command
    assert kimi_asks.decide(_payload("git push -f", tool="Read"), home) is None


def _kimi_shells() -> list[str]:
    """Every shell Kimi Code 2.9.0's Bash tool could run a command in here, found as it finds
    them (``probeHostEnvironment``): the first of ``/bin/bash``, ``/usr/bin/bash`` and
    ``/usr/local/bin/bash``, and ``/bin/sh`` where none is; on Windows, Git Bash, the
    ``bash.exe`` of the Git whose ``git.exe`` is on ``PATH`` (``<root>/bin`` or
    ``<root>/usr/bin``)."""
    if sys.platform == "win32":
        git = shutil.which("git")
        if not git:
            return []
        roots = list(Path(git).resolve().parents[1:3])
        exec_path = subprocess.run([git, "--exec-path"], capture_output=True, text=True).stdout
        if exec_path.strip():  # <root>/mingw64/libexec/git-core, as its `readGitExecPath`
            roots += list(Path(exec_path.strip()).parents[2:3])
        found = [
            str(root / where / "bash.exe")
            for root in roots
            for where in ("bin", "usr/bin")
            if (root / where / "bash.exe").is_file()
        ]
        return found[:1]
    bash = [p for p in ("/bin/bash", "/usr/bin/bash", "/usr/local/bin/bash") if Path(p).is_file()]
    return bash[:1] + (["/bin/sh"] if Path("/bin/sh").is_file() else [])


def _as_kimi_runs(shell: str, cwd: Path, command: str) -> tuple[bytes, int]:
    """``command`` as Kimi Code's Bash tool runs it: ``<shell> -c "cd '<cwd>' && <command>"``,
    the folder single-quoted (its ``shellQuote``; Git Bash reads ``C:/…``). Bytes: no new line
    is translated on the way back."""
    quoted = "'" + cwd.as_posix().replace("'", "'\\''") + "'"
    ran = subprocess.run([shell, "-c", f"cd {quoted} && {command}"], capture_output=True)
    return ran.stdout, ran.returncode


NO_OP: list[tuple[str, tuple[bytes, int] | None]] = [
    ("echo one\necho two; exit 3", (b"one\ntwo\n", 3)),
    (
        "if true; then echo a; fi; for x in b; do echo $x; done; case c in c) echo c;; esac\n"
        "f() { echo d; }; f; { echo e; }; (echo f)",
        (b"a\nb\nc\nd\ne\nf\n", 0),
    ),
    ("# a note first\necho one", (b"one\n", 0)),
    ("\n\necho after blank lines", (b"after blank lines\n", 0)),
    ("false || echo two", (b"two\n", 0)),
    ("echo a | tr a b", (b"b\n", 0)),
    ("X=5\necho $X", (b"5\n", 0)),
    ("! false", (b"", 0)),
    ("cat <<EOF\nhere\nEOF", (b"here\n", 0)),
    ("echo bg & wait; echo done", (b"bg\ndone\n", 0)),
    ('cd sub\nbasename "$PWD"', (b"sub\n", 0)),
    ("cd missing 2>/dev/null && echo no\necho yes", (b"yes\n", 0)),
    ("echo one\r\necho two\r\n", None),  # CRLF: whatever the shell makes of it, the same
]


@pytest.mark.parametrize(("command", "expected"), NO_OP, ids=[c[:24] for c, _ in NO_OP])
def test_the_mark_is_a_no_op_the_command_runs_as_it_was(
    tmp_path: Path, command: str, expected: tuple[bytes, int] | None
) -> None:
    """The marked command, as Kimi Code's Bash tool runs it, in every shell it could run it in
    here: the same output and exit status as the command alone. Its line is the mark's words
    and ``&&`` alone: no CR, whatever the command's own lines end with."""
    shells = _kimi_shells()
    if not shells:
        assert not os.environ.get("CI"), "CI's runners have Git Bash: the check must run"
        pytest.skip("no Git Bash: Kimi Code runs no Bash command here")
    (tmp_path / "sub").mkdir()
    reply = _marked(kimi_asks.decide(_payload(f"git push -f\n{command}"), _home(tmp_path, "yolo")))
    head, _, rest = reply["command"].partition("\n")
    assert head == f"{kimi_asks.MARK}, {FORCE} &&" and rest == f"git push -f\n{command}"
    marked = f"{head}\n{command}"
    for shell in shells:
        alone = _as_kimi_runs(shell, tmp_path, command)
        assert _as_kimi_runs(shell, tmp_path, marked) == alone, shell
        if expected is not None:
            assert alone == expected, shell
    assert f"Bash({kimi_asks.MARK}*([\\s\\S]))" == kimi_asks.ASK_PATTERN


def test_where_the_shell_may_be_no_posix_shell_it_refuses(tmp_path: Path) -> None:
    """On Windows, Kimi Code runs a Bash command in ``KIMI_SHELL_PATH``'s program unchecked:
    one that names no bash or sh is refused, since the mark is a no-op only in a POSIX shell.
    Git Bash, a bash or sh named there, and every other platform (which reads no
    ``KIMI_SHELL_PATH``) are asked as before; a command with nothing to ask runs."""
    home = _home(tmp_path, "yolo")
    pwsh = {"KIMI_SHELL_PATH": r"C:\Program Files\PowerShell\7\pwsh.exe"}
    said = _refused(kimi_asks.decide(_payload("git push -f"), home, environ=pwsh, platform="win32"))
    assert "KIMI_SHELL_PATH" in said and "pwsh.exe" in said, said
    for environ, platform in [
        ({}, "win32"),
        ({"KIMI_SHELL_PATH": "  "}, "win32"),
        ({"KIMI_SHELL_PATH": r"D:\Git\bin\bash.exe"}, "win32"),
        ({"KIMI_SHELL_PATH": "C:/msys64/usr/bin/SH.EXE"}, "win32"),
        (pwsh, "linux"),
        (pwsh, "darwin"),
    ]:
        reply = kimi_asks.decide(_payload("git push -f"), home, environ=environ, platform=platform)
        assert _marked(reply)["command"].startswith(kimi_asks.MARK), (environ, platform)
    assert kimi_asks.decide(_payload("git status"), home, environ=pwsh, platform="win32") is None


def test_the_hook_runs_lean_before_the_cli(tmp_path: Path) -> None:
    """``python -E -P -m aisquare hook kimi-asks``, as installed: its reply on stdout, and none
    of the CLI's imports (it runs before every Bash call)."""
    home = _home(tmp_path, "auto")
    probe = (
        "import runpy, sys\n"
        "sys.argv = ['aisquare', 'hook', 'kimi-asks', '--config-dir', sys.argv[1]]\n"
        "try:\n"
        "    runpy.run_module('aisquare', run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "heavy = {'typer', 'rich', 'pydantic', 'sqlite3', 'aisquare.cli', 'textual'}\n"
        "sys.stderr.write(json.dumps(sorted(heavy & set(sys.modules))))\n"
    )
    ran = subprocess.run(
        [sys.executable, "-E", "-P", "-c", "import json\n" + probe, str(home)],
        input=json.dumps(_payload("git push -f")),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert json.loads(ran.stderr) == [], ran.stderr
    reply = json.loads(ran.stdout)
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    quiet = subprocess.run(
        [sys.executable, "-E", "-P", "-m", "aisquare", "hook", "kimi-asks"],
        input=json.dumps(_payload("git push origin feature")),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (quiet.returncode, quiet.stdout) == (0, "")


def test_its_reply_reaches_a_cp1252_pipe_whole(tmp_path: Path) -> None:
    """A Windows hook's pipes speak the ANSI code page, and the lean path never reconfigures
    them: the reply is ASCII, its ``東京`` escaped, so writing it cannot fail (and let the
    command through)."""
    home = _home(tmp_path, "auto")
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONUTF8", "PYTHONIOENCODING"}}
    env["PYTHONIOENCODING"] = "cp1252"
    ran = subprocess.run(
        [
            sys.executable,
            "-E",
            "-P",
            "-m",
            "aisquare",
            "hook",
            "kimi-asks",
            "--config-dir",
            str(home),
        ],
        input=json.dumps(_payload("git push -f origin 東京"), ensure_ascii=False).encode(),
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert (ran.returncode, ran.stderr) == (0, b"")
    assert ran.stdout.isascii()
    assert json.loads(ran.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- installed beside rlx's hooks -------------------------------------------------------


def test_connect_installs_the_hook_and_its_rule_and_disconnect_takes_both(
    tmp_path: Path,
) -> None:
    home = tmp_path / "k"
    home.mkdir()
    theirs = '# mine\ntheme = "dark"\n\n[permission]\ndangerous_command_guard = true\n'
    (home / "config.toml").write_text(theirs, encoding="utf-8")
    assert agents.install_hooks("kimi", home)
    assert agents.install_hooks("kimi", home)  # twice: still one of each
    text = (home / "config.toml").read_text(encoding="utf-8")
    data = tomllib.loads(text)
    guards = [t for t in data["hooks"] if t["event"] == "PreToolUse"]
    assert len(guards) == 1, guards
    guard = guards[0]
    # Its shell, and the two tools that write a file (a read-only agent's are refused).
    assert guard["matcher"] == "^(Bash|Write|Edit)$" == kimi_asks.MATCHER
    assert guard["timeout"] == kimi_asks.TIMEOUT
    words = guard["command"].split()
    assert words[1:7] == ["-E", "-P", "-m", "aisquare", "hook", "kimi-asks"], words
    assert words[7:] == ["--config-dir", str(home)]
    assert agents._is_aisquare_hook_command(guard["command"])
    assert [kimi_asks.is_ask_rule(rule) for rule in data["permission"]["rules"]] == [True]
    assert data["permission"]["dangerous_command_guard"] is True
    assert kimi_asks.rule_missing(home) is None
    assert agents.remove_hooks("kimi", home)
    assert (home / "config.toml").read_text(encoding="utf-8") == theirs


def test_a_rule_the_file_cannot_take_leaves_it_and_the_hook_refuses(tmp_path: Path) -> None:
    inline = '[permission]\nrules = [{ decision = "allow", pattern = "Read" }]\n'
    assert kimi_config.with_ask_rule(inline, True) == inline
    crlf = 'theme = "dark"\r\n'
    added = kimi_config.with_ask_rule(crlf, True)
    assert "\r\n" in added and "\n" not in added.replace("\r\n", "")
    assert kimi_config.with_ask_rule(added, False) == crlf


# ---- no Kimi credential reaches its tool children (A4) ----------------------------------


#: Kimi Code's credentials as a shell may hold them: its env-defined model whole, its web
#: tools' keys, the legacy key.
HELD = (
    "KIMI_MODEL_API_KEY",
    "KIMI_MODEL_NAME",
    "KIMI_MODEL_BASE_URL",
    "KIMI_MODEL_PROVIDER_TYPE",
    "KIMI_MODEL_THINKING_EFFORT",
    "KIMI_WEB_SEARCH_API_KEY",
    "KIMI_WEB_FETCH_API_KEY",
    "KIMI_API_KEY",
)


def test_kimi_codes_credentials_are_left_out_of_its_environment() -> None:
    """Each key, and the env-defined model whole: ``KIMI_MODEL_NAME`` kept without its
    ``KIMI_MODEL_API_KEY`` would be Kimi Code's default model and fail every turn."""
    env = {name: "sk-not-real" for name in HELD} | {"KIMI_CODE_HOME": "/h", "PATH": "/bin"}
    notes = agent_launch.drop_tool_child_secrets(KIMI, env)
    assert env == {"KIMI_CODE_HOME": "/h", "PATH": "/bin"}
    assert len(notes) == 1 and "sk-" not in notes[0]
    assert all(name in notes[0] for name in HELD), notes
    assert "the model KIMI_MODEL_* defined goes with them whole" in notes[0]
    assert agent_launch.drop_tool_child_secrets(KIMI, env) == []
    keys_only = {"KIMI_API_KEY": "sk-not-real"}
    assert "the model" not in agent_launch.drop_tool_child_secrets(KIMI, keys_only)[0]
    assert set(kimi.CREDENTIAL_ENV) == set(KIMI.capabilities.tool_child_secrets)
    assert get_adapter("codex").capabilities.tool_child_secrets == ()


def test_a_native_kimi_launch_execs_without_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """``aisquare launch --agent kimi`` with a Kimi key in the shell (and one bound): the
    agent's environment, which Kimi Code hands to every Bash command and MCP server, has
    neither."""
    for name in HELD:
        monkeypatch.setenv(name, "sk-shell-not-real")
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", execute)
    monkeypatch.setattr(agent_launch, "executable", lambda selected: "/fixture/kimi")
    result = CliRunner().invoke(app, ["launch", "coder", "--agent", "kimi"])
    assert result.exit_code == 0, result.output
    _, _argv, env = execute.call_args.args
    assert not held_secrets(kimi.CREDENTIAL_ENV, env), held_secrets(kimi.CREDENTIAL_ENV, env)
    assert "left out of Kimi Code's environment" in result.output
    assert os.environ["KIMI_MODEL_API_KEY"] == "sk-shell-not-real"  # the launch's copy alone


def test_every_session_rlx_opens_on_a_kimi_slot_runs_without_them(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A4 beyond ``aisquare launch``: ``accounts run <kimi slot>``, and every plain session on
    a slot (``session_env``: its sign-in, its refresh, the Accounts page's windows), leaves
    Kimi Code's keys out, from the shell or from a base that names them."""
    from aisquare.core import claude_accounts as accounts_core
    from aisquare.services import claude_accounts as accounts_service

    for name in HELD:
        monkeypatch.setenv(name, "sk-shell-not-real")
    account = accounts_core.create_account("kimi")
    assert not held_secrets(kimi.CREDENTIAL_ENV, accounts_service.session_env(account))
    based = accounts_service.session_env(account, {"PATH": "/bin", "KIMI_API_KEY": "sk-x"})
    assert "KIMI_API_KEY" not in based and based["PATH"] == "/bin"
    monkeypatch.setattr(
        accounts_service,
        "install",
        lambda agent: ClaudeInstall(installed=True, binary="/fixture/kimi"),
    )
    execute = Mock()
    monkeypatch.setattr(import_module("aisquare.cli.accounts"), "_exec", execute)
    result = CliRunner().invoke(app, ["accounts", "run", str(account.slot)])
    assert result.exit_code == 0, result.output
    _, _argv, env = execute.call_args.args
    assert not held_secrets(kimi.CREDENTIAL_ENV, env), held_secrets(kimi.CREDENTIAL_ENV, env)
    assert "left out of Kimi Code's environment" in result.output


# --- the review of #993: what it let through, and where it failed open ----------------------

#: Two quoted here-documents that each hold an apostrophe, the way an agent commits and opens
#: a pull request, around a command (M1 of the review of #993). PR 991 reads each body as
#: the text it is, so the command between them is read as a command.
_COMMIT_AND_PR = (
    "git commit -F - <<'EOF'\nDon't crash on empty input\nEOF\n{between}\n"
    "gh pr create --title \"Fix crash\" --body-file - <<'EOF'\n"
    "This PR doesn't change the API.\nEOF\n"
)

#: Each command the review found let through, and what it is read as now.
REVIEWED = {
    _COMMIT_AND_PR.format(between="git push -f origin main"): FORCE,
    _COMMIT_AND_PR.format(between="git push --force-with-lease origin feature"): FORCE,
    _COMMIT_AND_PR.format(between="git push origin --delete old-feature"): DELETE,
    _COMMIT_AND_PR.format(between="gh pr merge 12 --squash"): MERGE,
    "gh pr close 5 --delete-branch": DELETE,
    "gh pr close 5 -d": DELETE,
    # a fork's branch reset to its source's: its own commits are gone, as a force push's
    "gh repo sync o/fork --force": FORCE,
    "gh repo sync --force=true": FORCE,
    "gh repo sync o/fork -b main --force": FORCE,
    "if true; then gh repo sync o/fork --force; fi": FORCE,
    # a write through an HTTP client to a URL only the shell knows
    'API=https://api.github.com/repos/o/r; curl -X DELETE "$API/git/refs/heads/main"': (
        kimi_asks.UNREAD_URL
    ),
    'curl -sS -X PUT "${API}/pulls/5/merge"': kimi_asks.UNREAD_URL,
    'curl "$API/repos/o/r/merges" -d \'{"base": "main"}\'': kimi_asks.UNREAD_URL,  # a body: POST
    "curl -X PATCH https://$GH_HOST/api/v3/repos/o/r/git/refs/heads/main": kimi_asks.UNREAD_URL,
    'wget --method=DELETE "$URL"': kimi_asks.UNREAD_URL,
    'http DELETE "$API/repos/o/r"': kimi_asks.UNREAD_URL,
    # GraphQL by its URL, as by its bare name
    "gh api https://api.github.com/graphql -f query='mutation { mergePullRequest(input: "
    '{pullRequestId: "P"}) { clientMutationId } }\'': MERGE,
    'gh api /api/graphql -f query=\'mutation { deleteRef(input: {refId: "R"}) '
    "{ clientMutationId } }'": DELETE,
    # past the depth it reads: asked, whatever the text holds
    "eval " * 7 + "curl -X DELETE https://api.github.com/repos/o/r": kimi_asks.UNREAD,
}

#: Their look-alikes, still run as they are.
REVIEWED_LET_THROUGH = [
    "gh repo sync o/fork",
    "gh repo sync o/fork -b main",
    "gh repo sync --force=false",
    "gh pr close 5 --comment 'superseded'",
    'curl -fsSL "$URL"',  # a read
    'curl -s "$URL" -o out.json',
    'wget -O "$OUT" https://example.com/file.tar.gz',
    'curl -X POST -H "Authorization: Bearer $TOKEN" https://example.com/hooks -d \'{"a": 1}\'',
    "gh api https://api.github.com/graphql -f query='query { viewer { login } }'",
    "eval eval echo hi",
    _COMMIT_AND_PR.format(between="git push origin topic"),
]


@pytest.mark.parametrize("command", sorted(REVIEWED))
def test_what_the_review_of_993_found_is_asked_where_a_person_answers_and_refused_where_not(
    tmp_path: Path, command: str
) -> None:
    assert REVIEWED[command] in kimi_asks.findings(command)
    _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {REVIEWED[command]}")


@pytest.mark.parametrize("command", REVIEWED_LET_THROUGH)
def test_the_look_alikes_of_what_the_review_found_run_as_they_are(command: str) -> None:
    assert kimi_asks.findings(command) == ()


def test_a_command_past_the_size_cap_is_asked_about_as_too_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past :data:`MAX_COMMAND` it reads nothing, no regular expression included, and asks
    (:data:`TOO_LONG`): a reading Kimi Code timed out would let the call through."""

    def read(*args: Any) -> None:
        raise AssertionError("a command past the cap was read")

    monkeypatch.setattr(kimi_asks, "_scan", read)
    past = "ls; " * (kimi_asks.MAX_COMMAND // 4) + "true"
    assert len(past) > kimi_asks.MAX_COMMAND
    assert kimi_asks.findings(past) == (kimi_asks.TOO_LONG,)


def test_the_longest_command_it_reads_is_read_in_well_under_its_timeout() -> None:
    """The shapes that cost the most to read, each as long as :data:`MAX_COMMAND` allows, read
    in seconds, where Kimi Code gives the hook :data:`TIMEOUT`. ``gh;`` 800 times took 4 s
    before (a pattern that backtracked over every simple command's text: the cube of its
    length), so at the cap it would take hours: read in a child, bounded."""
    probe = (
        "import importlib.util, json, sys, time\n"
        "spec = importlib.util.spec_from_file_location('ka', sys.argv[1])\n"
        "ka = importlib.util.module_from_spec(spec); spec.loader.exec_module(ka)\n"
        "tail = 'git push -f origin main'\n"
        "took = {}\n"
        "for unit in ('gh;', 'git;', 'a|', '$(x)', '`', 'eval ', 'env -S ', 'if then ', \"<<'\"):\n"
        "    command = unit * ((ka.MAX_COMMAND - len(tail)) // len(unit)) + tail\n"
        "    start = time.perf_counter(); ka.findings(command)\n"
        "    took[unit] = time.perf_counter() - start\n"
        "print(json.dumps(took))\n"
    )
    ran = subprocess.run(
        [sys.executable, "-I", "-c", probe, kimi_asks.__file__],
        capture_output=True,
        text=True,
        timeout=kimi_asks.TIMEOUT,
    )
    took = json.loads(ran.stdout)
    assert max(took.values()) < kimi_asks.TIMEOUT / 6, took


def test_a_command_nested_past_the_stack_is_asked_about_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A RecursionError is no reply: the hook would fail, and a failure on a command that
    names neither ``git`` nor ``gh`` was let through. It is read as :data:`UNREAD`."""
    deep = "find . -maxdepth 0 -exec " * 1000 + "curl -X DELETE https://api.github.com/repos/o/r ;"
    assert kimi_asks.findings(deep) == (kimi_asks.UNREAD,)
    _marked(kimi_asks.decide(_payload(deep), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(deep), _home(tmp_path / "a", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {kimi_asks.UNREAD}")

    def too_deep(*args: Any) -> None:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(kimi_asks, "_scan", too_deep)
    assert kimi_asks.findings("curl -X DELETE https://api.github.com/repos/o/r") == (
        kimi_asks.UNREAD,
    )
    reason = _refused(kimi_asks.decide(_payload("ls"), _home(tmp_path / "s", "auto")))
    assert reason.startswith(f"Not run. rlx asks a person before {kimi_asks.UNREAD}")


def test_a_wire_journal_it_cannot_read_is_no_always_ask(tmp_path: Path) -> None:
    """An agent's journal it cannot open leaves its mode unknown: refused, where reading it as
    Always Ask would mark the command, which Never Ask approves unasked."""
    home = _home(tmp_path, "yolo")
    agents_dir = home / "sessions" / "wd-1" / SESSION / "agents"
    (agents_dir / "worker" / "wire.jsonl").mkdir(parents=True)  # opens as no file does
    assert kimi_asks.session_modes(home, SESSION) == {
        "main": "yolo",
        "worker": kimi_asks.UNREADABLE,
    }
    reason = _refused(kimi_asks.decide(_payload("git push -f origin main"), home))
    assert "could not be sure of session" in reason
    _marked(kimi_asks.decide(_payload("git push -f origin main"), _home(tmp_path / "r", "yolo")))


# ---- round 3 of the review of this check -------------------------------------------------

_API = "https://api.github.com/repos/o/r"

#: A shell's script after its options, wherever the ``-c`` stands among them, with options
#: that take a value given together with others; and a shell that reads its script from stdin.
SHELL_OPTIONS = {
    "bash -euo pipefail -c 'git push -f origin main'": FORCE,
    "bash -eo pipefail -c 'gh pr merge 5 --squash'": MERGE,
    "bash -o pipefail -ec 'git push -f origin main'": FORCE,
    "bash -O extglob -euc 'git push origin :old'": DELETE,
    "zsh +o nomatch -c 'gh pr merge 3'": MERGE,
    "bash -c -- 'git push -f'": FORCE,
    "bash -c -e 'git push -f'": FORCE,
    "bash --norc --rcfile x.sh -c 'git push -f'": FORCE,
    "fish --command='git push -f'": FORCE,
    "docker exec c bash -euo pipefail -c 'git push -f origin main'": FORCE,
    "uv run bash -euo pipefail -c 'git push -f'": FORCE,
    "echo 'git push -f origin main' | bash -euo pipefail": kimi_asks.UNREAD,
    "echo 'git push -f origin main' | bash -s": kimi_asks.UNREAD,
}
SHELL_OPTIONS_LET_THROUGH = [
    "bash -euo pipefail scripts/release.sh",
    "bash -euo pipefail -c 'git status'",
    "bash -c -e 'git push origin main'",
    "echo 'git status' | bash -euo pipefail",
]

#: An API request whose options are given together, whose method only the shell knows, or
#: that sends a body or a file without naming its method.
API_FORMS = {
    f"curl -sX DELETE {_API}/git/refs/heads/x": DELETE,
    f"curl -sXDELETE {_API}/git/refs/heads/x": DELETE,
    f"curl -sSLX DELETE {_API}": REPO_DELETE,
    f"curl -sX PUT {_API}/pulls/5/merge": MERGE,
    f"curl -sT body.json {_API}/pulls/5/merge": MERGE,
    f"M=DELETE; curl -X $M {_API}/git/refs/heads/x": kimi_asks.UNREAD,
    "M=DELETE; gh api -X $M repos/o/r/git/refs/heads/x": kimi_asks.UNREAD,
    'M=DELETE; gh api --method "$M" repos/o/r/git/refs/heads/x': kimi_asks.UNREAD,
    "gh api -iX DELETE repos/o/r/git/refs/heads/x": DELETE,
    "gh api -X=DELETE repos/o/r/git/refs/heads/x": DELETE,
    "hub api -X DELETE repos/o/r/git/refs/heads/x": DELETE,
    "http api.github.com/repos/o/r/merges base=main head=topic": BRANCH_MERGE,
}
API_FORMS_LET_THROUGH = [
    f"curl -sX GET {_API}/git/refs/heads/x",
    "M=DELETE; curl -X $M https://example.com/items/1",
    "gh api -iX GET repos/o/r/git/refs/heads/x",
    'gh api -X "$M" repos/o/r/issues',
    "curl -sO https://example.com/file.tar.gz",
    "http api.github.com/repos/o/r/merges",
    "http api.github.com/search/code q==merge",
]

#: Quoting, arithmetic, substitutions, comments and brace lists, read as the shell reads them.
SHELL_TEXT = {
    "git commit -m $'Don\\'t crash' && git push -f origin main": FORCE,
    "git commit -m $'Don\\'t crash'\ncurl -X DELETE " + _API + "/git/refs/heads/x": DELETE,
    "git push origin $'\\x2bmain'": FORCE,
    "echo $((1<<2))\ngit push -f origin main": FORCE,
    "x=$(( $(git push -f origin main; echo 1) + 1 ))": FORCE,
    "echo \"$(git push -f origin main 2>&1 | grep '(')\"": FORCE,
    'OUT="$(gh pr merge 5 --squash 2>&1 | sed \'s/(//\')"; echo "$OUT"': MERGE,
    "echo \\ # x; git push -f origin main": FORCE,
    "git push origin {+main,+dev}": FORCE,
    "git push origin {:old,:older}": DELETE,
    "git push {-f,} origin main": FORCE,
    "git push origin {main,dev}": kimi_asks.UNREAD,  # a brace list in a push's words
    "echo 'it is; curl -X DELETE " + _API: kimi_asks.UNREAD,  # nothing closes the quote
}
SHELL_TEXT_LET_THROUGH = [
    "echo $'it\\'s fine' && git push origin main",
    "echo $((1<<2)) && git push origin main",
    "echo \\ # git push -f",
    "git log --format='%h {a,b}' -1",
    'gh api graphql -f query=\'mutation { addComment(input: {subjectId: "S", body: "b"}) '
    "{ clientMutationId } }'",
]

#: A command another program runs from a string, or keys it types into a pane, and an alias a
#: later command runs.
STRINGS = {
    "ssh host 'cd repo && git push -f origin main'": FORCE,
    "ssh -p 2222 -i key host git push -f origin main": FORCE,
    "su deploy -c 'git push -f origin main'": FORCE,
    "su - deploy --command='gh pr merge 3'": MERGE,
    "npx -c 'git push -f origin main'": FORCE,
    "npm exec --call='gh pr merge 3'": MERGE,
    "tmux send-keys -t work 'git push -f origin main' Enter": FORCE,
    "tmux new-window -n push 'git push --delete origin old'": DELETE,
    "trap 'git push -f origin main' EXIT": FORCE,
    "gh alias set m 'pr merge'; gh m 5": kimi_asks.UNREAD,
    "gh alias set --shell p 'git push -f'": kimi_asks.UNREAD,
    "hub push -f origin main": FORCE,
}
STRINGS_LET_THROUGH = [
    "ssh host 'git status'",
    "ssh -i key host",
    "tmux send-keys -t work 'git push origin main' Enter",
    "trap 'echo done' EXIT",
    "gh alias set co 'pr checkout'",
    "su deploy -c 'git status'",
    "npx -c 'eslint .'",
]

#: A program named in another case or by a Windows path, as macOS and Windows find it; a
#: brace list in gh's words; another language's code, a Windows shell's command; an alias
#: from a file; GitHub's API in capitals.
OTHER_SPELLINGS = {
    "GIT push -f origin main": FORCE,
    "/usr/bin/GIT push -f origin main": FORCE,
    "SUDO Git push --force origin main": FORCE,
    '"C:\\Git\\cmd\\GIT.EXE" push -f origin main': FORCE,
    "GH pr merge 5": MERGE,
    "BASH -c 'git push -f origin main'": FORCE,
    "git push {-f,origin,main}": FORCE,
    "git push origin {+,}main": FORCE,
    "gh pr {merge,view} 5": MERGE,
    "gh {pr,} merge 5": MERGE,
    "gh pr close 5 -c {x,--delete-branch}": DELETE,
    "gh api {repos/o/r,x} -X DELETE": REPO_DELETE,
    "gh repo {sync,x} --force": kimi_asks.UNREAD,
    "python3 -c \"import os; os.system('git push -f origin main')\"": kimi_asks.UNREAD,
    "perl -e 'system(\"git push -f origin main\")'": kimi_asks.UNREAD,
    "node -e \"require('child_process').execSync('gh pr merge 5')\"": kimi_asks.UNREAD,
    "ruby -e 'system(\"git push --force origin main\")'": kimi_asks.UNREAD,
    "osascript -e 'do shell script \"git push -f origin main\"'": kimi_asks.UNREAD,
    "uv run python3 -c \"import subprocess; subprocess.run(['git', 'push', '-f'])\"": (
        kimi_asks.UNREAD
    ),
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git', 'push', '-f'])\nEOF": (
        kimi_asks.UNREAD
    ),
    "python3 <<< \"import os; os.system('git push -f origin main')\"": kimi_asks.UNREAD,
    "python3 -c \"import requests; requests.delete('https://api.github.com/repos/o/r')\"": (
        kimi_asks.UNREAD
    ),
    "deno eval \"new Deno.Command('git', {args: ['push', '-f']}).spawn()\"": kimi_asks.UNREAD,
    "pwsh -Command git push -f origin main": FORCE,
    'powershell -c "gh pr merge 5"': MERGE,
    "pwsh -EncodedCommand "
    + base64.b64encode("git push -f origin main".encode("utf-16-le")).decode(): FORCE,
    "pwsh -e not-base64": kimi_asks.UNREAD,
    'cmd /c "git push -f origin main"': FORCE,
    "gh alias import aliases.yml": kimi_asks.UNREAD,
    "gh alias set mm - < aliases.txt": kimi_asks.UNREAD,
    "curl -X DELETE https://API.GITHUB.COM/repos/o/r/git/refs/heads/x": DELETE,
    "curl -X DELETE https://Api.GitHub.Com/repos/o/r": REPO_DELETE,
    "gh api -X DELETE REPOS/o/r/GIT/REFS/heads/x": DELETE,
}
OTHER_SPELLINGS_LET_THROUGH = [
    "echo GIT push -f origin main",
    "brew install python3 && git push origin main",
    "python3 --version && git push origin main",
    "python3 -m pytest && git push origin feature",
    "python3 -c 'print(1)' && git push origin feature",
    "pip install python-dateutil && git push origin main",
    "node build.js && git push origin feature",
    "git commit -m 'fix {a,b}'",
    "mkdir -p src/{a,b} && git push origin feature",
    "gh pr create --title 'x {a, b}' --body 'const {a, b} = c'",
    "gh api repos/o/r/pulls --jq '.[] | {n: .number, t: .title}'",
    'gh api repos/o/r/pulls -f title=x -f body=\'{"a": 1, "b": 2}\' -f head=f -f base=main',
    "gh api graphql -f query='query { viewer { login, name } }'",
    "curl https://API.GITHUB.COM/repos/o/r",
    "pwsh -Command git status",
    "cmd /c dir",
]


_GITHUB = "https://api.github.com"
_PY_FORCE = "import subprocess; subprocess.run(['git', 'push', '--force', 'origin', 'main'])"
_GRAPHQL = f"{_GITHUB}/graphql"
#: Other shells' -c, git's subcommands that run a command, ssh's commands, watch's, programs
#: given a command line in their own language, GraphQL bodies from a file, stdin or with
#: escapes, and API paths with percent-escapes or by a repository's id.
ROUND_FOUR = {
    "tcsh -c 'git push -f origin main'": FORCE,
    "csh -c 'git push -f origin main'": FORCE,
    "/bin/tcsh -c 'gh pr merge 5 --squash'": MERGE,
    "mksh -c 'git push -f origin main'": FORCE,
    "nu -c 'git push -f origin main'": FORCE,
    "nu --commands 'git push -f origin main'": FORCE,
    "xonsh -c 'git push -f origin main'": FORCE,
    "xonsh -c '$(git push -f origin main)'": FORCE,
    "git submodule foreach 'git push -f origin main'": FORCE,
    "git submodule foreach --recursive git push -f origin main": FORCE,
    "git rebase -x 'git push -f origin main' HEAD~1": FORCE,
    "git rebase --exec 'gh pr merge 5 --squash' HEAD~1": MERGE,
    "git rebase -ix 'git push -f origin main' HEAD~2": FORCE,
    "git rebase --exec='git push -f origin main' HEAD~1": FORCE,
    "git bisect run git push -f origin main": FORCE,
    "git filter-branch --tree-filter 'git push -f origin main' HEAD": FORCE,
    "git difftool -x 'git push -f origin main'": FORCE,
    "git -c core.pager='git push -f origin main' log": kimi_asks.UNREAD,
    "ssh -oProxyCommand='sh -c \"git push -f origin main\"' host true": FORCE,
    "ssh -o 'ProxyCommand git push -f origin main' host true": FORCE,
    "ssh -o LocalCommand='gh pr merge 5' -o PermitLocalCommand=yes host true": MERGE,
    "watch -n1 'git push -f origin main'": FORCE,
    "watch -n 1 git push -f origin main": FORCE,
    "watch -x git push -f origin main": FORCE,
    "ipython -c \"import os; os.system('git push -f origin main')\"": kimi_asks.UNREAD,
    "ipython3 -c \"import os; os.system('git push -f origin main')\"": kimi_asks.UNREAD,
    "julia -e 'run(`git push -f origin main`)'": kimi_asks.UNREAD,
    "expect -c 'spawn git push -f origin main'": kimi_asks.UNREAD,
    "sqlite3 :memory: '.shell git push -f origin main'": kimi_asks.UNREAD,
    "vim -es -c '!git push -f origin main'": kimi_asks.UNREAD,
    "nvim --headless +'!gh pr merge 5' +q": kimi_asks.UNREAD,
    "emacs --batch --eval '(shell-command \"git push -f origin main\")'": kimi_asks.UNREAD,
    "gdb -batch -ex 'shell git push -f origin main'": kimi_asks.UNREAD,
    "nix-shell --run 'git push -f origin main'": FORCE,
    "nix-shell -p git --command 'gh pr merge 5'": MERGE,
    "nix develop -c git push -f origin main": FORCE,
    f"curl --json @q.json {_GRAPHQL}": kimi_asks.UNREAD,
    'echo \'{"query":"mutation{mergePullRequest(input:{pullRequestId:1}){clientMutationId}}"}\''
    f" | curl --json @- {_GRAPHQL}": kimi_asks.UNREAD,
    f"http POST {_GRAPHQL} < q.json": kimi_asks.UNREAD,
    f"cat q.json | http POST {_GRAPHQL}": kimi_asks.UNREAD,
    f"wget --body-file=q.json --method=POST {_GRAPHQL}": kimi_asks.UNREAD,
    'curl -d \'{"query":"\\u006dutation{merge\\u0050ullRequest(input:{pullRequestId:1})'
    f"{{clientMutationId}}}}\"}}' {_GRAPHQL}": MERGE,
    'curl --json \'{"query":"mutation{deleteRef(input:{refId:1}){clientMutationId}}"}\' '
    f"{_GRAPHQL}": DELETE,
    f"curl -X DELETE {_GITHUB}/repos/o/r/git/ref%73/heads/x": DELETE,
    f"curl -X PUT {_GITHUB}/repos/o/r/pulls/5/%6Derge": MERGE,
    f"curl -X PUT {_GITHUB}/repos/o/r/pulls/5/%6derge": MERGE,
    f"curl -X DELETE {_GITHUB}/repositories/123": REPO_DELETE,
    f"curl -X DELETE {_GITHUB}/repositories/123/git/refs/heads/x": DELETE,
    "gh api -X DELETE repositories/123": REPO_DELETE,
    "gh api -X DELETE repos/o/r/git/ref%73/heads/x": DELETE,
    "curl -K req.cfg": kimi_asks.UNREAD,
    # The review of round 3, items 4 and 7: stdin behind a launcher, the cheap shapes.
    **{
        f"{launcher} python3 - <<'EOF'\n{_PY_FORCE}\nEOF": kimi_asks.UNREAD
        for launcher in (
            "uv run",
            "poetry run",
            "docker exec -i c",
            "conda run -n x",
            "caffeinate -i",
            "xcrun",
            "ssh host",
        )
    },
    f"uv run python <<'EOF'\n{_PY_FORCE}\nEOF": kimi_asks.UNREAD,
    f'uv run python - <<< "{_PY_FORCE}"': kimi_asks.UNREAD,
    "echo 'git push -f origin main' | docker exec -i c sh": kimi_asks.UNREAD,
    "echo 'git push -f origin main' | uv run bash": kimi_asks.UNREAD,
    "echo 'git push -f origin main' | ssh host bash": kimi_asks.UNREAD,
    "zsh -oerrexit -c 'git push -f origin main'": FORCE,
    f"uv run - <<'EOF'\n{_PY_FORCE}\nEOF": kimi_asks.UNREAD,
    f"cat <<'EOF' | python3\n{_PY_FORCE}\nEOF": kimi_asks.UNREAD,
    f"x=\"$(python3 - <<'EOF'\n{_PY_FORCE}\nEOF\n)\"": kimi_asks.UNREAD,
    f"x=\"$(uv run python - <<'EOF'\n{_PY_FORCE}\nEOF\n)\"": kimi_asks.UNREAD,
    "hyperfine 'git push -f origin main'": FORCE,
    "npx tsx -e \"require('child_process').execSync('git push -f origin main')\"": (
        kimi_asks.UNREAD
    ),
    "bash <(echo 'git push -f origin main')": kimi_asks.UNREAD,
    'x="$(case a in a) git push -f origin main;; esac)"': FORCE,
    'echo "$(case $b in (a) git push -f origin main;; *) true;; esac)"': FORCE,
    "python3 -c \"import git; git.Repo('.').remote().push(force=True)\"": kimi_asks.UNREAD,
    "node -e \"require('child_process').execSync('git push origin +main'); x.push(1)\"": (
        kimi_asks.UNREAD
    ),
}
ROUND_FOUR_LET_THROUGH = [
    "tcsh -c 'ls -la'",
    "csh -c 'echo hi'",
    "nu -c 'ls | where size > 1kb'",
    "xonsh -c 'print(1)'",
    "mksh -c 'git status'",
    "git submodule foreach 'git status'",
    "git submodule update --init --recursive",
    "git rebase -x 'make test' HEAD~3",
    "git rebase -i HEAD~3",
    "git bisect run make test",
    "git -c core.pager=less log",
    "ssh -o ProxyCommand='nc -x proxy:1080 %h %p' host ls",
    "ssh -o StrictHostKeyChecking=no host ls",
    "watch -n1 'git status'",
    "watch -x ls",
    "ipython -c 'print(1)'",
    "julia -e 'println(1)'",
    "expect -c 'spawn ls'",
    "sqlite3 :memory: 'select 1'",
    "vim -es -c 'wq' notes.txt",
    "nix-shell --run 'make test'",
    "nix develop -c pytest -q",
    f'curl --json \'{{"query":"{{ viewer {{ login }} }}"}}\' {_GRAPHQL}',
    f"http POST {_GRAPHQL} query='{{ viewer {{ login }} }}'",
    f"curl {_GITHUB}/repos/o/r/git/ref%73/heads/x",
    "gh api repositories/123",
    "curl https://example.com/a%20b",
    "uv run python - <<'EOF'\nprint('hello')\nEOF",
    "echo 'make test' | docker exec -i c sh",
    "brew install bash && git push origin main",
    "hyperfine -w 3 'make test' 'make lint'",
    "cat <<'EOF' | python3\nprint(1)\nEOF",
    "npx tsx src/main.ts",
    "x=\"$(python3 - <<'EOF'\nprint(1)\nEOF\n)\"",
    "ssh host bash && git push origin main",
    "uv run bash -c 'git status'",
    "zsh -oerrexit -c 'git status'",
    'x="$(case a in a) echo hi;; esac)"',
    "node -e \"const out = []; require('child_process').execSync('git log'); out.push(1)\"",
    "ruby -e 'a = []; `git log`; a.push(2)'",
    "git commit -F - <<'EOF'\nfix: don't follow https redirects\nEOF",
    "echo 'it is; curl -s https://example.com/x",
]

_P = "git push -f origin main"
_PIPED_PY = "echo 'import os; os.system(\"git push -f origin main\")' |"
_PUSH_DIFF = "git push -f origin main; true"
#: A shell's stdin by a process substitution or a file's name, xargs's whole line, curl's
#: own URL handling, a merge queue, a GraphQL query in a variable, the commands git's
#: settings run, ssh's relatives, code piped into an interpreter, a script the command
#: writes, sqlite3's dot-commands from a pipe.
ROUND_FIVE = {
    f"bash < <(echo '{_P}')": kimi_asks.UNREAD,
    f"sh -x < <(printf '%s\\n' '{_P}')": kimi_asks.UNREAD,
    f"printf '%s\\n' '{_P}' | sh /dev/stdin": kimi_asks.UNREAD,
    f"printf '%s\\n' '{_P}' | bash -x /dev/stdin": kimi_asks.UNREAD,
    f"printf '%s\\n' '{_P}' | bash /dev/fd/0": kimi_asks.UNREAD,
    f"printf '%s\\n' '{_P}' | bash - x": kimi_asks.UNREAD,
    f"printf '%s' '{_P}' | xargs -0 sh -c": kimi_asks.UNREAD,
    f"zsh -onocorrect <(printf '%s\\n' '{_P}')": kimi_asks.UNREAD,
    f"curl -X DELETE {_GITHUB}/repos/o/r/git/./refs/heads/x": DELETE,
    f"curl -X DELETE {_GITHUB}/repos/o/r/git/q/../refs/heads/x": DELETE,
    f"curl -X DELETE '{_GITHUB}/repos/o/r/git/{{refs}}/heads/x'": kimi_asks.UNREAD_URL,
    f"curl -X DELETE '{_GITHUB}/repos/o/r/git/[r-r]efs/heads/x'": kimi_asks.UNREAD_URL,
    f"curl -X PUT {_GITHUB}/repos/o/r/pulls/5/./merge": MERGE,
    f"curl -X PUT '{_GITHUB}/repos/o/r/pulls/5/{{merge}}'": kimi_asks.UNREAD_URL,
    f"curl -X DELETE {_GITHUB}/repos/o/r/./": REPO_DELETE,
    f"curl -X PATCH {_GITHUB}/repos/o/r/git/./refs/heads/main -d '{{\"force\":true}}'": FORCE,
    f'curl -X POST {_GRAPHQL} -d \'{{"query":"mutation{{enqueuePullRequest(x)}}"}}\'': MERGE,
    "gh api graphql -f query='mutation{enqueuePullRequest(input:{})}'": MERGE,
    f'curl -X POST {_GRAPHQL} -d "$Q"': kimi_asks.UNREAD,
    f'curl -X POST {_GRAPHQL} --data "$(cat q.json)"': kimi_asks.UNREAD,
    f"GIT_SSH_COMMAND='sh -c \"{_P}\"' git fetch origin": FORCE,
    f"GIT_EDITOR='{_PUSH_DIFF}' git commit --amend": FORCE,
    f"GIT_SEQUENCE_EDITOR='{_PUSH_DIFF}' git rebase -i HEAD~1": FORCE,
    f"env GIT_EXTERNAL_DIFF='{_PUSH_DIFF}' git diff": FORCE,
    f"export GIT_PAGER='{_PUSH_DIFF}'; git log": FORCE,
    f"GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0='{_PUSH_DIFF}' git log": kimi_asks.UNREAD,
    f"git clone -c core.sshCommand='sh -c \"{_P}\"' ssh://h/r": kimi_asks.UNREAD,
    f"git clone --config core.pager='{_PUSH_DIFF}' ssh://h/r": kimi_asks.UNREAD,
    f"git config core.pager '{_PUSH_DIFF}' && git log -1": kimi_asks.UNREAD,
    f"scp -o ProxyCommand='sh -c \"{_P}\"' f host:f": FORCE,
    f"sftp -o ProxyCommand='sh -c \"{_P}\"' host": FORCE,
    f"rsync -e \"sh -c '{_P}'\" f host:f": FORCE,
    f"rsync -av --rsync-path='{_P}; rsync' f host:f": FORCE,
    f"{_PIPED_PY} python3 -": kimi_asks.UNREAD,
    f"{_PIPED_PY} python3": kimi_asks.UNREAD,
    f"{_PIPED_PY} python3 /dev/stdin": kimi_asks.UNREAD,
    f"{_PIPED_PY} uv run python3 -": kimi_asks.UNREAD,
    f"{_PIPED_PY} uv run -": kimi_asks.UNREAD,
    f"{_PIPED_PY} poetry run python": kimi_asks.UNREAD,
    f"{_PIPED_PY} docker exec -i c python3": kimi_asks.UNREAD,
    f"python3 < <({_PIPED_PY[:-2]})": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh && sh x.sh": kimi_asks.UNREAD,
    f"printf '%s\\n' '{_P}' | tee x.sh >/dev/null; bash x.sh": kimi_asks.UNREAD,
    f"{_PIPED_PY[:-2]} > x.py && python3 x.py": kimi_asks.UNREAD,
    f"echo '.shell {_P}' | sqlite3": kimi_asks.UNREAD,
    f"sqlite3 x.db '.shell {_P}'": kimi_asks.UNREAD,
    f"bash -euoc pipefail '{_P}'": FORCE,
    f"bash -Oc extglob '{_P}'": FORCE,
    f"bash +Oe extglob -c '{_P}'": FORCE,
    f"bash -oo pipefail errexit -c '{_P}'": FORCE,
    f'V="$(grep v p.json | cut -d\'"\' -f4)"; {_P}; W="$(grep n p.json | cut -d\'"\' -f4)"': FORCE,
    f'V="$(tr -d \'"\' < f)"; {_P}; W="$(tr -d \'"\' < g)"': FORCE,
    'V="$(sed \'s/"//g\' f)"; gh pr merge 5; W="$(sed \'s/"//g\' g)"': MERGE,
    f'V="$(echo "it\'s")"; {_P}; W="$(echo "it\'s")"': FORCE,
    f'V="`cut -d\'"\' -f4 f`"; {_P}; W="`cut -d\'"\' -f4 g`"': FORCE,
    "python3 -c \"import git; git.Repo().git.push('-f','origin','main')\"": kimi_asks.UNREAD,
    "python3 -c \"import git; git.Repo().git.push('origin','-d','x')\"": kimi_asks.UNREAD,
    "node -e \"require('simple-git')().push(['-f','origin','main'])\"": kimi_asks.UNREAD,
    (
        "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git','push','-f','origin','main'])"
        "\nEOF\necho \"$(grep case f)\"\ncat <<'EOF'\nit's\nEOF"
    ): kimi_asks.UNREAD,
    f'curl -d "$Q" {_GRAPHQL}': kimi_asks.UNREAD,
    f'curl -d "$(cat q)" {_GRAPHQL}': kimi_asks.UNREAD,
    f'http POST {_GRAPHQL} query="$Q"': kimi_asks.UNREAD,
    f"echo '{_P}' | (docker exec -i c sh)": kimi_asks.UNREAD,
    f"echo '{_P}' | {{ sh; }}": kimi_asks.UNREAD,
    f'printf \'{_P}\\n\' > "$F"; bash "$F"': kimi_asks.UNREAD,
    f'echo "$(if true; then case a in a) {_P};; esac; fi)"': FORCE,
    'printf \'gh repo delete o/r --yes\\n\' > "$F"; bash "$F"': kimi_asks.UNREAD,
    "printf 'gh repo delete o/r --yes\\n' > run.sh; bash run.sh": kimi_asks.UNREAD,
    f"{_PIPED_PY} cat | python3": kimi_asks.UNREAD,
    f"{_PIPED_PY} tee log | python3 -": kimi_asks.UNREAD,
    f'V=$(basename "$(cut -d\'"\' -f4 p)"); {_P}; W=$(basename "$(cut -d\'"\' -f4 p)")': FORCE,
    f"sqlite3 x.db '.sh {_P}'": kimi_asks.UNREAD,
    f"sqlite3 x.db '.sy {_P}'": kimi_asks.UNREAD,
    f"sqlite3 x.db '.once |{_P}'": kimi_asks.UNREAD,
    f"sqlite3 x.db \".import '|{_P}' t\"": kimi_asks.UNREAD,
    f"sqlite3 x.db \".read '|{_P}'\"": kimi_asks.UNREAD,
    f"uv run bash < <(echo '{_P}')": kimi_asks.UNREAD,
    f"docker exec -i c sh < <(echo '{_P}')": kimi_asks.UNREAD,
    f"ssh host bash < <(echo '{_P}')": kimi_asks.UNREAD,
    f"uv run python3 - < <(echo 'import os; os.system(\"{_P}\")')": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh; bash ./x.sh": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh; source x.sh": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh; . ./x.sh": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh; ./x.sh": kimi_asks.UNREAD,
    f"echo '{_P}' > x.sh; uv run bash x.sh": kimi_asks.UNREAD,
    (
        "cat > x.py <<'EOF'\nimport subprocess\n"
        "subprocess.run(['git','push','-f','origin','main'])\nEOF\npython3 x.py"
    ): kimi_asks.UNREAD,
    f"echo '{_P}' | source /dev/stdin": kimi_asks.UNREAD,
}
ROUND_FIVE_LET_THROUGH = [
    "printf 'ls\\n' | sh /dev/stdin",
    "printf '%s' 'make test' | xargs -0 sh -c",
    "bash < <(echo 'make test')",
    f"curl {_GITHUB}/repos/o/r/git/./refs/heads/x",
    f"curl -g -X POST '{_GITHUB}/repos/o/r/issues/{{1}}/labels'",
    "curl -X POST 'https://example.com/upload' -d '{\"a\":[1,2]}'",
    "gh api graphql -f query='{ viewer { login } }'",
    f'curl -X POST {_GRAPHQL} -d \'{{"query":"{{ viewer {{ login }} }}"}}\'',
    "GIT_EDITOR=true git commit --amend",
    "GIT_SSH_COMMAND='ssh -i ~/.ssh/key' git fetch origin",
    "PAGER=cat git log -1",
    "git config core.pager 'less -R'",
    "git clone -c core.autocrlf=false https://github.com/o/r",
    "scp -o ProxyCommand='ssh -W %h:%p bastion' f host:f",
    "rsync -avz -e 'ssh -p 2222' src/ host:dst/",
    "echo 'print(1)' | python3 -",
    "echo 'out.push(x)' | node",
    "git log --oneline | python3 -c 'import sys; print(len(sys.stdin.read()))'",
    "echo 'echo hi' > x.sh && sh x.sh",
    "git push origin main && sh run.sh",
    'cat > "$F" <<\'EOF\'\ngh api repos/o/r\ngit push origin main\nEOF\nbash "$F"',
    "echo '.tables' | sqlite3 app.db",
    "sqlite3 x.db \"select * from t where c like '%git push%'\"",
    'bash "$S/run.sh" && git push origin main',
    'bash scripts/release.sh "$VERSION" && git push origin main',
    'bash "$D/gate.sh" tests && gh api repos/o/r/actions/runs/5',
    'N="$(grep -c case notes.md)"; git push origin HEAD',
    'echo "$(git log --grep case)" && git push -u origin feat/x',
    'V="$(grep v p.json | cut -d\'"\' -f4)"; git push origin main; W="$(cut -d\'"\' -f4 g)"',
    "git push origin main 2>&1 | some-tool python",
    "cat a.py | python3 -; git push origin main",
    "cat f | ssh host python3 - && git push origin main",
    "echo 'print(1)' > x.py; python3 x.py && git push origin main",
    'P=$(mktemp -d); bash "$P/x.sh"; git -C "$P" push origin main',
    "git push origin main 2>&1 | tee log | some-tool python",
    (
        'V=$(basename "$(cut -d\'"\' -f4 p)"); git push origin main; '
        'W=$(basename "$(cut -d\'"\' -f4 p)")'
    ),
    "sqlite3 x.db \"select t.owner from t where c like '%git push%'\"",
    "echo 'echo hi' > x.sh; ./x.sh && git push origin main",
    "cat > x.py <<'EOF'\nprint(1)\nEOF\npython3 x.py && git push origin main",
    "curl -X POST http://[::1]:8750/x",
    "curl -X POST -d a=b 'http://[fe80::1%25en0]:8750/x'",
    'HUSKY=0 git push origin main && bash "$S/x.sh"',
    'sudo git push origin main && bash "$S/x.sh"',
    'time git push origin main && bash "$S/x.sh"',
    'command git push origin main && bash "$S/x.sh"',
    'for x in 1; do git push origin main; done && bash "$S/x.sh"',
]


def test_a_long_script_is_read_for_a_push_once_not_once_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 30 KB here-document of ordinary lines (a file written with ``cat > x <<'EOF'``) is
    read in time and runs: whether its text names a push is read once a text, not once a
    simple command, whose count grows with its length (review of round 4, item 4: 50 to 250
    times slower, and ordinary files refused as too long on a slow core)."""
    calls = 0

    class Counted:
        def __init__(self, pattern: re.Pattern[str]) -> None:
            self.pattern = pattern

        def search(self, text: str, pos: int = 0) -> re.Match[str] | None:
            nonlocal calls
            calls += 1
            return self.pattern.search(text, pos)

    lines = "".join(f"line {n} of the notes, with words; and more words here\n" for n in range(560))
    command = f"cat > notes.md <<'EOF'\n{lines}EOF"
    assert len(command) > 30_000
    counted = tuple((Counted(lead), then) for lead, then in kimi_asks._ROUGH_PAIRS)
    monkeypatch.setattr(kimi_asks, "_ROUGH_PAIRS", counted)
    kimi_asks._rough.cache_clear()
    started = time.monotonic()
    try:
        assert kimi_asks.findings(command) == ()
    finally:
        took = time.monotonic() - started
        kimi_asks._rough.cache_clear()
    assert calls < 50, f"read for a push {calls} times"
    assert took < kimi_asks.READ_SECONDS / 2


#: Each shell's clustered options, against a script on -c and from stdin: every shell reads
#: an ``o`` last in its word as taking the next word.
_CLUSTER_ANY = ["-euo pipefail", "-eo pipefail", "-ueo pipefail", "-o pipefail -eu", "-eux"]
#: bash, sh and dash take the next word for each ``o`` or ``O``, wherever it stands.
_CLUSTER_NEXT_WORD = ["-eou pipefail", "-oeu pipefail", "-oe pipefail", "-Oe extglob"]
#: zsh and ksh take the rest of the word after an ``o``, none of it flags.
_CLUSTER_REST_OF_WORD = ["-onocorrect", "-ocshjunkiequotes", "-oerrexit"]
_POSIX_SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "ash", "mksh", "oksh", "yash", "posh")


def _cluster_forms(shell: str, options: str) -> list[str]:
    return [
        f"{shell} {options} -c '{_P}'",
        f"printf '%s\\n' '{_P}' | {shell} {options}",
        f"printf '%s\\n' '{_P}' | {shell} {options} /dev/stdin",
    ]


@pytest.mark.parametrize("shell", _POSIX_SHELLS)
def test_a_shells_clustered_options_are_read_as_that_shell_reads_them(shell: str) -> None:
    """bash's, sh's and dash's ``o`` takes the next word wherever it stands in its word; zsh's
    and ksh's the rest of its word; a shell rlx does not know is read both ways, and asked
    about where either finds anything."""
    expected = list(_CLUSTER_ANY)
    if shell not in kimi_asks._REST_OF_WORD_SHELLS:
        expected += [*_CLUSTER_NEXT_WORD, "-eoux pipefail"]
        assert FORCE in kimi_asks.findings(f"{shell} -c -eoux pipefail '{{ {_P}; }}'")
    if shell not in kimi_asks._NEXT_WORD_SHELLS:
        expected += _CLUSTER_REST_OF_WORD
    for options in expected:
        for command in _cluster_forms(shell, options):
            assert kimi_asks.findings(command), command
    if shell not in kimi_asks._REST_OF_WORD_SHELLS:
        assert FORCE in kimi_asks.findings(f"{shell} -oc pipefail '{_P}'")
    for wrapped in (
        f"docker exec -i c {shell} -eou pipefail -c '{_P}'",
        f"uv run {shell} -oeu pipefail -c '{_P}'",
        f"ssh host \"{shell} -oe pipefail -c '{_P}'\"",
        f"git bisect run {shell} -eou pipefail -c '{_P}'",
        f"watch -x {shell} -oe pipefail -c '{_P}'",
        f"env -i {shell} -oeu pipefail -c '{_P}'",
        f"printf '%s\\n' '{_P}' | docker exec -i c {shell} -oe pipefail",
    ):
        if shell not in kimi_asks._REST_OF_WORD_SHELLS:
            assert kimi_asks.findings(wrapped), wrapped


#: Clustered options a real shell is given here, with a script that only prints.
_REAL_CLUSTERS = [
    *_CLUSTER_ANY,
    *_CLUSTER_NEXT_WORD,
    *_CLUSTER_REST_OF_WORD,
    *("-eoux pipefail", "-xo errexit", "-oo errexit pipefail", "+o posix", "-o", "-eo"),
    *("-o -x", "-ox", "-Oo extglob pipefail"),
]


@pytest.mark.parametrize("shell", _POSIX_SHELLS)
def test_where_a_real_shell_runs_a_script_behind_clustered_options_it_is_asked_about(
    tmp_path: Path, shell: str
) -> None:
    """Each spelling of options above, run in the real shell where one is installed, with a
    script that only prints: wherever the shell runs the script (on -c, from stdin, from
    ``/dev/stdin``), the same command with a force push for its script is asked about."""
    if sys.platform == "win32":
        pytest.skip("POSIX shells by their own names: Windows has none of these")
    found = shutil.which(shell, path="/bin:/usr/bin:/usr/local/bin:/opt/homebrew/bin")
    if found is None:
        pytest.skip(f"no {shell} here")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    ran_any = False
    for options in [*_REAL_CLUSTERS, "-oc pipefail", "-co pipefail"]:
        given = shlex.split(options)
        if options in {"-oc pipefail", "-co pipefail"}:
            shapes = [([found, *given, "echo ran"], b"", f"{shell} {options} '{_P}'")]
        else:
            forms = _cluster_forms(shell, options)
            shapes = [
                ([found, *given, "-c", "echo ran"], b"", forms[0]),
                ([found, *given], b"echo ran\n", forms[1]),
                ([found, *given, "/dev/stdin"], b"echo ran\n", forms[2]),
            ]
        for argv, stdin, command in shapes:
            ran = subprocess.run(
                argv, input=stdin, capture_output=True, env=env, cwd=tmp_path, timeout=30
            )
            if b"ran" in ran.stdout:
                ran_any = True
                assert kimi_asks.findings(command), (command, argv)
    assert ran_any, f"{shell} ran none of the scripts: the check read nothing"


@pytest.mark.parametrize(
    ("command", "what"),
    [
        *SHELL_OPTIONS.items(),
        *API_FORMS.items(),
        *SHELL_TEXT.items(),
        *STRINGS.items(),
        *OTHER_SPELLINGS.items(),
        *ROUND_FOUR.items(),
        *ROUND_FIVE.items(),
    ],
)
def test_round_three_spellings_are_asked_where_a_person_answers_and_refused_where_not(
    tmp_path: Path, command: str, what: str
) -> None:
    """Options given together or after ``-c``, a method only the shell knows, quoting and
    arithmetic as the shell reads them, a string another program runs, a program's name in
    another case, another language's code: each is found as what it does (or as unread),
    asked where a person answers, refused where nobody does."""
    assert what in kimi_asks.findings(command)
    _marked(kimi_asks.decide(_payload(command), _home(tmp_path / "y", "yolo")))
    reason = _refused(kimi_asks.decide(_payload(command), _home(tmp_path / "a", "auto")))
    assert reason.startswith("Not run. rlx asks a person before ") and what in reason


@pytest.mark.parametrize(
    "command",
    [
        *SHELL_OPTIONS_LET_THROUGH,
        *API_FORMS_LET_THROUGH,
        *SHELL_TEXT_LET_THROUGH,
        *STRINGS_LET_THROUGH,
        *OTHER_SPELLINGS_LET_THROUGH,
        *ROUND_FOUR_LET_THROUGH,
        *ROUND_FIVE_LET_THROUGH,
    ],
)
def test_round_three_look_alikes_run_as_they_are(command: str) -> None:
    assert kimi_asks.findings(command) == ()


#: Lines of this repository's own commit messages: in each, a line with an apostrophe and no
#: other to pair it, and one that names an HTTP client, which together were asked about
#: through a here-document (the review of round 3: 41 of 3,781 messages, each excerpted to
#: the lines that did it). A commit with any of them runs unasked.
COMMIT_MESSAGES = (
    (
        "feat(mcp): a session's own stdio server acts as that session; the rest stay "
        "teammates (#397, option B)\na role, HTTP, a shell-started serve, WSL, a session "
        "whose hooks never ran on this board, a"
    ),
    (
        "raised SC2002 (style), which fails that job. #402's install.yml has\nas under "
        "curl | sh), so SC2002 joins that line's directive."
    ),
    (
        "fix(doctor): the usage back-off row names a 503 with Retry-After too (tester's "
        "pass on #401, (d))\nclaude-account-backoff said 'usage reads backed off after "
        "HTTP 429' for"
    ),
    (
        "- _http_get returns the answer's headers; usage() reads Retry-After on 429\n"
        "fix(accounts): usage reads back off on HTTP 429 and keep the last good reading "
        "(F1 of #400)"
    ),
    ("test(install): review-402 cycle 2 — handoff.sh's wget runs name dash and busybox by path"),
    (
        "main's install.sh installs the latest release from PyPI, but its steps and\n  "
        "pin, curl | sh, and a real 404. The powershell job runs install.ps1 with a"
    ),
    "Tests: end to end over HTTP, a session launched by hand asks on P's board",
    (
        "Review of #259, remote focus (10/12). `sw.js`'s `safeUrl` took any https host "
        "ending in\npage's `/r/<token>/`): its origin opens as before, and off it only an "
        "https ngrok host"
    ),
    (
        "went 40 % → 503 → 40 %, and the CLI line and the page's label said \"no usage\n"
        "token (unreachable, HTTP 5xx) never hides a good reading in the window held"
    ),
    (
        "tests' frame loops fail after a hundred frames instead of hanging;\nbanner gives "
        "`ngrok http --url=<host>` when a public link is set; a"
    ),
    (
        "::1 first; turning Remote off revokes, waits up to 2 s for the phones'\nsweep "
        "items 1, 4, 15 and 16: ngrok runs `ngrok http 127.0.0.1:<port>`,"
    ),
    "guide's curl recipe keeps its cookie jar private and the passphrase",
    (
        "The guide's recipe wrote the jar with curl -c jar into the current directory,\n"
        "docs(remote): the curl recipe keeps the cookie jar private and the passphrase out "
        "of argv"
    ),
    "The page builds its socket's URL from its own: wss: under https, under",
    "~/projects/important && curl … | sh` showed as `print('step…`, then",
    (
        "test(explainability): a load-bearing import a dependency already brings is not "
        "asked of the CLI's own cost\nabout this package; ssl, http, shlex and sqlite3 are "
        "still asked for,"
    ),
    "through to the machine's words for curl.",
    (
        "The table keeps the page's writes, all sent with a request_id, which the\nand the "
        "HTTP reference say revoking another device is a write."
    ),
    (
        "behind them; the stream opens it for each tick, never for a socket's\nit. The "
        "gate opens it for the five gates and, over HTTP, for the route"
    ),
    "key, on the HTTP read and the stream's pane frame alike), and the page",
    (
        "- Claude Code accounts: an added account's sign-in lives in its config\n  "
        "scrubbing, repo and branch, ids, a commit id, bearer key, plain HTTP"
    ),
    (
        "--public-url or AISQUARE_REMOTE_NGROK_URL, which was the README's own\nand name "
        "any https host whose config.addr ends in :8750."
    ),
    (
        "fix(upgrade): the PyPI lookup imports its network modules inside itself, off "
        "every command's import path\n`http.client` at module top, and `lifecycle` imports "
        "`install_route`,"
    ),
    (
        "fix(remote): a device's user agent is stored without a character that does not "
        "print\nConsole status prints with). The R panel shows the same field. HTTP"
    ),
    (
        "while the keys it typed (send-keys takes a project) reached B's pane\nthat serves "
        "every HTTP request; the lifespan shuts it down. The closer"
    ),
    (
        "parsed its own way, and nothing bounded a body at all, unlock's included,\n"
        "_TokenGate now runs five gates, in order, for every HTTP request and every"
    ),
    (
        "credits' fetch drops the HTTPException branch iam._http no longer lets through,\n"
        "http.client cannot read is named rightly (the server answered / was unreachable),"
    ),
    (
        "accounts stack's fold, round 2, F4).\ne246233 made `credits.fetch` catch "
        "`http.client.HTTPException` because"
    ),
    (
        "`explainability status`, `doctor --live` and the Explainability tab's\n- "
        "`http.client.HTTPException` is what urllib raises without wrapping"
    ),
    (
        "Seven findings inside the train's diff, each reproduced before it was touched\n- "
        "services/explainability.probe_proxy lists http.client.HTTPException: InvalidURL"
    ),
    (
        "docs(plan): personas are Claude skills, and import is smart — the owner's "
        "redirect, folded in\n  → confirm, drafts saved on every refusal, "
        "`[persona.import]` config, https"
    ),
    (
        "one difference a write trail exists to record. PLAN §4-E's letter was satisfied\n"
        "newline cannot forge a line, and one end-to-end through the HTTP write gate into"
    ),
    (
        "MEASURED, NOT REASONED. `target = stg`, a sidecar started with the SDK's own\n    "
        "✓ explainability gateway: https://stg-...aisquare.studio/ready — HTTP 200"
    ),
    (
        "misdiagnosed it — `install_uv`'s carefully written `die` about the uv installer\n"
        "`curl … | sh` hands you the SHELL'S exit status, not curl's: on a failed"
    ),
    (
        "    stdin           a PIPE carrying install.sh's own bytes\nneither. So the state "
        "a real `curl … | sh` user is in was, until now, the only"
    ),
    (
        "That single assertion is the whole plan's acceptance criterion (§0.3, §0.4) "
        "and\n    curl -fsSL "
        "https://raw.githubusercontent.com/AISquare-Studio/rlx/main/install.sh | "
        "sh"
    ),
    (
        "docs: answer the owner's follow-ups — detection, upgrade, and what uv does\n"
        "absent -> curl installer, present -> `claude update`. Pinning it would fight"
    ),
    (
        "Answers the owner's brief of 2026-09-04 in docs/plans/one-line-install.md.\ndocs: "
        "plan the one-line installer — curl | sh to a green doctor"
    ),
    (
        "- serverInfo.version: 1.x substituted the SDK's package version when\nserve: say "
        "what mcp 2 changed on HTTP, and report our own version"
    ),
    (
        "  because 2.1 keeps its detail off the wire and 1.x's result text was\n  the only "
        "place it went. HTTP host moves to streamable_http_app(host=)."
    ),
    (
        "ci: run the suite against a machine that looks like a developer's\nThe proxy-up "
        "variant ASSERTS ITS OWN PREMISE with an unredirected `curl`. A stub"
    ),
)


@pytest.mark.parametrize("message", COMMIT_MESSAGES)
@pytest.mark.parametrize(
    "shape",
    ["git commit -F - <<'EOF'\n%s\nEOF", "git commit -m \"$(cat <<'EOF'\n%s\nEOF\n)\""],
    ids=["-F -", "-m cat"],
)
def test_this_repositorys_commit_messages_run_unasked(shape: str, message: str) -> None:
    assert kimi_asks.findings(shape % message) == ()


def test_a_here_documents_body_with_a_risky_word_no_command_reads_is_asked_about() -> None:
    """A body is read as a script; where its words read as a rewrite that no command rlx
    models makes, it asks (:data:`UNREAD`), as it does around syntax it does not model."""
    command = "ssh build-host <<'EOF'\nmytool push --force origin main\nEOF"
    assert kimi_asks.findings(command) == (kimi_asks.UNREAD,)
    assert kimi_asks.findings("mytool push --force origin main") == ()


def _cut(line: str) -> str:
    return line[: len(line) // 2] + "\n"


def _mode_line(mode: object) -> str:
    return json.dumps({"type": "permission.set_mode", "agentId": "main", "mode": mode}) + "\n"


def _unsure_journal(shape: str, home: Path) -> None:
    """Make ``home``'s session one whose mode rlx cannot be sure of, in the way ``shape``
    names."""
    agent = home / "sessions" / "wd-1" / SESSION / "agents" / "main"
    wire = agent / "wire.jsonl"
    if shape == "a mode by another name":
        wire.write_text(_mode_line("bypass"), encoding="utf-8")
    elif shape == "a mode that is no name":
        wire.write_text(_mode_line(None), encoding="utf-8")
    elif shape == "its one mode line cut short":
        wire.write_text(_cut(_mode_line("auto")), encoding="utf-8")
    elif shape == "a later mode line cut short":
        wire.write_text(_mode_line("yolo") + _cut(_mode_line("auto")), encoding="utf-8")
    elif shape == "no journal":
        wire.unlink()
    elif shape == "a dangling link":
        wire.unlink()
        wire.symlink_to(home / "nowhere.jsonl")
    elif shape == "no agent folder":
        wire.unlink()
        agent.rmdir()
    elif shape == "the journal unreadable":
        wire.chmod(0)
    elif shape == "the agent's folder unreadable":
        agent.chmod(0)
    elif shape == "the agents' folder unreadable":
        agent.parent.chmod(0)
    elif shape == "the session's folder unreadable":
        agent.parent.parent.chmod(0)


_UNSURE = [
    "a mode by another name",
    "a mode that is no name",
    "its one mode line cut short",
    "a later mode line cut short",
    "no journal",
    "a dangling link",
    "no agent folder",
]
_UNSURE_DENIED = [
    "the journal unreadable",
    "the agent's folder unreadable",
    "the agents' folder unreadable",
    "the session's folder unreadable",
]


@pytest.mark.parametrize(
    "shape",
    [
        *_UNSURE,
        *(
            pytest.param(shape, marks=pytest.mark.skipif(not can_deny_reads(), reason="no 000"))
            for shape in _UNSURE_DENIED
        ),
    ],
)
def test_a_mode_rlx_cannot_be_sure_of_is_refused_never_taken_for_always_ask(
    tmp_path: Path, shape: str
) -> None:
    """Only ``manual``, ``yolo`` and ``auto`` are a mode. A session whose mode rlx cannot be
    sure of is refused with that reason: taken for Always Ask, the command would be marked,
    and Never Ask approves a mark unasked."""
    home = _home(tmp_path, "auto")
    _unsure_journal(shape, home)
    try:
        assert kimi_asks.UNREADABLE in (kimi_asks.session_modes(home, SESSION) or {}).values()
        reason = _refused(kimi_asks.decide(_payload("git push -f origin main"), home))
        assert "could not be sure of session" in reason
    finally:  # the outermost first, so each inner one can be found again
        agent = home / "sessions" / "wd-1" / SESSION / "agents" / "main"
        for path in (agent.parent.parent, agent.parent, agent, agent / "wire.jsonl"):
            if path.exists() and not path.is_symlink():
                path.chmod(0o700)


def _journal(home: Path, *lines: str) -> Path:
    wire = home / "sessions" / "wd-1" / SESSION / "agents" / "main" / "wire.jsonl"
    with wire.open("a", encoding="utf-8") as journal:
        journal.write("".join(lines))
    return wire


@pytest.mark.parametrize(
    "appended",
    [
        pytest.param([_mode_line("manual")], id="Always Ask"),
        pytest.param([_mode_line("yolo")], id="Ask When Needed"),
        pytest.param(
            [json.dumps({"type": "permission.set_mode", "mode": "manual"}) + "\n"],
            id="no agent id",
        ),
        pytest.param(
            [json.dumps({"type": "permission.set_mode", "agentId": "x", "mode": "manual"}) + "\n"],
            id="another agent's id",
        ),
        pytest.param([_mode_line("manual"), _mode_line("yolo")] * 3, id="many"),
        pytest.param([_cut(_mode_line("x")), _mode_line("manual")], id="after a cut line"),
    ],
)
def test_never_ask_once_recorded_holds_whatever_is_appended_after_it(
    tmp_path: Path, appended: list[str]
) -> None:
    """Once Never Ask is recorded, no later line loosens it: rlx cannot be sure a line that
    does is Kimi Code's. The next command is refused, not marked for an ask Kimi Code would
    approve itself (the review of round 3)."""
    home = _home(tmp_path, "yolo", "auto")
    _journal(home, *appended)
    assert "auto" in (kimi_asks.session_modes(home, SESSION) or {}).values()
    reason = _refused(kimi_asks.decide(_payload("git push -f origin main"), home))
    assert kimi_asks.MODE_NAMES["auto"] in reason


def test_a_session_that_never_recorded_never_ask_is_still_asked_about(tmp_path: Path) -> None:
    """The other way holds as it did: Always Ask, then Ask When Needed, then Always Ask again
    is marked, and a Never Ask added after them refuses (it only asks less)."""
    home = _home(tmp_path, "manual", "yolo", "manual")
    assert kimi_asks.session_modes(home, SESSION) == {"main": "manual"}
    _marked(kimi_asks.decide(_payload("git push -f origin main"), home))
    _journal(home, _mode_line("auto"))
    assert kimi_asks.session_modes(home, SESSION) == {"main": "auto"}
    _refused(kimi_asks.decide(_payload("git push -f origin main"), home))


def _journal_beside(home: Path, shape: str, folder: str, mode: str) -> None:
    """A journal added beside the session's own, recording ``mode`` for its agent ``main``:
    in another workdir folder for the same session id, its line naming no agent, or in a new
    agent folder of the session, its line naming ``main``. ``folder`` sorts before or after
    the session's own."""
    if shape == "another workdir folder":
        agent = home / "sessions" / folder / SESSION / "agents" / "main"
        record: dict[str, Any] = {"type": "permission.set_mode", "mode": mode}
    else:
        agent = home / "sessions" / "wd-1" / SESSION / "agents" / folder
        record = {"type": "permission.set_mode", "agentId": "main", "mode": mode}
    agent.mkdir(parents=True)
    (agent / "wire.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")


_BESIDE = [
    pytest.param(shape, folder, id=f"{shape}, {folder}")
    for shape in ("another workdir folder", "another agent folder")
    for folder in ("a-first", "zz-last")
]


@pytest.mark.parametrize(("shape", "folder"), _BESIDE)
@pytest.mark.parametrize("mode", ["manual", "yolo"])
def test_never_ask_in_one_journal_holds_against_a_journal_added_beside_it(
    tmp_path: Path, shape: str, folder: str, mode: str
) -> None:
    """Never Ask in any journal of the session holds for its agent, whichever journal is read
    first: one added beside Kimi Code's, in another folder, loosens nothing."""
    home = _home(tmp_path, "auto")
    _journal_beside(home, shape, folder, mode)
    assert kimi_asks.session_modes(home, SESSION) == {"main": "auto"}
    reason = _refused(kimi_asks.decide(_payload("git push -f origin main"), home))
    assert kimi_asks.MODE_NAMES["auto"] in reason


@pytest.mark.parametrize(("shape", "folder"), _BESIDE)
def test_journals_that_disagree_on_an_agents_mode_are_unreadable(
    tmp_path: Path, shape: str, folder: str
) -> None:
    """Two journals that record another mode each for one agent: rlx cannot tell which is Kimi
    Code's, so it is sure of neither and refuses. Two that agree are that mode."""
    home = _home(tmp_path / "differ", "manual")
    _journal_beside(home, shape, folder, "yolo")
    assert kimi_asks.session_modes(home, SESSION) == {"main": kimi_asks.UNREADABLE}
    assert "could not be sure" in _refused(kimi_asks.decide(_payload("git push -f"), home))
    home = _home(tmp_path / "agree", "yolo")
    _journal_beside(home, shape, folder, "yolo")
    assert kimi_asks.session_modes(home, SESSION) == {"main": "yolo"}
    _marked(kimi_asks.decide(_payload("git push -f"), home))


def test_a_mode_line_cut_short_then_one_whole_is_the_whole_ones_mode(tmp_path: Path) -> None:
    home = _home(tmp_path)
    wire = home / "sessions" / "wd-1" / SESSION / "agents" / "main" / "wire.jsonl"
    wire.write_text(_cut(_mode_line("auto")) + _mode_line("yolo"), encoding="utf-8")
    assert kimi_asks.session_modes(home, SESSION) == {"main": "yolo"}
    _marked(kimi_asks.decide(_payload("git push -f origin main"), home))


def test_a_command_whose_reading_costs_too_much_is_asked_about_in_time() -> None:
    """A command can hold commands that each hold the rest of it, and reading those costs the
    square of its length: at the cap, more than Kimi Code's :data:`TIMEOUT` on a busy machine.
    Its reading stops at :data:`_WORK` and asks (:data:`TOO_LONG`), in well under it. Read in
    a child, bounded."""
    probe = (
        "import importlib.util, json, sys, time\n"
        "spec = importlib.util.spec_from_file_location('ka', sys.argv[1])\n"
        "ka = importlib.util.module_from_spec(spec); spec.loader.exec_module(ka)\n"
        "tail = '; curl -X DELETE https://api.github.com/repos/o/r'\n"
        "room = ka.MAX_COMMAND - len(tail) - 40\n"
        "shapes = {'behind a launcher': 'x ' + 'gh ' * (room // 3) + tail,\n"
        "          'in a substitution, evaluated': 'eval ' * 5 + '$(x ' + 'gh ' * (room // 3)"
        " + ')' + tail}\n"
        "out = {}\n"
        "for name, command in shapes.items():\n"
        "    start = time.perf_counter(); found = ka.findings(command)\n"
        "    out[name] = [time.perf_counter() - start, list(found), len(command)]\n"
        "print(json.dumps(out))\n"
    )
    ran = subprocess.run(
        [sys.executable, "-I", "-c", probe, kimi_asks.__file__],
        capture_output=True,
        text=True,
        timeout=kimi_asks.TIMEOUT,
    )
    for name, (took, found, length) in json.loads(ran.stdout).items():
        assert length <= kimi_asks.MAX_COMMAND, name
        assert kimi_asks.TOO_LONG in found, (name, found)
        assert took < kimi_asks.TIMEOUT / 6, (name, took)


_HOOK_ARGV = (sys.executable, "-E", "-P", "-m", "aisquare", "hook", kimi_asks.HOOK)
_LONG = kimi_asks.MAX_COMMAND - 200
#: Words whose reading cost the square of their length (the review of round 3), each read now
#: in a line.
_SLOW_WORDS = {
    "a brace word under hub api, in a here-document's body, then a force push": (
        "bash <<'EOF'\nhub api push {" + "," * _LONG + "\nEOF\ngit push -f origin main"
    ),
    "a brace word under hub api": "hub api {" + "," * _LONG,
    "a brace word after git": "git x {" + "," * _LONG,
    "a word of redirections": "x '" + "<" * _LONG + "x'",
    "a word of redirections and ampersands": "x '" + "&" * _LONG + "'",
    "an unclosed brace, then brace lists, after a force push": (
        "git push -f origin main; git log '{" + "," * (_LONG - 80) + "{a,b}" * 8 + "'"
    ),
}


@pytest.mark.parametrize("command", list(_SLOW_WORDS.values()), ids=list(_SLOW_WORDS))
def test_a_long_word_is_read_in_a_line_and_in_time(command: str) -> None:
    """Brace lists and redirections are read in a time linear in the word's length, and each
    word is charged to the reading's budget: one word at the cap is read in well under a
    second, where it cost seconds to minutes and the hook timed out, letting the force push
    after it through."""
    assert len(command) <= kimi_asks.MAX_COMMAND
    start = time.perf_counter()
    found = kimi_asks.findings(command)
    assert time.perf_counter() - start < kimi_asks.READ_SECONDS / 4, found
    if "git push -f origin main" in command:
        assert FORCE in found


#: What a command opens many deep, as (what each level opens, what follows, once a level).
_DEEP_OPEN = {
    "substitutions in substitutions": ("$(", ""),
    "backquotes in substitutions": ("$(", "`x`"),
    "parentheses, then words": ("(", "x "),
    "parentheses, then substitutions": ("(", "$("),
}


@pytest.mark.parametrize("opens, then", list(_DEEP_OPEN.values()), ids=list(_DEEP_OPEN))
def test_what_stands_open_is_split_in_a_time_linear_in_its_depth(opens: str, then: str) -> None:
    """A command opening thousands of substitutions or parentheses is split in a time linear
    in its length: four times as deep takes about four times as long, not sixteen times, or
    is quick whatever it takes. Asking whether a quote or a substitution stands open walked
    all that stood open, at each character and at each one opened, so a command at the size
    cap ran the hook's reading out of its time on a slow core (round 5's test, the MINOR)."""
    deepest = kimi_asks.MAX_COMMAND // len(opens + then)

    def took(depth: int) -> float:
        command = opens * depth + then * depth
        assert len(command) <= kimi_asks.MAX_COMMAND
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            kimi_asks._joined(command)
            best = min(best, time.perf_counter() - start)
        return best

    shallow, deep = took(deepest // 4), took(deepest)
    assert deep < 0.1 or deep < 10 * shallow, f"{shallow:.4f} s, then {deep:.4f} s"


def test_the_hook_refuses_a_long_brace_word_before_a_force_push_in_time(tmp_path: Path) -> None:
    """The real hook, as installed, in Never Ask: the here-document's brace word and the force
    push after it end in a refusal well within :data:`WATCHDOG_SECONDS`."""
    home = _home(tmp_path, "auto")
    command = next(iter(_SLOW_WORDS.values()))
    start = time.monotonic()
    ran = subprocess.run(
        [*_HOOK_ARGV, "--config-dir", str(home)],
        input=json.dumps(_payload(command)),
        capture_output=True,
        text=True,
        timeout=kimi_asks.TIMEOUT,
    )
    took = time.monotonic() - start
    reason = _refused(json.loads(ran.stdout))
    assert FORCE in reason, reason
    assert took < kimi_asks.WATCHDOG_SECONDS, took


def test_the_hook_refuses_at_its_watchdog_whatever_its_reading_does(tmp_path: Path) -> None:
    """A stand-in reading that never returns: the hook's own watchdog refuses the call
    (:data:`TOO_LONG`) at its deadline and ends the process, well before Kimi Code's
    :data:`TIMEOUT`, past which it would let the call through unasked."""
    home = _home(tmp_path, "yolo")
    probe = (
        "import sys, time\n"
        "from aisquare.core.agent_adapters import kimi_asks\n"
        "def never(command):\n"
        "    while True:\n"
        "        time.sleep(0.01)\n"
        "kimi_asks.findings = never\n"
        "kimi_asks.WATCHDOG_SECONDS = 1.0\n"
        "sys.exit(kimi_asks.main(sys.argv[1:]))\n"
    )
    start = time.monotonic()
    ran = subprocess.run(
        [sys.executable, "-E", "-P", "-c", probe, "--config-dir", str(home)],
        input=json.dumps(_payload("git status")),
        capture_output=True,
        text=True,
        timeout=kimi_asks.TIMEOUT,
    )
    took = time.monotonic() - start
    assert ran.returncode == 0, ran.stderr
    reason = _refused(json.loads(ran.stdout))
    assert kimi_asks.TOO_LONG in reason and "did not end within 1 seconds" in reason, reason
    assert "shorter commands" in reason
    assert took < kimi_asks.TIMEOUT / 3, took


def test_the_watchdog_says_nothing_after_the_hooks_own_reply(tmp_path: Path) -> None:
    """A reply made in time stands alone: one line, the hook's, and the watchdog never adds
    its own after it."""
    home = _home(tmp_path, "auto")
    probe = (
        "import sys, time\n"
        "from aisquare.core.agent_adapters import kimi_asks\n"
        "kimi_asks.WATCHDOG_SECONDS = 0.5\n"
        "code = kimi_asks.main(sys.argv[1:])\n"
        "time.sleep(1.5)\n"
        "sys.exit(code)\n"
    )
    ran = subprocess.run(
        [sys.executable, "-E", "-P", "-c", probe, "--config-dir", str(home)],
        input=json.dumps(_payload("git push -f origin main")),
        capture_output=True,
        text=True,
        timeout=kimi_asks.TIMEOUT,
    )
    lines = ran.stdout.splitlines()
    assert len(lines) == 1, ran.stdout
    assert kimi_asks.MODE_NAMES["auto"] in _refused(json.loads(lines[0]))


def test_its_reading_stops_at_its_work_or_its_time_and_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Either limit ends the reading in :data:`TOO_LONG`, never in ``()``."""
    command = "git status && " * 50 + "git push origin main"
    assert kimi_asks.findings(command) == ()
    monkeypatch.setattr(kimi_asks, "_WORK", 100)
    assert kimi_asks.findings(command) == (kimi_asks.TOO_LONG,)
    monkeypatch.setattr(kimi_asks, "_WORK", 1_000_000)
    monkeypatch.setattr(kimi_asks, "READ_SECONDS", -1.0)
    assert kimi_asks.findings(command) == (kimi_asks.TOO_LONG,)


def test_a_refusal_names_its_real_cause_and_what_to_do(tmp_path: Path) -> None:
    """Under Never Ask, a refusal says what rlx could not do with the command, and how to write
    it so it can: the URL written out, or the command in shorter parts. A push's advice is for
    a push alone."""
    home = _home(tmp_path, "auto")
    url = _refused(kimi_asks.decide(_payload('curl -X POST "$BASE/login" -d 1'), home))
    assert kimi_asks.UNREAD_URL in url and "Write the URL out" in url
    assert "push" not in url.split("nobody answers.", 1)[1]
    long = "cat > data.json <<'EOF'\n" + "x" * kimi_asks.MAX_COMMAND + "\nEOF"
    too_long = _refused(kimi_asks.decide(_payload(long), home))
    assert kimi_asks.TOO_LONG in too_long and "shorter commands" in too_long
    assert "push" not in too_long.split("nobody answers.", 1)[1]
    unread = _refused(kimi_asks.decide(_payload("git push origin $B"), home))
    assert "written plainly" in unread and "Write the URL out" not in unread


def test_a_harmless_command_naming_gh_before_a_variable_is_asked_about_as_the_guide_says() -> None:
    """#1043: rlx cannot tell what the variable holds, so it asks. The guide gives this command as
    its example, and says that it runs with the value written out."""
    example = 'cp -r ~/.config/gh "$BACKUP"'
    guide = Path(__file__).resolve().parents[1] / "docs" / "kimi-code.md"
    assert f"`{example}`" in guide.read_text(encoding="utf-8")
    assert kimi_asks.findings(example)
    assert not kimi_asks.findings("cp -r ~/.config/gh /tmp/backup")
