// The Settings tab's sub-tabs (settings.js): where each setting is, the search over all of them, what is changed and what is
// not saved yet. The addresses go through app.js in settings_address.test.mjs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createSettings } = await load("settings.js");

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const setting = (key, more) => ({ key, label: key, help: "help", kind: "str", input: "text", value: "", default: "", source: "default", pending: null, ...more });
// The groups of GET /ui/api/settings in the server's order (test_dashboard_settings_meta.py checks their names).
const GROUPS = ["Login", "Qwen Code", "Local assistance", "Captchas", "Pacing", "Accounts", "Chats", "Models", "Refusals", "Projects", "Browser",
  "Server", "MCP", "Updates and usage"];
const keyOf = (name, n = 1) => `QWEN_${name.toUpperCase().replaceAll(" ", "_")}_${n}`;
const groups = () => GROUPS.map((name) => ({ name, description: `About ${name}.`, settings: [setting(keyOf(name)), setting(keyOf(name, 2))] }));

async function open(t, body = { groups: groups() }) {
  const posts = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (options.method === "POST" && url.endsWith("/settings")) {
      posts.push(JSON.parse(options.body));
      return Response.json({ ok: true, applied: true, restart: false });
    }
    return Response.json(url.endsWith("/settings") ? body : { token: "t" });
  });
  globalThis.location = { hash: "#settings" };
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  const panel = el("section");
  document.body.append(panel);
  t.after(() => {
    document.body.replaceChildren();
    delete globalThis.location;
    delete globalThis.history;
  });
  const page = createSettings(panel);
  page.show();
  await settle();
  const tabs = () => panel.querySelectorAll("[role=tab]");
  const tab = (name) => tabs().find((node) => node.textContent.startsWith(name));
  const row = (key) => panel.querySelectorAll(".setting").find((node) => node.dataset.key === key);
  const shown = () => panel.querySelectorAll(".setting").filter((node) => {
    for (let at = node; at !== panel; at = at.parentNode) if (at.hidden) return false;
    return true;
  }).map((node) => node.dataset.key);
  const input = (node, value) => {
    node.value = value;
    node.dispatchEvent(new Event("input"));
  };
  const search = (text) => input(panel.querySelector(".input-search"), text);
  const only = panel.querySelector(".settings-tools input[type=checkbox]");
  const changedOnly = (checked) => {
    only.checked = checked;
    only.dispatchEvent(new Event("change"));
  };
  const field = (key) => row(key).querySelector(".input");
  const again = async () => {
    page.show();
    await settle();
  };
  return { panel, page, posts, tabs, tab, row, shown, input, search, changedOnly, field, again, note: panel.querySelector(".settings-unsaved") };
}

test("every setting of the API is reachable through one sub-tab, those of an unknown group too", async (t) => {
  const body = { groups: [...groups(), { name: "Telepathy", settings: [setting("QWEN_TELEPATHY")] }] };
  const { tabs, shown } = await open(t, body);
  assert.deepEqual(tabs().map((node) => node.textContent), ["Accounts & login", "Captchas & pacing", "Chats & projects", "Models & answers", "System", "Other"]);
  const reached = tabs().flatMap((node) => {
    node.click();
    assert.deepEqual(tabs().filter((other) => other.getAttribute("aria-selected") === "true"), [node]);
    return shown();
  });
  assert.deepEqual(reached.toSorted(), body.groups.flatMap((group) => group.settings.map((s) => s.key)).toSorted(), "each once");
  assert.deepEqual(shown(), ["QWEN_TELEPATHY"]);
});

test("one sub-tab is open, with its cards in order, and there is no Other without an unknown group", async (t) => {
  const { panel, tabs, tab, shown } = await open(t);
  assert.equal(tabs().length, 5);
  assert.deepEqual(shown(), ["Login", "Accounts", "Qwen Code"].flatMap((name) => [keyOf(name), keyOf(name, 2)]));
  tab("Captchas").click();
  assert.equal(location.hash, "settings/captchas");
  const open_ = panel.querySelectorAll("[role=tabpanel]").filter((node) => !node.hidden);
  assert.deepEqual(open_.map((node) => node.getAttribute("aria-labelledby")), [tab("Captchas").id]);
  assert.equal(tab("Captchas").getAttribute("aria-controls"), open_[0].id);
});

test("the arrow keys, Home and End walk the sub-tabs like the main ones", async (t) => {
  const { tabs } = await open(t);
  const press = (key) => document.activeElement.dispatchEvent(new Event("keydown", { key }));
  const at = () => tabs().indexOf(document.activeElement);
  tabs()[0].focus();
  const walked = ["ArrowRight", "ArrowDown", "ArrowLeft", "End", "ArrowRight", "ArrowLeft", "Home"].map((key) => {
    press(key);
    assert.equal(document.activeElement.getAttribute("aria-selected"), "true");
    assert.deepEqual(tabs().map((node) => node.tabIndex).filter((n) => n === 0).length, 1, "one stop for Tab");
    return at();
  });
  assert.deepEqual(walked, [1, 2, 1, 4, 0, 4, 0]);
  assert.equal(location.hash, "#settings");
});

