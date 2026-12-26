// Fresh Overview. The status heartbeat can bring back the page before installation is verified.
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));
const press = async (text) => {
  const button = document.querySelectorAll("button").find((b) => b.textContent === text && !b.hidden && !b.disabled);
  assert.ok(button, text);
  button.click();
  await settle();
};

test("an install keeps a finished report for copying after reconnect, not its directions", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const offer = { installed: "a".repeat(40), sha: "b".repeat(40), expires: Date.now() / 1000 + 300, offer: "one" };
  const live = { id: "run", state: "done", lines: ["PRIVATE"], report: "Report A", check: "restart", restart_ready: true,
    terms: "Terms", checks: [{ name: "all", title: "Try both" }] };
  const answers = {
    session: { token: "t" }, status: {}, usage: { updated_at: new Date().toISOString() }, "live-check": live,
    desktop: { id: "one", available: true, update: { offer } }, update: { enabled: true, behind: 1 }, install: { id: "one" },
    control: { id: "one", restart: { possible: true }, waiting: [], put_back: [], running_requests: 0, signing_in: [] },
  };
  const calls = await loadDashboard(t, answers);
  const copies = [];
  navigator.clipboard = { writeText: (text) => copies.push(text) };
  t.after(() => delete navigator.clipboard);
  let reloads = 0;
  location.reload = () => { reloads++; };
  const panel = document.getElementById("live-check");
  await press("Live check");
  assert.match(panel.textContent, /PRIVATE.*choose after-restart/);
  await press("Review update…");
  assert.match(document.querySelector("dialog").textContent, /Live check report/);
  await press("Install update");
  const online = globalThis.fetch;
  globalThis.fetch = () => Promise.reject(new Error("down"));
  t.mock.timers.tick(5000);
  await settle();
  globalThis.fetch = online;
  answers.control = { ...answers.control, id: "two" };
  answers["live-check"] = { ...live, id: "new", state: "idle", check: null, lines: [], report: null, restart_ready: false };
  answers.update = { installed: { commit: offer.sha } };
  t.mock.timers.tick(5000);
  await settle();
  assert.equal(reloads, 0);
  assert.match(document.getElementById("banner-install").textContent, /Update installed.*Live check report/);
  assert.match(panel.textContent, /Earlier report.*Report A/);
  assert.doesNotMatch(panel.textContent, /PRIVATE|choose after-restart/);
  await press("Copy report");
  assert.deepEqual(copies, ["Report A"]);
  answers["live-check"] = { ...live, id: "other", check: "all", lines: [], report: "Report B", restart_ready: false };
  panel.querySelectorAll("button").find((b) => b.textContent === "Refresh").click();
  await settle();
  assert.match(panel.textContent, /Report A/);
  assert.match(panel.textContent, /Report B/);
  answers["live-check"] = { ...answers["live-check"], report: "Report A" };
  panel.querySelectorAll("button").find((b) => b.textContent === "Refresh").click();
  await settle();
  assert.equal(panel.querySelectorAll("pre").filter((node) => node.textContent === "Report A").length, 1);
  assert.deepEqual(calls.filter(([method]) => method === "POST"), [["POST", "/ui/api/desktop/install"]]);
  await press("Reload");
  assert.equal(reloads, 1);
});
