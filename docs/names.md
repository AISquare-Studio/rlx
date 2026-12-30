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
name. A name has up to 20 letters, digits, spaces and the marks `-` `'` `.` `&`. No two roles can have
the same one, and none can be another role's own word, such as `validator` or a role you added
yourself. *Change…*, on the row under *Names*, opens the form again.

An agent that is called just what you call a role keeps that name for itself. If you call managers
*Api* and one manager is named `api`, the other one's row says *manager*.

## What changes, and what does not

- **The app says the name** in rows, tabs, titles and buttons, such as *Add Big Sis*. In a sentence
  it keeps the plain word. An agent with a name of its own, such as `coder-cart`, keeps it. Icons do
  not change.
- **An agent may answer to its name** when you speak with it. It is told so in one line as it
  starts. One that is already running is told with your next message, or with the next thing it is
  sent, and is not woken for it. A manager, Bossman and the captain are told the other names too,
  and that the names are for you alone: to other agents they say the role.
- **The captain knows who you mean.** "Stop Big Sis" stops the manager, as "Stop the manager" does.
- **Nothing else changes.** How an agent works, and what it writes in files, commits, notes and
  reports, stays the same. Commands and what they print, the board, tasks and logs say the role.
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
