# Harvis on the Mac

Harvis uses the rlx captain for all workspaces in one rlx home.
The captain can ask each project manager for an answer or send work to that manager.
AISquare Sky accepts text and voice requests. It also checks Mac screens.

## Owner setup

Install rlx with the gate extra. Install the npm dependencies in your trusted AISquare Sky checkout.
Make sure Sky can find this version of `aisquare` on PATH.

1. Replace the example path with the absolute path to the folder that contains `app/main.js`.
2. Run these commands in your own terminal.

```sh
aisquare config set sky.path "/path/to/aisquare-tester"
aisquare config set experimental.captain true
aisquare captain gate enroll
```

Only the owner can enroll the gate. Keep the enrollment details private.
Under `[captain]` in `config.toml`, set `gate_window_minutes` to an integer from 1 to 720 (default 15).
Start the captain with `aisquare captain`.
Open Sky with `aisquare sky` in another terminal.

## Keep Sky open

1. Press **H** in the fleet panel.
2. Turn the **AISquare Sky** switch on.

rlx starts Sky and opens it again each time it ends. This includes **Quit AISquare Sky** in Sky settings.
Sky stays open when you close the fleet panel. To stop Sky, turn the switch off.
The switch shows if Sky runs now. rlx keeps your choice and uses it when the fleet panel starts again.
Each time Sky ends, rlx locks the owner gate.

## Ask Harvis

In Sky settings, select **Harvis** under **Brain**. This is the default.
Turn on **Voice** for spoken replies.
Sky sends typed or spoken words to `aisquare captain say` and displays the reply.
Select **Workspace manager** to ask the local manager directly.

## Check screens

Set up a Sky model for screen checks. Use a test account on a local or staging system.
Unlock the gate yourself with `aisquare captain gate unlock <code>`.
Ask Harvis to check named screens against a design URL.
Review each proposed screen action. Select **Allow** only for actions you want.
The captain records each Sky request and its result on the home board.

The captain creates a separate folder under `sky/` in the rlx home for each check.
It passes a task like this to Sky.

```json
{
  "goal": "Check the local sign-in page",
  "screens": ["Sign in"],
  "design": "https://example.org/mockup",
  "report": "report.json"
}
```

Sky saves JSON and HTML reports next to the task file.
The captain returns the status and JSON path. It includes a finding count only for a complete check.
After 120 seconds, the captain stops waiting. Check Sky before you retry. The task can still run.

To open a task file yourself, run `aisquare sky --task task.json`.
