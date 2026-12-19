// Dashboard heartbeat and local clock only. No real session, verification or network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const { watchWebCooldown } = await load("limits.js");
const now = Date.parse("2026-12-18T13:00:00Z");

test("web cooldown stops ticking on expiry or cancellation, and catches up after hiding", (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["Date", "setInterval"], now });
  const seen = [];
  const show = (left) => seen.push(left);
  const stop = watchWebCooldown(4, show);
  clock.tick(1000);
  stop();
  clock.tick(1000);
  assert.deepEqual(seen, ["0:04", "0:03"]);
  watchWebCooldown(60.1, show);
  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  clock.tick(60000);
  assert.equal(seen.at(-1), "1:01");
  document.hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  clock.tick(1000);
  clock.tick(5000);
  assert.deepEqual(seen.slice(2), ["1:01", "0:01", "now"]);
  for (const value of [0, -1, null, NaN]) assert.equal(watchWebCooldown(value, show), null);
  clock.tick(1000);
  assert.deepEqual(seen.slice(5), ["now", "now", null, null]);
});

test("the heartbeat refreshes just the web cooldown and restores pending and idle states", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["Date", "setTimeout", "setInterval"], now });
  const health = { captcha: { blocked: { remaining: 65.2 }, remaining: 99 }, code: { remaining_pct: 0, reserve: 5 } };
  const calls = await loadDashboard(t, { session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() } });
  const slot = document.getElementById("banner-captcha");
  const tile = document.querySelectorAll(".tile").find((node) => node.querySelector("dt").textContent === "Captcha");
  const poll = async (ms) => {
    const before = calls.length;
    clock.tick(ms);
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(calls.slice(before), [["GET", "/ui/api/status"], ["GET", "/ui/api/requests?limit=60"]]);
  };
  assert.match(slot.textContent, /verification.*proxy's web session/i);
  assert.match(slot.textContent, /web sends.*locally/i);
  assert.match(slot.textContent, /Chrome.*different profile/);
  assert.match(slot.textContent, /proxy's Qwen tab.*if prompted/i);
  assert.match(slot.textContent, /Retry in 1:06/);
  assert.match(tile.textContent, /Web cooldown.*1:06/);
  assert.doesNotMatch(slot.textContent, /reload|503|exhausted|used up/i);
  const initial = calls.length;
  clock.tick(1000);
  assert.match(slot.textContent, /Retry in 1:05/);
  assert.equal(calls.length, initial);

  health.captcha.blocked.remaining = 1.2;
  health.code.exhausted_until = new Date(now + 60000).toISOString();
  await poll(4000);
  assert.match(slot.textContent, /Retry in 0:02/);
  assert.match(slot.textContent, /Qwen Code.*quota.*used up/i);
  clock.tick(1000);
  assert.match(tile.textContent, /0:01/);
  const beforeExpiry = calls.length;
  clock.tick(1000);
  assert.match(slot.textContent, /next web request can check/i);
  assert.doesNotMatch(slot.textContent, /unblocked|paused|retry in/i);
  assert.match(tile.textContent, /cooldown elapsed/i);
  assert.equal(calls.length, beforeExpiry, "expiry does not cause a request");

  health.captcha.blocked = {};
  health.code.exhausted_until = new Date(now - 1000).toISOString();
  await poll(3000);
  assert.doesNotMatch(slot.textContent, /used up|NaN|undefined|Retry in|elapsed/i);
  health.captcha.blocked.remaining = 30;
  await poll(5000);
  assert.match(slot.textContent, /Retry in 0:30/);
  health.captcha = { pending: true, remaining: 10 };
  await poll(5000);
  clock.tick(1000);
  assert.match(slot.textContent, /gives up in 10 s/);
  assert.match(tile.textContent, /Waiting for you/);
  assert.doesNotMatch(slot.textContent, /cooldown|profile|retry in/i);
  health.captcha.solver = { solving: true };
  await poll(4000);
  assert.match(slot.textContent, /don't need to do anything/);
  assert.match(tile.textContent, /Solving the slider/);
  health.captcha = { blocked: { remaining: 30 } };
  await poll(5000);
  delete health.captcha;
  await poll(5000);
  clock.tick(1000);
  assert.equal(slot.textContent, "");
  assert.match(tile.textContent, /None pending/);
  assert.deepEqual(calls.filter(([method]) => method !== "GET"), []);
});
