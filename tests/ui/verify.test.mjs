// One bookmark, with subsequent view and visibility changes in the same SPA. No browser or network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
const statusRead = ["GET", "/ui/api/status"];
const focusWrite = ["POST", "/ui/api/captcha/focus"];
const recheckWrite = ["POST", "/ui/api/captcha/recheck"];

function delayed(data) {
  const response = Response.json(data);
  let release;
  response.text = () => new Promise((resolve) => { release = () => resolve(JSON.stringify(data)); });
  return { response, release: () => release() };
}

function visible(node) {
  for (let at = node; at; at = at.parentElement) if (at.hidden) return false;
  return node.isConnected;
}

function hide(hidden) {
  document.hidden = hidden;
  document.dispatchEvent(new Event("visibilitychange"));
}

async function navigate(link) {
  location.hash = link.href;
  window.dispatchEvent(new Event("hashchange"));
  await idle();
}

test("#verify shares the heartbeat and manual banner controls, without dashboard polling", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["Date", "setTimeout", "setInterval"], now: Date.now() });
  const first = delayed({ health: {} });
  const responses = { session: { token: "stub" }, status: first.response, usage: {} };
  const calls = await loadDashboard(t, responses, "#verify");
  const $ = (id) => document.getElementById(id);
  const page = $("verify");
  const heading = () => page.querySelector("h1").textContent;
  const buttons = () => page.querySelectorAll("button").filter(visible).map((node) => node.textContent);
  const button = (text) => page.querySelectorAll("button").find((node) => node.textContent === text);
  const focus = button("Show the browser");
  const recheck = button("Recheck proxy tab");
  const refresh = button("Refresh status");
  const back = page.querySelector('a[href="#status"]');
  const jump = page.querySelector('.verify-start').querySelector('a[target="_blank"]');
  const alerts = page.querySelector("details");
  const health = { captcha: { pending: false }, project: { name: "Private project" } };
  const tick = async (ms = 5000) => { clock.tick(ms); await idle(); };

  assert.equal(document.title, "Verification · qwen-proxy");
  assert.ok(visible(page) && !visible($("dashboard")) && !visible($("banner-captcha")));
  assert.ok(alerts && visible(alerts) && !alerts.open);
  assert.equal(alerts.querySelector("summary").textContent, "Phone alerts");
  alerts.open = true;
  const ntfy = alerts.querySelector("a");
  assert.equal(ntfy.href, "https://ntfy.sh/app");
  assert.equal(ntfy.getAttribute("target"), "_blank");
  assert.equal(ntfy.getAttribute("rel"), "noopener noreferrer");
  assert.equal(page.querySelectorAll("a").length, 3);
  assert.match(alerts.textContent, /mobile app.*subscribe.*same topic/i);
  assert.match(alerts.textContent, /iOS 16\.4\+.*Safari.*Add to Home Screen.*Android.*Chrome.*Firefox.*background notifications/);
  assert.match(alerts.textContent, /QWEN_PROXY_NTFY_URL.*QWEN_PROXY_NTFY_TARGET.*jump/);
  assert.ok(visible(back) && !visible(jump));
  assert.equal(page.querySelector("iframe, img, input, video, canvas, .tile, .banner"), null);
  assert.match(heading(), /Connecting/);
  assert.deepEqual(buttons(), []);
  first.release();
  await idle();
  assert.match(heading(), /unknown/);
  assert.deepEqual(buttons(), ["Refresh status"]);
  assert.deepEqual(calls, [["GET", "/ui/api/session"], statusRead]);
  responses.status = { health };
  refresh.click();
  assert.equal(refresh.disabled, true);
  await idle();
  assert.match(heading(), /No verification pending/);
  assert.deepEqual(buttons(), ["Refresh status"]);
  focus.click();
  recheck.click();
  health.captcha = { pending: true, remaining: 99 };
  await tick();
  assert.match(heading(), /Waiting for you/);
  assert.ok(visible(alerts) && alerts.open, "status polls preserve the open instructions");
  assert.doesNotMatch(page.textContent, /Private project|Retry in|stub/);
  assert.deepEqual(buttons(), ["Show the browser", "Refresh status"]);
  assert.ok(visible(jump));
  assert.match(jump.textContent, /Open Jump Desktop/);
  assert.equal(jump.href, "https://app.jumpdesktop.com/");
  assert.equal(jump.getAttribute("rel"), "noopener noreferrer");
  assert.match(page.textContent, /Connect 7\+.*My Computers → your Mac.*Chrome.*Qwen tab.*Return here/);
  assert.deepEqual(calls.slice(2), [statusRead, statusRead]);

  const showing = delayed({ ok: true });
  responses.focus = showing.response;
  focus.click();
  focus.dispatchEvent(new Event("click"));
  recheck.click();
  await idle();
  assert.ok(focus.disabled && recheck.disabled);
  assert.deepEqual(calls.slice(4), [focusWrite]);
  showing.release();
  await idle();
  assert.match(page.textContent, /in front now/);
  // A slow status response from before the switch must not revive an obsolete prompt.
  const stale = delayed({ health: { captcha: { pending: true } } });
  responses.status = stale.response;
  await tick();
  const before = calls.length;
  hide(true);
  await tick(310000);
  assert.equal(calls.length, before);
  health.captcha = { pending: false, blocks: 2, blocked: { since: 123, remaining: 61.2 } };
  const fresh = delayed({ health });
  responses.status = fresh.response;
  hide(false);
  stale.release();
  await idle();
  assert.match(heading(), /Connecting/);
  assert.deepEqual(buttons(), []);
  fresh.release();
  await idle();
  responses.status = { health };
  const timer = page.querySelector('[role="timer"]');
  assert.match(heading(), /cooldown/);
  assert.equal(timer.textContent, "Retry in 1:02");
  assert.deepEqual(buttons(), ["Show the browser", "Recheck proxy tab"]);
  await tick(1000);
  assert.equal(timer.textContent, "Retry in 1:01");
  assert.deepEqual(calls.slice(before), [statusRead]);

  const late = delayed({ state: "clear" });
  responses.recheck = late.response;
  recheck.click();
  recheck.dispatchEvent(new Event("click"));
  focus.click();
  await idle();
  health.captcha = { pending: false, blocks: 3, blocked: { since: 145, remaining: 120 } };
  await tick(4000);
  const next = delayed({ health });
  responses.status = next.response;
  late.release();
  await idle();
  assert.deepEqual(calls.slice(before), [statusRead, recheckWrite, statusRead, statusRead]);
  assert.equal(timer.textContent, "Retry in 2:00", "late clear cannot replace a newer cooldown");
  next.release();
  await idle();
  responses.status = { health };
  health.captcha.blocked.remaining = 1;
  responses.recheck = { state: "verification" };
  recheck.click();
  await idle();
  assert.match(page.textContent, /Verification is still required/);
  await tick(1000);
  assert.match(heading(), /elapsed/);
  assert.deepEqual(buttons(), ["Refresh status"]);
  recheck.click();
  responses.status = Response.json({ detail: "Private message" }, { status: 503 });
  await tick(4000);
  assert.match(heading(), /offline/);
  assert.deepEqual(buttons(), ["Refresh status"]);
  assert.ok(!visible(jump));
  assert.doesNotMatch(page.textContent, /Private message|Retry in/);
  focus.click();
  recheck.click();
  health.captcha.blocked.remaining = 45;
  responses.status = { health };
  await tick();
  assert.equal(timer.textContent, "Retry in 0:45");
  responses.recheck = { state: "clear" };
  health.captcha = { pending: false };
  recheck.click();
  await idle();
  assert.match(heading(), /No verification pending/);
  assert.deepEqual(buttons(), ["Refresh status"]);
  assert.deepEqual(calls.filter(([method]) => method === "POST"), [focusWrite, recheckWrite, recheckWrite, recheckWrite]);
  for (const { arguments: [, options] } of fetch.mock.calls) {
    if (options.method === "POST") assert.equal(options.headers["X-QP-Token"], "stub");
  }

  // Dashboard-only polls resume on exit. A slow stale usage read must not trigger a POST after re-entry.
  const usage = delayed({});
  responses.usage = usage.response;
  health.captcha = { pending: true };
  const leave = calls.length;
  await navigate(back);
  assert.ok(!visible(page) && visible($("panel-status")) && visible($("banner-captcha")));
  assert.ok($("banner-captcha").contains(focus));
  for (const path of ["usage", "code", "update", "requests?limit=60"]) {
    assert.ok(calls.slice(leave).some(([, url]) => url === `/ui/api/${path}`));
  }
  const overviewLink = $("panel-status").querySelector('a[href="#verify"]');
  const bannerLink = $("banner-captcha").querySelector('a[href="#verify"]');
  assert.ok(visible(overviewLink) && visible(bannerLink));
  const enter = calls.length;
  await navigate(bannerLink);
  usage.release();
  await idle();
  assert.ok(visible(page) && page.contains(focus) && !visible($("banner-captcha")));
  document.dispatchEvent(new Event("keydown", { key: "k", ctrlKey: true }));
  assert.equal(document.querySelector("dialog"), null);
  await tick(310000);
  assert.deepEqual(calls.slice(enter), [statusRead, statusRead]);
});
