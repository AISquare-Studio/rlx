"""rlx's own board lines as a person reads them, in asq and on the phone (R13; #85, round 2).

rlx writes some board lines itself, at a shell (a hook's process, a hand-over's worker): a
usage-limit line, a hand-over that failed, a pause, an exit, a ``watch`` line. They keep what
the agents act on: a command, a flag, a setting's key. A hand-over that failed also says why
``fleet.switch`` refused, in the shell's words (the captain is off: "turn it on with rlx config
set experimental.captain true, or AISQUARE_EXPERIMENTAL_CAPTAIN=1"; an account it could not
find: "see: rlx accounts"). The stored text stays as it is, and so does what the CLI prints.

asq's board (``cli.watch.shown_text``) and the phone (``remote_server.remote_board_text``)
show :func:`said_in_rlx` of such a line, after the command its kind keeps for the agents is
cut (``watch.STORED_TAILS``):

- each shell clause a stored refusal can hold is said rlx's way, in a whole sentence: where in
  rlx to act, or nothing (:data:`IN_RLX`);
- then a net: a line that still names a command, a flag or a variable to set shows its first
  clause and when its limit resets, never the rest (:func:`_net`).

An agent's own line (a note, a question, a result) is its author's, shown whole.
"""

from __future__ import annotations

import re

from aisquare.core.experimental import CAPTAIN_OFF_IN_RLX
from aisquare.core.places import ROLES_IN_SETTINGS

MACHINE_KINDS: frozenset[str] = frozenset(
    {
        "limited",
        "limited_handing_over",
        "before_limit",
        "handover_failed",
        "agent_paused",
        "agent_exited",
        "watch",
        "auto_mode_blocked",
        "switched",
        "restarted",
        "forked",
        "agent_renamed",
        "sessions_pruned",
        "prompt_unsent",
        "activate",
    }
)
"""The board kinds rlx writes itself, every word its own (``services.team``, ``services.hooks``,
``services.fleet``, ``services.watch``, ``services.auto_mode``): said in rlx's words
(:data:`IN_RLX`), then through the net (:func:`_net`)."""

QUOTING_KINDS: frozenset[str] = frozenset({"routed"})
"""The kinds rlx writes about another line, which they quote (``parent.routed_text``: a member's
event routed to its parent's board): rlx's frame, the quoted line said as its own kind is, and
no pointer to the member's board."""

REASON_KINDS: frozenset[str] = frozenset(
    {"task_released", "linked_all_done", "task_reopened", "task_blocked"}
)
"""The kinds rlx writes around an author's words: a task's title, with why rlx released it or
closed what it was delegated from, or why a brief's correction or failures reopened or blocked
it (``store.save_brief``'s transitions) beside an agent's own reason for a move. rlx's part in
rlx's words (:data:`REASON_WORDS`, each anchored at the line's end, where rlx's part is), the
author's whole: never :data:`IN_RLX`, nor the net, which would cut a title or a reason that
names a command (reviewer #5763)."""

SAID_IN_RLX: frozenset[str] = MACHINE_KINDS | QUOTING_KINDS | REASON_KINDS
"""Every kind :func:`said_in_rlx` says otherwise than as stored."""

AUTHORED_KINDS: frozenset[str] = frozenset(
    {
        "note",
        "decision",
        "question",
        "result",
        "task_added",
        "task_claimed",
        "task_done",
        "task_review",
        "task_dropped",
        "focus",
        "persona_attached",
        "captain_action",
        "wrapped_up",
        "attention",
        "notice",
        "turn_failed",
        "signal",
        "brief_created",
        "brief_updated",
        "brief_linked",
        "brief_finding",
        "brief_evidence",
    }
)
"""The kinds whose text is an author's, shown whole as asq always showed them: an agent's or a
person's note, a task's title and why it moved, a session's focus, a persona's note, the
captain's audit (which asq's board leaves out), what a manager that has wrapped up finished,
by a task's title, an agent's own words (a notification, an API
error), a signal an agent set, and a brief's requirements, links and evidence as their authors
wrote them (``store.add_signal_events``, ``store.add_brief``, ``store.save_brief``).
``tests/test_remote_board_words.py`` holds these four sets to every kind rlx's code writes."""

