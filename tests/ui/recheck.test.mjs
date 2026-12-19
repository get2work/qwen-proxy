// Only a click on the blocked banner may request a recheck. No browser or live endpoint.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));

function delayed(data) {
  const response = Response.json(data);
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  response.text = async () => {
    await ready;
    return JSON.stringify(data);
  };
  return { response, release };
}

test("Recheck proxy tab is manual, single-flight and only reports local state", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["setInterval", "setTimeout", "Date"], now: Date.now() });
  const health = { captcha: { blocked: { remaining: 180 } } };
  const responses = { session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() } };
  const calls = await loadDashboard(t, responses);
  const slot = document.getElementById("banner-captcha");
  const button = slot.querySelectorAll("button").find((node) => node.textContent === "Recheck proxy tab");
  assert.ok(button && !button.hidden);
  assert.match(slot.textContent, /Show the browser/);
  const poll = async () => {
    clock.tick(5000);
    await idle();
  };
  await poll();
  assert.deepEqual(calls.filter(([method]) => method !== "GET"), []);
  const click = async (result, expected) => {
    const start = calls.length;
    responses.recheck = result;
    button.click();
    assert.equal(button.disabled, true);
    button.dispatchEvent(new Event("click"));
    await idle();
    assert.equal(button.disabled, false);
    assert.deepEqual(calls.slice(start), [
      ["POST", "/ui/api/captcha/recheck"], ["GET", "/ui/api/status"], ["GET", "/ui/api/requests?limit=60"],
    ]);
    assert.match(slot.textContent, expected);
  };
  health.captcha.blocked.remaining = 1;
  await click({ state: "cooldown" }, /cooldown is still active/i);
  clock.tick(1000);
  assert.doesNotMatch(slot.textContent, /still active/i);
  health.captcha.blocked.remaining = 30;
  await click({ state: "verification" }, /verification is still required/i);
  await click({ state: "unavailable" }, /could not check/i);
  await click({ state: "constructor" }, /could not check/i);
  await click(Response.json({ detail: "error" }, { status: 500 }), /could not check/i);
  health.captcha = {};
  await click({ state: "clear" }, /no local cooldown/i);
  assert.match(slot.textContent, /next web request can check/i);
  assert.doesNotMatch(slot.textContent, /unblocked|will work|Retry in/i);
  assert.equal(button.isConnected, false);
  const before = calls.length;
  button.click();
  await idle();
  assert.equal(calls.length, before, "a stale button cannot recheck");
  slot.querySelector("button").click();
  assert.equal(slot.textContent, "", "the result can be dismissed");
  health.captcha = { pending: true };
  await poll();
  assert.ok(!button.isConnected || button.hidden);
  assert.doesNotMatch(slot.textContent, /no local cooldown/i);
  const tile = document.querySelectorAll(".tile").find((node) => node.querySelector("dt").textContent === "Captcha");
  await t.test("a late clear cannot dismiss a replacement cooldown even while the refresh is pending", async () => {
    health.captcha = { blocks: 1, blocked: { since: 100, remaining: 180 } };
    await poll();
    const clear = delayed({ state: "clear" });
    responses.recheck = clear.response;
    button.click();
    await idle();
    health.captcha = { blocks: 2, blocked: { since: 110, remaining: 296 } };
    await poll();
    assert.match(slot.textContent, /Retry in 4:56/);
    const fresh = delayed({ health });
    responses.status = fresh.response;
    clear.release();
    await idle();
    const banner = slot.textContent;
    const overview = tile.textContent;
    fresh.release();
    await idle();
    assert.match(banner, /Retry in 4:56/);
    assert.doesNotMatch(banner, /no local cooldown|checking the proxy/i);
    assert.match(overview, /Web cooldown.*4:56/);
  });

  await t.test("a clear invalidates an outstanding status read and queues a fresh one", async () => {
    const stale = delayed({ health: { captcha: { blocks: 2, blocked: { since: 110, remaining: 180 } } } });
    responses.status = stale.response;
    await poll();
    assert.deepEqual(calls.at(-1), ["GET", "/ui/api/status"]);
    const fresh = delayed({ health: { captcha: {} } });
    responses.status = fresh.response;
    responses.recheck = { state: "clear" };
    const start = calls.length;
    button.click();
    await idle();
    const afterClear = tile.textContent;
    stale.release();
    await idle();
    const banner = slot.textContent;
    const overview = tile.textContent;
    fresh.release();
    await idle();
    assert.match(banner, /no local cooldown/i);
    assert.doesNotMatch(banner + overview + afterClear, /retry in|web cooldown/i);
    assert.deepEqual(calls.slice(start), [
      ["POST", "/ui/api/captcha/recheck"], ["GET", "/ui/api/status"], ["GET", "/ui/api/requests?limit=60"],
    ]);
    assert.match(tile.textContent, /None pending/);
  });
  const posts = fetch.mock.calls.filter(({ arguments: [, options] }) => options.method === "POST");
  assert.equal(posts.length, 8);
  for (const { arguments: [url, options] } of posts) {
    assert.equal(url, "/ui/api/captcha/recheck");
    assert.equal(options.headers["X-QP-Token"], "stub");
  }
});
