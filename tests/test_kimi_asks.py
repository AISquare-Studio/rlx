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
import shutil
import subprocess
import sys
import tomllib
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


@pytest.mark.parametrize("modes", [(), ("manual",), ("yolo",), ("auto", "yolo")])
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


@pytest.mark.parametrize("modes", [("auto",), ("yolo", "auto"), ("manual", "auto")])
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


def test_a_hook_that_fails_refuses_whatever_names_git_or_gh(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reply it could not make (a bug, a surprise in the payload) refuses a command that
    names ``git`` or ``gh`` at all, and lets the rest run, as a hook that is not there would."""

    def broken(payload: Any, home: Any) -> None:
        raise RuntimeError("a fixture's fault")

    monkeypatch.setattr(kimi_asks, "decide", broken)
    for command, refused in (("git status", True), ("gh pr view", True), ("ls -la", False)):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(_payload(command)).encode()))
        monkeypatch.setattr(sys, "stdin", stdin)
        assert kimi_asks.main([]) == 0
        out = capsys.readouterr().out
        if refused:
            assert "a fixture's fault" in _refused(json.loads(out)), command
        else:
            assert out == "", command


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


@pytest.mark.parametrize(
    ("command", "what"),
    [
        *SHELL_OPTIONS.items(),
        *API_FORMS.items(),
        *SHELL_TEXT.items(),
        *STRINGS.items(),
        *OTHER_SPELLINGS.items(),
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
    ],
)
def test_round_three_look_alikes_run_as_they_are(command: str) -> None:
    assert kimi_asks.findings(command) == ()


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
