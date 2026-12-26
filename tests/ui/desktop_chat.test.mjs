import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));

test("even a verified update waits for Reload when the only input is the Chat key", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const offer = { installed: "d".repeat(40), sha: "a".repeat(40), expires: Date.now() / 1000 + 60, offer: "one" };
  const control = { id: "first", restart: { possible: true }, waiting: [], put_back: [], running_requests: 0, signing_in: [], after: { moves: false, url: "http://localhost/ui" } };
  const answers = { control, desktop: { id: "first", available: true, update: { offer } }, session: { token: "one" }, usage: { updated_at: new Date().toISOString() },
    models: { data: [] }, update: { enabled: true, behind: 1 }, install: { id: "first", after: control.after } };
  const calls = await loadDashboard(t, answers, "#chat");
  let reloads = 0;
  location.reload = () => { reloads++; };
  await settle();
  assert.ok(!calls.some(([, url]) => url.endsWith("/desktop")));
  document.getElementById("chat-key").value = "SECRET";
  document.querySelector(".update-notice").click();
  await settle();
  const question = () => document.querySelectorAll("dialog[open]").at(-1);
  const press = async (scope, text) => {
    scope.querySelectorAll("button").find((b) => !b.hidden && b.textContent === text).click();
    await settle();
  };
  await press(question(), "Review update…");
  assert.match(question().textContent, /Chat tab/);
  assert.doesNotMatch(question().textContent, /SECRET/);
  await press(question(), "Install update");
  answers.control = { ...control, id: "second" };
  answers.update = { installed: { commit: offer.sha } };
  t.mock.timers.tick(6000);
  await settle();
  assert.equal(reloads, 0);
  const bar = document.getElementById("banner-install");
  assert.match(bar.textContent, /Update installed.*Chat tab/);
  assert.doesNotMatch(bar.textContent, /SECRET/);
  await press(bar, "Reload");
  assert.equal(reloads, 1);
});
