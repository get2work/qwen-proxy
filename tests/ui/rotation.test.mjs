// What the rotation adds to the other tabs: the estimate in the Usage dialog (estimate.js), "Moved" in a request's details
// (requests.js), and the rotation settings (settings.js).
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event, elements } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createUsage } = await load("usage.js");
const { createEstimate, shareOf, usedRange, usedText } = await load("estimate.js");
const { createRequests } = await load("requests.js");
const { createSettings } = await load("settings.js");
const { learn, learnFor, nameOf, noteText, requestAccount } = await load("rotation.js");

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const missing = () => Response.json({ detail: "Not Found" }, { status: 404 });
const WORK = "browser-aaaaaaaaaaaa";
const HOME = "browser-cccccccccccc";

function serve(t, routes) {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = url.replace("/ui/api", "").split("?")[0];
    calls.push([options.method, path, options.body ? JSON.parse(options.body) : null]);
    const body = routes[path];
    return body === undefined ? missing() : body instanceof Response ? body.clone() : Response.json(body);
  });
  document.hidden = false;
  globalThis.window = el("div");
  globalThis.location = { hash: "#status" };
  t.after(() => {
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.body.replaceChildren();
  });
  return calls;
}

const row = (more) => ({ account: "default", route: "web", model: "qwen4-max", period_start: new Date().toISOString(), sends: 84, prompt_tokens: 17_400_000,
  tokens_complete: true, periods: 3, limit: { sends: [115, 190], prompt_tokens: [25_000_000, 42_000_000] }, used_pct: [41, 73], confidence: "low",
  reason: "3 full periods recorded; they differ by 65 %", ...more });

async function estimate(t, body) {
  serve(t, { "/usage/estimate": body });
  const view = createEstimate();
  await view.load();
  return view.node;
}

test("a range is drawn and named as a range, with its basis, confidence and reason", async (t) => {
  const node = await estimate(t, { recording: true, since: null, rows: [row()] });
  const text = node.textContent;
  assert.match(text, /84 messages sent, 17\.4M tokens/);
  assert.match(text, /Estimate: 41% to 73% of the limit used/);
  assert.match(text, /limit came after 115 to 190 messages, or 25M to 42M tokens before/);
  assert.match(text, /low confidence/);
  assert.match(text, /they differ by 65 %/);
  const bar = node.querySelector(".range-bar");
  assert.equal(bar.getAttribute("aria-label"), "Estimate: 41% to 73% of the chat limit used");
  const [, , , low, high] = elements(bar).filter((part) => part.localName === "rect");
  assert.equal(low.getAttribute("width"), "41%");
  assert.deepEqual([high.getAttribute("x"), high.getAttribute("width")], ["41%", "32%"]);
});

test("when only the least is known it says at least, with the server's reason and an open bar", async (t) => {
  const node = await estimate(t, { recording: true, rows: [row({ used_pct: [31.6, 100], at_least: true, reason: "nothing was recorded for <2 h>" })] });
  assert.match(node.textContent, /Estimate: at least 31% of the limit used/);
  assert.match(node.textContent, /nothing was recorded for <2 h>\./);
  assert.doesNotMatch(node.textContent, /31% to|100%/);
  const bar = node.querySelector(".range-bar");
  assert.equal(bar.getAttribute("aria-label"), "Estimate: at least 31% of the chat limit used");
  assert.deepEqual(shareOf({ used_pct: [31.6, 100], at_least: true }), { words: "at least 31%", from: 31, to: 100 });
  assert.equal(shareOf({ used_pct: [0.4, 100], at_least: true }), null, "at least nothing is no news");
  for (const at_least of [false, undefined]) assert.equal(shareOf({ used_pct: [31.6, 100], at_least }).words, "31% to 100%");
});