test("the search looks through all sub-tabs at label, key, help and choices, says where a hit is, and gives the tab back", async (t) => {
  const body = { groups: groups() };
  const [server, chats] = ["Server", "Chats"].map((name) => body.groups.find((group) => group.name === name).settings[0]);
  Object.assign(server, { label: "Write more detail", help: "For tracking down a problem." });
  Object.assign(chats, { input: "select", value: "full", default: "full", choices: [{ value: "full", label: "Everything", hint: "Copies the history." }] });
  const { panel, tab, shown, search } = await open(t, body);
  tab("Models").click();
  const before = shown();
  for (const [text, key] of [["more DETAIL", server.key], ["tracking", server.key], [server.key.toLowerCase(), server.key], ["everything", chats.key],
    ["copies history", chats.key], ['"Write more detail"', server.key]]) {
    search(text);
    assert.deepEqual(shown(), [key], text);
  }
  const card = panel.querySelectorAll(".group").find((node) => !node.hidden);
  const where = card.querySelector(".group-link");
  assert.deepEqual([where.hidden, where.textContent], [false, "in System"]);
  assert.deepEqual(panel.querySelectorAll("[role=tab]").filter((node) => node.getAttribute("aria-selected") === "true"), []);
  search("");
  assert.deepEqual(shown(), before);
  assert.equal(tab("Models").getAttribute("aria-selected"), "true");
  assert.equal(where.hidden, true);
  search("tracking");
  where.click();
  assert.equal(tab("System").getAttribute("aria-selected"), "true");
  assert.equal(document.activeElement.textContent, "Write more detail");
  assert.ok(shown().length > 1, "the setting among its neighbours");
});

test("while a filter is on the numbers on the sub-tabs are what it found, not what is changed", async (t) => {
  const body = { groups: groups() };
  Object.assign(body.groups.find((group) => group.name === "Captchas").settings[0], { value: "9", default: "5", source: "config" });
  const { panel, tabs, tab, search, changedOnly } = await open(t, body);
  const numbers = () => tabs().map((node) => [node.querySelector(".seg-count").textContent, node.querySelector(".visually-hidden").textContent, node.title]);
  const none = ["", "", ""];
  const before = [none, ["1", " changed", "1 changed from the default"], none, none, none];
  assert.deepEqual(numbers(), before);
  search("QWEN_SERVER");
  assert.deepEqual(numbers(), [none, none, none, none, ["2", " found", "2 found"]]);
  assert.equal(panel.querySelector("[role=tablist]").classList.contains("is-filtering"), true, "in the neutral colour");
  search("");
  assert.deepEqual(numbers(), before);
  assert.equal(panel.querySelector("[role=tablist]").classList.contains("is-filtering"), false);
  changedOnly(true);
  assert.deepEqual([tab("Captchas").textContent, tab("System").textContent], ["Captchas & pacing1 found", "System"]);
});

test("the search finds the value a setting has now, not one that is typed, and nothing of a secret", async (t) => {
  const body = { groups: groups() };
  const [login, , , , , , chats, , , , , server] = body.groups;
  const [port, other] = server.settings;
  Object.assign(port, { value: "8090", default: "8080", source: "config", input: "number" });
  Object.assign(other, { value: "old", default: "old", pending: "waiting-value", restart: true });
  Object.assign(chats.settings[0], { value: "qwen4-max", locked: true });
  Object.assign(login.settings[0], { kind: "secret", input: "secret", value: "stored-word", default: null, pending: "***cret" });
  Object.assign(login.settings[1], { kind: "secret", input: "text", value: "***tail", default: null });
  const { shown, search, input, field, again } = await open(t, body);
  for (const [text, key] of [["8090", port.key], ["waiting-value", other.key], ["QWEN4-max", chats.settings[0].key], ["server 8090", port.key]]) {
    search(text);
    assert.deepEqual(shown(), [key], text);
  }
  search("");
  input(field(login.settings[0].key), "typed-secret");
  input(field(port.key), "7777");
  for (const text of ["stored-word", "***", "cret", "tail", "typed-secret", "7777"]) {
    search(text);
    assert.deepEqual(shown(), [], text);
  }
  port.value = "9001";
  search("9001");
  await again();
  assert.deepEqual(shown(), [port.key], "the value of the latest read");
});

test("a search without a hit says so, and one click shows the settings again", async (t) => {
  const { panel, shown, search } = await open(t);
  search("teleport");
  const none = panel.querySelectorAll(".state").find((node) => !node.hidden);
  assert.match(none.textContent, /Nothing found for "teleport".*All sub-tabs were searched/);
  none.querySelector("button").click();
  assert.equal(none.hidden, true);
  assert.equal(shown().length, 6);
});

