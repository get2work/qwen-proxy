// Phone alerts, WireGuard and the local model set up on the Settings tab (alerts.js, tunnel.js, local_model.js), the question a
// server asks before it saves (asking.js), and the cards of settings_cards.js. The server is a stand-in: no alert is sent.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createSettings } = await load("settings.js");

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const flush = async () => { for (let n = 0; n < 12; n++) await new Promise((resolve) => setImmediate(resolve)); };
const NOTE = "Only for experts, not changeable here. `qwen-proxy config set` changes them.";
const TOPIC = "qwen-Secret_Topic-123";
const SUBSCRIBE = { topic: TOPIC, server: "https://ntfy.sh", web: `https://ntfy.sh/${TOPIC}`, app: `ntfy://ntfy.sh/${TOPIC}` };
const NASTY = '<img src=x onerror="alert(1)"> goes to <b>PyPI</b>';

const setting = (key, more) => ({ key, label: key, help: "help", kind: "str", input: "text", value: "", default: "", source: "default", pending: null, locked: false, locked_why: null, ...more });
const expert = (key) => setting(key, { locked: true, locked_why: "expert", restart: true });
const EXPERTS = ["QWEN_CHROME", "QWEN_BROWSER_PROFILE", "QWEN_HOST", "QWEN_PUBLIC_URL", "QWEN_PROXY_ALLOWED_HOSTS", "QWEN_PROXY_ALLOWED_ORIGINS", "QWEN_PROXY_UI",
  "QWEN_PROXY_DUMP_SSE", "QWEN_PROXY_MCP_CONFIG", "QWEN_PROXY_UPDATE_REPO", "QWEN_PROXY_ALLOW_API_RESET"];
const pick = (...values) => values.map((value) => ({ value, label: `Name of ${value}`, hint: `About ${value}.` }));

const settings = () => ({ path: "/x/config.env", locked_note: NOTE, groups: [
  { name: "Login", settings: [setting("QWEN_API_KEY")] },
  { name: "Local assistance", description: "server's words", settings: [
    setting("QWEN_PROXY_MLX_MODE", { input: "select", choices: pick("off", "external", "managed"), value: "off", default: "off" }),
    setting("QWEN_PROXY_MLX_PORT", { input: "number", kind: "int", value: "8080", default: "8080" }),
    setting("QWEN_PROXY_MLX_AUTO_UPDATE", { input: "toggle", kind: "bool", value: "false", default: "false" }),
  ] },
  { name: "Captchas", settings: [setting("QWEN_PROXY_CAPTCHA_SOUND"), setting("QWEN_PROXY_NTFY_URL", { input: "secret", kind: "secret", value: null, default: null }),
    setting("QWEN_PROXY_NTFY_TARGET", { input: "select", choices: pick("verify", "jump", "none"), value: "verify", default: "verify" })] },
  { name: "Browser", settings: [setting("QWEN_PROXY_BROWSER_PATH", { input: "select", choices: pick("chrome", "edge"), value: null, default: null, restart: true }), ...EXPERTS.slice(0, 2).map(expert)] },
  { name: "Server", settings: [setting("QWEN_PORT", { value: "8090", default: "8090" }), ...EXPERTS.slice(2, 8).map(expert), setting("QWEN_PROXY_WIREGUARD", { restart: true })] },
  { name: "MCP", settings: [expert(EXPERTS[8])] },
  { name: "Updates and usage", settings: EXPERTS.slice(9).map(expert) },
] });
const targets = (note = null) => [["verify", note], ["jump", null], ["none", null]].map(([value, missing]) => ({ value, label: `To ${value}`, needs: `Needs of ${value}.`, ready: !missing, note: missing }));
const alertsOff = () => ({ on: false, server: null, changeable: true, message: null, target: "verify", targets: targets() });
const alertsOn = (more) => ({ ...alertsOff(), on: true, server: "ntfy.sh", ...more });
const localModel = ({ settings: own, managed, ...more } = {}) => ({ changeable: true, message: null, managed: { possible: true, message: null, installed: false, ...managed },
  settings: { mode: "off", port: 8080, url: "", model: "auto", model_id: "", review: "off", auto_update: false, timeout: 4, ...own }, overridden: {},
  state: "off", says: "The local model is off.", progress: null, error: null, running: null, ...more });
const refusal = (status, code, message, fields) => Response.json({ error: { code, message, fields } }, { status });