test("each answer the server gives is shown as it says", async (t) => {
  const limit = { sends: [115, 190], prompt_tokens: null };
  const counted = "Counted from what went through qwen-proxy since 09:10, compared with 3 earlier times this limit was reached. Use on Qwen's website is not included, and the figure assumes that Qwen has not changed the limit.";
  const cases = [
    [{ limit, used_pct: [44, 74], at_least: false, confidence: "low", reason: counted }, "44% to 74%"],
    [{ limit, used_pct: [0, 74], at_least: false, confidence: "low", reason: `${counted} A new period can have begun since then, so the real share can be lower.` }, "0% to 74%"],
    [{ limit, used_pct: [32, 100], at_least: true, confidence: "low", reason: `${counted} qwen-proxy recorded nothing from 10:05 to 12:15, so more can be used.` }, "at least 32%"],
    [{ limit, used_pct: null, at_least: false, confidence: "none", reason: "qwen-proxy recorded nothing from 23 Dec 23:10 to 08:20. A new period can have begun unseen since the last limit, so the share is not known." }, null],
    [{ limit, used_pct: null, at_least: false, confidence: "low", period_start: null, sends: 0, reason: "The limit is reached now." }, null],
    [{ limit: null, used_pct: null, at_least: false, confidence: "none", reason: "qwen-proxy learns this limit from how much was sent from one time it was reached to the next. It could count that 2 times so far and needs 3." }, null],
    [{ limit: null, used_pct: null, at_least: false, confidence: "none", reason: "More went through qwen-proxy since 09:10 than Qwen allowed before, so what it learned about this limit is out of date. It can show a share again after the limit was reached a few more times." }, null],
  ];
  for (const [answer, share] of cases) {
    const node = await estimate(t, { recording: true, rows: [row(answer)] });
    const text = node.textContent;
    assert.ok(text.includes(answer.reason), text);
    assert.equal(/Estimate: (.+?) of the limit used/.exec(text)?.[1] ?? null, share);
    assert.equal(node.querySelector(".range-bar") !== null, share !== null);
    assert.equal(text.includes("115 to 190 messages"), answer.limit !== null);
    document.body.replaceChildren();
  }
});

test("without an estimate there is the server's reason and no bar and no percentage", async (t) => {
  const node = await estimate(t, { recording: true, rows: [row({ limit: null, used_pct: null, confidence: "none", reason: "1 of 3 full periods <recorded>", prompt_tokens: null })] });
  assert.equal(node.querySelector(".range-bar"), null);
  assert.match(node.textContent, /No estimate yet: 1 of 3 full periods <recorded>/);
  assert.match(node.textContent, /tokens not reported/);
  assert.doesNotMatch(node.textContent, /%/);
});

test("while the limit is reached there is its size and the reason, no share and no count", async (t) => {
  const node = await estimate(t, { recording: true, rows: [row({ used_pct: null, period_start: null, sends: 0, prompt_tokens: null, reason: "3 full periods recorded; the limit is reached now" })] });
  assert.equal(node.querySelector(".range-bar"), null);
  assert.match(node.textContent, /limit came after 115 to 190 messages.*the limit is reached now\./);
  assert.doesNotMatch(node.textContent, /No estimate|\b0 messages|used/);
});

test("never one exact-looking figure, also at the edges", () => {
  assert.equal(usedText(usedRange([50, 50])), "about 50%");
  assert.equal(usedText(usedRange([1, 1])), "about 1%");
  for (const none of [[0, 0], [0.4, 0.4]]) assert.equal(usedText(usedRange(none)), "under 1%");
  assert.equal(usedText(usedRange([41, 42])), "36% to 47%");
  assert.equal(usedText(usedRange([0, 1])), "0% to 1%", "nothing sent yet is not 6%");
  assert.equal(usedText(usedRange([99, 100])), "94% to 100%");
  assert.equal(usedText(usedRange([88, 141])), "88% to over 100%");
  for (const past of [[120, 180], [100, 141], [120, 120]]) assert.equal(usedText(usedRange(past)), "100% or more");
  assert.equal(usedText(usedRange([100, 100])), "about 100%");
  for (const bad of [null, 50, [50], ["41", "73"], [NaN, 3]]) assert.equal(usedRange(bad), null);
});

test("Qwen Code rows are left out, incomplete tokens say so, and a record that is off is named", async (t) => {
  const node = await estimate(t, { recording: false, rows: [row({ route: "code", model: "secret-code" }), row({ tokens_complete: false })] });
  assert.doesNotMatch(node.textContent, /secret-code/);
  assert.match(node.textContent, /at least 17\.4M tokens/);
  assert.match(node.textContent, /QWEN_PROXY_SEND_LOG/);
});

