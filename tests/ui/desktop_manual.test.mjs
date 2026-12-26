import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));
function shown(node) {
  for (; node; node = node.parentNode) if (node.hidden) return false;
  return true;
}
const button = (root, text) => root.querySelectorAll("button").find((b) => b.textContent === text && shown(b));

test("app without an offer: manual instructions on the Overview and notice, but no second update check", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const desktop = { id: "first", available: true, update: { message: "Check for updates.", offer: null } };
  const answers = { session: { token: "x" }, status: {}, usage: { updated_at: new Date().toISOString() }, desktop,
    update: { enabled: true, latest: { short: "bbbbbbb" }, behind: 3, command: "manual-command" },
    check: { ...desktop, update: { message: "This installation needs a manual update.", offer: null } } };
  const calls = await loadDashboard(t, answers);
  const overview = document.getElementById("panel-status");
  const copies = [];
  navigator.clipboard = { writeText: (text) => copies.push(text) };
  t.after(() => delete navigator.clipboard);
  button(overview, "Check for updates").click();
  await settle();
  answers.desktop = answers.check;
  document.querySelector(".update-notice").click();
  await settle();
  const dialog = document.querySelector("dialog");
  for (const place of [overview, dialog]) {
    const command = place.querySelector(".update-command");
    assert.match(place.textContent, /needs a manual update/);
    assert.ok(shown(command), "manual command can be reached");
    assert.equal(button(place, "Check now"), undefined);
    assert.equal(button(place, "Review update…"), undefined);
    const fold = command.closest("details");
    assert.ok(fold && !fold.open);
    assert.match(fold.textContent, /stop qwen-proxy/i);
    fold.open = true;
    button(fold, "Copy").click();
    await settle();
  }
  assert.deepEqual(copies, ["manual-command", "manual-command"]);
  // A disabled background check doesn't disable the separate app check.
  answers.update = { enabled: false, command: "manual-command" };
  t.mock.timers.tick(300000);
  await settle();
  assert.ok(shown(overview.querySelector(".update-command")));
  answers.check = { ...desktop, update: { offer: { installed: "a".repeat(40), sha: "b".repeat(40), offer: "v", expires: Date.now() / 1000 + 300 } } };
  button(dialog, "Check for updates").click();
  await settle();
  for (const place of [overview, dialog]) {
    assert.ok(button(place, "Review update…"));
    assert.ok(!shown(place.querySelector(".update-command")));
  }
  assert.deepEqual(calls.filter(([method, path]) => method === "POST" && path !== "/ui/api/usage/refresh").map(([, path]) => path), ["/ui/api/desktop/check", "/ui/api/desktop/check"]);
});
