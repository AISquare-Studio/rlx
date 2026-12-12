"""What each live agent consumes: ``aisquare fleet top`` and asq's *Agent resources* page.

Per live fleet row: the CPU, the resident memory and the number of processes of the tree its
tmux pane started (the agent's binary, whichever agent it is, and everything under it: MCP
servers, a ``pytest``, a build), how long it has run, and what its session has spent so far in
tokens and at list prices, read by its agent's own transcript reader.

**One read of each thing per sample**, whatever the number of agents: the store's live rows
(one query), one ``list-panes -a`` per tmux server the rows live on (one in practice, the
fleet's ``asq``), ONE ``ps -A`` for every process (``core.process_table``), and each session's
spend (:class:`SpendReader`). Nothing here writes: no row is ended, no pane or process is
touched — a row whose pane is gone reads ``gone`` until ``fleet ls`` or ``reap`` records it.

**A pane id is one server's.** The next server on a socket numbers its panes from ``%0``
again, so after a reboot or a ``kill-server`` a live row left behind names a pane id another
agent now holds. The listing says when its server started (``#{start_time}``, in the same
``list-panes``), and a row written before that (``services.fleet._outlived``, as ``fleet ls``
judges it) holds none of its panes: ``gone``, never charged with another agent's tree.

**Spend** starts from what the session's Stop hooks recorded (``usage_session``: the totals
and where their scan stopped, ``services.metrics``) and scans only what the transcript gained
since, so it is current mid-turn and costs a few milliseconds a session. A session no hook
recorded is scanned from its first line, once: a :class:`SpendReader` kept between samples
(the page keeps one) reads only the new bytes after that.
"""

from __future__ import annotations

import contextlib
import functools
import os
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import pricing, process_table
from aisquare.core import usage as usage_core
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.store import ContextStore, store_session
from aisquare.core.tmux import PanePids, TmuxError, TmuxServer
from aisquare.models import FleetAgent
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service

State = Literal["running", "exited", "gone", "unknown"]
"""An agent's process tree as one sample saw it:

- ``running``: its pane's process was in the process table;
- ``exited``: its pane is dead (``remain-on-exit``), or its process was not in the table
  (it exited between the tmux read and the ``ps`` read);
- ``gone``: its server answered and holds no such pane, or the row predates the server
  (its pane id is another's now);
- ``unknown``: its server did not answer, or ``ps`` could not be read."""

SortKey = Literal["cpu", "mem", "tokens"]
SORT_KEYS: tuple[SortKey, ...] = ("cpu", "mem", "tokens")


@dataclass(frozen=True)
class Spend:
    """What a session has spent so far."""

    tokens: int
    """Every token billed: input, cache writes, cache reads and output."""
    cost_usd: float
    """At list prices (``core.pricing``); a model with no price adds nothing (``priced``)."""
    priced: bool
    included: str | None = None
    """What the unpriced tokens' cost reads when a plan includes every one of them
    (:func:`_included`)."""


def _included(total: usage_core.Usage) -> str | None:
    """``included in the Kimi plan`` when every model of ``total`` without a list price is one
    a plan includes (``core.pricing.included_in_plan``), and there is one; else ``None``."""
    notes = {
        pricing.included_in_plan(name)
        for name, model in total.models.items()
        if not model.priced and model.total
    }
    if len(notes) != 1:
        return None
    (note,) = notes
    return note