test("the Usage dialog shows it apart from Qwen's weekly figure, and an older server just lacks it", async (t) => {
  const usage = { updated_at: new Date().toISOString(), agent: { remaining_percent: 62 } };
  const routes = { "/usage": usage, "/usage/estimate": { recording: true, rows: [row()] } };
  serve(t, routes);
  const slot = el("div");
  document.body.append(slot);
  const panel = createUsage(slot);
  await panel.refresh();
  panel.open();
  await settle();
  const section = document.body.querySelector(".estimates");
  assert.equal(section.hidden, false);
  assert.match(section.textContent, /^Chat usage, estimated/);
  assert.doesNotMatch(section.textContent, /62%/);
  assert.equal(section.querySelector("meter"), null);
  document.body.querySelector("dialog").close();
  delete routes["/usage/estimate"];
  panel.open();
  await settle();
  assert.equal(document.body.querySelector(".estimates").hidden, true);
  assert.match(document.body.querySelector("dialog").textContent, /62% left/);
});

test("the strip, the overview and the dialog name the default account once there are others", async (t) => {
  serve(t, { "/usage": { updated_at: new Date().toISOString(), agent: { remaining_percent: 62 } } });
  const slot = el("div");
  document.body.append(slot);
  const panel = createUsage(slot);
  await panel.refresh();
  const strip = slot.querySelector(".usage-strip");
  const visible = () => ["usage-account", "usage-left"].map((name) => !strip.querySelector(`.${name}`).hidden);
  assert.deepEqual(visible(), [false, false], "as before with one account");
  assert.equal(panel.hero.querySelector("h2").textContent, "Weekly Agent limit");
  panel.setSeveral(true);
  assert.deepEqual(visible(), [true, true]);
  assert.match(strip.getAttribute("aria-label"), /^Usage of the default account: Agent limit 62% left/);
  assert.equal(panel.hero.querySelector("h2").textContent, "Weekly Agent limit, default account");
  panel.open();
  assert.match(document.body.querySelector("dialog").textContent, /Accountdefault; the limits of the others are on the Accounts page/);
  panel.setSeveral(false);
  assert.deepEqual(visible(), [false, false]);
});

async function moved(t, moves, accounts, more = {}, row = "Moved") {
  const routes = { "/requests": { requests: [{ id: "r1", t: new Date().toISOString(), endpoint: "/v1/chat/completions", model: "qwen4-max", status: 200, duration_ms: 9, moves, ...more }] } };
  if (accounts) routes["/accounts"] = accounts;
  const calls = serve(t, routes);
  const panel = el("section");
  document.body.append(panel);
  const requests = createRequests(panel);
  t.after(() => requests.hide());
  requests.show();
  await settle();
  panel.querySelector(".expander").click();
  const at = panel.querySelectorAll("dt").findIndex((node) => node.textContent === row);
  return { text: at < 0 ? null : panel.querySelectorAll("dd")[at].textContent, calls };
}

test("a request without moves has no row and asks for no names", async (t) => {
  const { text, calls } = await moved(t, undefined);
  assert.equal(text, null);
  assert.ok(!calls.some(([, path]) => path === "/accounts"));
});

test("an older server without the accounts route: the ids are shown", async (t) => {
  const { text } = await moved(t, [{ from: "browser-0ld", to: "default", event: "upload_limit", ms: 1 }]);
  assert.equal(text, "from browser-0ld to default because browser-0ld reached its daily upload limit");
});

test("the details say from where to where and why, by label, for every move", async (t) => {
  const accounts = { browser: [{ id: WORK, label: "work" }, { id: HOME, label: "home" }], code: [] };
  const { text } = await moved(t, [{ from: WORK, to: HOME, event: "chat_limit", ms: 1200 }], accounts);
  assert.equal(text, "from work to home because work reached its chat limit");
  const code = await moved(t, [{ from: WORK, to: HOME, event: "wrong_login" }, { from: HOME, to: WORK, event: "unverified" }], accounts);
  assert.equal(code.text, "from work to home because work is signed in with another Qwen loginfrom home to work because home has a login Qwen has not confirmed");
  const back = await moved(t, [{ from: HOME, to: WORK, event: "return", ms: 1 }], accounts);
  assert.equal(back.text, "from home to work because work works again");
  const two = await moved(t, [{ from: WORK, to: HOME, event: "model_limit", project: "created" }, { from: HOME, to: "default", event: "failed", backup: true }], accounts);
  assert.equal(two.text, "from work to home because work reached its limit for this model (the project was created there with the same instructions)"
    + "from home to default because home failed before the message was sent (a backup model answered)");
});