test("what differs from its default is marked, counted on its sub-tab and shown by Changed only", async (t) => {
  const body = { groups: groups() };
  const [login, , , captcha] = body.groups.map((group) => group.settings[0]);
  const second = body.groups[3].settings[1];
  Object.assign(captcha, { value: "9", default: "5", source: "config" });
  Object.assign(second, { value: "0", default: "0", pending: "1", kind: "bool", input: "toggle", restart: true }); // saved, not running yet
  Object.assign(login, { input: "secret", kind: "secret", value: null, default: null });
  Object.assign(body.groups[0].settings[1], { value: "same", default: "same", source: "config" });
  const { panel, tab, row, shown, changedOnly } = await open(t, body);
  assert.match(tab("Captchas").textContent, /^Captchas & pacing2 changed/);
  assert.equal(tab("Accounts").textContent, "Accounts & login");
  const marked = panel.querySelectorAll(".setting-changed").filter((node) => !node.hidden);
  assert.equal(marked.length, 2);
  assert.match(row(second.key).textContent, /waits for a restart/);
  assert.equal(row(second.key).querySelector("input").checked, true, "the saved value");
  changedOnly(true);
  assert.deepEqual(shown(), [captcha.key, second.key]);
});

test("a saved value that waits says so as the bar does, whoever saved it, and a secret says only that", async (t) => {
  const body = { groups: groups() };
  const [server, terminal] = body.groups[11].settings;
  const [secret, flag] = body.groups[0].settings;
  Object.assign(server, { restart: true });
  Object.assign(terminal, { value: "old", default: "old", pending: "new", restart: false });
  Object.assign(secret, { input: "secret", kind: "secret", value: null, default: null, pending: "set", restart: false });
  Object.assign(flag, { value: "a", default: "", pending: "b", source: "flag", overridden: true, restart: true });
  const { row, field, input } = await open(t, body);
  const badge = (key) => row(key).querySelector(".setting-meta").textContent;
  const shown = (key) => row(key).querySelectorAll(".badge").filter((node) => !node.hidden).map((node) => node.textContent);
  assert.deepEqual([shown(server.key), shown(terminal.key), shown(secret.key)], [["needs restart"], ["waits for a restart"], ["waits for a restart", "set"]]);
  assert.equal(field(terminal.key).value, "new");
  assert.ok(!badge(flag.key).includes("waits"), "a restart does not bring it in");
  assert.equal(row(terminal.key).querySelector(".btn-link").hidden, true, "no button without a restart from the page");
  const answer = globalThis.fetch;
  globalThis.fetch = async (url, options) => (options.method !== "POST" ? answer(url, options)
    : Response.json({ ok: true, applied: false, restart: true, note: "takes effect the next time qwen-proxy starts" }));
  t.after(() => { globalThis.fetch = answer; });
  server.pending = "typed";
  input(field(server.key), "typed");
  row(server.key).querySelectorAll("button").find((node) => node.textContent === "Save").click();
  await settle();
  assert.equal(row(server.key).querySelector(".setting-msg").textContent, "Saved. It waits for a restart.");
  assert.deepEqual(shown(server.key), ["waits for a restart"]);
});

test("with nothing changed the filter says that", async (t) => {
  const { panel, changedOnly } = await open(t);
  changedOnly(true);
  assert.match(panel.querySelectorAll(".state").find((node) => !node.hidden).textContent, /Nothing is changed/);
});

test("unsaved input survives sub-tabs, searches and polls, and the page says where it is", async (t) => {
  const body = { groups: groups() };
  const { tab, input, search, changedOnly, field, again, note, posts, row } = await open(t, body);
  tab("Captchas").click();
  const key = keyOf("Pacing");
  input(field(key), "typed");
  assert.match(tab("Captchas").textContent, /, not saved yet$/);
  const dot = (name) => !tab(name).querySelector(".settings-dot").hidden;
  assert.deepEqual([dot("Captchas"), dot("System")], [true, false]);
  assert.equal(note.hidden, true, "it is on the screen");
  tab("System").click();
  assert.deepEqual([note.hidden, note.textContent], [false, `Not saved yet: ${key} in Captchas & pacing.`]);
  search("login");
  changedOnly(true);
  await again();
  search("");
  changedOnly(false);
  assert.equal(field(key).value, "typed");
  assert.equal(note.hidden, false);
  tab("Captchas").click();
  assert.equal(note.hidden, true);
  body.groups.find((group) => group.name === "Pacing").settings[0].value = "typed";
  row(key).querySelectorAll("button").find((node) => node.textContent === "Save").click();
  await settle();
  assert.deepEqual(posts, [{ key, value: "typed" }]);
  assert.equal(dot("Captchas"), false);
});

test("unsaved input survives a server that offers other settings", async (t) => {
  const body = { groups: groups() };
  const { tabs, input, field, again, note, tab } = await open(t, body);
  input(field(keyOf("Login")), "typed");
  tab("System").click();
  body.groups.push({ name: "Telepathy", settings: [setting("QWEN_TELEPATHY")] });
  await again();
  assert.equal(tabs().length, 6);
  assert.equal(tab("System").getAttribute("aria-selected"), "true");
  assert.equal(field(keyOf("Login")).value, "typed");
  assert.match(note.textContent, /QWEN_LOGIN_1 in Accounts & login/);
});