/** `server`: what GET answers by path, changed in place; `answers[path]`: what the next POST there gets (a function of the body). */
async function open(t, server = {}, at = "") {
  const state = { "/settings": settings(), "/alerts": alertsOff(), "/local-model": localModel(), ...server };
  const answers = {};
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = url.replace("/ui/api", "");
    if (path === "/session") return Response.json({ token: "t" });
    const body = options.body && JSON.parse(options.body);
    calls.push([options.method, path, ...(body ? [body] : [])]);
    if (options.method === "GET") return state[path] instanceof Response ? state[path].clone() : Response.json(state[path]);
    const answer = answers[path]?.(body) ?? { ok: true, applied: true, restart: false };
    return answer instanceof Response ? answer : Response.json(answer);
  });
  globalThis.location = { hash: "#settings" };
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  const panel = el("section");
  document.body.append(panel);
  const page = createSettings(panel);
  t.after(() => {
    page.hide();
    document.hidden = false;
    document.body.replaceChildren();
    document.activeElement = document.body;
    delete globalThis.location;
    delete globalThis.history;
  });
  if (at) page.go(at);
  page.show();
  await settle();
  const shown = (node) => {
    for (let up = node; up && up !== panel && up !== document.body; up = up.parentNode) if (up.hidden || (up.parentNode?.localName === "details" && !up.parentNode.open && up.localName !== "summary")) return false;
    return true;
  };
  const card = (name) => panel.querySelectorAll(".group").find((node) => node.dataset.name === name);
  const row = (key) => panel.querySelectorAll(".setting").find((node) => node.dataset.key === key);
  const buttons = (scope) => scope.querySelectorAll("button").filter(shown).map((node) => node.textContent);
  const press = async (text, scope = panel) => {
    const node = scope.querySelectorAll("button").find((button) => button.textContent === text && shown(button) && !button.disabled);
    assert.ok(node, `no button ${text}: ${buttons(scope)}`);
    node.focus();
    if (node.getAttribute("type") === "submit") node.closest("form").dispatchEvent(new Event("submit"));
    else node.click();
    await settle();
  };
  const type = (node, value) => {
    if (node.getAttribute("type") === "checkbox" || node.getAttribute("type") === "radio") node.checked = value;
    else node.value = value;
    node.dispatchEvent(new Event(["checkbox", "radio"].includes(node.getAttribute("type")) || node.localName === "select" ? "change" : "input"));
  };
  const id = (name) => panel.querySelector(`#${name}`);
  const dialog = () => document.querySelector("dialog");
  const posts = () => calls.filter(([method]) => method === "POST").map(([, path, body]) => [path, body]);
  const keys = () => panel.querySelectorAll(".setting").filter(shown).map((node) => node.dataset.key);
  const search = (text) => type(panel.querySelector(".input-search"), text);
  return { state, answers, calls, posts, panel, page, card, row, buttons, press, type, id, dialog, keys, search, shown };
}

// ---- the cards ----

test("the 11 rows for experts are one folded line, the phone has a sub-tab, and every setting is there once", async (t) => {
  const p = await open(t);
  const fold = p.card("Only for experts").querySelector("details");
  assert.equal(fold.open, false);
  assert.equal(fold.querySelector("summary").textContent, "Only for experts, not changeable here. qwen-proxy config set changes them. (11)");
  assert.deepEqual(fold.querySelectorAll(".setting").map((node) => node.dataset.key), EXPERTS);
  assert.equal(fold.querySelector("input"), null);
  assert.equal(p.card("MCP"), undefined, "nothing else is in that group here");
  const tabs = p.panel.querySelectorAll("[role=tab]").map((node) => node.textContent);
  assert.deepEqual(tabs, ["Accounts & login", "Captchas & pacing", "Phone & WireGuard", "Models & answers", "System"]);
  const all = p.panel.querySelectorAll(".setting").map((node) => node.dataset.key);
  assert.deepEqual(all.toSorted(), p.state["/settings"].groups.flatMap((group) => group.settings.map((s) => s.key)).toSorted());
  assert.ok(p.card("Phone alerts").contains(p.row("QWEN_PROXY_NTFY_URL")) && p.card("WireGuard").contains(p.row("QWEN_PROXY_WIREGUARD")));
});

test("the search finds a folded row and opens the fold, and gives it back closed; an address opens it for good", async (t) => {
  const p = await open(t);
  const fold = p.card("Only for experts").querySelector("details");
  p.search("allowed_hosts");
  assert.deepEqual([p.keys(), fold.open], [["QWEN_PROXY_ALLOWED_HOSTS"], true]);
  p.search("");
  assert.equal(fold.open, false);
  p.search("mlx_port");
  assert.deepEqual(p.keys(), ["QWEN_PROXY_MLX_PORT"]);
  assert.equal(p.shown(p.card("Local assistance").querySelector(".setup")), false, "one row was meant, not the whole card");
  p.search("phone alerts");
  assert.equal(p.shown(p.card("Phone alerts").querySelector(".setup")), true);
  p.search("");
  p.page.go("QWEN_PROXY_ALLOWED_HOSTS");
  assert.equal(fold.open, true);
  assert.equal(document.activeElement.textContent, "QWEN_PROXY_ALLOWED_HOSTS");
});

