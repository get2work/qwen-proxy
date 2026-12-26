import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));

test("fresh Logs: last app failure is text outside the log; the update notice works here too", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const offer = { installed: "d".repeat(40), sha: "a".repeat(40), expires: Date.now() / 1000 + 60, offer: "one" };
  const control = { id: "first", restart: { possible: true }, waiting: [], put_back: [], running_requests: 0, signing_in: [], after: { moves: false, url: "http://localhost/ui" } };
  const desktop = { id: "first", available: true, update: { offer, message: "Ready" }, crash: {
    at: "2025-07-01T02:01:00Z", message: "Startup failed (<TypeError>).", raw: "SECRET" } };
  const answers = { control, desktop, session: { token: "one" }, usage: { updated_at: new Date().toISOString() }, logs: { lines: [], next: 0 },
    update: { enabled: true, behind: 1 }, install: { id: "first", after: control.after } };
  const calls = await loadDashboard(t, answers, "#logs");
  let reloads = 0;
  location.reload = () => { reloads++; };
  await settle();
  const panel = document.getElementById("panel-logs");
  assert.match(panel.textContent, /2025.*Startup failed \(<TypeError>\)/);
  assert.doesNotMatch(panel.textContent, /SECRET/);
  assert.equal(panel.querySelector("typeerror"), null);
  assert.doesNotMatch(panel.querySelector(".log-view").textContent, /Startup failed/);
  document.querySelector(".update-notice").click();
  await settle();
  const press = async (text) => {
    document.querySelectorAll("dialog[open]").at(-1).querySelectorAll("button").find((b) => !b.hidden && b.textContent === text).click();
    await settle();
  };
  await press("Review update…");
  await press("Install update");
  assert.deepEqual(calls.filter(([method]) => method === "POST"), [["POST", "/ui/api/desktop/install"]]);
  assert.equal(reloads, 0);
  answers.control = { ...control, id: "second" };
  answers.update = { installed: { commit: offer.sha } };
  answers.session = { token: "two" };
  t.mock.timers.tick(6000);
  await settle();
  assert.ok(calls.filter(([, url]) => url.endsWith("/session")).length >= 2);
  assert.equal(location.hash, "#logs");
  assert.equal(reloads, 1);
});
