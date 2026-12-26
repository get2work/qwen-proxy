// Through the Qwen chats tab and api.js, over a stand-in for GET /chats and the two retitle routes.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const { el } = await load("dom.js");
const { createChats } = await load("chats.js");
const work = "browser-aaaaaaaaaaaa";
const row = (id, account = "default", more = {}) => ({ id, account, title: `[${id}]`, prunable: true, ...more });
const many = (n) => Array.from({ length: n }, (_, i) => row(String(i)));
const change = (id) => ({ id, before: `[${id}]`, title: `New <img> ${id}`, proof: `opaque-${id}` });
const skip = (id, reason) => ({ id, reason });
const settle = async () => {
  for (let n = 0; n < 25; n++) await new Promise((resolve) => setImmediate(resolve));
};
const dialog = () => document.querySelector("dialog");
const button = (root, name) => root.querySelectorAll("button").find((node) => node.textContent.startsWith(name));
const listing = (chats) => ({ chats, accounts: [{ id: "default", label: "default" }, { id: work, label: "work" }] });

async function open(t, rows, { preview, apply } = {}) {
  const checks = [];
  const sent = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (url.endsWith("/session")) return Response.json({ token: "stub" });
    if (url.startsWith("/ui/api/chats?")) return Response.json(listing(rows));
    const body = JSON.parse(options.body);
    const { account, ids, changes } = body;
    const checking = url === "/ui/api/chats/retitle/preview";
    (checking ? checks : sent).push([options.method, url, body]);
    const result = checking ? await preview?.(body) : await apply?.(body);
    if (result instanceof Response) return result;
    const answer = result ?? (checking ? { changes: ids.map(change) } : { renamed: changes.map((item) => item.id) });
    for (const id of answer.renamed ?? []) rows.find((item) => item.id === id).title = change(id).title;
    return Response.json({ account, skipped: [], stopped: null, ...(checking ? { changes: [] } : { renamed: [], failed: [] }), ...answer });
  });
  const panel = el("section");
  document.body.append(panel);
  t.after(() => document.body.replaceChildren());
  const page = createChats(panel);
  page.show();
  await settle();
  const find = (name) => button(panel, name);
  const action = find("Preview titles");
  assert.ok(action, "Preview titles is on the selection toolbar");
  assert.equal(action.disabled, true);
  find("Select all shown").click();
  async function ask() {
    action.click();
    await settle();
    return dialog();
  }
  async function go() {
    const rename = button(await ask(), "Rename");
    rename.click();
    rename.click();
    await settle();
  }
  return { checks, sent, panel, action, find, ask, go, page };
}

test("only selected, eligible ids, by account; the preview is text, Cancel changes nothing", async (t) => {
  const { ask, checks, sent, panel } = await open(t, [row("a"), row("b", work), row("c", work, { reason: "owner_unknown" }), row("d")]);
  const last = panel.querySelectorAll("tbody input").at(-1);
  last.checked = false;
  last.dispatchEvent(new Event("change"));
  const question = await ask();
  assert.deepEqual(checks, ["default", work].map((account, i) => ["POST", "/ui/api/chats/retitle/preview", { account, ids: [i ? "b" : "a"] }]));
  assert.match(question.textContent, /default.*\[a\].*New <img> a.*work.*\[b\].*New <img> b/);
  assert.match(question.textContent, /original login/);
  assert.doesNotMatch(question.textContent, /opaque-|New <img> [cd]/);
  assert.equal(question.querySelector("img"), null);
  assert.equal(document.activeElement, question);
  assert.equal(button(question, "Rename").textContent, "Rename 2 chats");
  button(question, "Cancel").click();
  await settle();
  assert.equal(dialog(), null);
  assert.deepEqual(sent, []);
});

test("a recorded title, a running chat or missing source is not a change; echo only what was confirmed, once", async (t) => {
  const { panel, go, sent } = await open(t, many(4), { preview: () => ({ changes: [change("2")], skipped: [skip("0", "already_titled"), skip("1", "running"), skip("3", "no_source")] }) });
  await go();
  assert.deepEqual(sent, [["POST", "/ui/api/chats/retitle", { account: "default", changes: [change("2")], confirm: true }]]);
  assert.match(panel.textContent, /Renamed 1 of 1 chat/);
  assert.match(panel.querySelector("tbody").textContent, /New <img> 2/);
});