test("what is typed in a fold that is closed again is named as not saved", async (t) => {
  const p = await open(t, {}, "QWEN_PROXY_MLX_PORT");
  p.type(p.row("QWEN_PROXY_MLX_PORT").querySelector("input"), "9000");
  const note = p.panel.querySelector(".settings-unsaved");
  assert.equal(note.hidden, true);
  const fold = p.card("Local assistance").querySelector(".setting-fold");
  fold.open = false;
  fold.dispatchEvent(new Event("toggle"));
  assert.equal(note.hidden, false);
  note.querySelector("button").click();
  assert.equal(location.hash, "settings/QWEN_PROXY_MLX_PORT");
  p.page.go("QWEN_PROXY_MLX_PORT"); // as the hashchange does
  assert.equal(fold.open, true);
});

test("a visitor who is not trusted sees the values outside the folds, no inputs and no buttons", async (t) => {
  const body = settings();
  for (const group of body.groups) for (const s of group.settings) if (/NTFY|MLX|WIREGUARD/.test(s.key)) Object.assign(s, { locked: true, locked_why: "not_allowed" });
  const says = "Only this computer or a trusted WireGuard peer can change it.";
  const p = await open(t, { "/settings": body, "/alerts": alertsOn({ server: null, changeable: false, message: says }), "/local-model": localModel({ changeable: false, message: says }) }, "phone");
  p.page.learn({ server: { wireguard: null }, health: {} });
  for (const name of ["Phone alerts", "WireGuard"]) {
    assert.deepEqual(p.card(name).querySelectorAll("input, select, textarea").filter(p.shown), []);
    assert.deepEqual(p.buttons(p.card(name)).filter((text) => text !== "" && !text.startsWith("in ")), []);
  }
  assert.deepEqual(p.keys(), ["QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET", "QWEN_PROXY_WIREGUARD"]);
  assert.ok(p.card("Phone alerts").textContent.includes(says));
  assert.match(p.row("QWEN_PROXY_WIREGUARD").textContent, /Only the computer with qwen-proxy or a device in its WireGuard network/);
  assert.equal(p.shown(p.card("WireGuard").querySelector(".setup-state")), false, "off or not told: the page does not know");
  assert.equal(p.shown(p.card("WireGuard").querySelector(".setup-how")), false, "there is no field to fill in");
  p.page.go("models");
  assert.equal(p.shown(p.id("mlx-review")), false);
  assert.ok(p.card("Local assistance").textContent.includes(says));
});

// ---- the question before a change ----

test("a setting that needs a yes: the server's text as text, nothing sent on a no, `confirm` only after the yes", async (t) => {
  const p = await open(t, {}, "phone");
  const key = "QWEN_PROXY_WIREGUARD";
  const field = p.row(key).querySelector("input");
  assert.equal(field.getAttribute("placeholder") ?? field.placeholder, "10.77.0.5/24");
  p.answers["/settings"] = (body) => (body.confirm ? { ok: true, applied: false, restart: true } : refusal(409, "needs_confirmation", NASTY));
  p.type(field, "10.77.0.5/24");
  await p.press("Save", p.row(key));
  assert.deepEqual(p.posts(), [["/settings", { key, value: "10.77.0.5/24" }]]);
  assert.ok(p.dialog().textContent.includes(NASTY));
  assert.equal(p.dialog().querySelector("img, b"), null);
  assert.equal(document.activeElement.textContent, "Cancel");
  await p.press("Cancel", p.dialog());
  assert.equal(p.posts().length, 1);
  assert.deepEqual([field.value, document.activeElement, p.row(key).querySelector(".setting-msg").textContent], ["10.77.0.5/24", field, "Not changed."]);
  await p.press("Save", p.row(key));
  p.dialog().close(); // Escape, or the way to the verification page
  await settle();
  assert.equal(p.posts().length, 2);
  await p.press("Save", p.row(key));
  p.state["/settings"].groups[4].settings.at(-1).pending = "10.77.0.5/24";
  await p.press("Save", p.dialog());
  assert.deepEqual(p.posts().slice(2), [["/settings", { key, value: "10.77.0.5/24" }], ["/settings", { key, value: "10.77.0.5/24", confirm: true }]]);
  assert.equal(p.row(key).querySelector(".setting-msg").textContent, "Saved. It waits for a restart.");
  assert.match(p.card("WireGuard").querySelector(".setup-state").textContent, /^$|saved address is used after a restart/);
});

