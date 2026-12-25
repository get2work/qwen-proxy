// The Accounts tab (accounts.js) over a fake /ui/api: one account, groups, limits, a damaged file, an older server, and
// every change the page can make.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import fs from "node:fs";
import path from "node:path";
import { ASSETS, load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createAccounts, accountState, limitText, loginText, problemText } = await load("accounts.js");
const { clockText } = await load("limits.js");

const WORK = "browser-aaaaaaaaaaaa";
const HOME = "browser-cccccccccccc";
const CODE = "code-bbbbbbbbbbbb";
const inHours = (hours) => new Date(Date.now() + hours * 3_600_000).toISOString();
const clock = (value) => clockText(value); // with the day once it is not today: these tests also run near midnight
const browser = (id, label, more) => ({ id, label, default: id === "default", enabled: true, running: true, signed_in: true, group: null, limits: [], ...more });
const code = (id, label, more) => ({ id, label, default: id === "default", enabled: true, logged_in: true, verified: true, linked_browser: null, weekly_left_pct: null, group: null, limits: [], ...more });

const one = () => ({ configured: false, error: null, rotation: { on: false, captcha: "never", events: [] }, browser: [browser("default", "default")], code: [], groups: [], moves: [] });
const three = () => ({
  configured: true, error: null, rotation: { on: true, captcha: "wait", order: "list", return: false, events: ["chat_limit", "model_limit"] },
  browser: [browser("default", "default"), browser(WORK, "work", { group: "office" }), browser(HOME, "home", { group: "office" })],
  code: [code(CODE, "work code", { group: "office", linked_browser: WORK, weekly_left_pct: 62 })],
  groups: [{ name: "office", browser: [WORK, HOME], code: [CODE], projects: ["rt_sp"], other_projects: false },
    { name: "private", browser: ["default"], code: [], projects: [], other_projects: true }],
  moves: [],
});

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

/** The page over `body`; `answer(method, path, sent)` may refuse a write. Returns the panel and the writes it made. */
async function page(t, body, { answer = () => null, requests = [], projects = {}, log = null } = {}) {
  const writes = [];
  const server = { body };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = decodeURIComponent(url.replace("/ui/api", ""));
    if (path === "/session") return Response.json({ token: "t" });
    if (path.startsWith("/requests")) {
      await log;
      return Response.json({ requests });
    }
    if (path === "/projects") return Response.json(projects);
    if (options.method === "GET" && server.gates?.length) {
      const [gate, then] = [server.gates.shift(), structuredClone(server.body)]; // read now, answered when the gate opens
      await gate.promise;
      return Response.json(then);
    }
    if (options.method === "GET") return server.body instanceof Response ? server.body.clone() : Response.json(server.body);
    const sent = JSON.parse(options.body);
    writes.push([options.method, path, sent]);
    return await answer(options.method, path, sent) ?? Response.json(server.body);
  });
  document.hidden = false;
  globalThis.window = el("div");
  globalThis.location = { hash: "#accounts" };
  const panel = el("section");
  document.body.append(panel);
  const opened = [];
  const accounts = createAccounts(panel, { openSettings: (key) => opened.push(key) });
  t.after(() => {
    accounts.hide();
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.body.replaceChildren();
  });
  accounts.show();
  await settle();
  return { panel, writes, server, opened, accounts, button: (name) => named(panel, name), dialog: () => document.body.querySelector("dialog") };
}

const named = (root, name) => root.querySelectorAll("button").find((node) => (node.getAttribute("aria-label") ?? node.textContent) === name);
const refused = (message) => Response.json({ error: { message, type: "invalid_request_error", code: "x" } }, { status: 409 });

const gate = () => Promise.withResolvers();
const flip = (panel, label) => {
  const box = panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === label);
  box.checked = !box.checked;
  box.dispatchEvent(new Event("change"));
};
const isOn = (panel, label) => panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === label).checked;
const names = (panel) => panel.querySelectorAll(".order-name").map((node) => node.textContent).slice(0, 2);