ACCOUNTS_PAGE = "see the Accounts page"
"""Where in rlx an account is added, enabled or named: the app's Accounts page."""

IN_RLX: tuple[tuple[re.Pattern[str], str], ...] = (
    # fleet._refuse_the_captain_while_off, which a hand-over of the captain's row meets.
    (
        re.compile(
            r"the captain is experimental; turn it on with \S+ config set "
            r"experimental\.captain true, or [A-Z][A-Z0-9_]*=1"
        ),
        CAPTAIN_OFF_IN_RLX,
    ),
    # fleet._paused_by_the_owner: the refusal a hand-over gets (it is not the owner).
    (
        re.compile(
            r"ask the owner: their `[^`]*\bfleet resume\b[^`]*` \(or (Resume agents… in rlx)\) "
        ),
        r"ask the owner: their \1 ",
    ),
    # fleet.switch's own refusal of a paused row, the owner's.
    (
        re.compile(r": `[^`]*\bfleet resume\b[^`]*` brings it back, and a switch then moves it"),
        ": resume it, then move it",
    ),
    # fleet._refuse_a_replay_spawn_refuses: the captain's board is the home's.
    (re.compile(r" — `\S+ captain` starts it"), ""),
    # fleet._require_role.
    (re.compile(r"one bound with `\S+ team bind`, "), "one with a preset, "),
    # fleet._in_hand_over and fleet._replaced.
    (re.compile(r"`[^`]*\bfleet ls\b[^`]*` shows it come back; "), ""),
    (re.compile(r" \(`[^`]*\bfleet ls\b[^`]*` shows who is running\)"), ""),
    # fleet.switch with every account over the line.
    (re.compile(r", or `[^`]*\bfleet switch\b[^`]*` moves it by hand"), ""),
    # services.claude_accounts' name for a role's binding, as the app says it (_bound_to, _rung).
    (re.compile(r"\bthe role binding for '([^']+)'"), r"\1's preset"),
    (re.compile(r"\(bound to ([^()\s]+)\)"), r"(\1's preset)"),
    # services.claude_accounts' refusals (NoSuchAccount, WrongAgent, AmbiguousAccount, a slot
    # removed meanwhile, a project's default that no longer exists).
    (re.compile(r" \(see: \S+ accounts\)"), f" ({ACCOUNTS_PAGE})"),
    (
        re.compile(r"(; | — )see: \S+ accounts(?: default --project)?(?![\w-])"),
        rf"\1{ACCOUNTS_PAGE}",
    ),
    (
        re.compile(r": \S+ accounts (?:move <slot\|alias\|email> top|enable \S+)"),
        " on the Accounts page",
    ),
    # The hand-over's setting, a refusal's line, a stop's flag, a watch line's command.
    (re.compile(r' \(`on_limit = "switch"`\)'), ""),
    (re.compile(r"\bover switch_at\b"), "over the line"),
    (re.compile(r" \(--force\)"), " (forced)"),
    (re.compile(r": \S+ watch show .*\Z", re.S), ""),
    # services.auto_mode's line: its step off auto, for a fleet agent and for any other row.
    (
        re.compile(
            r" · set a non-classifier mode \(.*\) and `[^`]*` \(its session resumes\), or run it "
            r"untraced\Z",
            re.S,
        ),
        # Nothing in the app runs it untraced (its Explainability page is not mounted).
        f" · choose a permission other than auto for its role in {ROLES_IN_SETTINGS}, then stop "
        "it and spawn it again (a Restart keeps its mode)",
    ),
    (
        re.compile(r" · restart it with --permission-mode acceptEdits, or untraced\Z"),
        " · restart it in a permission mode other than auto (acceptEdits)",
    ),
    # The names of two subcommands said in prose: `hook hand-over` and `fleet auto-stop`.
    (re.compile(r"\bhand-over\b"), "handover"),
    (re.compile(r"\bstopped by auto-stop\b"), "stopped automatically"),
    # services.wrap_up's stop of a manager that has finished, and of its agents.
    (re.compile(r"\bstopped by wrap-up \(([^()]*)\)"), r"stopped: \1"),
)
"""Each shell clause a stored line of rlx's can hold, and how asq and the phone say it: as the
builder's own app words say it where it has them (``prog.shell_advice``' ``app=``), else where
in rlx to act. A sentence stays whole: the role list stays, an owner's Resume stays theirs."""