test("a switch goes back after a no, and any other refusal is no question", async (t) => {
  const p = await open(t, {}, "QWEN_PROXY_MLX_AUTO_UPDATE");
  const field = p.row("QWEN_PROXY_MLX_AUTO_UPDATE").querySelector("input");
  p.answers["/settings"] = () => refusal(409, "needs_confirmation", "It installs packages.");
  p.type(field, true);
  await settle();
  await p.press("Cancel", p.dialog());
  assert.equal(field.checked, false);
  assert.equal(p.row("QWEN_PROXY_MLX_AUTO_UPDATE").querySelector(".setting-switch-state").textContent, "Off");
  p.answers["/settings"] = () => refusal(409, "overridden", "Set somewhere else.");
  p.type(field, true);
  await settle();
  assert.ok(!p.dialog());
  assert.match(p.row("QWEN_PROXY_MLX_AUTO_UPDATE").textContent, /Not saved: Set somewhere else\./);
  assert.equal(p.posts().some(([, body]) => "confirm" in body), false);
});

test("the browser is a choice, and none is one of them", async (t) => {
  const p = await open(t, {}, "system");
  const key = "QWEN_PROXY_BROWSER_PATH";
  const field = p.row(key).querySelector("select");
  assert.deepEqual([field.value, field.options.map((option) => option.textContent)], ["", ["Automatic", "Name of chrome", "Name of edge"]]);
  assert.match(p.row(key).textContent, /default: Automatic/);
  p.state["/settings"].groups[3].settings[0].value = "edge";
  p.type(field, "edge");
  await p.press("Save", p.row(key));
  p.type(field, "");
  await p.press("Save", p.row(key));
  assert.deepEqual(p.posts(), [["/settings", { key, value: "edge" }], ["/settings", { key, value: null }]]);
});

// ---- phone alerts ----

test("from nothing to a test alert in two clicks; the topic is on the page only, and gone when the tab is left", async (t) => {
  const told = [];
  for (const name of ["log", "info", "warn", "error"]) t.mock.method(console, name, (...args) => told.push(args.join(" ")));
  const kept = [];
  t.mock.method(localStorage, "setItem", (...args) => kept.push(args.join(" ")));
  const p = await open(t, {}, "phone");
  const card = p.card("Phone alerts");
  assert.deepEqual(p.buttons(card).filter((text) => !text.startsWith("in ")), ["Turn on alerts"]);
  p.answers["/alerts/topic"] = () => {
    p.state["/alerts"] = alertsOn();
    return { ...alertsOn(), subscribe: SUBSCRIBE };
  };
  p.answers["/alerts/test"] = () => ({ ok: true, message: "ntfy.sh took it. <b>fine</b>" });
  await p.press("Turn on alerts");
  const steps = card.querySelector(".setup-steps");
  assert.equal(p.shown(steps), true);
  assert.equal(document.activeElement, steps.querySelector("h4"));
  assert.ok(steps.textContent.includes(TOPIC));
  assert.match(steps.textContent, /Anybody who knows it can read your alerts and send you some/);
  assert.match(steps.textContent, /Android.*Google Play.*iPhone.*App Store.*Safari.*Share.*Add to Home Screen/);
  const web = steps.querySelector("a");
  assert.deepEqual([web.href, web.getAttribute("rel"), web.getAttribute("target")], [SUBSCRIBE.web, "noopener noreferrer", "_blank"]);
  await p.press("Send a test alert");
  assert.deepEqual(p.posts(), [["/alerts/topic", {}], ["/alerts/test", {}]]);
  assert.ok(steps.textContent.includes("ntfy.sh took it. <b>fine</b>"));
  assert.equal(steps.querySelector("b"), null);

  document.hidden = true; // he goes to the ntfy app and types the topic there
  p.page.hide();
  document.hidden = false;
  p.page.show();
  await settle();
  assert.ok(steps.textContent.includes(TOPIC));
  p.page.hide();
  assert.ok(!document.body.textContent.includes(TOPIC));
  assert.equal(steps.querySelector("a"), null);
  assert.ok(![location.hash, ...told, ...kept, ...p.calls.map(([, path]) => path)].some((text) => text.includes(TOPIC)));
  assert.equal(p.calls.some(([, path]) => path === "/alerts/subscribe"), false, "the topic was not asked for");
});

test("the topic is asked for only at the press; on an Android phone the app's link is there, first", async (t) => {
  const agent = Object.getOwnPropertyDescriptor(navigator, "userAgent");
  t.after(() => (agent ? Object.defineProperty(navigator, "userAgent", agent) : delete navigator.userAgent));
  const p = await open(t, { "/alerts": alertsOn() }, "phone");
  assert.deepEqual(p.posts(), []);
  p.answers["/alerts/subscribe"] = () => SUBSCRIBE;
  const first = async (value) => {
    Object.defineProperty(navigator, "userAgent", { value, configurable: true });
    await p.press("Subscribe a phone");
    const got = [p.panel.querySelector(".setup-ways dt").textContent, p.panel.querySelectorAll(".setup-ways a").map((node) => node.href)];
    await p.press("Hide the topic");
    assert.ok(!p.panel.textContent.includes(TOPIC));
    assert.equal(document.activeElement.textContent, "Subscribe a phone");
    return got;
  };
  assert.deepEqual(await first("Mozilla/5.0 (iPhone; CPU iPhone OS 26_0)"), ["iPhone", [SUBSCRIBE.web]]);
  assert.deepEqual(await first("Mozilla/5.0 (Linux; Android 16)"), ["Android", [SUBSCRIBE.app, SUBSCRIBE.web]]);
  p.answers["/alerts/subscribe"] = () => ({ ...SUBSCRIBE, web: "javascript:alert(1)", app: "javascript:alert(2)" });
  assert.deepEqual(await first("Android"), ["Android", []]);
});