test("nothing to rename: explain exclusions, no confirmation", async (t) => {
  const reasons = ["already_titled", "titles_off", "no_source", "unchanged", "running", "changed", "invalid_id"];
  const { ask, sent } = await open(t, many(reasons.length), { preview: ({ ids }) => ({ skipped: ids.map((id) => skip(id, reasons[id])) }) });
  const question = await ask();
  for (const words of [/nothing to rename/i, /already has a title/i, /QWEN_PROXY_CHAT_TITLE/, /saved request/i, /same title/i, /in use/, /changed/, /chat id/]) assert.match(question.textContent, words);
  assert.equal(button(question, "Rename"), undefined);
  assert.deepEqual(sent, []);
});

test("Forget-only chats are never offered", async (t) => {
  const { action, find } = await open(t, [row("a", work, { prunable: false }), row("b", work, { reason: "running" })]);
  assert.equal(action.disabled, true);
  assert.equal(find("Forget locally").disabled, false);
});

test("a delayed preview can be closed without bringing back the dialog or starting the next batch", async (t) => {
  let release;
  const { ask, checks, sent } = await open(t, many(201), { preview: () => new Promise((resolve) => { release = resolve; }) });
  const loading = await ask();
  assert.equal(button(loading, "Rename"), undefined);
  button(loading, "Cancel").click();
  release();
  await settle();
  assert.equal(dialog(), null);
  assert.equal(checks.length, 1);
  assert.deepEqual(sent, []);
});

for (const wrong of [{ account: work }, { changes: [change("foreign")] }, { changes: [change("0"), change("0")] }, { changes: [{ ...change("0"), proof: null }] }]) {
  test(`a mismatched preview cannot be confirmed: ${JSON.stringify(wrong)}`, async (t) => {
    const { ask } = await open(t, many(1), { preview: () => ({ changes: [change("0")], ...wrong }) });
    const question = await ask();
    assert.match(question.textContent, /could not preview/i);
    assert.equal(button(question, "Rename"), undefined);
  });
}

test("a partial stop includes skipped and unconfirmed chats once; skips the next batch of this account, not the next account", async (t) => {
  const { go, panel, checks, sent } = await open(t, [...many(201), row("other", work)], {
    apply: ({ account, changes }) => account === work ? null : { renamed: ["0"], failed: [skip("1", "unconfirmed")],
      skipped: [skip("2", "changed"), ...changes.slice(3).map(({ id }) => skip(id, "stopped"))], stopped: { reason: "captcha", message: "captcha" } },
  });
  await go();
  assert.deepEqual(checks.map(([, , body]) => body.ids.length), [200, 1, 1]);
  assert.deepEqual(sent.map(([, , body]) => [body.account, body.changes.length]), [["default", 200], [work, 1]]);
  for (const words of [/Renamed 2 of 202 chats/, /default.*198 skipped.*1 unconfirmed.*1 not sent/, /changed/, /captcha.*Chrome window for default/, /work.*Renamed 1 of 1 chat/]) assert.match(panel.textContent, words);
});

test("Stop waits for the current batch; cleanup and selection actions stay disabled until its answer", async (t) => {
  let release;
  const { go, panel, find, sent, page } = await open(t, many(201), { apply: () => new Promise((resolve) => { release = resolve; }) });
  await go();
  assert.equal(dialog(), null);
  assert.equal(page.retitling(), true);
  assert.equal(panel.querySelector(".clean .btn-danger").disabled, true);
  find("Select all shown").click();
  for (const name of ["Preview titles", "Delete at Qwen", "Forget locally"]) assert.equal(find(name).disabled, true);
  panel.querySelector(".retitle button").click();
  release();
  await settle();
  assert.equal(sent.length, 1);
  assert.equal(page.retitling(), false);
  assert.match(panel.textContent, /Renamed 200 of 201 chats.*1 not sent/);
  assert.equal(panel.querySelector(".clean .btn-danger").disabled, false);
});

