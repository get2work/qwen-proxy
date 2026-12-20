// Same dashboard instance throughout: back/forward dispatch hashchange, replaceState does not.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
async function navigate(hash) {
  location.hash = hash;
  window.dispatchEvent(new Event("hashchange"));
  await idle();
}

test("dashboard work across verification navigation", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["Date", "setTimeout", "setInterval"], now: Date.now() });
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  const session = new Response();
  let release;
  session.text = () => new Promise((resolve) => { release = () => resolve('{"token":"stub"}'); });
  const fresh = { updated_at: new Date().toISOString() };
  const responses = { session, status: { health: {} }, usage: {}, refresh: fresh };
  const calls = await loadDashboard(t, responses);
  const refreshes = () => fetch.mock.calls.filter(({ arguments: [url] }) => url === "/ui/api/usage/refresh");
  const polls = (from) => calls.slice(from).map(([, url]) => url.split("/").at(-1))
    .filter((name) => ["usage", "code", "update"].includes(name)).sort();

  await t.test("a stale cache cannot start a refresh when the session arrives on #verify", async () => {
    assert.ok(calls.some(([, url]) => url === "/ui/api/usage"));
    assert.equal(refreshes().length, 0);
    await navigate("#verify");
    release();
    await idle();
    assert.equal(refreshes().length, 0);
  });

  await t.test("back to #verify closes the palette before Enter can run a dashboard command", async (t) => {
    await navigate("#status");
    assert.equal(refreshes().at(-1).arguments[1].body, "{}", "stale usage refreshes on the dashboard");
    responses.usage = fresh;
    document.dispatchEvent(new Event("keydown", { key: "k", ctrlKey: true }));
    const palette = document.querySelector("dialog.palette");
    assert.ok(palette.open);
    t.after(() => { if (palette.open) palette.close(); });
    const input = palette.querySelector("input");
    const start = calls.length;
    await navigate("#verify");
    assert.ok(document.activeElement === document.getElementById("verify"));
    input.dispatchEvent(new Event("keydown", { key: "Enter" }));
    await idle();
    assert.equal(location.hash, "#verify");
    assert.equal(palette.open, false);
    assert.deepEqual(polls(start), []);
    await navigate("#status");
    assert.deepEqual(polls(start), ["code", "update", "usage"]);
  });

  await t.test("replaceState exit resumes immediate and periodic polls", async () => {
    await navigate("#verify");
    const start = calls.length;
    document.getElementById("tab-status").click();
    await idle();
    assert.equal(location.hash, "#status");
    assert.deepEqual(polls(start), ["code", "update", "usage"]);
    const resumed = calls.length;
    clock.tick(300000);
    await idle();
    assert.deepEqual(polls(resumed), ["code", "update", "usage"]);
  });

  await t.test("explicit Read again still works and a normal dialog closes on verification", async () => {
    await navigate("#status");
    responses.usage = { updated_at: new Date().toISOString() };
    const strip = document.querySelector(".usage-strip");
    strip.focus();
    strip.click();
    const dialog = document.querySelector("dialog");
    const before = refreshes().length;
    dialog.querySelectorAll("button").find((button) => button.textContent === "Read again").click();
    await idle();
    assert.equal(refreshes().length, before + 1);
    assert.deepEqual(JSON.parse(refreshes().at(-1).arguments[1].body), { refresh: true });
    // Native close events run later than close(), after the new page has focus.
    dialog.close = () => { dialog.open = false; };
    await navigate("#verify");
    assert.equal(dialog.open, false);
    dialog.dispatchEvent(new Event("close"));
    assert.ok(document.activeElement === document.getElementById("verify"));
  });
});