test("a new topic is the server's question, off is the page's own, and a no changes nothing", async (t) => {
  const p = await open(t, { "/alerts": alertsOn() }, "phone");
  p.answers["/alerts/topic"] = (body) => (body.confirm ? { ...alertsOn(), subscribe: SUBSCRIBE } : refusal(409, "needs_confirmation", "Every phone has to subscribe again."));
  await p.press("New topic");
  assert.match(p.dialog().textContent, /Every phone has to subscribe again\./);
  await p.press("Cancel", p.dialog());
  assert.deepEqual(p.posts(), [["/alerts/topic", {}]]);
  assert.equal(document.activeElement.textContent, "New topic");
  await p.press("New topic");
  await p.press("Make a new topic", p.dialog());
  assert.deepEqual(p.posts().at(-1), ["/alerts/topic", { confirm: true }]);
  await p.press("Turn off");
  await p.press("Cancel", p.dialog());
  assert.equal(p.posts().some(([path]) => path === "/alerts/off"), false);
  p.answers["/alerts/off"] = () => (p.state["/alerts"] = alertsOff());
  await p.press("Turn off");
  await p.press("Turn off", p.dialog());
  assert.deepEqual([p.shown(p.panel.querySelector(".setup-steps")), document.activeElement.textContent], [false, "Turn on alerts"]);
  assert.ok(!p.panel.textContent.includes(TOPIC));
});

test("where a tap leads: what each needs, what is missing, and the last of several steps is saved", async (t) => {
  const p = await open(t, { "/alerts": alertsOn({ targets: targets("There is no WireGuard address yet.") }) }, "phone");
  const card = p.card("Phone alerts");
  assert.match(card.textContent, /Needs of verify\.There is no WireGuard address yet\..*Needs of jump\..*Needs of none\./);
  assert.deepEqual(["verify", "jump", "none"].map((value) => p.id(`alert-target-${value}`).checked), [true, false, false]);
  assert.ok(p.buttons(card).includes("Go to WireGuard"));
  p.answers["/settings"] = ({ value }) => {
    p.state["/alerts"].target = value;
    return { ok: true, applied: true };
  };
  p.type(p.id("alert-target-jump"), true);
  p.type(p.id("alert-target-none"), true);
  await settle();
  assert.deepEqual(p.posts(), ["jump", "none"].map((value) => ["/settings", { key: "QWEN_PROXY_NTFY_TARGET", value }]));
  assert.deepEqual(["verify", "jump", "none"].map((value) => p.id(`alert-target-${value}`).checked), [false, false, true]);
  assert.ok(!p.buttons(card).includes("Go to WireGuard"));
  p.answers["/settings"] = () => refusal(403, "not_allowed", "Not from here.");
  p.type(p.id("alert-target-jump"), true);
  await settle();
  assert.equal(p.id("alert-target-none").checked, true, "back to what is saved");
  assert.match(card.textContent, /Not saved: Not from here\./);
});

test("a topic from the environment can be shown and tried, but not changed", async (t) => {
  const p = await open(t, { "/alerts": alertsOn({ changeable: false, message: "It is set in the environment." }) }, "phone");
  const actions = p.card("Phone alerts").querySelector(".setup-actions");
  assert.deepEqual(p.buttons(actions), ["Subscribe a phone", "Send a test alert"]);
  assert.match(p.card("Phone alerts").textContent, /It is set in the environment\./);
  p.answers["/alerts/test"] = () => ({ ok: false, message: "ntfy.sh could not be reached." });
  await p.press("Send a test alert", actions);
  const said = p.card("Phone alerts").querySelector(".setup-outcome");
  assert.deepEqual([said.textContent, said.classList.contains("inline-error")], ["ntfy.sh could not be reached.", true]);
});

// ---- WireGuard ----

