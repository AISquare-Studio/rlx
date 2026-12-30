# What you call your agents

rlx calls its agents by their role: captain, Bossman, manager, coder, tester and reviewer. You can
pick other names for them. App settings ▸ Display ▸ *Names* lists each theme with its names, and your pick
applies at once. Ctrl+Z takes it back.

| Theme | Captain | Bossman | Manager | Coder | Tester | Reviewer |
|---|---|---|---|---|---|---|
| Plain, the default | Captain | Bossman | Manager | Coder | Tester | Reviewer |
| Corporate | CEO | Senior Manager | Manager | Engineer | QA | Auditor |
| Family | Grandma | Mom | Big Sis | Kid | Baby | Auntie |
| Rides | Plane | Bus | Car | Bike | Crash Dummy | Traffic Cop |
| Video game | Final Boss | Boss | Mini-Boss | Player | Button Masher | Judge |
| School | Principal | Vice Principal | Teacher | Student | Class Clown | Examiner |
| Space | Galaxy | Sun | Planet | Moon | Meteor | Telescope |
| Sizes | XXL | XL | L | M | S | XS |

## Your own names

*Your own*, the last in the list, asks for a name for each role. One you leave empty keeps its plain
name. A name has up to 20 letters, digits, spaces and the marks `-` `'` `.` `&`, and begins with a
letter or a digit. No two roles can have the same one, and none can be another role's own word, such
as `validator` or a role you added yourself. *Change…*, on the row under *Names*, opens the form
again.

## Which agent is which

An agent that rlx labelled itself has your name with its number. In Family `coder-1` is *Kid 1* and
`tester-2` is *Baby 2*, and *Kid 1* is always `coder-1`, also when it is the only one. The first
manager is *Big Sis*. An agent with a label of its own, such as `coder-cart`, keeps it.
Where a long name does not fit, it is cut and its number stays: *Button Ma… 1*.

The app says that name wherever it names the agent: on its row, in its header, on the board, under
*Needs you* and in the line that says it has stopped. The question before a stop, a pause, a restart
or another change says the label.

Commands take the label, whatever the names are. Give one the name, and its answer says the label:

```
$ rlx fleet tell "Kid 1" "run the tests again"
no live agent 'Kid 1' in shop: that is coder-1
```

If some agent's own label is what you call another one, only that agent has the name, in the app
and in what the agents are told. If you call
managers *Api* and one manager is named `api`, the other one's row says *manager*.

## What changes, and what does not

- **The app says the name** in rows, tabs, titles and buttons, such as *Add Big Sis*. In a sentence
  about a role, not one agent, it keeps the plain word. Icons do not change.
- **An agent may answer to its name** when you speak with it, `coder-1` to *Kid 1*. It is told so in
  one line as it starts. One that is already running is told with your next message, or with the next thing it is
  sent, and is not woken for it. A manager, Bossman and the captain are told the other names too,
  and that the names are for you alone: to other agents they say the role or the label.
- **The captain knows who you mean.** "Stop Big Sis" stops the manager, as "Stop the manager" does,
  and "Stop Kid 1" stops `coder-1`.
- **Nothing else changes.** How an agent works, and what it writes in files, commits, notes and
  reports, stays the same. What commands print, and what is written on the board, in tasks and in
  logs, says the role or the label.
- **The plain name stays** in warnings, in the questions before a stop, a pause, a restart or a
  delete, in Doctor, in errors, and on your phone (Remote).
- **Only you pick the names.** rlx refuses the setting to an agent, and a reset that an agent runs
  keeps them.

## From a shell

```sh
rlx config set ui.names family
rlx config set ui.names own
rlx config set ui.own_names.coder Bix
rlx config unset ui.names             # back to the plain names
```

The themes are `plain`, `corporate`, `family`, `rides`, `game`, `school`, `space`, `sizes` and `own`.
A value rlx does not know is read as `plain`.