class SpendReader:
    """Each session's spend, kept between samples so that each scans only what its transcript
    gained since the one before (the page's tick every few seconds).

    The first read of a session starts from its recorded ``usage_session`` row when it has one
    (its totals and its scan's position), else from the transcript's first line. Read by the
    agent's own reader (``AgentTranscript.usage``, the one its Stop hook records with), so a
    Codex agent's rollout is scanned as Codex writes it, and the position a Stop recorded is
    the same reader's (#113)."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[Path, usage_core.Usage, str | None, str | None]] = {}

    def spend(self, store: ContextStore, session_id: str, agent: str | None = None) -> Spend | None:
        """``session_id``'s spend now, or ``None`` when nothing of it can be read (no transcript
        recorded, none on disk, no usage row, an agent whose transcript holds no token record).
        ``agent`` is the row's (its session's when ``None``)."""
        seen = self._seen.get(session_id)
        if seen is None:
            seen = self._start(store, session_id, agent)
            if seen is None:
                return None
        transcript, total, state, whose = seen
        adapter = recorded_adapter(whose)
        reader = adapter.transcript_reader if adapter is not None else None
        if reader is None:
            return None
        if transcript.is_file():
            scan = reader.usage(transcript, state)
            if scan is not None:
                total.add(scan.delta)
                state = scan.state
        self._seen[session_id] = (transcript, total, state, whose)
        totals = total.totals()
        return Spend(totals.total, totals.cost_usd, totals.priced, _included(total))

    @staticmethod
    def _start(
        store: ContextStore, session_id: str, agent: str | None
    ) -> tuple[Path, usage_core.Usage, str | None, str | None] | None:
        recorded = store.session_usage(session_id)
        session = store.get_session(session_id)
        path = recorded.transcript_path if recorded is not None else None
        if not path:
            path = session.transcript_path if session is not None else None
        if not path:
            return None
        whose = agent or (session.agent if session is not None else None)
        if recorded is None:
            return Path(path), usage_core.Usage(), None, whose
        return Path(path), usage_core.Usage.from_dict(recorded.usage), recorded.state, whose

    def forget(self, keep: Collection[str]) -> None:
        """Drop every session but ``keep``'s: an agent that ended takes its memory with it."""
        for session_id in list(self._seen):
            if session_id not in keep:
                del self._seen[session_id]


@dataclass(frozen=True)
class AgentUse:
    """One live agent in a sample."""

    agent_id: str
    project_id: str
    project: str
    """The project as a person names it (``services.project.display_name``)."""
    codename: str | None
    label: str
    role: str
    account: str | None
    """The account's label (its alias, an agent's plain home by its own name, ``plain claude`` or
    ``plain codex``, else ``account N``); ``None``: none chosen."""
    account_slot: int | None
    session_id: str | None
    pane_id: str
    state: State
    pid: int | None = None
    """The process the pane started: the agent's own (``aisquare launch`` execs it)."""
    cpu: float | None = None
    """Percent of one core, the tree summed (``process_table``: ``ps``'s ``pcpu``)."""
    rss_kb: int | None = None
    processes: int = 0
    uptime: int | None = None
    """Seconds the pane's process has run."""
    tokens: int | None = None
    cost_usd: float | None = None
    priced: bool = True
    included: str | None = None
    """What the cost of the tokens no list prices reads, when a plan includes every one of
    them (``included in the Kimi plan``): a Kimi-backed slot's agent. ``None`` otherwise."""

    def as_json(self) -> dict[str, Any]:
        """The row for ``--json``. ``included`` only when there is one, as :class:`Totals` says
        it: a sample of an Anthropic-only fleet reads as it always has."""
        out: dict[str, Any] = {
            "agent_id": self.agent_id,
            "project_id": self.project_id,
            "project": self.project,
            "codename": self.codename,
            "label": self.label,
            "role": self.role,
            "account": self.account,
            "account_slot": self.account_slot,
            "session_id": self.session_id,
            "pane_id": self.pane_id,
            "state": self.state,
            "pid": self.pid,
            "cpu_percent": self.cpu,
            "rss_kb": self.rss_kb,
            "processes": self.processes,
            "uptime_seconds": self.uptime,
            "tokens": self.tokens,
            "cost_usd": None if self.cost_usd is None else round(self.cost_usd, 4),
            "priced": self.priced,
        }
        if self.included is not None:
            out["included"] = self.included
        return out