test("WireGuard says who can do what, whether the phone gets in, and where", async (t) => {
  const p = await open(t, {}, "phone");
  const card = p.card("WireGuard");
  assert.match(card.textContent, /Every device in that network can do everything here:.*add MCP servers, which are programs that run on this computer/);
  assert.match(card.textContent, /for example 10\.77\.0\.5\/24/);
  const line = card.querySelector(".setup-state");
  const url = "http://10.77.0.5:8090/ui";
  const learn = (wireguard) => p.page.learn({ server: { wireguard }, health: {} });
  assert.equal(p.shown(line), false, "not known yet");
  learn(null);
  assert.equal(line.textContent, "OffOnly this computer gets in.");
  learn({ address: "10.77.0.5", url, state: "waiting", message: "Connect <i>WireGuard</i> on it." });
  assert.equal(line.textContent, "Not connected yetConnect <i>WireGuard</i> on it.");
  assert.equal(line.querySelector("i"), null);
  learn({ address: "10.77.0.5", url, state: "listening", message: null });
  assert.match(line.textContent, /^OnYour phone/);
  const copy = card.querySelector(".setup-copy button");
  assert.equal(card.querySelector(".setup-copy code").textContent, url);
  const copied = [];
  navigator.clipboard = { writeText: async (text) => copied.push(text) };
  t.after(() => delete navigator.clipboard);
  copy.click();
  await settle();
  assert.deepEqual(copied, [url]);
  learn({ address: "10.77.0.5", url, state: "listening", message: null });
  assert.equal(card.querySelector(".setup-copy button"), copy, "a poll leaves the button alone");
  for (const state of ["away", "port"]) {
    learn({ address: "10.77.0.5", url, state, message: `Why ${state}.` });
    assert.match(line.textContent, new RegExp(`Why ${state}\\.`));
  }
  learn(undefined);
  assert.equal(p.shown(line), false, "an older server says nothing about it");
});

// ---- the local model ----

test("managed: one save with only what was changed, after the server's question; nothing without the yes", async (t) => {
  const p = await open(t, {}, "models");
  const card = p.card("Local assistance");
  p.type(p.id("mlx-mode-managed"), true);
  p.type(p.id("mlx-model"), "9b");
  p.type(p.id("mlx-auto-update"), true);
  assert.deepEqual(p.page.unsaved(), ["the local model"]);
  p.answers["/local-model"] = (body) => (body.confirm ? localModel({ settings: { mode: "managed", model: "9b", auto_update: true }, state: "ready", says: "Ready." })
    : refusal(409, "needs_confirmation", "Several gigabytes from Hugging Face."));
  await p.press("Install and start");
  assert.match(p.dialog().textContent, /Several gigabytes from Hugging Face\./);
  await p.press("Cancel", p.dialog());
  const wanted = { mode: "managed", model: "9b", auto_update: true };
  assert.deepEqual(p.posts(), [["/local-model", wanted]]);
  assert.deepEqual([p.id("mlx-mode-managed").checked, p.id("mlx-model").value], [true, "9b"], "his choice stays");
  await p.press("Install and start");
  p.state["/local-model"] = localModel({ settings: wanted, state: "ready", says: "Ready." });
  await p.press("Yes, go on", p.dialog());
  assert.deepEqual(p.posts().slice(1), [["/local-model", wanted], ["/local-model", { ...wanted, confirm: true }]]);
  assert.deepEqual(p.page.unsaved(), []);
  assert.match(card.querySelector(".setup-state").textContent, /^Ready/);
});

test("the page asks every two seconds while it installs, not afterwards, not in another tab and not in a hidden page", async (t) => {
  const p = await open(t, {}, "models");
  const working = (step, downloaded = null) => localModel({ settings: { mode: "managed" }, state: "starting", says: `Doing ${step}.`,
    progress: { step, number: 1, of: 3, since: "2026-12-25T15:00:00Z", downloaded } });
  const card = p.card("Local assistance");
  const asked = () => p.calls.filter(([method, path]) => method === "GET" && path === "/local-model").length;
  p.state["/local-model"] = working("packages");
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const initial = asked();
  p.page.show();
  await flush();
  assert.equal(asked(), initial + 1, "one initial read, then a two second wait");
  const spinner = card.querySelector(".spinner");
  assert.ok(spinner);
  assert.deepEqual(card.querySelectorAll(".setup-progress li").map((node) => node.getAttribute("class")), ["is-done", "is-now", "is-next"]);
  const tick = async (ms) => {
    const before = asked();
    t.mock.timers.tick(ms);
    await flush();
    return asked() - before;
  };
  assert.equal(await tick(2000), 1);
  assert.equal(card.querySelector(".spinner"), spinner, "the same step is not drawn again");
  p.state["/local-model"] = working("model", 1288490188);
  assert.equal(await tick(2000), 1);
  assert.match(card.querySelector(".setup-progress").textContent, /1\.2 GB so far/);
  p.page.hide();
  assert.equal(await tick(20000), 0);
  document.hidden = true;
  const before = asked();
  p.page.learn({ server: {}, health: { mlx: { state: "ready" } } });
  await flush();
  assert.equal(asked(), before);
  assert.equal(await tick(20000), 0);
  document.hidden = false;
  p.page.show();
  await flush();
  assert.equal(await tick(2000), 1);
  p.state["/local-model"] = localModel({ settings: { mode: "managed" }, state: "ready", says: "It is ready." });
  assert.equal(await tick(2000), 1);
  assert.equal(await tick(60000), 0);
  assert.equal(p.shown(card.querySelector(".setup-progress")), false);
  p.state["/local-model"] = working("packages");
  p.page.learn({ server: {}, health: { mlx: { state: "starting" } } }); // from another device
  await flush();
  assert.equal(await tick(2000), 1);
});

