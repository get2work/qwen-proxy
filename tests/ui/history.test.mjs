// The Usage history dialog (history.js) over the shape of GET /ui/api/usage/history (send_log.SendLog.report).
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { openHistory } = await load("history.js");
const { createUsage } = await load("usage.js");
const { el } = await load("dom.js");

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const totals = (more) => ({ sends: 0, refused: 0, unsure: 0, prompt_tokens: null, completion_tokens: null, tokens_unknown: 0, tokens_complete: true, last: null, ...more });
const report = (more = {}) => ({
  since: "2026-12-18T04:00:00-05:00", days: 7, recording: true, path: "sends.db",
  accounts: [
    { account: "default", label: null, uploads: { accepted: 2, refused: 1, unsure: 0, bytes: 2048 },
      models: [totals({ route: "web", model: "qwen4-max", sends: 48, refused: 2, prompt_tokens: 2_100_000, completion_tokens: 9000, tokens_unknown: 1, tokens_complete: false, last: "2026-12-24T10:00:00Z" })],
      limits: [
        { route: "web", kind: "model", model: "qwen4-max", times: 3, last_met: "2026-12-20T10:00:00Z", recovers_at: null, ended: "2026-12-20T15:30:00Z",
          since_then: totals({ sends: 5 }), periods: [totals({ start: "2026-12-10T10:00:00Z", end: "2026-12-20T10:00:00Z", sends: 41, prompt_tokens: 1_500_000 })] },
        { route: "web", kind: "chat", model: null, times: 1, last_met: "2026-12-21T10:00:00Z", recovers_at: new Date(Date.now() + 3600_000).toISOString(), ended: null, since_then: totals(), periods: [] },
        { route: "web", kind: "captcha", model: null, times: 1, last_met: "2026-12-21T10:00:00Z", recovers_at: null, ended: null }] },
    { account: "browser-aaaa", label: "work", uploads: {}, models: [totals({ route: "code", model: "qwen3.8-max", sends: 1 })], limits: [] },
    { account: "browser-gone", label: null, uploads: {}, models: [], limits: [] },
    { account: "api-key", label: null, uploads: {}, models: [], limits: [] },
  ], ...more });

async function open(t, answer = () => report()) {
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    asked.push(url);
    const body = await answer(url, asked.length);
    return body instanceof Response ? body : Response.json(body);
  });
  t.after(() => document.body.replaceChildren());
  openHistory();
  await settle();
  const dialog = document.querySelector("dialog");
  const choose = async (days) => {
    const select = dialog.querySelector("select");
    select.value = days;
    select.dispatchEvent(new Event("change"));
    await settle();
  };
  return { dialog, asked, choose };
}

test("it shows per account and model what was sent, and per limit when it was met and over", async (t) => {
  const { dialog, asked } = await open(t);
  assert.match(asked[0], /\/usage\/history\?days=7$/);
  assert.deepEqual(dialog.querySelectorAll("h3").map((node) => node.textContent),
    ["Account default", "Account work", "A removed account", "Programs with an API key of their own"]);
  const [sent, limits, second] = dialog.querySelectorAll("table");
  const [row] = sent.querySelectorAll("tbody tr");
  const cells = row.querySelectorAll("td").map((node) => node.textContent);
  assert.match(cells[0], /^qwen4-maxweb chat, last /);
  assert.deepEqual(cells.slice(1), ["482 refused", "2.1Mat least", "9kat least"]);
  const over = limits.querySelectorAll("tbody tr").map((node) => node.querySelectorAll("td").map((cell) => cell.textContent));
  assert.match(over[0][0], /^qwen4-max limitmet 3 times$/);
  assert.match(over[0][2], /\d\d:\d\d$/);
  assert.match(over[1][2], /^still onuntil /);
  assert.match(over[2].join("|"), /Captcha that stopped a request.*not known.*nothing got through since/);
  assert.match(second.textContent, /qwen3\.8-maxQwen Code1not told/);
  assert.match(dialog.textContent, /2 files uploaded \(2 KB\), 1 refused/);
  assert.match(dialog.querySelector("details").textContent, /Since the last one: 5 messages.*: 41 messages, 1\.5M tokens/);
  assert.equal(dialog.querySelectorAll("details").length, 1, "nothing to unfold where nothing was counted");
});

test("the days can be chosen, and a slow answer for the earlier choice is not drawn over the later one", async (t) => {
  let release;
  const slow = new Promise((resolve) => {
    release = resolve;
  });
  const { dialog, asked, choose } = await open(t, async (url) => {
    if (!url.endsWith("days=30")) return report();
    await slow;
    return report({ accounts: [] });
  });
  await choose("30");
  await choose("180");
  assert.match(asked.at(-1), /days=180$/);
  release();
  await settle();
  assert.equal(dialog.querySelectorAll("h3").length, 4);
});

test("nothing recorded, a record that is off and an error each say so", async (t) => {
  let body = report({ accounts: [], recording: false });
  const { dialog, choose } = await open(t, () => body);
  assert.match(dialog.textContent, /Nothing recorded in this time/);
  assert.equal(dialog.querySelector("a").href, "#settings/QWEN_PROXY_SEND_LOG");
  body = Response.json({ error: { message: "sends.db cannot be read" } }, { status: 500 });
  await choose("30");
  assert.match(dialog.textContent, /Could not load this.*sends\.db cannot be read/);
  assert.equal(dialog.querySelectorAll("h3").length, 0);
});

test("the tables keep their roles, which drawing rows as blocks on a phone would take away", async (t) => {
  const { dialog } = await open(t);
  for (const table of dialog.querySelectorAll("table")) {
    assert.equal(table.getAttribute("role"), "table");
    assert.ok(table.querySelectorAll("td").every((node) => node.getAttribute("role") === "cell"));
    assert.ok(table.querySelectorAll("th").every((node) => node.getAttribute("role") === "columnheader"));
  }
});

test("it opens beside Details on the Overview and from the Usage dialog, which it replaces", async (t) => {
  globalThis.location = { hash: "#status" };
  t.after(() => {
    delete globalThis.location;
  });
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    asked.push(url);
    return Response.json(url.includes("/history") ? report() : url.endsWith("/session") ? { token: "t" } : { updated_at: new Date().toISOString() });
  });
  document.hidden = true; // no polling
  t.after(() => {
    document.hidden = false;
    document.body.replaceChildren();
  });
  const usage = createUsage(el("div"));
  document.body.append(usage.hero);
  const press = (root) => root.querySelectorAll("button").find((node) => node.textContent === "History").click();
  press(usage.hero);
  await settle();
  assert.match(document.querySelector("dialog").textContent, /Usage history/);
  document.querySelector("dialog").close();
  usage.open();
  press(document.querySelector("dialog"));
  await settle();
  const open_ = document.querySelectorAll("dialog");
  assert.equal(open_.length, 1);
  assert.match(open_[0].textContent, /^Usage history/);
});
