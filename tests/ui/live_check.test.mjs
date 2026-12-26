// Live checks over a fake API and clock, then from a fresh Overview.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const { createStatus } = await load("status.js");
const { el } = await load("dom.js");
const idle = { id: "before", check: null, state: "idle", question: null, lines: [], report: null,
  terms: "Qwen could restrict or close any of them.", checks: ["look", "chrome", "all", "restart", "after-restart", "move", "code", "summary", "undo"].map((name) => ({ name, title: `Try ${name}` })) };
const running = { ...idle, id: "run-1", state: "running", check: "all" };
const asking = { ...running, state: "asking", lines: ["For you <img>\nprivate", "Cost: 2 messages"],
  question: { id: "first", text: "Go on?", choices: [{ value: "yes", label: "Send messages" }, { value: "no", label: "No" }] } };
const done = { ...running, state: "done", lines: asking.lines, report: "look: PASSED\nall: NOT PROVEN <b>" };
const accounts = { browser: [{ id: "default", default: true }, { id: "one", label: "Spare" }, { id: "two", label: "Two" }, { id: "off", enabled: false }] };
const flush = () => new Promise((resolve) => setImmediate(resolve));
const button = (root, label) => root.querySelectorAll("button").find((b) => b.textContent === label);
const click = async (root, label) => {
  const b = button(root, label);
  assert.ok(b && !b.closest("[hidden]") && !b.disabled, `cannot click ${label}`);
  b.click();
  await flush();
};
const choose = (select, value) => {
  select.value = value;
  select.dispatchEvent(new Event("change"));
};

async function page(t, state = idle) {
  document.hidden = false;
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = { reads: 0, state, writes: [], reply: () => running };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = url.slice("/ui/api/".length);
    if (path === "session") return Response.json({ token: "token" });
    if (path === "accounts") return Response.json(accounts);
    if (options.method === "POST") {
      server.writes.push([path, JSON.parse(options.body), options.headers["X-QP-Token"]]);
      const data = await server.reply();
      if (!(data instanceof Response)) server.state = data;
      return data instanceof Response ? data : Response.json(data);
    }
    assert.equal(path, "live-check");
    server.reads++;
    const data = await server.state;
    return data instanceof Response ? data : Response.json(data);
  });
  const root = el("section");
  document.body.append(root);
  const status = createStatus(root, { refresh() {} });
  t.after(() => { status.hide(); document.body.replaceChildren(); });
  status.update({});
  status.show();
  await click(root, "Live check");
  return { server, status, root, panel: root.querySelector(".live-check"), tick: async () => { t.mock.timers.tick(2100); await flush(); } };
}

test("only confirm starts; the choice is by id, not label; restart is two explicit checks", async (t) => {
  const { panel, server } = await page(t);
  const pick = panel.querySelector("#live-step");
  const second = panel.querySelector("#live-second");
  assert.deepEqual(second.options.map((option) => option.value), ["", "one", "two"]);
  choose(second, "two");
  choose(pick, "move");
  await click(panel, "Review check");
  const dialog = document.querySelector("dialog");
  assert.ok(dialog.textContent.includes(idle.terms));
  assert.match(dialog.textContent, /Two/);
  assert.match(dialog.textContent, /close other/i);
  assert.match(dialog.textContent, /uploads/);
  assert.equal(document.activeElement.textContent, "Cancel");
  await click(dialog, "Cancel");
  choose(pick, "after-restart");
  assert.match(panel.textContent, /same account/i);
  await click(panel, "Review check");
  assert.deepEqual(server.writes, []);
  await click(document, "Start check");
  assert.deepEqual(server.writes, [["live-check/start", { id: "before", check: "after-restart", second: "two", confirm: true }, "token"]]);
});

test("a question keeps focus across polls, posts once, ignores old reads and old choices", async (t) => {
  const { panel, status, server, tick } = await page(t, asking);
  assert.match(panel.textContent, /<img>\nprivate.*Cost: 2 messages.*Go on\?/s);
  assert.equal(panel.querySelector("img"), null);
  const send = button(panel, "Send messages");
  send.focus();
  await tick();
  assert.equal(document.activeElement, send);
  assert.equal(button(panel, "Send messages"), send);
  const late = Promise.withResolvers();
  server.state = late.promise;
  await tick();
  server.reply = () => ({ ...asking, question: { id: "second", text: "See it?", choices: [{ value: "unknown", label: "I cannot say" }] } });
  send.click(); send.click();
  await flush();
  late.resolve(asking);
  await flush();
  send.click();
  await flush();
  assert.ok(!button(panel, "Send messages"));
  assert.ok(button(panel, "I cannot say"));
  assert.deepEqual(server.writes, [["live-check/answer", { id: "run-1", question: "first", answer: "yes" }, "token"]]);
  status.hide();
  const reads = server.reads;
  await tick();
  assert.equal(server.reads, reads);
  server.state = running;
  status.show();
  await flush();
  assert.equal(button(panel, "I cannot say"), undefined);
  server.reply = () => ({ ...running, state: "stopping" });
  await click(panel, "Stop check");
  assert.deepEqual(server.writes[1], ["live-check/cancel", { id: "run-1" }, "token"]);
  server.state = { ...done, state: "cancelled" };
  await tick();
  assert.match(panel.textContent, /Stopped|Cancelled/);
  assert.match(panel.textContent, /undo/);
});

