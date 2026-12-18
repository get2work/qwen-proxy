// Per-model limits (limits.js): which ids a limited model covers, the countdown text, an older server without the
// field, and how chat.js and models.js show them: the picker's marks and note, the 429 card that offers other models.
import { test, beforeEach, afterEach, mock } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { modelLimits, limitFor, baseOf, limitName, untilText, backText, limitSummary, anyDue, rowLimit, MODEL_LIMIT } = await load("limits.js");
const { createChat } = await load("chat.js");
const { createModels } = await load("models.js");

const NOW = Date.parse("2026-12-18T15:50:00-05:00");
const MAX = {
  model: "qwen4-max", exhausted: true, recovers_at: "2026-12-19T03:00:00-05:00", seen_at: "2026-12-18T15:49:59-05:00",
  message: "You've reached the limit for Qwen4-Max. Quota resets: 2026-12-19 03:00. Switch to another model to continue.",
};
const PLUS = { model: "qwen3.5-plus", exhausted: true, recovers_at: null, seen_at: null, message: "You've reached the limit for Qwen3.5-Plus. Switch to another model." };

// ---- the pure parts ----

test("a limited model covers its effort variants and project ids, case-insensitively", () => {
  const limits = [MAX];
  for (const id of ["qwen4-max", "qwen4-max-thinking", "qwen4-max-fast", "qwen4-max-nothink", "qwen4-max@rt_sp", "qwen4-max-thinking@rt_sp", "Qwen4-Max"]) {
    assert.equal(limitFor(id, limits), MAX, id);
  }
  for (const id of ["code/qwen4-max", "code/qwen4-max-thinking", "qwen4-max-preview", "qwen4", "qwen3-max", "", null]) {
    assert.equal(limitFor(id, limits), null, String(id));
  }
  assert.equal(baseOf("code/qwen4-max"), null, "code/ is Qwen Code's route and limit");
  assert.equal(baseOf("qwen4-max-thinking@rt"), "qwen4-max");
});

test("a model id with a dot keeps it", () => {
  assert.equal(limitFor("qwen3.5-plus-fast@p", [MAX, PLUS]), PLUS);
  assert.equal(limitName(PLUS), "Qwen3.5-Plus");
});

test("an older server without models, or junk in it, means no model is limited", () => {
  for (const usage of [null, undefined, {}, { models: null }, { models: "qwen4-max" }, { models: [] }]) {
    assert.deepEqual(modelLimits(usage), [], JSON.stringify(usage));
  }
  assert.deepEqual(modelLimits({ models: [null, 3, { model: "" }, { model: "x", exhausted: false }, MAX] }), [MAX]);
  assert.equal(limitSummary(modelLimits({})), null, "the strip shows nothing");
});

test("the countdown text: days, hours and minutes, minutes and seconds, then now", () => {
  assert.equal(untilText(MAX.recovers_at, NOW), "11h 10m");
  assert.equal(untilText("2026-12-21T03:00:00-05:00", NOW), "2d 11h");
  assert.equal(untilText(NOW + 65_000, NOW), "1m 05s");
  assert.equal(untilText(NOW + 59_001, NOW), "1m 00s");
  assert.equal(untilText(NOW + 9_000, NOW), "9s");
  assert.equal(untilText(NOW, NOW), "now");
  assert.equal(untilText(NOW - 5_000, NOW), "now", "it stops at zero");
  assert.equal(untilText(null, NOW), null);
  assert.equal(untilText("soon", NOW), null);
  assert.equal(backText(MAX, NOW), "back in 11h 10m");
  assert.equal(backText({ ...MAX, recovers_at: null }, NOW), "reset time unknown");
  assert.equal(backText(MAX, Date.parse(MAX.recovers_at) + 1), "resetting now");
});

test("the strip's words name one model, or count several and give the next reset", () => {
  assert.deepEqual(limitSummary([MAX], NOW), ["Qwen4-Max limit", "reached · back in 11h 10m"]);
  assert.deepEqual(limitSummary([{ ...MAX, recovers_at: null }], NOW), ["Qwen4-Max limit", "reached · reset time unknown"]);
  const soon = { ...MAX, model: "qwen3-max", recovers_at: new Date(NOW + 3_600_000).toISOString() };
  assert.deepEqual(limitSummary([MAX, PLUS, soon], NOW), ["3 model limits", "reached · next back in 1h 0m"]);
  assert.deepEqual(limitSummary([PLUS, { ...PLUS, model: "y" }], NOW), ["2 model limits", "reached · reset times unknown"]);
  assert.equal(limitName({ model: "qwen4-max", message: "" }), "qwen4-max", "the id when the message names none");
});