@dataclass(frozen=True)
class Totals:
    """Every agent of a sample summed: the totals row."""

    agents: int
    running: int
    cpu: float
    rss_kb: int
    processes: int
    tokens: int
    cost_usd: float
    priced: bool
    included: str | None = None
    """What the unpriced tokens' cost reads when a plan includes every one of them, every
    agent's alike (``included in the Kimi plan``): the rows' own word for it, so the total
    says what they say. ``cost_usd`` is then the priced agents' alone. ``None`` when every
    token is priced, or some no list prices and no plan includes."""

    def as_json(self) -> dict[str, Any]:
        """The totals for ``--json``. ``included`` only when there is one: a sample with no
        plan-included agent (an Anthropic-only fleet) reads as it always has."""
        out: dict[str, Any] = {
            "agents": self.agents,
            "running": self.running,
            "cpu_percent": self.cpu,
            "rss_kb": self.rss_kb,
            "processes": self.processes,
            "tokens": self.tokens,
            "cost_usd": round(self.cost_usd, 4),
            "priced": self.priced,
        }
        if self.included is not None:
            out["included"] = self.included
        return out


@dataclass(frozen=True)
class TopReport:
    """One sample of every live agent (:func:`sample`)."""

    agents: list[AgentUse]
    sampled_at: datetime
    took_ms: float
    """How long the sample took, store, tmux, ``ps`` and transcripts together."""
    ps_read: bool = True
    """Whether ``ps`` answered; when it did not, every agent is ``unknown``."""
    unanswered: list[str] = field(default_factory=list)
    """The tmux servers that did not answer, by socket: their agents are ``unknown``."""

    def totals(self) -> Totals:
        running = [agent for agent in self.agents if agent.state == "running"]
        # The plan the unpriced agents' tokens are in, when it is one and every one of them
        # is (a Kimi-only fleet, or a mixed one whose priced rows add up beside it): the total
        # says it as their rows do (docs walk, #31392: it read "$0.00*" beside rows of "plan").
        unpriced = {agent.included for agent in self.agents if not agent.priced}
        included = next(iter(unpriced)) if len(unpriced) == 1 else None
        return Totals(
            agents=len(self.agents),
            running=len(running),
            cpu=round(sum(agent.cpu or 0.0 for agent in running), 1),
            rss_kb=sum(agent.rss_kb or 0 for agent in running),
            processes=sum(agent.processes for agent in running),
            tokens=sum(agent.tokens or 0 for agent in self.agents),
            cost_usd=sum(agent.cost_usd or 0.0 for agent in self.agents),
            priced=all(agent.priced for agent in self.agents),
            included=included,
        )

    def sorted(self, by: SortKey = "cpu") -> list[AgentUse]:
        return sort_agents(self.agents, by)

    def as_json(self, by: SortKey = "cpu") -> dict[str, Any]:
        return {
            "sampled_at": self.sampled_at.isoformat(),
            "took_ms": round(self.took_ms, 1),
            "sort": by,
            "ps_read": self.ps_read,
            "unanswered": list(self.unanswered),
            "agents": [agent.as_json() for agent in self.sorted(by)],
            "totals": self.totals().as_json(),
        }


def sort_agents(agents: Collection[AgentUse], by: SortKey) -> list[AgentUse]:
    """Heaviest first by ``by`` (CPU, resident memory or tokens); an agent with no figure for
    it last; ties by project, then label, so a refresh does not shuffle equal rows."""

    def figure(agent: AgentUse) -> float:
        value = {"cpu": agent.cpu, "mem": agent.rss_kb, "tokens": agent.tokens}[by]
        return -1.0 if value is None else float(value)

    return sorted(agents, key=lambda agent: (-figure(agent), agent.project, agent.label))


ServerOf = Callable[[FleetAgent], TmuxServer]