REASON_WORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    # A task released by a shutdown: why, in plain words (fleet._release_or_say).
    (re.compile(r" \(fleet shutdown\)\Z"), " (the fleet was shut down)"),
    # A brief's correction reopening a task: the app has no page that reads a brief.
    (re.compile(r"; read `\S+ brief show [^`]+`\Z"), ""),
)
"""rlx's own part of a :data:`REASON_KINDS` line, at its end, in rlx's words."""

PROGRAMS = ("rlx", "asq", "aisquare", "relax")
"""The names rlx is typed by (``views.doctor.PROGRAMS``, which a test holds this to)."""

RLX_COMMANDS = (
    "accounts", "agents", "app-entry", "auth", "board", "brief", "captain", "capture", "code",
    "config",
    "connectors", "context", "ctx", "doctor", "enforce", "exec", "explainability", "fleet",
    "hook", "init", "inject", "instances", "launch", "log", "login", "logout", "metrics",
    "move-home", "note", "open", "outcomes", "persona", "policy", "power-saver", "project",
    "remember",
    "remote", "reports", "serve", "service", "share", "standby", "star", "status", "sync",
    "task", "team",
    "tidy", "ui", "uninstall", "upgrade", "watch", "whoami", "why", "workspace",
)  # fmt: skip
"""Every top-level command of rlx's CLI (``views.doctor.RLX_COMMANDS``, which a test holds
this to): reading them off the CLI would load all of it here."""


COMMAND_PAIRS: tuple[str, ...] = (
    "accounts add", "accounts alias", "accounts default", "accounts disable", "accounts enable",
    "accounts list", "accounts move", "accounts order", "accounts remove", "accounts run",
    "accounts sessions", "accounts settings", "accounts share", "accounts statusline",
    "accounts trust", "accounts usage", "accounts workspace", "agents connect",
    "agents disconnect", "agents list", "agents refresh-hooks", "agents scan", "agents status",
    "agents use", "app-entry install", "app-entry open", "app-entry remove",
    "app-entry status", "auth status",
    "auth token", "brief check", "brief create", "brief evidence", "brief finding", "brief link",
    "brief list", "brief show", "brief update", "captain actions", "captain attention",
    "captain bt", "captain chat", "captain log", "captain next", "captain resolve", "captain say",
    "captain serve", "captain since", "captain snooze", "captain uav", "captain voice",
    "captain wololo", "capture pause", "capture resume", "capture start", "capture status",
    "capture stop", "code find", "code index", "code refs", "code similar", "config get",
    "config list", "config redaction", "config reset", "config set", "config unset",
    "connectors add",
    "connectors list", "connectors remove", "connectors status", "context add", "context edit",
    "context export", "context import", "context list", "context preview", "context promote",
    "context remove", "context roles", "context search", "context show", "ctx add", "ctx edit",
    "ctx export", "ctx import", "ctx list", "ctx preview", "ctx promote", "ctx remove", "ctx roles",
    "ctx search", "ctx show",
    "enforce disable", "enforce enable", "enforce status", "explainability disable",
    "explainability doctor", "explainability enable", "explainability env",
    "explainability post-root", "explainability register", "explainability reset",
    "explainability ship", "explainability status", "explainability studios", "explainability use",
    "explainability workspaces", "fleet adopt", "fleet attach", "fleet brief", "fleet capacity",
    "fleet conversation", "fleet dismiss", "fleet gate",
    "fleet ls", "fleet manager-policy", "fleet pause", "fleet peek", "fleet reap",
    "fleet relabel",
    "fleet rename", "fleet restart", "fleet resume", "fleet shutdown", "fleet spawn",
    "fleet status", "fleet stop", "fleet switch", "fleet tell", "fleet top", "fleet wrap-up",
    "gate enroll",
    "gate lock", "gate status", "gate unlock", "group add", "group cap", "group create",
    "group delete", "group list", "group move", "group parent", "group remove", "group rename",
    "group route", "hook auto-stop", "hook before-limit", "hook codex", "hook compact-check",
    "hook event", "hook hand-over", "hook held", "hook kimi-asks", "hook notification",
    "hook one-model", "hook opencode-asks", "hook session-end", "hook session-start", "hook stop",
    "hook stop-failure", "hook user-prompt-submit", "hook wrap-up", "key clear", "key set",
    "key show", "metrics backfill", "metrics ledger", "metrics list", "metrics memory",
    "metrics ping",
    "metrics ship", "metrics show", "metrics stats", "metrics tokens", "persona attach",
    "persona edit", "persona export", "persona import", "persona list", "persona new",
    "persona rm", "persona show", "persona validate", "policy list", "power-saver off",
    "power-saver on", "power-saver status", "project forget",
    "project fresh", "project info", "project link", "project list", "project move",
    "project onboard", "project pin", "project prune", "project rename", "project reset",
    "project switch", "project unpin", "remote allow-write", "remote install-page", "remote needs",
    "remote regenerate-password", "remote revoke", "remote serve", "remote status", "reports list",
    "reports prune", "reports seal", "reports show", "reports stats", "service install",
    "service refresh", "service restart", "service run", "service start", "service status",
    "service stop", "service sweep", "service tray", "service uninstall", "share draft",
    "share off", "share on", "share open", "share preview", "share reset-id", "share status",
    "star reset", "star status", "task add", "task block", "task claim",
    "task done", "task drop", "task list", "task move", "task next", "task release",
    "task reopen", "task review", "task show", "team bind", "team focus", "team harness",
    "team log", "team on",
    "team prune", "team read-env-file", "team role", "team show", "team signal", "team signals",
    "team spawn", "team standby", "team status", "team verify", "watch show", "workspace forget",
    "workspace fresh", "workspace info", "workspace link", "workspace list", "workspace move",
    "workspace onboard", "workspace pin", "workspace prune", "workspace rename", "workspace reset",
    "workspace switch", "workspace unpin",
)  # fmt: skip
"""Every command path of rlx's CLI, by its last two words (a sub-group's commands by its own
name). ``fleet resume`` is a command with no program word before it, said in prose ("wait for
fleet resume"), which the net catches as the phone's guard does (tester #5672). A pair counts
only when both words make a real path, so English that shares a word does not. A test holds
this to the CLI (``tests/test_remote_board_words.py``)."""