for (const mode of ["network", "short"]) {
  test(`${mode} answer: no retry or claim of success, later accounts not sent`, async (t) => {
    const { go, panel, sent } = await open(t, [row("a"), row("b", work)], { apply: () => {
      if (mode === "network") throw new TypeError("disconnected");
      return { renamed: [] };
    } });
    await go();
    assert.equal(sent.length, 1);
    assert.match(panel.textContent, /default.*1 unconfirmed.*work.*1 not sent/);
  });
}

test("a stop in the preview names the account; only the next account can be confirmed", async (t) => {
  const { ask, sent } = await open(t, [row("a"), row("b", work)], {
    preview: ({ account }) => account === work ? null : { skipped: [skip("a", "stopped")], stopped: { reason: "closed", message: null } },
  });
  const question = await ask();
  assert.match(question.textContent, /default.*Chrome is not open.*work.*New <img> b/);
  assert.equal(question.querySelector("a").getAttribute("href"), "#accounts");
  button(question, "Rename 1 chat").click();
  await settle();
  assert.deepEqual(sent.map(([, , body]) => body.account), [work]);
});

test("the confirmation never carries over to another server after a token refusal", async (t) => {
  const { go, sent, panel } = await open(t, [row("a"), row("b", work)], { apply: () => Response.json({ error: { code: "bad_ui_token", message: "New server" } }, { status: 403 }) });
  await go();
  assert.equal(sent.length, 1);
  assert.match(panel.querySelector(".retitle").textContent, /preview again.*work.*1 not sent/i);
});

test("a refused request and a rename without confirmation have different outcomes", async (t) => {
  const { go, panel } = await open(t, [row("a"), row("b", work)], {
    apply: ({ account }) => account === work ? { failed: [skip("b", "unconfirmed")] } : Response.json({ detail: "unknown account" }, { status: 400 }),
  });
  await go();
  assert.match(panel.querySelector(".retitle").textContent, /default.*1 skipped.*unknown account.*work.*1 unconfirmed.*Check Qwen before trying again/i);
});

test("when all renames took but the record was not saved, warn even though the count is complete", async (t) => {
  const { go, panel } = await open(t, many(1), { apply: () => ({ renamed: ["0"], stopped: { reason: "error", message: "Could not save the record" } }) });
  await go();
  const result = panel.querySelector(".retitle .clean-outcome");
  assert.match(result.textContent, /Renamed 1 of 1 chat.*Could not save the record/);
  assert.ok(result.classList.contains("is-bad"));
});

test("fresh #chats: renaming warns before restart and blocks installation", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const data = listing([row("a")]);
  const calls = await loadDashboard(t, { session: { token: "t" }, status: { server: {}, health: {} }, usage: { updated_at: new Date().toISOString() },
    update: { enabled: true, behind: 1 }, desktop: { id: "one", available: true, update: { offer: {
      installed: "a".repeat(40), sha: "b".repeat(40), expires: Date.now() / 1000 + 60, offer: "first" } } },
    control: { id: "one", restart: { possible: true }, running_requests: 0, signing_in: [], waiting: [{ key: "QWEN_PORT", label: "Port" }], after: { url: "/ui" }, put_back: [] },
    "chats?account=all": data, "chats?older_than=7d&account=all": data, preview: { account: "default", changes: [change("a")], skipped: [], stopped: null } }, "#chats");
  const before = globalThis.fetch;
  let finish;
  globalThis.fetch = (url, opts) => url.endsWith("/retitle") ? new Promise((resolve) => { finish = () => resolve(Response.json({ account: "default", renamed: ["a"], skipped: [], failed: [] })); }) : before(url, opts);
  await settle();
  const panel = document.getElementById("panel-chats");
  button(panel, "Select all shown").click();
  button(panel, "Preview titles").click();
  await settle();
  button(dialog(), "Rename").click();
  await settle();
  button(document.getElementById("banner-restart"), "Restart now").click();
  await settle();
  assert.match(dialog().textContent, /chats are being renamed/i);
  assert.ok(!calls.some(([, url]) => url.endsWith("/restart")));
  button(dialog(), "Cancel").click();
  document.querySelector(".update-notice").click();
  await settle();
  button(dialog(), "Review update").click();
  await settle();
  assert.match(dialog().textContent, /chats are being renamed/i);
  assert.equal(button(dialog(), "Install update").disabled, true);
  button(dialog(), "Cancel").click();
  finish();
  await settle();
});
