# What's new

After an update, the first time rlx opens it shows the few things worth knowing about the release:
a small dialog, closed with Escape or *Got it*, that never comes back by itself. A release without
notes opens nothing.

## For you

- **When it opens.** Once for each release, as rlx starts, in one window even when two open
  together. Never on a fresh install, and never after going back to an older release. If you skipped
  releases, you get the newest notes and one line with the titles of the ones in between.
- **When it waits.** While another dialog or a card is open, while an agent waits for your answer,
  while you type, and for a few seconds after any key. If a minute passes with no good moment, it
  leaves you alone and tries at the next start. It does not open in a window it does not fit whole
  (under 70 columns, or too low), such as rlx over SSH on a phone.
- **What is blue** says where the thing is, and opens it.
- ***Restart agents…*** shows while an agent runs that was started before the update. It is the one
  under `Q`, and asks first.
- **See it again:** ⚙ Settings ▸ *What's new*, or *What's new* in the command palette (`F1`).
- **Turn it off:** App settings ▸ Display ▸ *Show what's new after an update*
  (`[ui] show_whats_new`). Settings still shows it when you ask.

It is part of rlx: nothing is fetched and nothing is sent.

## Writing a release's notes

One file, `src/aisquare/assets/whats_new/<version>.toml`, named by the release that ships it:

```toml
title = "Everyone comes back"

[[highlight]]
name = "Quit, and your agents come back"
text = "Quit with your agents. Open rlx again and each is back where it was."
key = "Q"

[[highlight]]
name = "Your week"
text = "What got done in a week or a month, and a picture of it to keep."
place = "your-week"
```

- **`title`**: what the release is about, at most 40 characters. Someone who skips this release reads
  only its title, later, so it must say something by itself.
- **One to five highlights**, the ones you would tell a friend about first. The CHANGELOG has the rest.
  - **`name`**: a few words, on one line with its `key` or `place`.
  - **`text`**: a sentence or two in a person's words, at most two lines of 72 characters.
  - **`key`** or **`place`**, or neither: what opens it. `key` is one the app has, as its footer
    writes it (`Q`, `t`, `F1`). `place` is a link of Settings (`your-week`, `accounts`, `doctor`…) or
    a tab of App settings (`agent-settings`, `preferences`, `display`).

Look at it, and check it:

```sh
python -m aisquare.cli.ui.whats_new src/aisquare/assets/whats_new/0.10.7.toml
pytest tests/test_whats_new.py
```

The first shows the dialog as the app would, or says what is wrong. The test fails for a file whose
version is no release in the CHANGELOG nor the next one, that is too long, or that names a key or a
place the app does not have, and says which.

**Leave the file out** when a release has nothing a person needs to hear, such as one of fixes alone:
nothing opens, and that is a normal release. Keep the files of earlier releases, since someone who
skipped them reads their titles. Notes for a release still to come may be merged early: rlx shows none
newer than itself.