test("Stop ends an installation, and one that failed says why and is tried again with the same mode", async (t) => {
  const failed = localModel({ settings: { mode: "managed" }, state: "unavailable", says: "x", error: "The <b>packages</b> could not be installed." });
  const p = await open(t, { "/local-model": failed }, "models");
  const card = p.card("Local assistance");
  assert.match(card.querySelector(".setup-state").textContent, /^Not workingThe <b>packages<\/b> could not be installed\./);
  const starting = localModel({ settings: { mode: "managed" }, state: "starting", says: "Installing.", progress: { step: "packages", number: 2, of: 3, since: "2026-12-25T15:00:00Z", downloaded: null } });
  p.answers["/local-model"] = ({ mode }) => (p.state["/local-model"] = mode === "off" ? localModel() : starting);
  await p.press("Try again");
  assert.deepEqual(p.buttons(card.querySelector(".setup-actions")), ["Stop"]);
  await p.press("Stop");
  assert.deepEqual(p.posts(), [["/local-model", { mode: "managed" }], ["/local-model", { mode: "off" }]]);
  assert.match(card.querySelector(".setup-state").textContent, /^Off/);
});

test("a server of his own: what is wrong stands at its field, and a save is followed by a test", async (t) => {
  const p = await open(t, {}, "models");
  p.type(p.id("mlx-mode-external"), true);
  p.type(p.id("mlx-url"), "http://192.168.1.5");
  p.answers["/local-model"] = () => refusal(400, "invalid_request", "no", { url: "expected a loopback URL" });
  await p.press("Save and test");
  assert.deepEqual([p.id("mlx-url-err").textContent, document.activeElement, p.posts().length], ["expected a loopback URL", p.id("mlx-url"), 1]);
  p.type(p.id("mlx-url"), " http://127.0.0.1:8080/v1 ");
  assert.equal(p.id("mlx-url-err").textContent, "");
  p.type(p.id("mlx-model-id"), "local-model");
  const own = { mode: "external", url: "http://127.0.0.1:8080/v1", model_id: "local-model" };
  p.answers["/local-model"] = () => (p.state["/local-model"] = localModel({ settings: own, state: "ready", says: "Set to use your local server." }));
  p.answers["/local-model/test"] = () => ({ ok: false, message: "The local model did not answer." });
  await p.press("Save and test");
  assert.deepEqual(p.posts().slice(1), [["/local-model", own], ["/local-model/test", {}]]);
  const said = p.card("Local assistance").querySelector(".setup-outcome");
  assert.deepEqual([said.textContent, said.classList.contains("inline-error")], ["The local model did not answer.", true]);
  assert.equal(said.previousSibling.textContent, "Save and test", "beside the button");
});

test("not possible here is a sentence without a button; what is set shows, `all` with what it sends", async (t) => {
  const why = "The managed local model needs a Mac with Apple silicon.";
  const p = await open(t, { "/local-model": localModel({ managed: { possible: false, message: why }, settings: { mode: "external", review: "all", url: "http://127.0.0.1:1234" }, state: "ready",
    overridden: { url: "in the environment" } }) }, "models");
  const card = p.card("Local assistance");
  assert.equal(p.id("mlx-mode-managed"), null);
  assert.ok(card.textContent.includes(why));
  assert.equal(p.id("mlx-review").value, "all");
  assert.match(card.textContent, /excerpt of every reply from the web chat, which can hold private text\. Each reply is held back/);
  assert.deepEqual([p.id("mlx-url").value, p.id("mlx-url").disabled, p.id("mlx-model-id").disabled], ["http://127.0.0.1:1234", true, false]);
  assert.match(card.textContent, /The url is set in the environment, which wins over this page\./);
  p.type(p.id("mlx-mode-off"), true);
  assert.match(card.textContent, /When it is on again, it looks at replies too: all web replies\./);
});

test("an answer of an older read does not undo a newer change", async (t) => {
  const p = await open(t, {}, "models");
  let release;
  const slow = Response.json({});
  slow.clone = () => slow;
  slow.text = () => new Promise((resolve) => { release = () => resolve(JSON.stringify(localModel())); });
  p.state["/local-model"] = slow;
  p.page.show();
  await settle();
  p.type(p.id("mlx-mode-external"), true);
  p.answers["/local-model"] = () => (p.state["/local-model"] = localModel({ settings: { mode: "external" }, state: "ready", says: "Set." }));
  p.answers["/local-model/test"] = () => ({ ok: true, message: "It answered." });
  await p.press("Save and test");
  release();
  await settle();
  assert.match(p.card("Local assistance").querySelector(".setup-state").textContent, /^Ready/);
});