test("a read that began before a change is not drawn over it", async (t) => {
  for (const [act, seen, after] of [
    [(p) => flip(p.panel, "Use home"), (p) => isOn(p.panel, "Use home"), false],
    [(p) => p.button("Move home up").click(), (p) => names(p.panel).join(), "home,work"],
  ]) {
    const body = three();
    const p = await page(t, body, { answer: (method, path, sent) => {
      if (method === "PATCH") body.browser[2].enabled = sent.enabled;
      else Object.assign(body.groups[0], sent);
      return Response.json(body);
    } });
    const slow = gate();
    p.server.gates = [slow];
    p.button("Refresh").click();
    await settle();
    act(p);
    await settle();
    assert.equal(seen(p), after);
    slow.resolve();
    await settle();
    assert.equal(seen(p), after, "the old state is back");
    p.accounts.hide();
    p.panel.remove();
  }
});

test("of two reads the one that began later counts, whichever answers first", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const flush = async () => { for (let i = 0; i < 12; i++) await new Promise((resolve) => setImmediate(resolve)); };
  const body = three();
  const opened = page(t, body);
  await flush();
  t.mock.timers.tick(5);
  const { panel, server } = await opened;
  await flush();
  const slow = gate();
  server.gates = [slow];
  t.mock.timers.tick(1000);
  named(panel, "Refresh").click();
  await flush();
  body.browser[2].enabled = false;
  t.mock.timers.tick(14_000); // the poll, while that read still runs
  await flush();
  assert.equal(isOn(panel, "Use home"), false);
  slow.resolve();
  await flush();
  assert.equal(isOn(panel, "Use home"), false, "the older read is drawn over the newer one");
});

test("two changes answered out of order end with what the server has", async (t) => {
  const body = three();
  const answers = [];
  const { panel, dialog, button } = await page(t, body, { answer: async (method, path, sent) => {
    if (sent.label) body.browser[1].label = sent.label;
    else body.browser[2].enabled = sent.enabled;
    const then = structuredClone(body);
    answers.push(gate());
    await answers.at(-1).promise;
    return Response.json(then);
  } });
  flip(panel, "Use home");
  await settle();
  button("Rename work").click();
  dialog().querySelector("input").value = "job";
  named(dialog(), "Rename").click();
  await settle();
  answers[1].resolve();
  await settle();
  assert.ok(button("Rename job"));
  assert.equal(button("Move home up").disabled, true, "the first change is still under way");
  answers[0].resolve();
  await settle();
  assert.ok(button("Rename job"), "the older answer is drawn over the newer one");
  assert.equal(isOn(panel, "Use home"), false);
  assert.equal(button("Move home up").disabled, false);
});

test("the page does not wait for the request log, which only names the projects of the moves", async (t) => {
  const body = three();
  body.moves = [{ time: new Date().toISOString(), request_id: "slow-log", model: "qwen4-max", from: WORK, to: HOME, reason: "chat_limit" }];
  const log = gate();
  const p = await page(t, body, { requests: [{ id: "slow-log", project: "rt_sp" }], log: log.promise });
  assert.match(p.panel.querySelector(".move-list")?.textContent ?? "", /qwen4-max moved from work/);
  log.resolve();
  await settle();
  assert.match(p.panel.querySelector(".move-list").textContent, /rt_sp moved from work/);
});

test("Refresh takes a refusal away, a poll does not", async (t) => {
  const { panel, button, accounts } = await page(t, three(), { answer: () => refused("accounts.json is locked") });
  flip(panel, "Use home");
  await settle();
  assert.match(panel.querySelector(".inline-error").textContent, /locked/);
  accounts.hide();
  accounts.show();
  await settle();
  assert.ok(panel.querySelector(".inline-error"), "it would be gone before it is read");
  button("Refresh").click();
  await settle();
  assert.equal(panel.querySelector(".inline-error"), null);
});

test("during and after a refused save the focus stays in the dialog, on the message or the field", async (t) => {
  const { button, dialog } = await page(t, three(), { answer: () => refused("accounts.json is locked") });
  for (const [open, save, prepare] of [["Rename home", "Rename", () => { dialog().querySelector("input").value = "flat"; }], ["Delete group office", "Delete group", null], ["Edit group office", "Save", null]]) {
    button(open).click();
    await settle();
    prepare?.();
    const press = named(dialog(), save);
    press.focus();
    press.click();
    assert.equal(document.activeElement, dialog(), `${save}: every control is off, so the dialog itself holds the focus`);
    await settle();
    const at = document.activeElement;
    assert.ok(at.localName === "input" || /locked/.test(at.textContent) && at.getAttribute("role") === "alert", `${save}: ${at.localName}`);
    assert.ok(dialog().contains(at));
    dialog().close();
    await settle();
  }
});