test("the request's account: its label, a removed one, and nothing when there is only the default", async (t) => {
  const accounts = { browser: [{ id: "default", label: "default" }, { id: WORK, label: "work" }], code: [] };
  const shown = async (account, list = accounts) => (await moved(t, undefined, list, { account, account_label: "old label" }, "Account")).text;
  assert.equal(await shown(WORK), "work");
  assert.equal(await shown("default"), "default");
  assert.equal(await shown("browser-111111111111"), "a removed account");
  assert.equal(await shown(undefined), null);
  assert.equal(await shown("browser-222222222222", { browser: [{ id: "default", label: "default" }], code: [], error: "not shown" }), null);
  assert.equal(await shown("default"), null, "the last list held the default account only");
});

test("the table is there before the account names, which come in when they arrive", async (t) => {
  const account = "browser-333333333333";
  const names = Promise.withResolvers();
  t.mock.method(globalThis, "fetch", async (url) => {
    if (!url.endsWith("/accounts")) return Response.json({ requests: [{ id: "r3", t: new Date().toISOString(), model: "qwen4-max", status: 200, account, account_label: "as sent" }] });
    await names.promise;
    return Response.json({ browser: [{ id: "default", label: "default" }, { id: account, label: "late" }], code: [] });
  });
  document.hidden = false;
  const panel = el("section");
  document.body.append(panel);
  const requests = createRequests(panel);
  t.after(() => {
    requests.hide();
    document.hidden = true;
    document.body.replaceChildren();
  });
  requests.show();
  await settle();
  assert.equal(panel.querySelectorAll(".expander").length, 1, "the table waits for GET /accounts");
  panel.querySelector(".expander").click();
  names.resolve();
  await settle();
  assert.match(panel.querySelector(".details").textContent, /Accountlate/);
});

test("names read before a rename do not come back after it", async (t) => {
  const id = "browser-444444444444";
  const list = (label) => ({ browser: [{ id: "default", label: "default" }, { id, label }], code: [] });
  const slow = Promise.withResolvers();
  t.mock.method(globalThis, "fetch", async () => {
    await slow.promise;
    return Response.json(list("before"));
  });
  const asked = learnFor([id]);
  learn(list("after"));
  slow.resolve();
  await asked;
  assert.equal(nameOf(id), "after");
});

test("an account whose name could not be read is not called removed, and it is asked for again", async (t) => {
  const id = "browser-666666666666";
  learn({ browser: [{ id: "default", label: "default" }, { id: WORK, label: "work" }], code: [] });
  const routes = { "/accounts": Response.json({ error: { message: "busy" } }, { status: 503 }) };
  serve(t, routes);
  assert.equal(await learnFor([id]), false);
  assert.deepEqual([requestAccount({ account: id, account_label: "new one" }), nameOf(id)], ["new one", id]);
  routes["/accounts"] = { browser: [{ id: "default", label: "default" }, { id, label: "new name" }], code: [] };
  assert.equal(await learnFor([id]), true);
  assert.equal(requestAccount({ account: id, account_label: "new one" }), "new name");
});

test("the estimate does not wait for the names, and its latest read counts", async (t) => {
  const account = "browser-555555555555";
  const names = Promise.withResolvers();
  const first = Promise.withResolvers();
  let reads = 0;
  t.mock.method(globalThis, "fetch", async (url) => {
    if (url.endsWith("/accounts")) {
      await names.promise;
      return Response.json({ browser: [{ id: account, label: "late" }], code: [] });
    }
    const sends = ++reads === 1 ? 11 : 22;
    if (sends === 11) await first.promise;
    return Response.json({ recording: true, since: null, rows: [row({ account, sends })] });
  });
  const estimate = createEstimate();
  const older = estimate.load();
  const newer = estimate.load();
  await settle();
  assert.match(estimate.node.textContent, /22 messages/, "it waits for GET /accounts");
  first.resolve();
  await settle();
  assert.match(estimate.node.textContent, /22 messages/, "the older read is drawn over the newer one");
  names.resolve();
  await Promise.all([older, newer]);
  assert.match(estimate.node.textContent, /on late.*22 messages/);
});

