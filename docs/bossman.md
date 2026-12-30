# Bossman

A project with [two or more managers](several-managers.md) has a *Bossman* tab, first on its page,
where a project with one manager has *Manager*. Bossman is one agent who talks to all of the
managers for you. Say what you want there. It passes it to the right manager or managers, asks
them for you, and answers you in one short message.

It is no gate. You can still talk to any manager yourself, the managers write to each other as
before, and all of it goes on while Bossman is stopped, at a usage limit or gone. It writes no
code, and has no agents and no tasks of its own.

## When it runs

- It starts when you first open its tab: click it, or come to it with the arrow keys and press
  Enter. The arrow keys alone only show the tab. Nothing is spent on Bossman before.
- Stop it like any agent. Opening its tab does not start it again then; *Start Bossman* does.
- When one manager is left, the *Manager* tab is back and rlx stops Bossman, once it is idle and
  nothing is asked or half typed there. Its conversation is kept, and goes on when you open the
  tab with several managers again.
- When it has ended, its tab says how, and opening the tab again brings it back with its
  conversation.
- It restarts, pauses, moves to another account at a limit, and comes back with rlx as a manager
  does. Its row in *⚙ Settings ▸ App settings* is there while a project has several managers.

## Whose word it is

A manager always reads who speaks:

| Bossman sends | The manager reads |
| --- | --- |
| your words | `Your person, through bossman: "…"` |
| words from a text you pasted | `Pasted by your person, through bossman: "…"` |
| a question or a remark of its own | `bossman asks, not your person: …` |

Bossman picks the words with `rlx fleet tell <manager> --quote "<your words>"`, which no other
agent can use. rlx looks them up in what you wrote to Bossman, and passes on more than was picked,
so that a "don't" is never lost:

- A message of up to 1,000 characters goes on whole.
- Of a longer one, the whole paragraph goes on. A list always has the line above it, and
  *Only when the tests are green:* always has what comes under it.
- Words out of a text you pasted go on with what you typed just before and after it.
- A `…` stands where something was left out.

A message of more than one line looks like this to the manager:

```text
Your person, through bossman:
> Please do NOT do any of these before Tuesday:
> - merge the branch
> - delete the old one
```

Words you did not write are refused. So is a message that rlx cannot read, as one with a picture
in it, or cannot tell from what another agent told Bossman. The refusal says so, and Bossman asks
you to write it again as plain text.

It stops, restarts or adds a manager only in a turn that a message of yours started. A manager
that it tells to [wrap up](several-managers.md), to carry on, or that a part of its work goes to a
new manager, reads your message with that, if it is a short one that rlx can read. A manager that
could not be told is not wrapping up.

No other agent can write to a manager as if it passed on your words, in a message or on the board.

## What wakes it

Your message, and a post addressed to it (`rlx note "…" --to bossman`). A manager's routine news
does not, nor does a post to all managers. What a manager asks Bossman is not in *Needs you* as
well, unless Bossman is not running to hear it.

## Going back to an older rlx

rlx 0.10.6 and older do not know Bossman. One that runs stays in the list as an agent called
`bossman` and still answers you. A restart of it is refused as an "unknown role", and it is left
running. Its conversation goes on when you update again.