test("while a card saves, the card holds the focus, and the control gets it back", async (t) => {
  const slow = gate();
  const body = three();
  const { panel, button } = await page(t, body, { answer: async () => {
    await slow.promise;
    return Response.json(body);
  } });
  const box = panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === "Use home");
  box.focus();
  flip(panel, "Use home");
  assert.equal(document.activeElement.getAttribute("aria-label"), "Account home");
  assert.ok(panel.contains(document.activeElement));
  slow.resolve();
  await settle();
  assert.equal(document.activeElement.getAttribute("aria-label"), "Use home");
  assert.equal(button("Move home up").disabled, false);
});

test("the countdowns' timer stops when the page is left and goes on when it is back", async (t) => {
  const running = new Set();
  const start = globalThis.setInterval;
  t.mock.method(globalThis, "setInterval", (...args) => {
    const id = start(...args);
    running.add(id);
    return id;
  });
  const stop = globalThis.clearInterval;
  t.mock.method(globalThis, "clearInterval", (id) => {
    running.delete(id);
    stop(id);
  });
  const body = three();
  body.browser[1].limits = [{ kind: "chat", until: inHours(1) }];
  const { panel, accounts } = await page(t, body);
  assert.equal(running.size, 1);
  accounts.hide();
  assert.equal(running.size, 0);
  assert.ok(panel.querySelector(".account-limits"), "what it shows stays");
  accounts.show();
  assert.equal(running.size, 1);
});

test("an entry that is no account, group or move is left out", async (t) => {
  const body = three();
  body.browser.push("default", 3, null, { id: null, label: null });
  body.code.push(true);
  body.groups.push("office", { name: null });
  body.moves = ["x", null];
  body.browser[1].limits = ["chat"];
  const { panel } = await page(t, body);
  assert.deepEqual(panel.querySelectorAll("h4").map((node) => node.textContent), ["default", "work", "home", "work code", "office", "private"]);
  assert.match(panel.textContent, /None since qwen-proxy started/);
  assert.doesNotMatch(panel.textContent, /Not updated|null/);
});