test("without the routes the setup is not there and not asked for again; the settings are", async (t) => {
  const gone = () => refusal(404, "not_found", "nothing here");
  const p = await open(t, { "/alerts": gone(), "/local-model": gone() }, "phone");
  const asked = () => p.calls.filter(([, path]) => path !== "/settings").length;
  assert.equal(asked(), 2);
  p.page.show();
  await settle();
  assert.equal(asked(), 2);
  assert.equal(p.shown(p.card("Phone alerts").querySelector(".setup")), false);
  assert.ok(p.row("QWEN_PROXY_NTFY_URL").querySelector("input"));
});

test("an older server's settings stay as they were, with their commands, and it is not asked for the setup", async (t) => {
  const old = settings();
  delete old.locked_note;
  for (const s of old.groups.flatMap((group) => group.settings)) {
    delete s.locked_why;
    s.locked ||= /NTFY|WIREGUARD/.test(s.key);
  }
  const p = await open(t, { "/settings": old });
  assert.deepEqual(p.calls, [["GET", "/settings"]]);
  assert.equal(p.card("Phone alerts"), undefined);
  assert.equal(p.panel.querySelector(".setup, .setting-fold"), null);
  assert.ok(p.row("QWEN_PROXY_WIREGUARD").textContent.includes("qwen-proxy config set QWEN_PROXY_WIREGUARD VALUE"));
});

test("a yes returns focus to the setting after Save becomes disabled", async (t) => {
  const p = await open(t, {}, "phone");
  const row = p.row("QWEN_PROXY_WIREGUARD");
  p.answers["/settings"] = (body) => body.confirm ? { restart: true } : refusal(409, "needs_confirmation", "Restart?");
  p.type(row.querySelector("input"), "10.77.0.5/24");
  await p.press("Save", row);
  p.state["/settings"].groups[4].settings.at(-1).pending = "10.77.0.5/24";
  await p.press("Save", p.dialog());
  assert.equal(document.activeElement.id, "set-QWEN_PROXY_WIREGUARD");
});

test("leaving the phone sub-tab hides the topic, even if it has not come back yet", async (t) => {
  const p = await open(t, { "/alerts": alertsOn() }, "phone");
  p.answers["/alerts/subscribe"] = () => SUBSCRIBE;
  await p.press("Subscribe a phone");
  p.page.go("models");
  assert.ok(!p.panel.textContent.includes(TOPIC));
  p.page.go("phone");
  let release;
  const slow = Response.json({});
  slow.text = () => new Promise((resolve) => { release = () => resolve(JSON.stringify(SUBSCRIBE)); });
  p.answers["/alerts/subscribe"] = () => slow;
  await p.press("Subscribe a phone");
  p.page.hide();
  release();
  await flush();
  assert.ok(!p.panel.textContent.includes(TOPIC));
});

test("the folded select does not offer managed on an unsupported computer, even with a saved managed mode", async (t) => {
  const body = settings();
  body.groups[1].settings[0].value = "managed";
  const unavailable = localModel({ managed: { possible: false, message: "Needs Apple silicon." }, settings: { mode: "managed" }, state: "unavailable" });
  const p = await open(t, { "/settings": body, "/local-model": unavailable }, "QWEN_PROXY_MLX_MODE");
  const mode = p.id("set-QWEN_PROXY_MLX_MODE");
  assert.equal(mode.value, "managed");
  assert.equal(mode.options.find((option) => option.value === "managed").disabled, true);
  assert.equal(p.id("mlx-mode-managed"), null);
  assert.ok(!p.buttons(p.card("Local assistance")).includes("Try again"));
});

test("an existing program path stays visible but is not selectable", async (t) => {
  const body = settings();
  const setting = body.groups[3].settings[0];
  setting.value = "/usr/bin/my-browser";
  setting.choices.push(...pick(setting.value));
  const p = await open(t, { "/settings": body }, "system");
  const control = p.id("set-QWEN_PROXY_BROWSER_PATH");
  assert.equal(control.value, setting.value);
  assert.equal(control.options.at(-1).disabled, true);
});

test("a hidden model card stops polling and reopens at the current step", async (t) => {
  const server = localModel({ settings: { mode: "managed" }, state: "starting", says: "Preparing." });
  const p = await open(t, { "/local-model": server }, "models");
  p.page.go("phone");
  const asked = () => p.calls.filter(([, path]) => path === "/local-model").length;
  const before = asked();
  p.page.learn({ health: { mlx: { state: "starting" } } });
  server.state = "ready";
  server.says = "Now ready.";
  p.page.go("models");
  await flush();
  assert.equal(asked(), before + 1);
  assert.match(p.card("Local assistance").querySelector(".setup-state").textContent, /Now ready/);
});