HYPHENATED_COMMANDS = (
    "allow-write", "app-entry", "auto-stop", "before-limit", "compact-check", "hand-over",
    "install-page", "kimi-asks", "manager-policy", "move-home", "one-model", "opencode-asks",
    "post-root", "power-saver", "read-env-file", "refresh-hooks",
    "regenerate-password", "reset-id", "session-end", "session-start", "stop-failure",
    "user-prompt-submit", "wrap-up",
)  # fmt: skip
"""Every hyphenated name in rlx's CLI (``regenerate-password``, ``read-env-file``): a word no
prose has, a command wherever it stands. A test holds this to the CLI."""


def _either(words: tuple[str, ...]) -> str:
    return "|".join(sorted(map(re.escape, words), key=lambda word: (-len(word), word)))


THIRD_PARTY_PARTS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\btmux -[A-Za-z]\b|\bpython3? -[A-Za-z]\b|\bcp \S"),
    re.compile(r"\bnpm install\b|\bpip install\b|\bbrew install\b|\buv tool\b"),
    re.compile(r"curl -fsSL|\bpipx (?:install|inject|upgrade)\b"),
    re.compile(r"\b(?:apt|apt-get|dnf|yum|zypper) install\b|\bpacman -S\b|\bgh auth login\b"),
    re.compile(r"\bclaude mcp add\b"),
    re.compile(r"\bexport [A-Za-z_][A-Za-z0-9_]*="),
)
THIRD_PARTY = "|".join(part.pattern for part in THIRD_PARTY_PARTS)
"""The other programs' commands the Doctor's ``COMMAND`` knows (an install line, tmux, python
-m, gh's sign-in, a variable exported), word for word (a test holds it to the Doctor's): a
refusal ``fleet.switch`` stores whole may name one (reviewer #5721, finding 2)."""