test("a reset time that passed asks for a new read", () => {
  assert.equal(anyDue([MAX], NOW), false);
  assert.equal(anyDue([MAX], Date.parse(MAX.recovers_at)), true);
  assert.equal(anyDue([PLUS], NOW), false, "no time, nothing to wait for");
});

test("a request row refused for a model limit, from its CODE: message error", () => {
  const row = { model: "qwen4-max-thinking@rt", model_used: "qwen4-max", status: 429, error: `${MODEL_LIMIT}: ${MAX.message}` };
  assert.deepEqual(rowLimit(row), { model: "qwen4-max", message: MAX.message });
  assert.equal(rowLimit({ ...row, model_used: null }).model, "qwen4-max-thinking@rt");
  assert.equal(rowLimit({ status: 429, error: "quota_exhausted: Qwen's chat limit is used up" }), null);
  assert.equal(rowLimit({ status: 429, error: "rate_limit_exceeded: too many" }), null);
  assert.equal(rowLimit({ status: 200, error: null }), null);
});

// ---- the chat tab and the Models tab with a usage source ----

// The DOM tests run on the real clock: a reset five hours from now.
const SOON = { ...MAX, recovers_at: new Date(Date.now() + 5 * 3_600_000).toISOString() };
const MODELS = { data: ["qwen4-max", "qwen4-max-thinking", "qwen4-max@rt", "qwen3-coder-plus", "qwen3-coder-plus-fast", "code/qwen4-max"].map((id) => ({ id })) };
let panel;
let usage;
let replies;
let calls;

function source(list) {
  const listeners = new Set();
  let limits = list;
  return {
    limits: () => limits,
    onChange: (fn) => listeners.add(fn),
    set(next) {
      limits = next;
      for (const fn of listeners) fn();
    },
  };
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(check, ms = 3000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) return false;
    await sleep(5);
  }
  return true;
}

beforeEach(() => {
  replies = [];
  calls = [];
  globalThis.fetch = async (url, opts = {}) => {
    calls.push({ url: String(url), opts });
    if (String(url) === "/v1/models") return new Response(JSON.stringify(MODELS), { status: 200, headers: { "Content-Type": "application/json" } });
    const next = replies.shift();
    if (!next) throw new Error(`unexpected request ${url}`);
    return next(opts);
  };
  panel = document.createElement("section");
  document.body.append(panel);
});

afterEach(() => panel.remove());

async function openChat(limits) {
  usage = source(limits);
  const chat = createChat(panel, { usage, onLimit: () => {} });
  chat.show();
  await until(() => !panel.querySelector("#chat-model").disabled);
  return chat;
}

const option = (id) => panel.querySelectorAll("option").find((o) => o.value === id);
const picker = () => panel.querySelector("#chat-model");

function choose(id) {
  picker().value = id;
  picker().dispatchEvent(new Event("change"));
}

// First of the DOM tests: limits.js runs one interval for every countdown, and here it must be the faked one.
test("the card's countdown ticks each second and stops at zero", async (t) => {
  await openChat([]);
  choose("qwen4-max");
  mock.timers.enable({ apis: ["setInterval", "Date"], now: NOW });
  t.after(() => mock.timers.reset());
  const at = new Date(NOW + 3_000).toISOString();
  replies.push(() => new Response(JSON.stringify({ error: { message: MAX.message, code: MODEL_LIMIT, model: "qwen4-max", recovers_at: at } }),
    { status: 429, headers: { "Content-Type": "application/json" } }));
  panel.querySelector("#chat-input").value = "hello";
  panel.querySelector(".send-btn").click();
  for (let n = 0; n < 2000 && !panel.querySelector(".msg-error"); n++) await new Promise((resolve) => setImmediate(resolve));
  const when = () => panel.querySelector(".msg-error-when .num").textContent;
  const seen = [when()];
  for (let n = 0; n < 5; n++) {
    mock.timers.tick(1000);
    seen.push(when());
  }
  assert.deepEqual(seen, ["in 3s", "in 2s", "in 1s", "now", "now", "now"]);
});

