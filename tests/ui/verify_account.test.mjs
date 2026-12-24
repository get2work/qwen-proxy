// "#verify/<account id>", where the phone alert of an added account leads: that account's page until somebody goes to
// another one. No browser or network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { readFileSync } from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { ASSETS, loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
const NOBODY = { pending: false };
const WAITING = { pending: true, waited: 3, remaining: 170 };
const SOLVED = { pending: false, last_outcome: "solved" };

test("on a slow line the dashboard does not show before the page of any account", () => {
  const boot = readFileSync(path.join(ASSETS, "theme-boot.js"), "utf8");
  const marked = (hash) => {
    const root = document.createElement("html");
    vm.runInNewContext(boot, { window: { location: { hash } }, localStorage: { getItem: () => null },
      document: { documentElement: Object.assign(root, { style: { removeProperty() {} } }), querySelector: () => null } });
    return root.hasAttribute("data-verify");
  };
  assert.deepEqual(["", "#status", "#verifying", "#verify", "#verify/browser-b"].map(marked), [false, false, false, true, true]);
  assert.match(readFileSync(path.join(ASSETS, "app.css"), "utf8"), /^\[data-verify\] body:not\(\[data-tab\]\) \.app \{ display: none; \}$/m);
});

test("the page an alert opens is about its account", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["setInterval", "setTimeout", "Date"], now: Date.now() });
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  const work = { id: "browser-a", label: "work", captcha: NOBODY };
  const home = { id: "browser-b", label: "home", captcha: WAITING };
  const accounts = { browser: [work, home, { id: "browser-c", label: "unused", started: false }] };
  const health = { captcha: NOBODY, accounts };
  const responses = { session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() },
    focus: { ok: true }, recheck: { state: "cooldown" } };
  const calls = await loadDashboard(t, responses, "#verify/browser-b");
  const page = document.getElementById("verify");
  const heading = () => page.querySelector("h1").textContent;
  const detail = () => page.querySelector("h1").parentElement.textContent.slice(heading().length);
  const shown = (node) => { for (let at = node; at; at = at.parentElement) if (at.hidden) return false; return node.isConnected; };
  const buttons = () => page.querySelectorAll("button").filter(shown).map((node) => node.textContent);
  const press = async (text) => {
    page.querySelectorAll("button").filter(shown).find((node) => node.textContent === text).click();
    await idle();
  };
  const poll = async (set = {}) => {
    Object.assign(health, set);
    clock.tick(5000);
    await idle();
  };
  const navigate = async (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
    await idle();
  };
  const sent = (path) => fetch.mock.calls.filter(({ arguments: [url] }) => url === `/ui/api/captcha/${path}`)
    .map(({ arguments: [, options] }) => JSON.parse(options.body));

  assert.equal(heading(), "Waiting for you");
  assert.match(detail(), /^Account home\. Show Chrome/);
  assert.equal(location.hash, "#verify/browser-b");
  assert.deepEqual([...new Set(calls.map(([, url]) => url))], ["/ui/api/session", "/ui/api/status"], "no dashboard polls here");
  document.dispatchEvent(new Event("keydown", { key: "k", ctrlKey: true }));
  assert.equal(document.querySelector("dialog"), null, "and no palette");
  document.getElementById("palette-button").click();
  assert.equal(document.querySelector("dialog"), null, "nor by its button");

  await t.test("it stays with the account when others get a captcha later", async () => {
    work.captcha = WAITING;
    await poll({ captcha: WAITING });
    await poll();
    assert.match(detail(), /^Account home\./);
    assert.deepEqual(buttons(), ["Show the browser", "default", "work", "Refresh status"]);
    await press("Show the browser");
    assert.deepEqual(sent("focus"), [{ account: "browser-b" }]);
  });

  await t.test("also when its captcha ends in a block, which nobody can solve now", async () => {
    home.captcha = { pending: false, blocks: 1, blocked: { since: 100, remaining: 120 } };
    await poll();
    assert.equal(heading(), "Web cooldown");
    assert.match(detail(), /^Account home\./);
    await press("Recheck proxy tab");
    assert.deepEqual(sent("recheck"), [{ account: "browser-b" }]);
    home.captcha = { pending: true, blocks: 1, blocked: null };
    await poll();
    assert.equal(heading(), "Waiting for you");
  });

  await t.test("it says when that one is solved, and offers the next", async () => {
    home.captcha = { ...SOLVED, blocks: 1 };
    await poll();
    await poll();
    assert.equal(heading(), "Solved");
    assert.match(detail(), /^Account home\./);
    assert.match(page.textContent, /Now waiting for you: default work/);
    assert.deepEqual(buttons(), ["default", "work", "Refresh status"]);
    await press("work");
    assert.equal(location.hash, "#verify/browser-a");
    assert.equal(heading(), "Waiting for you");
    assert.match(detail(), /^Account work\./);
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), { account: "browser-a" });
  });

  await t.test("#verify stays with the default account while that waits, then says so and goes on", async () => {
    home.captcha = WAITING;
    await poll();
    await press("default");
    assert.equal(location.hash, "#verify");
    assert.match(detail(), /^Account default\./);
    await poll();
    assert.match(detail(), /^Account default\./);
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), {});
    await poll({ captcha: SOLVED });
    assert.match(detail(), /^Account work\./);
    assert.match(page.textContent, /Account default: solved\..*Also waiting for you: home/);
    work.captcha = SOLVED;
    home.captcha = NOBODY;
    await poll();
    assert.equal(heading(), "Solved");
    assert.match(detail(), /^Account work\./);
    home.captcha = WAITING;
    await poll();
    assert.match(detail(), /^Account home\./, "a new one shows by itself");
  });

  await t.test("another account's alert, tapped while a page is open, leads to its account", async () => {
    work.captcha = WAITING;
    await poll({ captcha: WAITING });
    for (const [hash, name] of [["#verify/browser-a", "work"], ["#verify", "default"], ["#verify/browser-b", "home"], ["#verify", "default"]]) {
      await navigate(hash);
      assert.match(detail(), new RegExp(`^Account ${name}\\.`), hash);
      await poll();
      assert.match(detail(), new RegExp(`^Account ${name}\\.`), hash);
    }
  });

  await t.test("a captcha nobody solved in time is not called solved", async () => {
    work.captcha = NOBODY;
    await poll({ captcha: NOBODY });
    await navigate("#verify/browser-b");
    home.captcha = { pending: false, last_outcome: "timeout" };
    await poll();
    assert.equal(heading(), "No verification pending");
    assert.match(detail(), /^Account home\./);
  });

  await t.test("a login that is left to the person is shown like a captcha", async () => {
    home.login = { waiting: { since: 5, waited: 4, remaining: 176 }, last: null };
    await poll();
    assert.equal(heading(), "Waiting for you");
    assert.match(detail(), /^Account home\. Qwen needs you to log in\. /);
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), { account: "browser-b" });
    home.login = { waiting: null, last: "by_person" };
    await poll();
    assert.equal(heading(), "Solved");
    home.login = { waiting: { since: 9 }, last: "by_person" };
    await poll();
    home.login = { waiting: null, last: "failed" };
    await poll();
    assert.equal(heading(), "No verification pending");
  });

  await t.test("an account that never ran is quiet, an unknown one is as no account at all", async () => {
    await navigate("#verify/browser-c");
    assert.equal(heading(), "No verification pending");
    assert.match(detail(), /^Account unused\./);
    work.captcha = WAITING;
    for (const hash of ["#verify/browser-gone", "#verify/", "#verify"]) {
      await navigate("#verify/browser-c");
      await navigate(hash);
      assert.match(detail(), /^Account work\./, hash);
    }
  });

  await t.test("a page that is not shown the accounts is about the default one, until it is", async () => {
    await navigate("#verify/browser-b");
    home.captcha = WAITING;
    await poll({ captcha: WAITING, accounts: undefined });
    assert.match(detail(), /^Account home\./, "one status without them can be a file that is just being replaced");
    for (let n = 0; n < 2; n++) await poll();
    assert.match(detail(), /^Show Chrome/);
    assert.doesNotMatch(page.textContent, /Account|browser-b/);
    await press("Show the browser");
    assert.deepEqual(sent("focus").at(-1), {});
    await poll({ accounts });
    assert.match(detail(), /^Account home\./);
  });

  await t.test("back on the dashboard the banner is about the same account and leads to its page", async () => {
    await navigate("#status");
    const slot = document.getElementById("banner-captcha");
    assert.match(slot.textContent, /^Account home: Qwen wants a captcha/);
    assert.equal(slot.querySelector("a").href, "#verify/browser-b");
    home.captcha = SOLVED;
    await poll();
    assert.match(slot.textContent, /^Account default: .*Account home: solved\./);
    assert.equal(slot.querySelector("a").href, "#verify");
    home.captcha = NOBODY;
    home.login = { waiting: { since: 20 } };
    work.captcha = NOBODY;
    await poll({ captcha: NOBODY });
    assert.match(slot.textContent, /^Account home: Qwen needs you to log in/);
  });

  await t.test("a reply in the chat waits for a captcha of the default account, and says so, but not of a login", async () => {
    let answer;
    responses.models = { data: [{ id: "qwen3-max" }] };
    responses.completions = new Response(new ReadableStream({ start(controller) { answer = controller; } }),
      { headers: { "Content-Type": "text/event-stream" } });
    await poll({ captcha: NOBODY, accounts: undefined });
    await navigate("#chat");
    const panel = document.getElementById("panel-chat");
    for (let n = 0; n < 20 && panel.querySelector("#chat-model").disabled; n++) await idle();
    panel.querySelector("#chat-input").value = "hello";
    panel.querySelectorAll(".send-btn").find((node) => !node.classList.contains("is-stop")).click();
    await idle();
    const status = () => panel.querySelectorAll(".msg-status").at(-1).textContent;
    const settle = async (set) => { for (const change of [set, {}, {}]) await poll(change); }; // the chat draws a look later
    const banner = document.getElementById("banner-captcha");
    await settle({ login: { waiting: { since: 30 } } });
    assert.match(banner.textContent, /^Qwen needs you to log in/);
    assert.match(status(), /^Waiting for Qwen/);
    await settle({ login: undefined, captcha: WAITING });
    assert.match(status(), /^Qwen wants a captcha solved; this reply continues once it is/);
    home.captcha = WAITING;
    await settle({ captcha: NOBODY, accounts });
    assert.match(banner.textContent, /^Account home: Qwen wants a captcha/);
    assert.match(status(), /^Waiting for Qwen/, "that captcha is not this reply's");
    home.captcha = NOBODY;
    answer.close();
    await idle();
  });

  await t.test("one account: solved reads as it always did", async () => {
    await navigate("#verify");
    for (let n = 0; n < 3; n++) await poll({ captcha: NOBODY, accounts: undefined });
    await poll({ captcha: WAITING });
    await poll({ captcha: SOLVED });
    assert.equal(heading(), "No verification pending");
    assert.match(detail(), /^No local cooldown/);
  });
});