def sample(
    project_ids: Collection[str] | None = None,
    *,
    spend: SpendReader | None = None,
    read_ps: process_table.Reader | None = None,
    server_of: ServerOf | None = None,
) -> TopReport:
    """Every live agent's resources now: of ``project_ids``' fleets, or every project's.

    ``spend`` keeps each session's scan between samples (a fresh one otherwise); ``read_ps``
    and ``server_of`` are the ``ps`` read and the tmux server of a row, which a test fakes.
    """
    began = time.perf_counter()
    spend = spend if spend is not None else SpendReader()
    with store_session() as store:
        rows = [
            row
            for row in store.live_fleet_agents()
            if project_ids is None or row.project_id in project_ids
        ]
        projects = {row.project_id: store.get_project(row.project_id) for row in rows}
        # Slot 0 is an account too (Codex's plain home): "none chosen" is None alone.
        chosen = any(r.account_slot is not None for r in rows)
        labels = accounts_service.slot_labels(store) if chosen else {}
    if not rows:  # nothing to read the processes of: neither tmux nor ps is asked
        spend.forget(())
        return TopReport([], datetime.now(tz=UTC), (time.perf_counter() - began) * 1000)
    if server_of is None:
        config = fleet_service.settings()  # read once, not once a row
        server_of = functools.partial(fleet_service.server_of, config=config)
    panes, unanswered = _pane_pids(rows, server_of)
    table = process_table.read(read_ps)
    me = os.getpid()
    agents: list[AgentUse] = []
    with store_session() as store:
        for row in rows:
            project = projects.get(row.project_id)
            pids = panes.get(row.id)
            agents.append(
                _agent_use(
                    row,
                    project_service.display_name(project) if project else row.project_id,
                    project.codename if project else None,
                    _account(row.account_slot, labels),
                    pids,
                    table,
                    me,
                    spend.spend(store, row.session_id, row.agent) if row.session_id else None,
                )
            )
    spend.forget({row.session_id for row in rows if row.session_id})
    return TopReport(
        agents=agents,
        sampled_at=datetime.now(tz=UTC),
        took_ms=(time.perf_counter() - began) * 1000,
        ps_read=table is not None,
        unanswered=unanswered,
    )


_Panes = PanePids | None
"""A row's server's answer: its panes' pids and when it started, or ``None`` when it did not
answer."""


def _pane_pids(rows: list[FleetAgent], locate: ServerOf) -> tuple[dict[str, _Panes], list[str]]:
    """Row id → its server's panes, each server asked once; and the servers that did not
    answer, by socket."""
    asked: dict[tuple[str, str | None], _Panes] = {}
    by_row: dict[str, _Panes] = {}
    unanswered: list[str] = []
    for row in rows:
        try:
            server = locate(row)
        except Exception:  # no tmux at all, an unreadable config: this row is unknown
            by_row[row.id] = None
            continue
        key = (server.socket, str(server.path) if server.path is not None else None)
        if key not in asked:
            answer: _Panes = None
            with contextlib.suppress(TmuxError):
                answer = server.pane_pids()
            asked[key] = answer
            if answer is None:
                unanswered.append(key[1] or key[0])
        by_row[row.id] = asked[key]
    return by_row, unanswered


def own_work_running(
    agent: FleetAgent,
    *,
    root: int | None,
    table: process_table.Table | None,
    lines: Sequence[str] | None,
) -> str | None:
    """Why ``agent`` has work of its own running, which a stop or a pause would kill, or
    ``None`` when nothing runs: the one predicate auto-stop (AS1) and power saver (PS1) ask.

    - **Its screen.** Where its agent's screen counts its background work
      (``AgentScreen.background_on_screen``: Claude Code's footer, ``1 shell``, ``1 monitor``,
      ``1 background agent``), asked of ``lines``, the pane as captured. An agent whose screen
      shows no such count is read by its tree alone.
    - **Its tree.** A process its tools started, under the pane's process ``root``, in the one
      ``ps`` read ``table`` (``process_table.Table.own_work``): a shell directly under the agent
      and whatever runs below it (a ``pytest``, ``fleet gate``, a build). The agent's binary, its
      MCP servers and its own helpers are not work.

    Fail closed: a screen that could not be captured (``lines`` ``None``) or shows no footer,
    no ``ps`` read (``table`` ``None``), no root, or a tree that cannot be told apart each
    answer a reason, so the caller keeps the agent."""
    from aisquare.services.captain import screen  # lazy: the captain's package reads the fleet

    if screen.reads_background(agent):
        if lines is None:
            return "its screen could not be read"
        shown = screen.background_showing(agent, lines)
        if shown is None:
            return "its footer could not be read (no input box drawn)"
        if shown:
            return f"its screen shows {', '.join(shown)} running"
    if table is None:
        return "the process table could not be read"
    if root is None:
        return "its pane's process could not be found"
    names = {Path(agent.binary).name} if agent.binary else set()
    work = table.own_work(root, agent_names=names)
    if work is None:
        return "its pane's processes could not be told apart"
    if work:
        busiest = next(
            (proc for proc in reversed(work) if proc.name not in process_table.SHELLS), work[-1]
        )
        more = f" and {len(work) - 1} more" if len(work) > 1 else ""
        return f"{busiest.name or 'a process'} (pid {busiest.pid}){more} runs in its pane"
    return None


