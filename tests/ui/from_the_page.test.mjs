// Things that needed a terminal or another tab before: the routing switches, default and folder of a project, when to use
// Qwen Code, the log as text, and what to do when qwen-proxy does not answer or is behind.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createProjects } = await load("projects.js");
const { createCode } = await load("code.js");
const { createLogs } = await load("logs.js");
const { createUpdate } = await load("update.js");
const { createStatus } = await load("status.js");
const { offlineHelp } = await load("offline.js");

const settle = () => new Promise((resolve) => setTimeout(resolve, 15));
const button = (root, name) => root.querySelectorAll("button").find((node) => (node.getAttribute("aria-label") ?? node.textContent) === name);

/** `routes`: "METHOD /path" -> answer or function of the body. What was sent is in the list it returns. */
function serve(t, routes, hostname = "127.0.0.1") {
  const sent = [];
  globalThis.location = { hash: "#status", hostname };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = url.replace("/ui/api", "").split("?")[0];
    const body = options.method === "GET" ? null : JSON.parse(options.body);
    if (body) sent.push([options.method, path, body]);
    if (path === "/session") return Response.json({ token: "t" });
    const route = routes[`${options.method} ${path}`];
    const answer = typeof route === "function" ? await route(body) : route;
    return answer instanceof Response ? answer : Response.json(answer ?? {});
  });
  t.after(() => {
    document.body.replaceChildren();
    delete globalThis.location;
  });
  return sent;
}

// ---- projects ----

function projectServer(more = {}) {
  const state = { default: { name: "rt_sp", id: null }, allowed: ["rt_sp", "notes"], map: { "/code/rt_sp": "rt_sp" }, from_prompt: false, header: false, known: [], models: [], last: null, ...more };
  const body = () => ({ ...state, entries: state.allowed.map((name) => ({ name, default: state.default?.name === name, allowed: true, models: [],
    directories: Object.keys(state.map).filter((dir) => state.map[dir] === name) })) });
  const routes = {
    "GET /projects": body,
    "POST /projects": ({ name, directory, make_default }) => {
      if (make_default) state.default = { name, id: null };
      if (directory) state.map = { ...state.map, [directory]: name };
      return body();
    },
    "POST /settings": ({ key, value }) => {
      state[key === "QWEN_PROJECT_HEADER" ? "header" : "from_prompt"] = value === "true";
      return { ok: true, applied: true, restart: false, note: null };
    },
  };
  return { state, routes };
}

async function projects(t, own = projectServer()) {
  const sent = serve(t, own.routes);
  const panel = el("section");
  document.body.append(panel);
  createProjects(panel).show();
  await settle();
  const flip = async (id) => {
    const box = panel.querySelector(`#${id}`);
    box.checked = !box.checked;
    box.dispatchEvent(new Event("change"));
    await settle();
    return panel.querySelector(`#${id}`);
  };
  return { panel, sent, flip, ...own };
}

test("both routing switches are on the page, save at once and keep the focus", async (t) => {
  const { panel, sent, flip } = await projects(t);
  assert.match(panel.textContent, /Both switches are off, so every chat goes to the default project/);
  assert.match(panel.textContent, /1 folder below waits for this switch/);
  const header = await flip("route-header");
  assert.deepEqual(sent.at(-1), ["POST", "/settings", { key: "QWEN_PROJECT_HEADER", value: "true" }]);
  assert.equal(header.checked, true);
  assert.equal(document.activeElement, header);
  await flip("route-from_prompt");
  assert.deepEqual(sent.at(-1), ["POST", "/settings", { key: "QWEN_PROJECT_FROM_PROMPT", value: "true" }]);
  assert.doesNotMatch(panel.textContent, /Both switches are off|waits for this switch/);
  await flip("route-header");
  assert.deepEqual(sent.at(-1)[2], { key: "QWEN_PROJECT_HEADER", value: "false" });
});

