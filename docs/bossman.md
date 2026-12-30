# Bossman

A project with [two or more managers](several-managers.md) has a *Bossman* tab, first on its page,
where a project with one manager has *Manager*. Bossman is one agent who talks to all of the
managers for you. Say what you want there. It passes it to the right manager or managers, asks
them for you, and answers you in one short message.

It is no gate. You can still talk to any manager yourself, the managers write to each other as
before, and all of it goes on while Bossman is stopped, at a usage limit or gone. It writes no
code, and has no agents and no tasks of its own.

## When it runs

- It starts when you first open its tab. Nothing is spent on it before.
- Stop it like any agent. Opening its tab does not start it again then; *Start Bossman* does.
- When one manager is left, the *Manager* tab is back and rlx stops Bossman. Its conversation is
  kept, and goes on when you open the tab with several managers again.
- It restarts, pauses, moves to another account at a limit, and comes back with rlx as a manager
  does. Its row in *⚙ Settings ▸ App settings* is there while a project has several managers.

## Whose word it is

A manager always reads who speaks:

| Bossman sends | The manager reads |
| --- | --- |
| your words | `Your person, through bossman: "…"` |
| words from a text you pasted | `Pasted by your person, through bossman: "…"` |
| a question or a remark of its own | `bossman asks, not your person: …` |

Your words are looked up in what you wrote to Bossman, and passed on with the whole sentence they
are in, so that a "don't" is never lost. Words you did not write are refused, and so is a message
that rlx cannot tell from what another agent told Bossman. For this Bossman uses
`rlx fleet tell <manager> --quote "<your words>"`, which no other agent can.

It stops, restarts or adds a manager only in a turn that a message of yours started.

## What wakes it

Your message, and a post addressed to it (`rlx note "…" --to bossman`). A manager's routine news
does not, nor does a post to all managers. What a manager asks Bossman is not in *Needs you* as
well, unless Bossman is not running to hear it.

## Going back to an older rlx

rlx 0.10.6 and older do not know Bossman. One that runs stays in the list as an agent called
`bossman` and still answers you. A restart of it is refused as an "unknown role", and it is left
running. Its conversation goes on when you update again.