def _account(slot: int | None, labels: dict[int, str]) -> str | None:
    """The slot's alias, else its built-in name, as ``fleet ls`` names it
    (``core.claude_accounts.slot_name``: every agent's plain home by its own name, ``plain
    claude``, ``plain codex``, else ``account N``); ``None`` for a row that chose none."""
    if slot is None:
        return None
    return labels.get(slot) or accounts_core.slot_name(slot)


def agent_roots(rows: list[FleetAgent], server_of: ServerOf | None = None) -> dict[str, int]:
    """Row id → the pid its tmux pane started, for each of ``rows`` its launch record places
    (``fleet.placed_row``: its server, socket and pane the record's, never the store's, as
    every act of the fleet's) and whose pane its server holds now: the roots of the trees
    :func:`sample` charges, read the same way (one ``list-panes`` per server; a row that
    predates its server holds none of its panes). A row no record places, one rewritten in
    the store, one whose server did not answer, or whose pane is gone or dead, is left out.
    What power saver (PS1) measures, lowers and pauses by."""
    if not rows:
        return {}
    if server_of is None:
        config = fleet_service.settings()
        server_of = functools.partial(fleet_service.server_of, config=config)
    placed: list[FleetAgent] = []
    for row in rows:
        try:
            placed.append(fleet_service.placed_row(row))
        except Exception:  # no record, or the row rewritten: never acted on
            continue
    panes, _unanswered = _pane_pids(placed, server_of)
    roots: dict[str, int] = {}
    for agent in placed:
        found = panes.get(agent.id)
        if found is None or agent.pane_id not in found.pids:
            continue
        if fleet_service._outlived(agent, found.server_started):
            continue
        pid = found.pids[agent.pane_id]
        if pid is not None:
            roots[agent.id] = pid
    return roots


def agent_rss_kb(agent: FleetAgent, table: process_table.Table, root: int) -> int:
    """The resident memory of the agent itself: its pane's tree (:meth:`process_table.Table.tree`)
    less its own work's (:meth:`process_table.Table.own_work`, what :func:`own_work_running`
    reads), which a pause would not free for good. Power saver (PS1) ranks the agents it may
    pause by it. The whole tree's when the work cannot be told apart; ``0`` for a root ``ps``
    does not list."""
    use = table.tree(root)
    if use is None:
        return 0
    names = {Path(agent.binary).name} if agent.binary else set()
    work = table.own_work(root, agent_names=names) or []
    return max(0, use.rss_kb - sum(proc.rss_kb for proc in work))


def _agent_use(
    row: FleetAgent,
    project: str,
    codename: str | None,
    account: str | None,
    panes: _Panes,
    table: process_table.Table | None,
    me: int,
    spent: Spend | None,
) -> AgentUse:
    base = AgentUse(
        agent_id=row.id,
        project_id=row.project_id,
        project=project,
        codename=codename,
        label=row.label,
        role=row.role,
        account=account,
        account_slot=row.account_slot,
        session_id=row.session_id,
        pane_id=row.pane_id,
        state="unknown",
        tokens=spent.tokens if spent else None,
        cost_usd=spent.cost_usd if spent else None,
        priced=spent.priced if spent else True,
        included=spent.included if spent else None,
    )
    if panes is None or table is None:
        return base
    if row.pane_id not in panes.pids or fleet_service._outlived(row, panes.server_started):
        return replace(base, state="gone")
    pid = panes.pids[row.pane_id]
    tree = table.tree(pid, skip=me) if pid is not None else None
    if tree is None:
        return replace(base, state="exited", pid=pid)
    return replace(
        base,
        state="running",
        pid=pid,
        cpu=tree.cpu,
        rss_kb=tree.rss_kb,
        processes=tree.processes,
        uptime=tree.uptime,
    )
