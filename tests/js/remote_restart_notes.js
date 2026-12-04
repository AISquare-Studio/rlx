/* The phone page fed what a real Remote answered a restart (PL7): the notes the machine's
 * restart returned, drawn once, beside the agent it started. Test-only; not packaged.
 *
 * It boots the page in remote_page_boot.js's fake browser. Like that harness it asserts
 * nothing: it prints ONE JSON report, and tests/test_remote_restart_notes.py asserts on it.
 *
 * usage: ASQ_RESTART_ANSWER=<api/agent/restart's body> node tests/js/remote_restart_notes.js
 */
"use strict";

const { bootPage, signedIn, settle, buttonNamed, click, textsOf, descendants } = require("./remote_page_boot.js");

const ANSWER = JSON.parse(process.env.ASQ_RESTART_ANSWER);
const PID = ANSWER.project;
const LABEL = ANSWER.started.label;

/* The fleet with `id` under the label: the row restarted, the one it started, a later one. */
function fleet(id) {
  return {
    project: { id: PID, root: "/tmp/x" },
    name: "x",
    agents: [{ agent: { id, label: LABEL, role: "coder" }, state: "waiting", detail: null, exit_command: "/exit" }],
  };
}

/* Each notes box under `root`, as its lines. */
function noted(root) {
  return descendants(root).filter((node) => node.className === "event noted").map((box) => textsOf(box.childNodes));
}

/* The Fleet tab, in order: each agent's row and each notes box. */
function fleetTab(page) {
  return descendants(page.main())
    .filter((node) => (node.tagName === "BUTTON" && node.className === "row") || node.className === "event noted")
    .map((node) => (node.className === "row" ? "row " + node.rowKey : "notes: " + textsOf(node.childNodes).join(" | ")));
}

async function agentView(restart) {
  const page = bootPage("#/p/" + PID + "/a/" + LABEL + "/live", signedIn({
    "POST api/agent/restart": restart,
    "GET api/fleet": () => ({ status: 200, json: fleet(ANSWER.replaced.id) }),
  }));
  await settle();
  page.acceptSockets();
  page.live().frame("remote", { allow_write: true, auto_off_at: null, version: "test" });
  page.live().frame("fleet", fleet(ANSWER.replaced.id));
  page.live().frame("pane", { rows: [], width: 80, height: 0 }, { agent: LABEL, project: PID });
  await settle();
  return page;
}

async function restart(page) {
  click(buttonNamed(page.main(), "Actions…"));
  click(buttonNamed(page.run("UI.sheet"), "Restart…"));
  click(buttonNamed(page.run("UI.sheet"), "Restart"));
  await settle();
}

/* Restarted from its agent view: the toast; nothing beside the row the fleet still names, then
 * the notes once it names the row the restart started; under that row on the Fleet tab; and
 * nothing once a later row holds the label. */
async function fromTheAgentView() {
  const page = await agentView(() => ({ status: 200, json: ANSWER }));
  const before = noted(page.main());
  await restart(page);
  const answered = { toast: page.toast(), toasts: page.toasts(), noted: noted(page.main()) };
  page.live().frame("fleet", fleet(ANSWER.started.id));
  await settle();
  const started = noted(page.main());
  click(buttonNamed(page.main(), "‹ Fleet"));
  await settle();
  const tab = fleetTab(page);
  page.live().frame("fleet", fleet("agt_later"));
  await settle();
  return { before, answered, started, tab, later: fleetTab(page) };
}

/* The restart's request lost on the way back: its answer comes in the ledger's action frame
 * once a socket is open again, and its notes are drawn as the direct answer's are. */
async function fromTheLedger() {
  const page = await agentView(() => "network");
  await restart(page);
  page.acceptSockets();
  page.live().frame("pane", { rows: [], width: 80, height: 0 }, { agent: LABEL, project: PID });
  await settle();
  const id = page.sent("api/agent/restart")[0].request_id;
  page.live().frame("action", {
    actions: [{ request_id: id, endpoint: "agent/restart", status: 200, body: ANSWER, at: "2026-12-03T10:00:00+00:00" }],
  });
  page.live().frame("fleet", fleet(ANSWER.started.id));
  await settle();
  return { toast: page.toast(), noted: noted(page.main()) };
}

async function main() {
  const report = { agentView: await fromTheAgentView(), ledger: await fromTheLedger() };
  process.stdout.write(JSON.stringify(report) + "\n");
}

main().catch((error) => {
  process.stderr.write(String(error && error.stack ? error.stack : error) + "\n");
  process.exitCode = 1;
});