NAMES_A_COMMAND = re.compile(
    r"`"
    r"|(?<![\w-])--[a-z]"
    rf"|\b(?:{_either(PROGRAMS)}) (?:{_either(RLX_COMMANDS)})\b"
    rf"|\b(?:{_either(PROGRAMS)}) --?[a-zA-Z]"
    rf"|{THIRD_PARTY}"
    rf"|\b(?:{_either(COMMAND_PAIRS)})\b"
    rf"|(?<![\w-])(?:{_either(HYPHENATED_COMMANDS)})(?![\w-])"
    r"|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+="
)
"""What the net looks for in a line after :data:`IN_RLX`: a code span, a long flag, one of
rlx's commands with or without its program word (a path's last two words, a hyphenated name),
a program's flag, another program's command (:data:`THIRD_PARTY`), a variable set for a command
(``AISQUARE_EXPERIMENTAL_CAPTAIN=1``): PHONE_GUARD's parts and the Doctor's."""

_CLAUSES = (" — ", "; ")
"""What a line of rlx's is made of: its first clause, then the rest, each after one of these."""

_RESET = re.compile(r"(?:; its own limit resets| · resets) [^;—]*?(?=; | — |\Z)")
"""How a line says when a limit lifts (``hooks._own_reset``, ``team._limited_text``)."""


_WITHIN = (" (", ", ", ": ", " · ")
"""Where a first clause that names a command is cut back to, the nearest before it: what it
says before the bracket, the comma, the colon or the dot it opens the command with."""


def _net(text: str) -> str:
    """``text``, or, while it still names a command (:data:`NAMES_A_COMMAND`), its first clause
    and when its limit resets. Where the first clause itself names one, it is cut back to its
    words before it (:data:`_WITHIN`), whole: '<label>: not switched; its own limit resets …',
    '<label>' for '<label>: `rlx …`', never "(see;" or a line that opens with "; " (reviewer
    #5721, nit 3). One with nothing before its command says "…" (reviewer #5889, nit 3)."""
    hit = NAMES_A_COMMAND.search(text)
    if hit is None:
        return text
    first = min((at for at in (text.find(sep) for sep in _CLAUSES) if at >= 0), default=len(text))
    head = text[:first]
    if hit.start() < first:
        cut = max(text.rfind(sep, 0, hit.start()) for sep in _WITHIN)
        head = text[:cut] if cut > 0 else ""
    head = head.rstrip(" :;,(—·")
    reset = _RESET.search(text, first)
    said = head + (reset.group(0) if reset is not None else "")
    said = said.removeprefix("; ") if not head else said
    if NAMES_A_COMMAND.search(said) is not None:
        said = ""
    return said or "…"  # never an empty line (reviewer #5763, nit 4)


_ROUTED = re.compile(
    r"(?P<frame>routed from \S+ \((?P<kind>\w+) by [^)]*\): )(?P<line>.*?)"
    r"(?: — \S+ board --project \S+)?\Z",
    re.S,
)
"""``parent.routed_text``: its frame, the quoted line's kind, the line, and the pointer a
parent's manager is given to the member's board."""


def said_in_rlx(kind: str, text: str) -> str:
    """A line of ``kind`` as asq and the phone say it: rlx's own (:data:`MACHINE_KINDS`) in
    rlx's words (:data:`IN_RLX`), then through the net (:func:`_net`); one that quotes another
    (:data:`QUOTING_KINDS`) with the quoted line said as its own kind is, and no pointer; rlx's
    part of a line around an author's words (:data:`REASON_KINDS`) in rlx's words
    (:data:`REASON_WORDS`); an author's
    (:data:`AUTHORED_KINDS`, or any other) whole."""
    if kind in QUOTING_KINDS:
        routed = _ROUTED.match(text)
        if routed is None:
            return _net(text)
        return routed["frame"] + said_in_rlx(routed["kind"], routed["line"])
    if kind in REASON_KINDS:
        for pattern, words in REASON_WORDS:
            text = pattern.sub(words, text)
        return text
    if kind not in MACHINE_KINDS:
        return text
    for pattern, words in IN_RLX:
        text = pattern.sub(words, text)
    return _net(text)