test("details that are open follow an account that was renamed or removed", async (t) => {
  const accounts = { browser: [{ id: "default", label: "default" }, { id: WORK, label: "work" }, { id: HOME, label: "home" }], code: [] };
  learn(accounts);
  serve(t, { "/requests": { requests: [{ id: "r9", t: new Date().toISOString(), model: "qwen4-max", status: 200, account: HOME, moves: [{ from: WORK, to: HOME, event: "chat_limit" }] }] } });
  const panel = el("section");
  document.body.append(panel);
  const requests = createRequests(panel);
  t.after(() => requests.hide());
  requests.show();
  await settle();
  panel.querySelector(".expander").click();
  const again = async (browser) => {
    learn({ browser, code: [] });
    requests.hide();
    requests.show();
    await settle();
    return panel.querySelector(".details").textContent;
  };
  assert.match(panel.querySelector(".details").textContent, /Accounthome.*from work to home/);
  assert.match(await again([accounts.browser[0], accounts.browser[1], { id: HOME, label: "flat" }]), /Accountflat.*from work to flat/);
  assert.match(await again(accounts.browser.slice(0, 2)), /Accounta removed account.*from work to a removed account/);
});

test("what moving.py says about the project reads as sentences, and unknown words stay", () => {
  assert.equal(noteText("created"), "The project was created there with the same instructions.");
  assert.equal(noteText("a backup model answers; 1 more file(s); something new"), "A backup model answered; the project there has 1 more file; something new.");
  assert.equal(noteText("12 more file(s); another instruction, the first one goes along"),
    "The project there has 12 more files; the project there has other instructions, so the conversation brings its own along.");
  assert.equal(noteText("constructor"), "Constructor.");
});

const setting = (key, more) => ({ key, label: key, help: "help", kind: "str", value: "", default: "", source: "default", ...more });

async function settings(t) {
  const on = setting("QWEN_PROXY_ROTATE_ON", { input: "list", separator: ",", value: "chat_limit,future_event", default: "chat_limit" });
  const body = { groups: [{ name: "Accounts", settings: [setting("QWEN_PROXY_ROTATE", { kind: "bool", input: "toggle", value: false, default: false }), on] }] };
  const calls = serve(t, { "/settings": body, "/session": { token: "t" } });
  const panel = el("section");
  document.body.append(panel);
  const page = createSettings(panel);
  page.show();
  await settle();
  const boxes = Object.fromEntries(panel.querySelectorAll(".event-choices input").map((node) => [node.value, node]));
  const tick = (value, checked) => {
    boxes[value].checked = checked;
    boxes[value].dispatchEvent(new Event("change"));
  };
  return { panel, calls, boxes, tick, page, field: panel.querySelectorAll("input").find((node) => node.id === "set-QWEN_PROXY_ROTATE_ON") };
}

test("the limits that move a turn are ticked in plain words and saved as the server's list", async (t) => {
  const { panel, calls, boxes, tick, field } = await settings(t);
  assert.deepEqual([boxes.chat_limit.checked, boxes.block.checked], [true, false]);
  assert.match(panel.textContent, /Moving can cost the next account a block too/);
  tick("model_limit", true);
  assert.equal(field.value, "chat_limit,model_limit,future_event");
  assert.deepEqual(calls.filter(([method]) => method !== "GET"), [], "nothing is saved before Save");
  const save = panel.querySelectorAll("button").find((node) => node.textContent === "Save" && !node.disabled);
  save.click();
  await settle();
  assert.deepEqual(calls.find(([method]) => method === "POST"), ["POST", "/settings", { key: "QWEN_PROXY_ROTATE_ON", value: "chat_limit,model_limit,future_event" }]);
  assert.equal(boxes.chat_limit.disabled, false, "usable again after the save");
});

test("no limit ticked is off, and Escape brings the ticks back", async (t) => {
  const { boxes, tick, field } = await settings(t);
  field.value = "chat_limit";
  field.dispatchEvent(new Event("input"));
  tick("chat_limit", false);
  assert.equal(field.value, "off");
  field.dispatchEvent(new Event("keydown", { key: "Escape" }));
  assert.equal(field.value, "chat_limit,future_event");
  assert.equal(boxes.chat_limit.checked, true);
});

test("the Accounts tab opens the rotation setting by key, whatever its group is called", async (t) => {
  const { panel, page } = await settings(t);
  page.reveal("QWEN_PROXY_ROTATE");
  assert.equal(globalThis.location.hash, "settings/QWEN_PROXY_ROTATE");
  page.go("QWEN_PROXY_ROTATE"); // app.js, at the hashchange
  assert.equal(document.activeElement, panel.querySelector(".setting-label"));
  assert.equal(panel.querySelector(".setting").classList.contains("is-found"), true);
  assert.equal(panel.querySelector("a.group-link").getAttribute("href"), "#accounts");
});