test("the styles of this page do not reach the other pages' controls", () => {
  const css = fs.readFileSync(path.join(ASSETS, "app.css"), "utf8");
  const selectors = [...css.matchAll(/^([^@{}\n][^{}]*)\{/gm)].flatMap((rule) => rule[1].split(",").map((one) => one.trim()));
  assert.ok(selectors.includes(".icon-btn:hover"), "the sheet is read");
  for (const shared of [".icon-btn:disabled", ".field > .check", ".field > .check input", ".badge", ".btn"]) {
    const found = selectors.filter((one) => one === shared).length;
    assert.equal(found, [".badge", ".btn"].includes(shared) ? 1 : 0, shared);
  }
});

test("the state that stops an account comes first, and a single model leaves it partly usable", () => {
  const until = inHours(1);
  const chat = { kind: "chat", until };
  const cases = [
    [{}, "ready", "ok"],
    [{ enabled: false, running: false }, "off", "outline"],
    [{ running: false, signed_in: null }, "Chrome not running", "outline"],
    [{ signed_in: false, limits: [chat] }, "needs sign-in", "warn"],
    [{ limits: [chat] }, `limited until ${clock(until)}`, "bad"],
    [{ limits: [chat, { kind: "block", until: null }] }, "limited", "bad"],
    [{ limits: [{ kind: "captcha", until: null }] }, "captcha waiting", "warn"],
    [{ limits: [{ kind: "model", model: "qwen4-max", until }] }, "partly limited", "warn"],
    [{ running: null, signed_in: null }, "not checked yet", "outline"],
    [{ signed_in: null, login_problem: "x", limits: [chat] }, "sign-in not confirmed", "warn"],
    [{ signed_in: false, login_problem: "x" }, "needs sign-in", "warn"],
    [{ login_problem: "x" }, "ready", "ok"], // the default account's chats go on
  ];
  for (const [more, words, kind] of cases) assert.deepEqual(accountState(browser(WORK, "work", more)), [words, kind]);
  assert.deepEqual(accountState(code(CODE, "c", { logged_in: false })), ["needs sign-in", "warn"]);
  assert.deepEqual(accountState(code("default", "default", { logged_in: false, limits: [{ kind: "reserve", until: null }] })), ["not logged in", "outline"]);
});

test("a sign-in that Qwen did not confirm says why, and is not blamed when the check failed", async (t) => {
  const body = three();
  body.browser[0].login_problem = "Qwen says that the sign-in is no longer valid";
  Object.assign(body.browser[1], { signed_in: null, login_problem: "Qwen did not say who is signed in (HTTP 502)" });
  Object.assign(body.browser[2], { signed_in: false, login_problem: "nobody is signed in to chat.qwen.ai" });
  const { panel } = await page(t, body);
  const card = (name) => panel.querySelectorAll("article").find((node) => node.getAttribute("aria-label") === `Account ${name}`).textContent;
  assert.match(card("default"), /ready.*Qwen says that the sign-in is no longer valid\. Its chats go on/);
  assert.match(card("work"), /sign-in not confirmed.*\(HTTP 502\)\. Its sign-in may be fine/);
  assert.doesNotMatch(card("work"), /accounts login/);
  assert.match(card("home"), /needs sign-in.*Nobody is signed in to chat\.qwen\.ai\.Sign in from a terminal:/);
  assert.equal(problemText({ ...body.browser[1], enabled: false }), null);
});

test("one sentence says whose login a Qwen Code account has, for every combination", () => {
  const cases = [
    [{ linked_browser: "default", verified: true }, "Same Qwen login as default"],
    [{ linked_browser: "default", verified: false }, "Added as the same Qwen login as default, which Qwen has not confirmed yet"],
    [{ linked_browser: "default", verified: null }, "Added as the same Qwen login as default"],
    [{ linked_browser: "default", verified: false, logged_in: false }, "Added as the same Qwen login as default"],
    [{ verified: true }, "Not linked to a browser account"],
    [{ verified: false }, "Not linked to a browser account; Qwen has not confirmed yet whose login it is"],
    [{ verified: false, logged_in: false }, "Not linked to a browser account"],
  ];
  for (const [more, words] of cases) assert.equal(loginText(code(CODE, "c", more)), words);
});

test("a limit says when it is over in local time, or that nobody knows", () => {
  const now = new Date(2026, 5, 1, 12, 0).getTime();
  const until = new Date(2026, 5, 1, 15, 10).toISOString();
  assert.equal(limitText({ kind: "model", model: "qwen4-max", until }, now), "qwen4-max limit reached, back at 15:10 (3h 10m)");
  assert.equal(limitText({ kind: "chat", until }, now + 4 * 3_600_000), "Chat limit reached, over about now");
  assert.equal(limitText({ kind: "chat", until: null }), "Chat limit reached, back time unknown");
  assert.match(limitText({ kind: "brand_new", until: null }), /brand_new/);
});

test("with one account: how to add a second, the terms, and nothing about groups", async (t) => {
  const { panel } = await page(t, one());
  const text = panel.textContent;
  assert.match(text, /One account is all you need/);
  assert.match(text, /may be against Qwen's terms, and Qwen could restrict or close any of them, the default one included/);
  assert.match(text, /qwen-proxy accounts add browser work/);
  assert.doesNotMatch(text, /New group|Recent moves|Moving at a limit|always on/);
  const name = panel.querySelector("input");
  name.value = "my second";
  name.dispatchEvent(new Event("input"));
  assert.match(panel.textContent, /accounts add browser "my second"/);
  name.value = "x; del *";
  name.dispatchEvent(new Event("input"));
  assert.doesNotMatch(panel.textContent, /del \*/);
});

test("who never used Qwen Code is not asked to sign in to it", async (t) => {
  const body = { ...one(), code: [code("default", "default", { logged_in: false, linked_browser: "default" })] };
  assert.doesNotMatch((await page(t, body)).panel.textContent, /Qwen Code accounts|code login|needs sign-in/);
  assert.match((await page(t, { ...three(), code: body.code })).panel.textContent, /not logged in.*Only needed to use Qwen Code through qwen-proxy:qwen-proxy code login/);
});

test("groups, order, projects, the linked login and Qwen's own weekly figure are shown", async (t) => {
  const { panel, opened } = await page(t, three());
  const text = panel.textContent;
  assert.match(text, /goes to the next account of its group at: chat limit, model limit\. On a captcha a turn waits up to 3 minutes for you, then moves/);
  assert.match(text, /Same Qwen login as work/);
  assert.match(text, /62% left, as Qwen reports it/);
  assert.deepEqual(panel.querySelectorAll(".order-name").map((node) => node.textContent), ["work", "home", "work code", "default"]);
  assert.match(text, /every project in no other group/);
  assert.equal(named(panel, "Rename default"), undefined, "the default login is not in accounts.json");
  assert.match(panel.querySelector(".server").textContent, /Your first login, always on/);
  assert.match(text, /get past limits may break Qwen's terms/);
  named(panel, "Change it or switch it off in Settings").click();
  assert.deepEqual(opened, ["QWEN_PROXY_ROTATE"]);
});

test("moving is on by default, and says that nothing moves while no group has a second account that is on", async (t) => {
  const off = three();
  off.browser[2].enabled = false;
  const single = { ...three(), groups: [{ name: "office", browser: [WORK], code: [CODE], projects: [], other_projects: true }] };
  for (const body of [off, single, { ...three(), groups: [] }]) {
    const { panel, accounts } = await page(t, body);
    const line = panel.querySelector(".rotation-line").textContent;
    assert.match(line, /No group has a second account that is on, so no turn moves/);
    assert.doesNotMatch(line, /goes to the next account|terms/);
    accounts.hide();
    panel.remove();
  }
  const no = { ...three(), rotation: { on: false, captcha: "never", events: ["chat_limit"] } };
  const { panel } = await page(t, no);
  assert.match(panel.querySelector(".rotation-line").textContent, /off.*A turn that meets a limit fails there.*Change it in Settings/);
});

test("sign-in and removal give the exact command", async (t) => {
  const body = three();
  body.browser[0].signed_in = false;
  body.browser[1].signed_in = false;
  body.code.push(code("default", "default", { logged_in: false }));
  const { panel, dialog } = await page(t, body);
  const commands = panel.querySelectorAll("code").map((node) => node.textContent);
  assert.deepEqual(commands, ["qwen-proxy warmup", `qwen-proxy accounts login ${WORK}`, "qwen-proxy code login"]);
  named(panel, "Remove work code").click();
  assert.deepEqual(dialog().querySelectorAll("code").map((node) => node.textContent),
    [`qwen-proxy accounts remove ${CODE}`, `qwen-proxy accounts remove ${CODE} --delete-credentials`]);
});

test("the order changes with buttons and the rest of the group is sent as it was", async (t) => {
  const { panel, writes, server } = await page(t, three(), { answer() {
    server.body = three();
    server.body.groups[0].browser = [HOME, WORK];
  } });
  assert.equal(named(panel, "Move work up").disabled, true);
  named(panel, "Move home up").click();
  await settle();
  assert.deepEqual(writes, [["PUT", "/accounts/groups/office", { browser: [HOME, WORK], code: [CODE], projects: ["rt_sp"], other_projects: false }]]);
  assert.match(panel.querySelector(".toolbar-gap").textContent, /home is now number 1 of 2 in office/);
  assert.equal(document.activeElement.getAttribute("aria-label"), "Move home down", "the focus stays on the moved account");
});

test("a group changed somewhere else is not overwritten", async (t) => {
  const { panel, writes, server } = await page(t, three());
  server.body = three();
  server.body.groups[0].projects = ["rt_sp", "added-in-a-terminal"];
  named(panel, "Move home up").click();
  await settle();
  assert.deepEqual(writes, []);
  assert.match(panel.querySelector(".inline-error").textContent, /changed somewhere else/);
});

test("a new group: chosen accounts, projects and the rest; an existing name is refused, not replaced", async (t) => {
  const body = three();
  body.browser.push(browser("browser-dddddddddddd", "spare"));
  const { panel, writes, dialog } = await page(t, body, { projects: { entries: [{ name: "site" }], known: [{ name: "rt_sp" }] } });
  named(panel, "New group").click();
  await settle();
  const boxes = Object.fromEntries(dialog().querySelectorAll("label").filter((node) => node.classList.contains("check"))
    .map((node) => [node.textContent, node.querySelector("input")]));
  assert.equal(boxes["workin group office"].disabled, true, "an account is in one group at most");
  assert.equal(named(dialog(), "Add rt_sp"), undefined, "a project of another group is not offered");
  boxes.spare.checked = true;
  named(dialog(), "Add site").click();
  const name = dialog().querySelector("input");
  name.value = "OFFICE";
  named(dialog(), "Create group").click();
  await settle();
  assert.deepEqual(writes, []);
  assert.match(dialog().textContent, /there is already a group OFFICE/);
  name.value = "extra";
  named(dialog(), "Create group").click();
  await settle();
  assert.deepEqual(writes, [["PUT", "/accounts/groups/extra", { browser: ["browser-dddddddddddd"], code: [], projects: ["site"], other_projects: false }]]);
  assert.equal(dialog(), null);
});

test("an account whose Qwen Code twin is in another group cannot be split from it", async (t) => {
  const body = three();
  body.groups[0].browser = [HOME];
  const { panel, dialog } = await page(t, body);
  named(panel, "Edit group private").click();
  const label = dialog().querySelectorAll("label").find((node) => node.textContent.startsWith("work"));
  assert.equal(label.querySelector("input").disabled, true);
});

test("editing keeps the order and puts new accounts last", async (t) => {
  const body = three();
  body.groups[0].browser = [HOME];
  body.browser[1].group = null;
  body.code = [];
  body.groups[0].code = [];
  const { panel, writes, dialog } = await page(t, body);
  named(panel, "Edit group office").click();
  dialog().querySelectorAll("label").find((node) => node.textContent === "work").querySelector("input").checked = true;
  dialog().querySelector("textarea").value = "rt_sp\n notes \n\nrt_sp";
  named(dialog(), "Save").click();
  await settle();
  assert.deepEqual(writes, [["PUT", "/accounts/groups/office", { browser: [HOME, WORK], code: [], projects: ["rt_sp", "notes"], other_projects: false }]]);
});

test("a refusal and a notice are shown as the server wrote them, as text", async (t) => {
  let say = refused("project <b>x</b> is already in group home");
  const { panel, dialog } = await page(t, three(), { answer: () => say });
  named(panel, "Edit group office").click();
  named(dialog(), "Save").click();
  await settle();
  assert.match(dialog().textContent, /project <b>x<\/b> is already in group home/);
  assert.equal(dialog().querySelector("b"), null);
  say = Response.json({ ...three(), notice: "4 recorded chats stay there." });
  named(dialog(), "Save").click();
  await settle();
  const notice = panel.querySelector(".callout");
  assert.equal(notice.hidden, false);
  assert.equal(notice.textContent, "4 recorded chats stay there.");
});

test("rename, off and delete", async (t) => {
  let say = null;
  const { panel, writes, dialog } = await page(t, three(), { answer: () => say });
  named(panel, "Rename home").click();
  dialog().querySelector("input").value = "bad@name";
  named(dialog(), "Rename").click();
  assert.equal(writes.length, 0);
  dialog().querySelector("input").value = "WORK";
  named(dialog(), "Rename").click();
  assert.match(dialog().textContent, /Another account already has this name/);
  assert.equal(writes.length, 0);
  dialog().querySelector("input").value = "flat";
  const renamed = three();
  renamed.browser[2].label = "flat";
  say = Response.json(renamed);
  named(dialog(), "Rename").click();
  await settle();
  assert.equal(panel.querySelector(".toolbar-gap").textContent, "Renamed home to flat.");
  say = null;
  named(panel, "Delete group office").click();
  assert.match(dialog().textContent, /Its projects then use group private/);
  named(dialog(), "Delete group").click();
  await settle();
  assert.equal(panel.querySelector(".toolbar-gap").textContent, "Deleted group office.");
  say = refused("accounts.json is busy");
  const on = panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === "Use home");
  on.checked = false;
  on.dispatchEvent(new Event("change"));
  await settle();
  assert.deepEqual(writes, [["PATCH", `/accounts/${HOME}`, { label: "flat" }], ["DELETE", "/accounts/groups/office", {}], ["PATCH", `/accounts/${HOME}`, { enabled: false }]]);
  assert.match(panel.querySelector(".inline-error").textContent, /accounts\.json is busy/);
  assert.equal(panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === "Use home").checked, true);
});

test("recent moves name the project of the request, else the model, and an account that is gone is a removed one", async (t) => {
  const body = three();
  const time = new Date().toISOString();
  body.moves = [{ time, request_id: "r1", route: "web", model: "qwen4-max", from: WORK, to: HOME, reason: "chat_limit", note: null },
    { time, request_id: "r9", route: "web", model: "qwen3-max", from: "browser-000000000000", to: WORK, reason: "something_new", note: "created" }];
  const { panel } = await page(t, body, { requests: [{ id: "r1", project: "rt_sp" }] });
  const rows = panel.querySelectorAll(".move-list li").map((node) => node.textContent);
  assert.equal(rows[0], `${clock(time)}rt_sp moved from work to home: chat limit`);
  assert.equal(rows[1], `${clock(time)}qwen3-max moved from a removed account to work: something newThe project was created there with the same instructions.`);
});

test("an account removed while the page is open is a removed one from the next read on", async (t) => {
  const body = three();
  body.moves = [{ time: new Date().toISOString(), request_id: null, model: "qwen4-max", from: WORK, to: HOME, reason: "chat_limit" }];
  const { panel, server } = await page(t, body);
  assert.match(panel.querySelector(".move-list").textContent, /from work to home/);
  server.body = { ...structuredClone(body), browser: body.browser.slice(0, 2) };
  named(panel, "Refresh").click();
  await settle();
  assert.match(panel.querySelector(".move-list").textContent, /from work to a removed account/);
});

test("a damaged accounts.json shows the server's sentence and nothing to change", async (t) => {
  const { panel } = await page(t, { ...one(), configured: true, error: "accounts.json: invalid <JSON>" });
  assert.match(panel.querySelector(".state-error").textContent, /accounts\.json: invalid <JSON>/);
  assert.doesNotMatch(panel.textContent, /New group|One account is all you need/);
  assert.equal(named(panel, "Add account").hidden, true);
});

test("a caller that may not see the added accounts is told so, not that the file is damaged", async (t) => {
  const { panel } = await page(t, { ...one(), error: "added accounts and groups are only shown to this computer" });
  assert.equal(panel.querySelector(".state-error"), null);
  assert.match(panel.textContent, /Added accounts and groups are only shown to this computer/);
  assert.doesNotMatch(panel.textContent, /accounts\.json|One account is all you need|New group/);
});

test("an account no request has used yet offers its sign-in command", async (t) => {
  const body = three();
  Object.assign(body.browser[1], { running: null, signed_in: null });
  const { panel, dialog } = await page(t, body);
  named(panel, "Sign in to work").click();
  assert.equal(dialog().querySelector("code").textContent, `qwen-proxy accounts login ${WORK}`);
  assert.equal(named(panel, "Sign in to home"), undefined);
});

test("an older server without the route, and one with fields missing", async (t) => {
  const old = await page(t, Response.json({ detail: "Not Found" }, { status: 404 }));
  assert.match(old.panel.textContent, /Accounts are not available yet/);
  const bare = await page(t, { browser: [{ id: WORK }], groups: [{ name: "g" }] });
  assert.match(bare.panel.textContent, /Group g|g/);
  assert.doesNotMatch(bare.panel.textContent, /undefined|null|NaN/);
});

test("a poll with nothing new leaves the page as it is", async (t) => {
  const { panel } = await page(t, three());
  const first = panel.querySelector(".server");
  named(panel, "Refresh").click();
  await settle();
  assert.equal(panel.querySelector(".server"), first);
});
