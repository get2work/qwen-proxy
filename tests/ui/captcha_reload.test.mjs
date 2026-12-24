// The banner after a reload while several accounts wait, and over a status without them. No browser or network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
const NOBODY = { pending: false };

test("the banner stays with its account over a reload and over one status without the accounts", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["setInterval", "setTimeout", "Date"], now: Date.now() });
  const at = (since) => ({ pending: true, since, waited: 3, remaining: 100 });
  const work = { id: "browser-a", label: "work", captcha: at(3000) };
  const home = { id: "browser-b", label: "home", captcha: at(1000) };
  const accounts = { browser: [work, home] };
  const health = { captcha: at(2000), accounts };
  const responses = { session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() }, focus: { ok: true } };
  await loadDashboard(t, responses);
  const slot = document.getElementById("banner-captcha");
  const poll = async (set = {}) => {
    Object.assign(health, set);
    clock.tick(5000);
    await idle();
  };

  assert.match(slot.textContent, /^Account home: .*Also waiting for you: default work/, "who has waited longest, whose Chrome is in front");
  work.captcha = { pending: false, blocks: 1, blocked: { since: 500, remaining: 120 } };
  home.captcha = { pending: false, blocks: 1, blocked: { since: 400, remaining: 20 } };
  await poll({ captcha: NOBODY });
  assert.match(slot.textContent, /^Account home: Verification blocked/);
  home.captcha = at(4000);
  work.captcha = at(3500);
  await poll();
  assert.match(slot.textContent, /^Account home: /, "it was shown first");
  for (const missing of [{ error: "busy", browser: [] }, undefined]) {
    await poll({ accounts: missing });
    assert.match(slot.textContent, /^Account home: .*Also waiting for you: work/);
    slot.querySelectorAll("button").find((node) => node.textContent === "work").click();
    assert.match(slot.textContent, /^Account work: /, "also when a click asks for the status again");
    slot.querySelectorAll("button").find((node) => node.textContent === "home").click();
    await poll({ accounts });
    assert.match(slot.textContent, /^Account home: /);
  }
  await poll({ accounts: undefined });
  await poll();
  assert.match(slot.textContent, /^Account home: /);
  await poll();
  assert.equal(slot.textContent, "", "by then it is the truth");
});
