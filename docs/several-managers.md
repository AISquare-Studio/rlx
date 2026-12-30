# Several managers in one project

A project starts with one manager. You can add more, each with its own part of the work. All of them
are equal: none is above another, and you talk to each one directly. A project with one manager
looks and works as it always has.

## What each one has

- **Its own agents.** The coders, testers and reviewers it starts are its own, and the sidebar lists
  them under it.
- **Its own board.** Its tasks and news are there, and wake it alone. Open it with the *Board* tab
  of the manager's view, or `b` on its row.
- **One board they share.** The project's own board has the tasks and notes that concern more than
  one manager. Click the project's name to open it.

## Talking to all of them

You can talk to each manager yourself: click its row. Or open the *Bossman* tab on the project's
page and say there what you want. [Bossman](bossman.md) passes it to the right manager, asks them
for you, and brings their answers back in one message.

## Adding one

Pick *Add a manager…* in the project's menu or, once there are two, *Add manager* on the project's
board. Say what it works on, and give it a name. It starts empty, or split off from a manager that
is running, with a brief that you or that manager writes. From a shell:

```sh
rlx fleet spawn manager --label docs --work "the user guide"
rlx fleet spawn manager --label docs --work "the user guide" --split-from manager
```

Adding a manager is your decision: a manager does it only when you ask it to.

## Stopping one

*Stop* on a manager with agents running or tasks open asks which of the two you want:

- **Wrap up** lets it finish. It takes on nothing new, finishes its tasks and lets its agents finish.
  Then rlx stops its agents, closes its board and quits it. Its line says what it waits for
  meanwhile, and *Carry on* takes it back. If it waits for your answer, that is under *needs you*.
- **Stop now** stops it and its agents at once.

A manager never stops by itself. From a shell:

```sh
rlx fleet wrap-up docs            # and `--cancel` to take it back
rlx fleet stop docs --now
```

## The line in the sidebar

A line joins each manager to its agents. App settings ▸ Display ▸ *Managers' line* has three, each
shown as it looks, and your pick applies at once:

| Pick | `ui.manager_line` | What it is |
|---|---|---|
| Thin, the default | `thin` | A thin, faint line |
| Bracket | `bracket` | The same, its ends turned to the manager and to its last agent |
| Own colour | `colour` | A wider bar, in each manager's own colour |

```sh
rlx config set ui.manager_line bracket
rlx config unset ui.manager_line      # back to the default
```

A value rlx does not know draws the thin line. A project with one manager has no line, whatever the
setting says.

## Going back to an older rlx

rlx 0.10.6 and older know one manager a project. Those that run stay in the list, still answer you,
and the agents they start there are theirs when you update again. Two things are different until
then:

- **Do not restart a manager there.** It is stopped, and its start is refused, as the project
  "already has a manager".
- *Quit rlx and stop agents…* brings back one manager of each project, not the others.

Nothing is lost: every manager, its board, its tasks and its agents are kept. When you update again,
the managers that did not come back start by themselves. One you restarted is under *needs you*,
with *Start again*.
