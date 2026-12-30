# What's new

After an update, the first time rlx opens it shows the few things worth knowing about the release:
a small dialog, closed with Escape or *Got it*, that never comes back by itself. A release without
notes opens nothing.

## For you

- **When it opens.** Once for each release, as rlx starts, in one window even when two open
  together. Never on a fresh install, and never after going back to an older release. If you skipped
  releases, you get the newest notes and one line with the titles of the ones in between. Coming
  from a release before 0.10.3, which kept no record of itself, you are taken for a fresh install
  and get none; *See it again*, below, has them.
- **When it waits.** While another dialog or a card is open, while an agent waits for your answer,
  while you type, and for a few seconds after any key. If a minute passes with no good moment, it
  leaves you alone and tries at the next start. It does not open in a window it does not fit whole
  (under 70 columns, or too low), such as rlx over SSH on a phone.
- **The small scenes.** Beside the highlights a tiny rlx acts one of them out. `↑` and `↓`, or a
  click, choose another. A scene plays once, in a few seconds, and rests on its last picture. With
  power saver on, or `TEXTUAL_ANIMATIONS=none` in the environment, nothing moves and the last
  picture shows at once.
- **What is blue** says where the thing is, and opens it.
- ***Restart agents…*** shows while an agent runs that was started before the update. It is the one
  under `Q`, and asks first.
- **See it again:** ⚙ Settings ▸ *What's new*, or *What's new* in the command palette (`F1`).
- **Turn it off:** App settings ▸ User preferences ▸ *Show what's new*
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
scene = "all-come-back"

[[highlight]]
name = "Your week"
text = "What got done in a week or a month, and a picture of it to keep."
place = "your-week"
scene = "bars-grow"
```

- **`title`**: what the release is about, at most 40 characters. Someone who skips this release reads
  only its title, later, so it must say something by itself.
- **One to five highlights**, the ones you would tell a friend about first. The CHANGELOG has the rest.
  - **`name`**: a few words, at most 34 characters.
  - **`text`**: a sentence or two in a person's words, at most two lines of 72 characters, less
    where a `key` or `place` stands beside it.
  - **`key`** or **`place`**, or neither: what opens it. `key` is one the app has, as its footer
    writes it (`Q`, `t`, `F1`). `place` is a link of Settings (`your-week`, `accounts`, `doctor`…) or
    a tab of App settings (`agent-settings`, `preferences`, `display`).
  - **`scene`**, or none: what acts it out. See below.

### Scenes

Name one of the ready scenes: `all-come-back`, `one-comes-back`, `work-carries-on`,
`message-waits`, `bars-grow`. All of them are in `src/aisquare/assets/whats_new/scenes/`, a file
each. A highlight without one leaves the place beside it empty.

Or draw your own, under its highlight in the notes, or as a new file in that folder to use it again
(there each table is `[[frame]]`). The quickest way is to copy a ready one and change its words:

```toml
[[highlight.frame]]
seconds = 1
rows = '''
 shop          [muted]2[/] │ ❯ [muted]ship it[/]
 ✦ manager     ▶ │ ● ────── ───
 λ coder-cart  ◦ │
'''

[[highlight.frame]]
seconds = 1
rows = '''
 shop          [muted]2[/] │ ❯ [muted]ship it[/]
 ✦ manager     ▶ │ ● ────── ───
 λ coder-cart  ▶ │ [good]on it[/]
'''
```

- **A frame** is up to 7 rows of 32 characters, and the seconds it stays. The last one stays for
  good, so it must say it all by itself.
- **Colours.** rlx's own marks take theirs: roles (`✦ λ ✓ ◉`), states (`▶ ◦ ✗`), lines and blocks.
  Colour other words with `[good]words[/]`: `text`, `muted`, `line`, `accent`, `good`, `bad`, or a
  role's name. They follow the person's theme, and a role's mark the icons they chose.
- **Keep it calm.** At most 24 frames and 10 seconds, 0.15 seconds or more a frame, and nothing that
  comes and goes in under half a second.
- **Characters only**, one cell each: no emoji and no images. It has to look right in every terminal,
  in tmux and over SSH.

### Look at it, and check it

```sh
python -m aisquare.cli.ui.whats_new src/aisquare/assets/whats_new/0.10.7.toml
pytest tests/test_whats_new.py
```

The first shows the dialog as the app would, scenes too, or says what is wrong. The test fails for a
file whose version is no release in the CHANGELOG nor the next one, that is too long, that names a
key, a place or a scene there is none of, or whose scene is too big, too long or blinks, and says
which.

### Leave one out

**Leave the file out** when a release has nothing a person needs to hear, such as one of fixes alone:
nothing opens, and that is a normal release. Keep the files of earlier releases, since someone who
skipped them reads their titles. Notes for a release still to come may be merged early: rlx shows none
newer than itself.