test("a switch that another source decides, or that is refused, goes back and says why", async (t) => {
  const own = projectServer();
  own.routes["POST /settings"] = () => ({ ok: true, applied: false, restart: false, note: "note: QWEN_PROJECT_HEADER is also set in the environment, which wins" });
  const { panel, flip } = await projects(t, own);
  assert.equal((await flip("route-header")).checked, false);
  assert.match(panel.textContent, /Saved, but not in use: QWEN_PROJECT_HEADER is also set in the environment/);
  own.routes["POST /settings"] = () => Response.json({ error: { message: "the file is locked" } }, { status: 400 });
  assert.equal((await flip("route-header")).checked, false);
  assert.match(panel.textContent, /Not saved: the file is locked/);
});

test("Make default is one click, and is not offered for the one that is", async (t) => {
  const { panel, sent } = await projects(t);
  assert.equal(button(panel, "Make rt_sp the default project"), undefined);
  const make = button(panel, "Make notes the default project");
  make.click();
  make.click();
  await settle();
  assert.deepEqual(sent.filter(([, path]) => path === "/projects"), [["POST", "/projects", { name: "notes", make_default: true }]]);
  assert.match(panel.textContent, /notes is the default now/);
  assert.equal(button(panel, "Make notes the default project"), undefined);
  assert.equal(document.activeElement, button(panel, "Add a folder to notes"));
});

test("one change at a time, also when the page was read again in between", async (t) => {
  const own = projectServer();
  const save = own.routes["POST /projects"];
  let release;
  const held = new Promise((resolve) => {
    release = resolve;
  });
  own.routes["POST /projects"] = async (body) => {
    await held;
    return save(body);
  };
  const { panel, sent } = await projects(t, own);
  button(panel, "Make notes the default project").click();
  button(panel, "Refresh").click();
  await settle();
  button(panel, "Make notes the default project").click();
  release();
  await settle();
  assert.equal(sent.length, 1);
  assert.match(panel.textContent, /notes is the default now/);
});