test("a stale question reads the fresh result, copy and its fallback hold only the safe report", async (t) => {
  const { server, panel } = await page(t, asking);
  server.state = done;
  server.reply = () => Response.json({ error: { message: "Already answered" } }, { status: 409 });
  await click(panel, "No");
  assert.equal(button(panel, "No"), undefined);
  assert.match(panel.textContent, /Already answered/);
  assert.ok(panel.textContent.includes(done.report));
  assert.equal(panel.querySelector("b"), null);
  const copied = [];
  navigator.clipboard = { writeText: (text) => copied.push(text) };
  t.after(() => delete navigator.clipboard);
  await click(panel, "Copy report");
  assert.deepEqual(copied, [done.report]);
  delete navigator.clipboard;
  await click(panel, "Copy report");
  assert.equal(panel.querySelector("textarea").value, done.report);
  assert.equal(server.writes.length, 1);
});

test("unavailable live checks can be read again without starting, and missing terms cannot be accepted", async (t) => {
  const { server, panel } = await page(t, Response.json({}, { status: 404 }));
  assert.match(panel.textContent, /update/i);
  server.state = { ...idle, terms: "" };
  await click(panel, "Refresh");
  assert.equal(button(panel, "Review check"), undefined);
  server.state = done;
  await click(panel, "Refresh");
  assert.match(panel.textContent, /NOT PROVEN/);
  assert.deepEqual(server.writes, []);
});

test("the Code check doesn't send an unrelated browser choice; a lost reply is read back, never retried", async (t) => {
  const { server, panel } = await page(t);
  choose(panel.querySelector("#live-second"), "one");
  choose(panel.querySelector("#live-step"), "code");
  assert.ok(panel.querySelector("#live-second").disabled);
  await click(panel, "Review check");
  assert.match(document.querySelector("dialog").textContent, /weekly Agent limit/);
  server.reply = () => {
    server.state = { ...running, check: "code" };
    throw new Error("Connection lost");
  };
  await click(document, "Start check");
  assert.deepEqual(server.writes, [["live-check/start", { id: "before", check: "code", confirm: true }, "token"]]);
  assert.ok(button(panel, "Stop check"));
  assert.match(panel.textContent, /No reply/);
});

test("Refresh follows a check started in another tab until the report arrives, then stops polling", async (t) => {
  const { server, panel, tick } = await page(t);
  server.state = running;
  await click(panel, "Refresh");
  assert.match(panel.textContent, /Running/);
  server.state = asking;
  await tick();
  assert.ok(button(panel, "Send messages"));
  server.state = done;
  await tick();
  assert.ok(panel.textContent.includes(done.report));
  const reads = server.reads;
  await tick();
  assert.equal(server.reads, reads);
  assert.deepEqual(server.writes, []);
});

test("declining restart sends no continuation instructions, even with restart still selected", async (t) => {
  const { server, panel } = await page(t);
  choose(panel.querySelector("#live-step"), "restart");
  server.reply = () => ({ ...asking, check: "restart" });
  await click(panel, "Review check");
  await click(document, "Start check");
  server.reply = () => ({ ...done, check: "restart", report: "restart: NOT RUN (0 messages)", restart_ready: false });
  await click(panel, "No");
  assert.match(panel.textContent, /restart: NOT RUN/);
  assert.equal(panel.querySelector("#live-step").value, "restart");
  assert.doesNotMatch(panel.textContent, /After restarting|choose after-restart/i);
});

test("only the server can say a restart is ready, not the verdict or message count", async (t) => {
  const { panel } = await page(t, { ...done, check: "restart", report: "restart: PASSED (1 message)" });
  assert.doesNotMatch(panel.textContent, /choose after-restart/i);
});

test("a ready flag on any other check or a failed restart never suggests quitting", async (t) => {
  const { panel, server } = await page(t, { ...done, restart_ready: true });
  assert.doesNotMatch(panel.textContent, /choose after-restart/i);
  server.state = { ...done, check: "restart", state: "failed", restart_ready: true };
  await click(panel, "Refresh");
  assert.doesNotMatch(panel.textContent, /choose after-restart/i);
});

test("returning after a restart drops the old confirmation and doesn't send to the new server", async (t) => {
  const { server, status, panel } = await page(t, { ...done, check: "restart", restart_ready: true });
  assert.match(panel.textContent, /within an hour/i);
  await click(panel, "Review check");
  status.hide();
  server.state = { ...idle, id: "new" };
  status.show();
  await flush();
  assert.equal(document.querySelectorAll("dialog[open]").length, 0);
  assert.ok(!panel.textContent.includes(done.report));
  assert.deepEqual(server.writes, []);
});

// Last: app.js registers a connection listener that lives for the lifetime of the page.
test("Overview → Checks: opening Live check only reads; re-reading the account stays separate", async (t) => {
  const calls = await loadDashboard(t, { session: { token: "token" }, status: {}, usage: { updated_at: new Date().toISOString() }, accounts, "live-check": idle });
  const root = document.getElementById("panel-status");
  const checks = root.querySelector(".checks-card");
  assert.ok(!calls.some(([, path]) => path.includes("/live-check")));
  await click(checks, "Live check");
  assert.match(root.querySelector(".live-check").textContent, /Try look/);
  assert.ok(calls.some(([method, path]) => method === "GET" && path === "/ui/api/live-check"));
  await click(checks, "Re-read the account");
  assert.deepEqual(calls.filter(([method]) => method === "POST"), [["POST", "/ui/api/account/recheck"]]);
});
