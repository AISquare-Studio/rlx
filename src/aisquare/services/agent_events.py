"""Normalize native lifecycle observations into the shared AISquare services."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from aisquare.core import agents, launch_seal, orchestrator
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.agent_adapters.types import AgentAdapter, AgentEvent
from aisquare.core.claude_accounts import LimitNotice
from aisquare.core.store import ContextStore, store_session
from aisquare.models import TeamSession
from aisquare.services import hooks, metrics


def session_key(adapter: AgentAdapter, config_dir: Path, native_id: str) -> str:
    """The board's id for a native session: the native id where AISquare named the
    session at launch (``assigns_session_id``, which keeps existing board references),
    else one derived from the config dir, as a native id is unique within an agent
    installation, not across vendors."""
    if adapter.capabilities.assigns_session_id:
        return native_id
    return str(uuid5(NAMESPACE_URL, f"aisquare:{adapter.id}:{config_dir.resolve()}:{native_id}"))


def handle(
    adapter: AgentAdapter,
    payload: dict[str, Any],
    config_dir: Path,
    *,
    definition: str | None = None,
) -> str:
    """One native hook call of ``adapter``'s, through the shared lifecycle services.

    ``payload`` names its event in ``hook_event_name``; ``config_dir`` is the home the
    hook ran for; ``definition`` the fingerprint a hook that needs trust was installed
    with. Returns what the hook prints (:meth:`AgentAdapter.encode_reply`): context, a
    Stop decision, or ``""``. A redelivered prompt or stop of the same turn answers as
    the first did, and is not handled twice.
    """
    event = adapter.decode_event(payload)
    if event is None:
        return ""
    event = _with_transcript(adapter, event, config_dir)
    session_id = session_key(adapter, config_dir, event.session_id) if event.session_id else None
    if adapter.capabilities.requires_hook_trust:
        agents.observe_hooks(adapter.id, config_dir, definition)
    if session_id and event.kind in _ENDS_UNNAMED and not event.own_turn:
        _end_turn(
            adapter, session_id, _with_its_turn(adapter, event)
        )  # as the next, off its journal
    elif session_id and event.kind in _TURN_ENDS:
        # Before anything this end writes (`waiting`, `limited`): a `tool_done` of this turn
        # landing after it then finds it over (`orders_its_turns`). And before the redelivery
        # check: a subagent's `Stop` of the same number, landed first, answers the session's
        # own from the cache (its key is the number alone), and its end is recorded all the same.
        _end_turn(adapter, session_id, event)
    if session_id and event.kind == "prompt":
        # Before its `working`: a new turn of the session's own agent, whose subagents' hooks
        # may set the state again (`_own_turn_closed`).
        _open_turn(adapter, session_id)
    cacheable = bool(session_id and event.turn_id) and event.kind in {"prompt", "stop"}
    cached_key = f"agent-event:{session_id}:{event.kind}:{event.turn_id}:{event.stop_hook_active}"
    if event.kind == "prompt":
        # A prompt submitted while a turn runs (Codex's steer) comes under that turn's
        # id (measured on 0.162.1): another prompt, not a redelivery of the first, so
        # its text is part of what makes it the same event.
        digest = hashlib.sha256((event.prompt or "").encode()).hexdigest()[:16]
        cached_key = f"{cached_key}:{digest}"
    pending = ""
    rebinds = bool(session_id) and _rebinds_its_launch(adapter, event)
    if session_id and (cacheable or not adapter.capabilities.assigns_session_id or rebinds):
        # These are exact launch tokens supplied by AISquare, never a search for
        # the newest transcript. Metadata may precede the fleet row without a race.
        with store_session() as store:
            from aisquare.core.agent_sessions import bind_launch_session, own_process

            if not adapter.capabilities.assigns_session_id:
                bind_launch_session(store, session_id, own=own_process(adapter))
            elif rebinds:
                bind_launch_session(store, session_id, own=True)
            if cacheable:
                pending = json.dumps(
                    {
                        "pending_at": time.time(),
                        "monotonic_at": time.monotonic(),
                        "owner": uuid4().hex,
                    }
                )
                claimed = store.set_meta_once(cached_key, pending)
                if claimed and event.kind == "prompt":
                    # A prompt in a turn whose Stop was already answered (steered in as
                    # the turn ended) reopens it: that turn's next Stop is a new one,
                    # not the redelivery the cache answers. Measured on Codex 0.162.1.
                    for active in (False, True):
                        store.delete_meta(f"agent-event:{session_id}:stop:{event.turn_id}:{active}")
                cached = store.get_meta(cached_key)
                # A failed owner may have released the row between our INSERT
                # and SELECT. We still need a claim before dispatching.
                if not claimed and cached is None and not store.set_meta_once(cached_key, pending):
                    return ""
                if not claimed and cached is not None:
                    try:
                        value = json.loads(cached)
                    except ValueError:
                        value = None
                    if isinstance(value, str):
                        if value and event.kind == "stop":
                            # Answered before, maybe for a subagent's Stop of the same number
                            # (the key is the number alone): a reply that keeps the session's
                            # own agent going opens its turn as the first answer did.
                            with suppress(Exception):
                                _kept_going(store, session_id, adapter, event)
                        return value
                    if _pending_fresh(value):
                        return ""
                    if not store.compare_meta(cached_key, cached, pending):
                        return ""
    try:
        output = adapter.encode_reply(event.kind, _dispatch(adapter, event, config_dir, session_id))
    except Exception:
        if cacheable:
            with store_session() as store:
                store.delete_meta(cached_key, expected=pending)
        raise
    if cacheable:
        with store_session() as store:
            store.compare_meta(cached_key, pending, json.dumps(output))
    return output


def _pending_fresh(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    wall = value.get("pending_at")
    monotonic = value.get("monotonic_at")
    if not isinstance(wall, (int, float)) or isinstance(wall, bool):
        return False
    wall_age = time.time() - wall
    if monotonic is None:
        return 0 <= wall_age < 180
    if not isinstance(monotonic, (int, float)) or isinstance(monotonic, bool):
        return False
    age = time.monotonic() - monotonic
    # Monotonic is shared between processes on supported platforms, but may
    # pause during suspend. Wall time also bounds a claim across sleep; a
    # backwards wall adjustment alone does not steal an active owner's claim.
    return 0 <= age < 180 and wall_age < 180


def _record_where_it_writes(adapter: AgentAdapter, cwd: Path) -> None:
    """A session of an agent that sandboxes its tools starts in ``cwd``: recorded for good as
    a place it may write (``core.sandbox_roots``), whether aisquare launched it or not (a
    Codex started by hand in a folder of several repositories, #99). Never fails the hook."""
    from aisquare.core import sandbox_roots

    try:
        with store_session() as store:
            sandbox_roots.record(store, adapter.id, [cwd])
    except Exception:
        return


def _dispatch(
    adapter: AgentAdapter, event: AgentEvent, config_dir: Path, session_id: str | None
) -> str | None:
    """Run ``event`` through the shared services; the reply to encode, if any."""
    cwd = event.cwd
    # The account a session runs under, where the hook names its home (else the services
    # read it off the transcript path).
    account = str(config_dir) if adapter.capabilities.hook_names_home else None
    # The transcript a turn's token usage is read off, by the agent's own reader
    # (`AgentTranscript.usage`; #346, SCOPE #113 274 L2), which records nothing for an agent
    # whose transcript holds no token record.
    usage = event.transcript_path
    notice = (
        _usage_limit(adapter, event, session_id)
        if adapter.capabilities.limits_in_transcript
        and event.kind in {"stop", "interrupt", "session_end"}
        else None
    )
    if notice is not None:
        # In place of the Stop (or the Interrupt's `waiting`), as StopFailure is
        # Claude Code's: parked `limited`, the manager told, and — unless the
        # session is ending, with nothing left to move — the hand-over if configured.
        hooks.turn_failed(
            session_id=session_id,
            error="rate_limit",
            message=f"{adapter.label} hit its {notice.window} limit",
            notice=notice,
            hand_over=event.kind != "session_end",
            transcript_path=usage,
            cwd=cwd,
            agent=adapter.id,
        )
        if event.kind == "session_end":
            hooks.session_ended(cwd, session_id=session_id, transcript_path=usage, agent=adapter.id)
            metrics.close_turn(session_id)
        return None
    if event.kind == "session_start":
        if adapter.capabilities.sandboxes_tools and cwd:
            _record_where_it_writes(adapter, Path(cwd))
        return hooks.session_start_context(
            cwd,
            session_id=session_id,
            source=event.source,
            transcript_path=event.transcript_path,
            model=event.model,
            effort=event.effort,
            agent=adapter.id,
            native_session_id=event.session_id,
            account=account,
            config_dir=config_dir,
            at_rest=event.at_rest,
        )
    if event.kind == "prompt":
        source = adapter.id
        if event.prompt and session_id and adapter.capabilities.stop_reason_as_prompt:
            with store_session() as store:
                expected = store.get_meta(f"continuation-prompt:{session_id}")
                if expected == hashlib.sha256(event.prompt.encode()).hexdigest():
                    source = f"{adapter.id}:continuation"
                    store.set_meta(f"continuation-prompt:{session_id}", "")
        return hooks.prompt_submitted(
            event.prompt,
            cwd,
            session_id=session_id,
            transcript_path=event.transcript_path,
            model=event.model,
            effort=event.effort,
            source=source,
            agent=adapter.id,
            native_session_id=event.session_id,
            account=account,
            handed=event.handed,
        )
    if event.kind == "stop":
        _note_turn(adapter, config_dir, None)
        if session_id:
            hooks.observe_stop(session_id, adapter.id, event.session_id, usage, account)
        decision = hooks.turn_stopped(
            cwd,
            session_id=session_id,
            stop_hook_active=event.stop_hook_active,
            model=event.model,
            effort=event.effort,
            last_message=event.message,
            permission_mode=event.permission_mode,
            transcript_path=usage,
            agent=adapter.id,
        )
        _deliver_owed_nudge(_nudge_owed_after(adapter, session_id))
        if decision is None:
            return None
        if session_id and _ordered_turn(adapter, event) is not None:
            # The reply keeps the session's own agent going with no UserPromptSubmit (a note or
            # a tell that reached it while it worked, the manager's wake-up): a turn of its own
            # (Kimi Code's Stop hook block), whose subagents' hooks set the state again.
            with suppress(Exception), store_session() as store:
                _kept_going(store, session_id, adapter, event)
        if session_id and adapter.capabilities.stop_reason_as_prompt:
            with store_session() as store:
                store.set_meta(
                    f"continuation-prompt:{session_id}",
                    hashlib.sha256(decision.reason.encode()).hexdigest(),
                )
        return decision.reason
    if event.kind == "session_end":
        hooks.session_ended(
            cwd, session_id=session_id, reason=event.reason, transcript_path=usage, agent=adapter.id
        )
        if adapter.capabilities.session_end_closes_turn:
            metrics.close_turn(session_id)
    elif event.kind == "turn_failed":
        _note_turn(adapter, config_dir, event.message or "")
        limited = event.error == "rate_limit"
        hooks.turn_failed(
            session_id=session_id,
            error=event.error,
            message=event.message,
            details=event.details,
            notice=LimitNotice("session", event.lifts_at) if event.lifts_at and limited else None,
            transcript_path=usage,
            cwd=cwd,
            agent=adapter.id,
        )
    elif event.kind in {"attention", "notification"}:
        if session_id and _turn_over(adapter, session_id, event):
            return None  # its turn ended before this landed: no dialog is up for it

        def over(store: ContextStore) -> bool:
            # Asked again in the transaction that writes `attention`, as `tool_done` asks: an end
            # recorded since the look above, its `waiting` written, stands (#1040).
            return session_id is not None and _turn_over(adapter, session_id, event, store=store)

        hooks.needs_attention(
            cwd,
            session_id=session_id,
            message=event.message,
            notification_type=event.notification_type,
            transcript_path=usage,
            over=over if adapter.capabilities.orders_its_turns else None,
        )
    elif event.kind == "interrupt" and session_id:
        with store_session() as store:
            if store.get_session(session_id):
                store.touch_session(session_id, state="waiting")
        metrics.close_turn(session_id)
    elif event.kind == "tool_done" and session_id:
        owed = None
        with store_session() as store:
            session = store.get_session(session_id)
            if session:
                # The check and the write in one write transaction (`BEGIN IMMEDIATE`), as the
                # end's record is in its own: either this lands first and the end's `waiting`
                # follows it, or the end's record is here to read.
                with store.transaction():
                    if _turn_over(adapter, session_id, event, store=store):
                        pass  # its own turn is over: the end's state stands
                    elif _own_turn_closed(adapter, session_id, event, store):
                        # A subagent's result landing after the session's own turn ended: its
                        # approval answered, so a line still up clears, but to the end's
                        # `waiting`, never back to `working` (CI's Kimi Code 2.9.0 job, the
                        # subagent's PermissionResult ending 0.1 s after the session's Stop).
                        current = store.get_session(session_id)
                        if current is not None and current.state == "attention":
                            store.touch_session(session_id, state="waiting")
                    else:
                        store.touch_session(session_id, state="working")
                store.renew_leases(session_id, harness_lease())
                owed = _nudge_owed(adapter, store, session.project_id)
        _deliver_owed_nudge(owed)
    return None


#: The hooks that end a turn, whose number an agent that orders its turns records.
_TURN_ENDS = frozenset({"stop", "interrupt"})
_ENDS_UNNAMED = {"turn_failed": "failed", "interrupt": "cancelled"}
"""Those that do not say which turn of which agent they ended, and how the session's transcript
says it ended (``EndedTurn.how``): Kimi Code's ``StopFailure`` names neither, its ``Interrupt`` no
agent (:func:`_with_its_turn`). A hook that says so itself (opencode's) is not asked about."""
_sleep = time.sleep
_END_LOOKS, _END_LOOK_EVERY = 10, 0.1
"""How often, and how many seconds apart, :func:`_with_its_turn` looks for the turn's end: Kimi
Code writes its journal and starts its hook side by side. A subagent's end is never there, so its
hook takes the whole second; Kimi Code waits for neither hook (2.9.0 and 2.12.0)."""
_TURN_ENDED = "turn-ended:"
"""Store meta ``turn-ended:<session id>``: the highest turn number of the session's own agent
that has ended (``capabilities.orders_its_turns``). Kept across a resume: Kimi Code 2.9.0
replays its turn count from the session's journal and goes on from it (turns 0 and 1, then 2
and 3 after the resume), so a late result of the process before is still over after it."""


_OWN_TURN_OPEN = "own-turn-open:"
"""Store meta ``own-turn-open:<session id>``, for an agent that ``orders_its_turns``: ``1`` from
a turn of the session's own agent opening until its end is recorded (:func:`_end_turn`), then
``0``. While ``0``, a subagent's hook moves the row back to ``working`` no more
(:func:`_own_turn_closed`): a subagent runs inside a turn of the session's own agent, so one of
its hooks landing after that turn ended is late, its hook process slower than the session's
``Stop`` (they run side by side, unwaited for).

A turn opens with the human's prompt (``UserPromptSubmit``), with a ``Stop`` reply of rlx's that
keeps the agent going (:func:`_kept_going`, the reply given fresh or from the cache), or with no
hook at all: Kimi Code 2.9.0 fires ``UserPromptSubmit`` for a prompt of the human's alone, and
takes a Stop hook's block, a background task's end and a scheduled run each as a turn of its
own (``kimi_transcript``). Those last are read off the session's transcript when a subagent's
hook finds the turn closed (:data:`_OWN_TURN_ENDED_AT`). An ``Interrupt`` (it names no agent)
and a ``StopFailure``, which names nothing, close the turn the session's transcript says they
ended (:func:`_with_its_turn`), and none where it says nothing."""

_OWN_TURN_ENDED_AT = "own-turn-ended-at:"
"""Store meta ``own-turn-ended-at:<session id>``: where the session's own transcript stood when
its own turn's end was recorded (:func:`_end_turn`), the journal its ``Stop`` named and its
length then, as JSON (``transcript``, ``offset``). A turn begun in it since (the agent's
``AgentTranscript.activity_since``: a prompt of any origin, or a step of the agent's) is a turn
of the session's own agent that opened with no prompt hook (:func:`_begun_since_its_end`)."""


def _open_turn(adapter: AgentAdapter, session_id: str) -> None:
    """Record that the session's own agent began a turn (:data:`_OWN_TURN_OPEN`). Never raises:
    a record not written leaves the session as it was, its subagents' hooks free as before."""
    if not adapter.capabilities.orders_its_turns:
        return
    with suppress(Exception), store_session() as store:
        store.set_meta(_OWN_TURN_OPEN + session_id, "1")


def _kept_going(
    store: ContextStore, session_id: str, adapter: AgentAdapter, event: AgentEvent
) -> None:
    """The reply to ``event``, a ``Stop`` of the session's own agent, keeps that agent going: a
    turn of its own with no UserPromptSubmit, open as a prompt opens one
    (:data:`_OWN_TURN_OPEN`). Only after the newest end recorded (:func:`_end_turn`), so a late
    redelivery of an older ``Stop`` opens nothing; nothing for a subagent's ``Stop`` or an agent
    that does not order its turns (:func:`_ordered_turn`)."""
    number = _ordered_turn(adapter, event)
    if number is not None and _last_turn_ended(store, session_id) == number:
        store.set_meta(_OWN_TURN_OPEN + session_id, "1")


def _own_turn_closed(
    adapter: AgentAdapter, session_id: str, event: AgentEvent, store: ContextStore
) -> bool:
    """Whether ``event`` is a subagent's hook (no hook of the session's own agent) landing after
    the session's own agent ended its turn, with no turn of its begun since
    (:data:`_OWN_TURN_OPEN`): an agent that ``orders_its_turns`` alone. A turn that opened with
    no hook, found in the session's transcript (:func:`_begun_since_its_end`), is recorded open
    in ``store`` (the caller's transaction), so the session's next hooks read it there.
    ``False`` for every other agent, whose hooks it waits for and so come in order, for the
    session's own agent's hooks (:func:`_turn_over` orders those by number), and wherever the
    record cannot be read or was never written."""
    if not adapter.capabilities.orders_its_turns or event.own_turn:
        return False
    try:
        if store.get_meta(_OWN_TURN_OPEN + session_id) != "0":
            return False
        if _begun_since_its_end(adapter, store, session_id):
            store.set_meta(_OWN_TURN_OPEN + session_id, "1")
            return False
        return True
    except Exception:
        return False


def _begun_since_its_end(adapter: AgentAdapter, store: ContextStore, session_id: str) -> bool:
    """Whether the session's own agent began a turn after its last recorded end with no hook
    of its own to say so (a Stop hook's block, a background task's end, a scheduled run): the
    journal its ``Stop`` named, grown since by a turn's opening, as the agent's reader reads it
    (``AgentTranscript.activity_since``, :data:`_OWN_TURN_ENDED_AT`). Each Kimi Code agent writes
    its own journal, so a subagent's work never reads as one. ``False`` where no reader,
    journal or length was recorded, or the journal cannot be read: the end's state stands, as a
    late subagent's result must leave it (a row left ``working`` by one has no ``Stop`` to come
    and end it; a missed turn costs that turn's state, until its own ``Stop``)."""
    reader = adapter.transcript_reader
    held = store.get_meta(_OWN_TURN_ENDED_AT + session_id)
    if reader is None or not held:
        return False
    try:
        where = json.loads(held)
        transcript, offset = where["transcript"], where["offset"]
        if not isinstance(transcript, str) or not transcript or not isinstance(offset, int):
            return False
        return bool(reader.activity_since(Path(transcript), offset))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _where_it_ended(event: AgentEvent) -> str:
    """The session's transcript as its own turn's end leaves it (:data:`_OWN_TURN_ENDED_AT`):
    the journal ``event`` names and its length now, or ``""`` where it names none or it cannot
    be read."""
    if not event.transcript_path:
        return ""
    try:
        offset = Path(event.transcript_path).stat().st_size
    except OSError:
        return ""
    return json.dumps({"transcript": event.transcript_path, "offset": offset})


def _with_its_turn(adapter: AgentAdapter, event: AgentEvent) -> AgentEvent:
    """``event``, a turn's end that does not say whose turn it was (:data:`_ENDS_UNNAMED`), as the
    end of the session's own agent's turn where the session's transcript says that one ended so
    (``AgentTranscript.ended_turn``), for an agent that ``orders_its_turns``. Unrecorded, a turn
    that failed on a quota went back from ``limited`` to ``working`` when the answer to an earlier
    approval landed after it, with no hook to come that ends it (#1040). Unchanged where the
    session's own turn runs on (a subagent's end), and where nothing can be read."""
    reader = adapter.transcript_reader
    if not adapter.capabilities.orders_its_turns or reader is None or not event.transcript_path:
        return event
    with suppress(Exception):
        for look in range(_END_LOOKS):
            if look:
                _sleep(_END_LOOK_EVERY)
            ended = reader.ended_turn(Path(event.transcript_path))
            if (
                ended is not None
                and ended.how == _ENDS_UNNAMED[event.kind]
                and event.turn_id in (None, ended.turn)
            ):
                return replace(event, turn_id=ended.turn, own_turn=True)
    return event


def _ordered_turn(adapter: AgentAdapter, event: AgentEvent) -> int | None:
    """``event``'s turn as a number, for an agent whose hooks number its turns in order
    (``orders_its_turns``) and a hook that says the turn is the session's own agent's
    (``AgentEvent.own_turn``); ``None`` for every other agent, for a subagent's hook or one
    that names no agent (Kimi Code's ``Interrupt``), and for an id that is no number."""
    if not adapter.capabilities.orders_its_turns or not event.own_turn or event.turn_id is None:
        return None
    try:
        number = int(event.turn_id)
    except ValueError:
        return None
    return number if number >= 0 else None


def _last_turn_ended(store: ContextStore, session_id: str) -> int | None:
    held = store.get_meta(_TURN_ENDED + session_id)
    try:
        return int(held) if held is not None else None
    except ValueError:
        return None


def _end_turn(adapter: AgentAdapter, session_id: str, event: AgentEvent) -> None:
    """Record that ``event``'s turn of ``session_id`` is over, keeping the highest: only an end
    that says it is the session's own agent's (:func:`_ordered_turn`). A subagent's, whose
    number may pass the session's own turn, would have that turn's approvals read as over.
    A new end closes the session's own turn too (:data:`_OWN_TURN_OPEN`), and records where its
    transcript stood (:data:`_OWN_TURN_ENDED_AT`), in the same transaction. Never raises: a
    record not written costs the ordering of this one turn, never the hook."""
    number = _ordered_turn(adapter, event)
    if number is None:
        return
    with suppress(Exception):
        where = _where_it_ended(event)  # its length read before the store is locked
        with store_session() as store, store.transaction():
            held = _last_turn_ended(store, session_id)
            if held is None or number > held:
                store.set_meta(_TURN_ENDED + session_id, str(number))
                store.set_meta(_OWN_TURN_OPEN + session_id, "0")
                store.set_meta(_OWN_TURN_ENDED_AT + session_id, where)


def _turn_over(
    adapter: AgentAdapter,
    session_id: str,
    event: AgentEvent,
    *,
    store: ContextStore | None = None,
) -> bool:
    """Whether ``event``'s turn of ``session_id`` had already ended when this hook landed (an
    agent that ``orders_its_turns``, a hook of the session's own agent): its own ``Stop``, or a
    later turn's, is recorded. ``False`` for every other agent, for a subagent's hook (its turns
    are its own count), and wherever the record cannot be read."""
    number = _ordered_turn(adapter, event)
    if number is None:
        return False
    try:
        if store is not None:
            ended = _last_turn_ended(store, session_id)
        else:
            with store_session() as opened:
                ended = _last_turn_ended(opened, session_id)
    except Exception:
        return False
    return ended is not None and number <= ended


def _nudge_owed(adapter: AgentAdapter, store: ContextStore, project_id: str) -> str | None:
    """``project_id`` when a write of this agent's tools owed its manager a nudge
    (``services.fleet.NUDGE_OWED``), where the agent sandboxes them
    (``capabilities.sandboxes_tools``): tmux refuses its sandbox, and its hooks run
    outside it. Read in the store session the hook has open, so a hook with nothing owed
    opens the store no further time (review r4 of #113, finding 13). An agent whose
    tools run unsandboxed (Claude Code) sent its nudges itself. Never raises."""
    if not adapter.capabilities.sandboxes_tools:
        return None
    try:
        from aisquare.services import fleet  # lazy: the fleet imports the team service

        return project_id if store.get_meta(fleet.NUDGE_OWED + project_id) is not None else None
    except Exception:  # the hook's own work is done; a lost nudge is the whole cost
        return None


def _nudge_owed_after(adapter: AgentAdapter, session_id: str | None) -> str | None:
    """:func:`_nudge_owed` for ``session_id``'s project, in one store session of its own
    (a ``Stop``, whose own writes are ``hooks.turn_stopped``'s). Never raises."""
    if not adapter.capabilities.sandboxes_tools or session_id is None:
        return None
    try:
        with store_session() as store:
            session = store.get_session(session_id)
            return None if session is None else _nudge_owed(adapter, store, session.project_id)
    except Exception:
        return None


def _deliver_owed_nudge(project_id: str | None) -> None:
    """Send ``project_id``'s manager the nudge :func:`_nudge_owed` found owed
    (``services.fleet.deliver_owed_nudge``). After the hook's own writes, as a write's
    nudge comes after the write; it never raises."""
    if project_id is None:
        return
    try:
        from aisquare.services import fleet  # lazy: the fleet imports the team service

        fleet.deliver_owed_nudge(project_id)
    except Exception:  # the hook's own work is done; a lost nudge is the whole cost
        return


def _note_turn(adapter: AgentAdapter, config_dir: Path, failure: str | None) -> None:
    """How a turn ended (``failure``: the words it failed with; ``None``: it ended), on the slot
    whose home the hook names, for an agent whose slots keep a profile (``AgentAccounts.
    profile``: Kimi Code's). Its service's refusal of the login's plan (Kimi's "does not have
    access to Kimi Code") is noted there, so the slot reads as a login with no Kimi Code and is
    out of every automatic choice, and a turn that ends clears it (``SlotProfile.note_turn``).
    The slot is the home's, by the agent's own ``launched_account``: no store read. Nothing for
    any other agent. Never raises: a note not kept costs its display, never the hook."""
    with suppress(Exception):
        accounts = accounts_core.kind(adapter.id)
        if accounts.profile is None:
            return
        account = accounts.launched_account(
            {accounts.home_env: str(config_dir)}, accounts_core.list_accounts()
        )
        if account is not None and account.agent == adapter.id:
            accounts.profile.note_turn(account, failure, now=datetime.now(tz=UTC))


def _rebinds_its_launch(adapter: AgentAdapter, event: AgentEvent) -> bool:
    """Whether ``event``, a hook of an agent whose session AISquare names at launch
    (``assigns_session_id``: Claude Code's), binds its session to the launch again where the
    link is gone (``agent_sessions.bind_launch_session`` keeps one that is there): any hook
    but a session's start, which binds it itself (``hooks.session_start_context``), and its
    end, from the launch's own process (``agent_sessions.own_process``: Claude Code's pid the
    one the launch ran as). A link a day old whose session was not seen for a day is dropped
    (``store.expire_native_launches``), and Claude Code's next start was all that bound it
    again: an agent woken by a prompt after a day idle was refused its own ``--as`` (SL1).
    Codex's and Kimi Code's hooks bind it at every hook already. A hook from another
    process, an agent one of the launch's tools started, binds nothing."""
    if not adapter.capabilities.assigns_session_id:
        return False
    if event.kind in {"session_start", "session_end"}:
        return False
    from aisquare.core.agent_sessions import own_process

    return own_process(adapter) is True


def _with_transcript(adapter: AgentAdapter, event: AgentEvent, config_dir: Path) -> AgentEvent:
    """``event``, naming its session's transcript: the one its hook named, else the one the
    agent's reader lists for the session in ``config_dir``, the home the hook ran for
    (``AgentTranscript.conversations``, by the agent's own id for it). Kimi Code's hooks name
    none (2.9.0): its ``wire.jsonl`` is in its home under the session's id. Unchanged for an
    event with no session, and where none is listed; a home that cannot be listed lists none."""
    reader = adapter.transcript_reader
    if event.transcript_path or not event.session_id or reader is None:
        return event
    with suppress(Exception):
        for native, path in reader.conversations(config_dir):
            if native == event.session_id:
                return replace(event, transcript_path=str(path))
    return event


def _usage_limit(
    adapter: AgentAdapter, event: AgentEvent, session_id: str | None
) -> LimitNotice | None:
    """The usage limit the session's transcript records at its end, or ``None``.

    The transcript is the event's ``transcript_path``, handed to this hook by the agent,
    else the one this window's launch record holds for the session (``core.launch_seal``),
    as the agent's own hook reported it: never the board session's ``transcript_path``,
    which an agent's sandbox writes, so a transcript of its making parked the row
    ``limited`` and handed it over (review r5 of #113, finding 2). Fails open: a
    transcript that cannot be read is no limit, and the event is handled as it always was.
    """
    try:
        if adapter.accounts is None or session_id is None:
            return None
        transcript = event.transcript_path or _recorded_transcript(session_id)
        if not transcript:
            return None
        return adapter.accounts.limit_from_transcript(Path(transcript))
    except Exception:
        return None


def _recorded_transcript(session_id: str) -> str | None:
    """The transcript the launch record of this hook's window (``AISQUARE_FLEET_AGENT``)
    holds for ``session_id``; ``None`` outside the fleet, or for another session."""
    agent_id = orchestrator.env_fleet_agent()
    record = launch_seal.read(agent_id) if agent_id is not None else None
    facts = record.session if isinstance(record, launch_seal.LaunchRecord) else None
    return facts.transcript if facts is not None and facts.id == session_id else None


def failed_turn(
    agent_id: str,
    session: TeamSession,
    record: launch_seal.LaunchRecord | str | None = None,
) -> bool:
    """Record the turn ``session``'s transcript says ended on an error that fired no hook
    (``AgentAccounts.failed_turn``: Codex 0.162.1 fires no ``Stop`` for a failed turn);
    ``True`` when this call recorded it. ``session`` is the board's session of the fleet
    row ``agent_id``; ``record`` its launch record, when the caller has read it.

    The transcript read, and the agent whose reader reads it, are the row's launch
    record's (``core.launch_seal``): the session the agent's own hook reported, never
    ``session``'s ``transcript_path`` or ``agent``, which an agent's sandbox writes for any
    row — a transcript of its making ending in a usage limit parked the row ``limited``
    and detached a hand-over (review r5 of #113, finding 2). A record that holds no
    session, or another, reads nothing. A failure the transcript recorded before the
    session's last hook is an earlier turn's, read before the turn that hook's prompt
    began wrote its start: it is not this turn's to end (r5, finding 7).

    As Claude Code's ``StopFailure`` is recorded (``hooks.turn_failed``): a usage limit
    parks the session ``limited`` with the reset ``limit_from_transcript`` reads, tells the
    manager and hands a fleet agent over where ``[accounts] on_limit`` says so; any other
    error returns it to ``waiting`` with a ``turn_failed`` line. Once per turn, whoever
    reads it first — every fleet listing reads a working row's transcript
    (``services.fleet``) — under the ``agent-event:`` key of a ``turn_failed`` of that
    turn, pruned with the session's others; the limit's window is read only by the one
    that records it. Never raises: a transcript that cannot be read is no failure, and a
    record that could not be written gives the turn back to the next read.
    """
    record = launch_seal.read(agent_id) if record is None else record
    facts = record.session if isinstance(record, launch_seal.LaunchRecord) else None
    if facts is None or facts.id != session.id or not facts.transcript:
        return False
    adapter = recorded_adapter(facts.agent)
    accounts = adapter.accounts if adapter is not None else None
    if accounts is None or adapter is None or not adapter.capabilities.limits_in_transcript:
        return False
    transcript = facts.transcript
    try:
        failure = accounts.failed_turn(Path(transcript))
    except Exception:
        return False
    if failure is None or (failure.at is not None and failure.at < session.last_seen_at):
        return False
    # A turn with no id of its own is the one the prompt that stamped `last_seen_at` began.
    turn = failure.turn_id or session.last_seen_at.isoformat()
    key = f"agent-event:{session.id}:turn_failed:{turn}"
    claim = json.dumps({"pending_at": time.time(), "owner": uuid4().hex})
    try:
        with store_session() as store:
            if not store.set_meta_once(key, claim):
                return False
        limit = failure.error == "rate_limit"
        hooks.turn_failed(
            session_id=session.id,
            error=failure.error,
            message=failure.message,
            notice=accounts.limit_from_transcript(Path(transcript)) if limit else None,
        )
    except Exception:
        with suppress(Exception), store_session() as store:
            store.delete_meta(key, expected=claim)
        return False
    return True


def harness_lease() -> datetime:
    from datetime import UTC, datetime, timedelta

    from aisquare.core.orchestrator import lease_minutes

    return datetime.now(UTC) + timedelta(minutes=lease_minutes())
