// Work that /control cannot see: the Overview's Live check, a rename in progress and a draft on a hidden form.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));
const dialog = () => document.querySelectorAll("dialog[open]").at(-1);
const button = (root, text) => root.querySelectorAll("button").find((b) => b.textContent === text && !b.hidden);
const press = async (root, text) => {
  const node = button(root, text);
  assert.ok(node && !node.disabled, text);
  node.click();
  await settle();
};
const $ = (id) => document.getElementById(id);

test("work across tabs at restart and update", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  const offer = { installed: "a".repeat(40), sha: "b".repeat(40), expires: Date.now() / 1000 + 300, offer: "one" };
  const live = { id: "run", state: "running", lines: ["PRIVATE"], check: "all", terms: "Terms", checks: [{ name: "all", title: "Try both" }] };
  const answers = {
    session: { token: "t" }, status: {}, usage: { updated_at: new Date().toISOString() }, "live-check": live,
    desktop: { id: "one", available: true, update: { offer } }, update: { enabled: true, behind: 1 },
    control: { id: "one", restart: { possible: true }, waiting: [], put_back: [], running_requests: 0, signing_in: [] },
    settings: { locked_note: "Only for experts", groups: [{ name: "Local assistance", settings: [{ key: "QWEN_PROXY_MLX_MODE", label: "Mode", kind: "str", input: "text", value: "off", default: "off" }] }] },
    "local-model": { changeable: true, managed: { possible: false }, settings: { mode: "off", review: "off" }, state: "off" },
  };
  const calls = await loadDashboard(t, answers);
  await settle();
  const overview = $("panel-status");
  const visit = async (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
    await settle();
  };
  async function review(pattern, blocked) {
    document.querySelector(".update-notice").click();
    await settle();
    await press(dialog(), "Review update…");
    const question = dialog();
    await press(question, "Cancel");
    assert.match(question.textContent, pattern);
    assert.doesNotMatch(question.textContent, /PRIVATE/);
    assert.equal(button(question, "Install update").disabled, blocked);
  }

  await t.test("a running check still matters off Overview; returning reads both the check and app again", async () => {
    await press(overview, "Live check");
    await visit("#settings/models");
    const reads = (name) => calls.filter(([, path]) => path.endsWith(name)).length;
    const before = reads("/live-check");
    t.mock.timers.tick(3000);
    await settle();
    assert.equal(reads("/live-check"), before);
    await review(/live check/i, true);
    const apps = reads("/desktop");
    await visit("#status");
    assert.ok(reads("/desktop") > apps && reads("/live-check") > before);
    await press(overview, "Restart now");
    assert.match(dialog().textContent, /live check/i);
    await press(dialog(), "Cancel");
  });

  await t.test("a finished report is named, not copied into the update question", async () => {
    answers["live-check"] = { ...live, state: "done", report: "PRIVATE REPORT" };
    await visit("#settings/models");
    await visit("#status");
    await review(/live check report/i, false);
  });

  await t.test("an edit to a local server stays unsaved even after switching back to Off", async () => {
    answers["live-check"] = { ...live, state: "idle", lines: [], check: null };
    await visit("#settings/models");
    $("mlx-mode-external").dispatchEvent(new Event("change"));
    $("mlx-model-id").value = "PRIVATE MODEL";
    $("mlx-model-id").dispatchEvent(new Event("input"));
    $("mlx-mode-off").dispatchEvent(new Event("change"));
    await visit("#status");
    await review(/local model in Settings/, false);
    await press(overview, "Restart now");
    assert.match(dialog().textContent, /local model in Settings/);
    assert.doesNotMatch(dialog().textContent, /PRIVATE/);
    await press(dialog(), "Cancel");
    assert.deepEqual(calls.filter(([method]) => method === "POST"), []);
    $("mlx-model-id").value = "";
    $("mlx-model-id").dispatchEvent(new Event("input"));
  });

  await t.test("a fast restart without an offline heartbeat still allows copying a changed report", async () => {
    let reloads = 0;
    location.reload = () => { reloads++; };
    answers["live-check"] = { ...live, state: "done", report: "First report" };
    const refresh = () => press($("live-check"), "Refresh");
    await refresh();
    await press(overview, "Restart now");
    assert.match(dialog().textContent, /Live check report/);
    await press(dialog(), "Restart now");
    answers["live-check"] = { ...live, state: "done", report: "Changed report" };
    await refresh();
    answers.control = { ...answers.control, id: "two" };
    answers["live-check"] = { ...live, id: "new", state: "idle", lines: [], check: null };
    t.mock.timers.tick(1000);
    await settle();
    assert.equal(reloads, 0);
    assert.match($("banner-restart").textContent, /Reload.*Live check report/);
    assert.doesNotMatch($("live-check").textContent, /PRIVATE/);
    assert.match($("live-check").textContent, /Changed report/);
  });
});