test("the picker marks every id of a limited model, still choosable, and notes it under the picker", async () => {
  await openChat([SOON]);
  for (const id of ["qwen4-max", "qwen4-max-thinking", "qwen4-max@rt"]) {
    assert.ok(option(id).classList.contains("is-limited"), id);
    assert.match(option(id).textContent, /^qwen4-max\S* · limit reached, back /, id);
    assert.equal(option(id).disabled, false, `${id} can still be chosen`);
  }
  for (const id of ["qwen3-coder-plus", "code/qwen4-max"]) {
    assert.ok(!option(id).classList.contains("is-limited"), id);
    assert.equal(option(id).textContent, id);
  }
  choose("qwen4-max-thinking");
  const note = panel.querySelector(".chat-limit");
  assert.equal(note.hidden, false);
  assert.match(note.textContent, /Qwen4-Max limit reached: Qwen refuses qwen4-max-thinking until .* \(back in .*\)\. The other models still work\./);
  assert.equal(picker().getAttribute("aria-describedby"), "chat-limit");
  choose("code/qwen4-max");
  assert.equal(note.hidden, true, "Qwen Code's route has its own limit");
});

test("the marks go when the next usage read no longer lists the model", async () => {
  await openChat([SOON]);
  choose("qwen4-max");
  assert.equal(panel.querySelector(".chat-limit").hidden, false);
  usage.set(modelLimits({ models: [] }));
  assert.equal(panel.querySelector(".chat-limit").hidden, true);
  assert.equal(option("qwen4-max").textContent, "qwen4-max");
  assert.ok(!option("qwen4-max").classList.contains("is-limited"));
});

test("an older server's usage marks nothing", async () => {
  await openChat(modelLimits({ available: true, chat: { exhausted: false } }));
  assert.equal(panel.querySelectorAll("option").filter((o) => o.classList.contains("is-limited")).length, 0);
  assert.equal(panel.querySelector(".chat-limit").hidden, true);
});

test("a model-limit 429 names the model and its reset, and sends to another model on one click", async () => {
  await openChat([]);
  choose("qwen4-max");
  replies.push(() => new Response(JSON.stringify({ error: { message: MAX.message, type: "rate_limit_error", code: MODEL_LIMIT,
    model: "qwen4-max", recovers_at: SOON.recovers_at } }), { status: 429, headers: { "Content-Type": "application/json", "Retry-After": "40200" } }));
  panel.querySelector("#chat-input").value = "hello";
  panel.querySelector(".send-btn").click();
  assert.ok(await until(() => panel.querySelector(".msg-error")));
  const card = panel.querySelector(".msg-error");
  assert.ok(card.classList.contains("is-limit"));
  assert.equal(card.querySelector("strong").textContent, "Qwen4-Max limit reached");
  assert.match(card.querySelector(".msg-error-when").textContent, /^Back at .* \(in \d+h \d+m\)\. Other models still work\.$/);
  assert.doesNotMatch(card.textContent, /Retry-After 40200 s/, "not a 40200-second countdown");
  const offers = card.querySelectorAll(".msg-error-actions button").filter((b) => b.textContent.startsWith("Send to "));
  assert.deepEqual(offers.map((b) => b.textContent), ["Send to qwen3-coder-plus", "Send to qwen3-coder-plus-fast"],
    "the same route, not another id of the limited model, plain ids first");
  replies.push(() => new Response(JSON.stringify({ choices: [{ message: { content: "ok" } }] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  offers[0].click();
  assert.ok(await until(() => calls.filter((c) => c.url === "/v1/chat/completions").length === 2));
  assert.equal(JSON.parse(calls.at(-1).opts.body).model, "qwen3-coder-plus");
  assert.equal(picker().value, "qwen3-coder-plus");
});

test("the Models tab badges every row of a limited model and clears it on the next read", async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ models: [
    { id: "qwen4-max", project: null }, { id: "qwen4-max@rt", project: "rt" }, { id: "qwen3-coder-plus", project: null }] }),
  { status: 200, headers: { "Content-Type": "application/json" } });
  usage = source([SOON]);
  const tab = createModels(panel, { usage });
  await tab.show();
  const rows = panel.querySelectorAll("tbody tr");
  const byId = Object.fromEntries(rows.map((tr) => [tr.querySelector(".mono").textContent, tr.querySelector(".limit-badge")]));
  assert.equal(byId["qwen4-max"].hidden, false);
  assert.equal(byId["qwen4-max@rt"].hidden, false);
  assert.equal(byId["qwen3-coder-plus"].hidden, true);
  assert.match(byId["qwen4-max@rt"].textContent, /^limit reached · back in \d+h \d+m$|^limit reached · back in \d+d \d+h$/);
  assert.match(byId["qwen4-max"].title, /You've reached the limit for Qwen4-Max.*\(resets /);
  usage.set([]);
  assert.equal(byId["qwen4-max"].hidden, true);
});
