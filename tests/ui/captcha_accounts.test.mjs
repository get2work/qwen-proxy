// The captcha banner and #verify with several accounts: which one they name, and which one the buttons act on. No browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
const NOBODY = { pending: false };
const WAITING = { pending: true, waited: 3, remaining: 170 };
const SOLVING = { pending: true, solver: { solving: true } };
const BLOCKED = { pending: false, blocks: 1, blocked: { since: 100, remaining: 120 } };

test("one banner names the account that waits, lists the others and acts on the one it names", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["setInterval", "setTimeout", "Date"], now: Date.now() });
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  const work = { id: "browser-a", label: "work", captcha: NOBODY };
  const home = { id: "browser-b", label: "home", captcha: NOBODY };
  const unused = { id: "browser-c", label: "unused", started: false };
  const health = { captcha: WAITING };
  const responses = { session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() }, focus: { ok: true } };
  const calls = await loadDashboard(t, responses);
  const slot = document.getElementById("banner-captcha");
  const buttons = () => slot.querySelectorAll("button").filter((node) => !node.hidden).map((node) => node.textContent);
  const press = async (text, root = slot) => {
    root.querySelectorAll("button").find((node) => node.textContent === text).click();
    await idle();
  };
  const poll = async (set = {}) => {
    Object.assign(health, set);
    clock.tick(5000);
    await idle();
  };
  const sent = (path) => fetch.mock.calls.filter(({ arguments: [url] }) => url === `/ui/api/captcha/${path}`)
    .map(({ arguments: [, options] }) => JSON.parse(options.body));

  assert.match(slot.textContent, /^Qwen wants a captcha solved in the browser window/, "one account: as before");
  await press("Show the browser");
  assert.deepEqual(sent("focus"), [{}]);

  await poll({ captcha: NOBODY, accounts: { browser: [work, home, unused] } });
  assert.equal(slot.textContent, "");
  work.captcha = WAITING;
  await poll();
  assert.match(slot.textContent, /^Account work: Qwen wants a captcha/);
  assert.match(slot.textContent, /gives up in/);
  assert.deepEqual(buttons(), ["Show the browser"]);
  await press("Show the browser");
  assert.deepEqual(sent("focus").at(-1), { account: "browser-a" });
  assert.match(slot.textContent, /in front now/);

  await t.test("the shown account stays while others join it, and a click changes to one of them", async () => {
    home.captcha = WAITING;
    await poll({ captcha: WAITING });
    assert.match(slot.textContent, /^Account work: .*in front now\. Also waiting for you: default homeShow the browser/);
    const other = slot.querySelectorAll("button").find((node) => node.textContent === "home");
    await poll();
    assert.ok(other.isConnected, "a poll keeps the button and its focus");
    await press("home");
    assert.match(slot.textContent, /^Account home: .*Also waiting for you: default workShow the browser/);
    assert.doesNotMatch(slot.textContent, /in front now/, "that was said of another account");
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), { account: "browser-b" });
    home.captcha = NOBODY;
    await poll();
    assert.match(slot.textContent, /^Account default: .*Also waiting for you: workShow the browser/);
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), {});
  });

  await t.test("who needs the person comes before a block and before the solver", async () => {
    work.captcha = BLOCKED;
    await poll({ captcha: SOLVING });
    assert.match(slot.textContent, /^Account work: Verification blocked.*Retry in 2:00/);
    assert.doesNotMatch(slot.textContent, /Also waiting/, "the solver needs nobody yet");
    home.captcha = WAITING;
    await poll();
    assert.match(slot.textContent, /^Account home: .*Also waiting for you: workShow the browser/);
    home.captcha = NOBODY;
    await poll({ captcha: NOBODY });
  });

  await t.test("the recheck is of the named account and leaves the default one's tile alone", async () => {
    const tile = document.querySelectorAll(".tile").find((node) => node.querySelector("dt").textContent === "Captcha");
    await poll({ captcha: { ...NOBODY, last_outcome: "solved" } });
    const before = tile.textContent;
    assert.match(slot.textContent, /^Account work: Verification blocked/);
    responses.recheck = { state: "clear" };
    let answered;
    responses.status = Response.json({ health });
    responses.status.text = () => new Promise((resolve) => { answered = () => resolve(JSON.stringify({ health })); });
    await press("Recheck proxy tab");
    assert.deepEqual(sent("recheck"), [{ account: "browser-a" }]);
    assert.match(slot.textContent, /No local cooldown/);
    assert.equal(tile.textContent, before);
    work.captcha = NOBODY;
    responses.status = { health };
    answered();
    await idle();
  });

  await t.test("an answer about one account is not shown for another", async () => {
    work.captcha = WAITING;
    await poll();
    let answer;
    responses.focus = Response.json({ ok: false });
    responses.focus.text = () => new Promise((resolve) => { answer = () => resolve('{"ok": false}'); });
    await press("Show the browser");
    work.captcha = NOBODY;
    home.captcha = WAITING;
    await poll();
    answer();
    await idle();
    assert.match(slot.textContent, /^Account home/);
    assert.doesNotMatch(slot.textContent, /Could not bring|Bringing/);
    responses.focus = { ok: true };
  });

  await t.test("the verification page is about the same account and lists the others", async () => {
    work.captcha = WAITING;
    location.hash = "#verify";
    window.dispatchEvent(new (await import("./dom_stub.mjs")).Event("hashchange"));
    await idle();
    const page = document.getElementById("verify");
    assert.match(page.textContent, /Waiting for youAccount home\. Show Chrome/);
    assert.match(page.textContent, /Also waiting for you: work/);
    await press("work", page);
    assert.match(page.textContent, /Account work\. Show Chrome/);
    await press("Show the browser", page);
    assert.deepEqual(sent("focus").at(-1), { account: "browser-a" });
    work.captcha = home.captcha = NOBODY;
    await poll();
    assert.match(page.textContent, /No verification pending/);
  });

  await t.test("a page that is not shown the accounts keeps the default one", async () => {
    await poll({ captcha: WAITING, accounts: { error: "damaged", browser: [] } });
    for (let n = 0; n < 2; n++) await poll(); // not at once: the file can just be being replaced
    assert.match(document.getElementById("verify").textContent, /Waiting for youShow Chrome/);
  });
  assert.ok(calls.length);
});