test("Folder adds one, says when it moves from another project, and switches the folders on", async (t) => {
  const { panel, sent, state } = await projects(t);
  button(panel, "Add a folder to notes").click();
  const dialog = document.querySelector("dialog");
  const folder = dialog.querySelector(".input");
  button(dialog, "Add folder").click();
  assert.match(dialog.textContent, /Enter the folder's path/);
  folder.value = "/Code/RT_SP/";
  folder.dispatchEvent(new Event("input"));
  assert.match(dialog.textContent, /This folder goes to rt_sp now; adding it here moves it/);
  folder.value = "/code/notes";
  folder.dispatchEvent(new Event("input"));
  assert.doesNotMatch(dialog.textContent, /moves it/);
  button(dialog, "Add folder").click();
  await settle();
  assert.deepEqual(sent.slice(-2), [["POST", "/projects", { name: "notes", directory: "/code/notes" }],
    ["POST", "/settings", { key: "QWEN_PROJECT_FROM_PROMPT", value: "true" }]]);
  assert.equal(document.querySelector("dialog"), null);
  assert.equal(state.from_prompt, true);
  assert.match(panel.textContent, /Chats of agents in \/code\/notes go to notes\./);
});

test("without that tick the folder waits, and the page says so", async (t) => {
  const { panel, sent } = await projects(t);
  button(panel, "Add a folder to notes").click();
  const dialog = document.querySelector("dialog");
  dialog.querySelector(".input").value = "/code/notes";
  dialog.querySelector("input[type=checkbox]").checked = false;
  button(dialog, "Add folder").click();
  await settle();
  assert.equal(sent.some(([, path]) => path === "/settings"), false);
  assert.match(panel.textContent, /It counts once "By the agent's folder" is on/);
});

// ---- Qwen Code ----

async function codeCard(t, settingsAnswer, more = {}) {
  const state = { mode: "off", logged_in: false, login: { state: "idle" }, ...more };
  const sent = serve(t, {
    "GET /code": () => state,
    "POST /settings": (body) => {
      const answer = settingsAnswer?.(body) ?? { ok: true, applied: true, note: null };
      if (!(answer instanceof Response) && answer.applied) state.mode = body.value;
      return answer;
    },
  });
  const code = createCode({ openSettings() {} });
  document.body.append(code.section);
  code.refresh();
  await settle();
  t.after(() => {
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.hidden = false;
  });
  const mode = code.section.querySelector("#code-mode");
  const pick = (value) => {
    mode.value = value;
    mode.dispatchEvent(new Event("change"));
  };
  return { code, state, sent, mode, pick, save: button(code.section, "Save"), note: () => code.section.querySelector(".setting-msg").textContent };
}

test("when to use Qwen Code is chosen in its card, and saved only by Save", async (t) => {
  const { code, sent, mode, pick, save, note } = await codeCard(t);
  assert.equal(mode.value, "off");
  assert.equal(save.disabled, true);
  assert.doesNotMatch(code.section.textContent, /in a terminal/);
  pick("prefer");
  assert.deepEqual(sent, []);
  assert.match(code.section.querySelector("#code-mode-hint").textContent, /until the weekly Agent limit is down to the reserve/);
  code.refresh(); // a poll must not undo a choice that is not saved
  await settle();
  assert.equal(mode.value, "prefer");
  save.click();
  await settle();
  assert.deepEqual(sent, [["POST", "/settings", { key: "QWEN_CODE_MODE", value: "prefer" }]]);
  assert.match(note(), /^Saved\. It applies from the next turn on\. Log in to Qwen Code too/);
  assert.equal(save.disabled, true);
});

test("the card follows a change made elsewhere, and goes back when another source decides", async (t) => {
  const { code, state, mode, pick, save, note } = await codeCard(t, () => ({ ok: true, applied: false, note: "QWEN_CODE_MODE comes from env, which wins over config.env" }), { logged_in: true });
  state.mode = "fallback";
  code.refresh();
  await settle();
  assert.equal(mode.value, "fallback");
  pick("prefer");
  save.click();
  await settle();
  assert.equal(mode.value, "fallback");
  assert.match(note(), /Saved, but not in use: QWEN_CODE_MODE comes from env/);
});

test("a refused mode stays chosen and is called not saved", async (t) => {
  const { mode, pick, save, note } = await codeCard(t, () => Response.json({ error: { message: "QWEN_CODE_MODE: no" } }, { status: 400 }));
  pick("prefer");
  save.click();
  await settle();
  assert.equal(note(), "Not saved: no");
  assert.equal(mode.value, "prefer");
  assert.equal(save.disabled, false);
});

// ---- logs ----

const line = (seq, level, message) => ({ seq, t: "2026-12-01T10:00:00Z", level, logger: "qwen_proxy.server", message });

async function logs(t, lines) {
  serve(t, { "GET /logs": { lines, next: 9, dropped: 0 } });
  const panel = el("section");
  document.body.append(panel);
  const page = createLogs(panel);
  await page.show();
  await settle();
  t.after(() => page.hide());
  return { panel, status: panel.querySelector(".log-status") };
}

test("Copy and Download give exactly the lines shown, both the same text", async (t) => {
  const { panel, status } = await logs(t, [line(1, "DEBUG", "hidden below the level"), line(2, "INFO", "login Bearer [redacted] <b>"), line(3, "ERROR", "first\nsecond"), line(4, "INFO", "other")]);
  const filter = panel.querySelector("input");
  filter.value = "r"; // "other" and the two before it; the marks around a hit are not in the text
  let copied = null;
  Object.defineProperty(globalThis.navigator, "clipboard", { value: { writeText: async (text) => { copied = text; } }, configurable: true });
  t.after(() => delete globalThis.navigator.clipboard);
  button(panel, "Info and up").click();
  button(panel, "Copy").click();
  await settle();
  const time = panel.querySelector(".log-time").textContent;
  const expected = `${time} INFO server login Bearer [redacted] <b>\n${time} ERROR server first\nsecond\n${time} INFO server other\n`;
  assert.equal(copied, expected);
  assert.match(status.textContent, /Copied 3 lines\./);

  let blob = null;
  t.mock.method(URL, "createObjectURL", (value) => {
    blob = value;
    return "blob:log";
  });
  t.mock.method(URL, "revokeObjectURL", () => {});
  t.mock.timers.enable({ apis: ["setTimeout"] });
  button(panel, "Download").click();
  t.mock.timers.tick(60000);
  t.mock.timers.reset();
  assert.equal(await blob.text(), expected);
  assert.match(status.textContent, /Saved 3 lines as qwen-proxy-log-\d{4}-\d\d-\d\d-\d\d-\d\d\.txt\./);
});

test("without the clipboard of a secure page it copies the older way, and says when that fails too", async (t) => {
  const { panel, status } = await logs(t, [line(1, "INFO", "one")]);
  let field = null;
  document.execCommand = () => {
    field = document.querySelector("textarea").value;
    return true;
  };
  t.after(() => delete document.execCommand);
  button(panel, "Copy").click();
  await settle();
  assert.match(field, /INFO server one\n$/);
  assert.equal(document.querySelector("textarea"), null);
  assert.match(status.textContent, /Copied 1 line\./);
  document.execCommand = () => false;
  button(panel, "Copy").click();
  await settle();
  assert.match(status.textContent, /Could not copy\. Use Download\./);
});

test("with no line shown there is nothing to copy or save", async (t) => {
  const { panel } = await logs(t, []);
  assert.deepEqual(["Copy", "Download"].map((name) => button(panel, name).disabled), [true, true]);
});

// ---- not responding, and the update ----

test("not responding: the icon first, on another device WireGuard before it, the command folded away", (t) => {
  const texts = {};
  for (const hostname of ["127.0.0.1", "localhost", "[::1]", "10.77.0.5"]) {
    globalThis.location = { hash: "", hostname };
    const help = offlineHelp();
    texts[hostname] = help.textContent;
    const fold = help.querySelector("details");
    assert.match(fold.textContent, /terminal/);
    fold.remove();
    assert.doesNotMatch(help.textContent, /terminal/);
    assert.match(help.textContent, /Qwen Proxy icon.*choose Start/);
    assert.match(help.textContent, /Show Window/);
  }
  t.after(() => delete globalThis.location);
  for (const here of ["127.0.0.1", "localhost", "[::1]"]) assert.doesNotMatch(texts[here], /WireGuard/);
  assert.match(texts["10.77.0.5"], /^Is WireGuard on, on this device\?/);
});

const update = (more) => ({ enabled: true, installed: { version: "1", short: "aaa", commit: "aaa", kind: "git" }, latest: { short: "bbb", message: "news" }, behind: 3, command: "python -m pip install X", ...more });

test("an update is done in the app; the pip command is folded away, and there are no steps without one", async (t) => {
  let answer = update();
  serve(t, { "GET /update": () => answer, "POST /update/check": () => answer }, "10.77.0.5");
  const slot = el("div");
  const { section } = createUpdate(slot);
  document.body.append(slot, section);
  t.after(() => {
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.hidden = false;
  });
  await settle();
  const how = section.querySelector(".update-how");
  assert.equal(how.hidden, false);
  assert.match(how.textContent, /Check for Updates.*Install Update…/);
  assert.match(how.textContent, /not from here/);
  assert.equal(how.querySelector("details").querySelector(".update-command").textContent, "python -m pip install X");
  answer = update({ behind: 0 });
  button(section, "Check now").click();
  await settle();
  assert.equal(how.hidden, true);
});

test("the Overview's update check points to those steps in place of the command", () => {
  const panel = el("section");
  const status = createStatus(panel, { refresh() {}, openSettings() {} });
  status.update({ health: {}, server: {}, doctor: [{ id: "update", label: "Update", state: "warn", detail: "3 behind", fix: "python -m pip install X" },
    { id: "tools", label: "Tools", state: "warn", detail: "", fix: "do that" }] });
  assert.deepEqual(panel.querySelectorAll(".check-fix").map((node) => node.textContent),
    ["Fix: see Update below to check and install with the Qwen Proxy app, or for steps without it.", "Fix: do that"]);
});
