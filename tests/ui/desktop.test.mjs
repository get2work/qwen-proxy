// The real dashboard, starting on Overview. The app and the background update reporter disagree deliberately.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { loadDashboard } from "./assets.mjs";

const settle = () => new Promise((resolve) => setImmediate(resolve));
const button = (scope, text) => scope.querySelectorAll("button").find((b) => b.textContent === text && !b.hidden);
const press = async (scope, text) => {
  const found = button(scope, text);
  assert.ok(found && !found.disabled, text);
  found.click();
  await settle();
};
const $ = (id) => document.getElementById(id);
const dialog = () => document.querySelectorAll("dialog[open]").at(-1);
const offer = (more) => ({ installed: "a".repeat(40), sha: "b".repeat(40), offer: "opaque", expires: Date.now() / 1000 + 300, ...more });
const desktop = (bid = null) => ({ id: "first", available: true, login: { enabled: false, revision: "v1" }, update: { offer: bid, message: bid ? "Ready" : "Ask me" },
  crash: { at: "2026-02-04T15:01:00Z", message: "Startup failed (<ValueError>).", raw: "SECRET" } });
const control = { id: "first", restart: { possible: true }, running_requests: 0, signing_in: [], waiting: [], put_back: [], after: { moves: false, url: "http://localhost/ui" } };
const refused = (code = "stale", status = 409) => Response.json({ error: { code, message: "The choice changed." } }, { status });

test("Qwen Proxy app controls from the dashboard", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const replies = { session: { token: "t" }, status: {}, control, usage: { updated_at: new Date().toISOString() },
    update: { enabled: true, latest: { sha: "c".repeat(40), short: "ccccccc" }, behind: 3, installed: { commit: offer().installed } },
    desktop: desktop(), check: desktop(offer()), install: { id: "first", after: control.after } };
  const calls = await loadDashboard(t, replies);
  let reloads = 0;
  location.reload = () => { reloads++; };
  const answer = globalThis.fetch;
  const writes = [];
  let offline = false;
  globalThis.fetch = (url, options) => {
    if (options.method === "POST" && url.includes("/desktop/")) writes.push([url, JSON.parse(options.body), options.headers["X-QP-Token"]]);
    if (offline && !url.endsWith("/session")) return Promise.reject(new Error("offline"));
    return answer(url, options);
  };
  const tick = async (ms) => { t.mock.timers.tick(ms); await settle(); };
  const overview = $("panel-status");
  const launch = $("launch-at-login");
  const notice = document.querySelector(".update-notice");
  const review = "Review update…";
  const refresh = () => press(overview, "Refresh app status");
  const check = () => press(overview, "Check for updates");
  const ask = () => press(overview, review);
  const install = () => press(dialog(), "Install update");
  const bar = () => $("banner-install").textContent;
  const flip = async () => {
    launch.checked = !launch.checked;
    launch.dispatchEvent(new Event("change"));
    await settle();
  };
  await settle();
  assert.ok(launch, "Launch at Login from a fresh Overview");
  await tick(30000);
  assert.equal(calls.filter(([, path]) => path.endsWith("/desktop")).length, 1, "not on every heartbeat");
  assert.ok(!button(overview, review), "no install from the background check");
  assert.deepEqual(calls.filter(([method]) => method === "POST"), []);

  await t.test("Launch at Login uses the last revision and shows the returned state", async () => {
    assert.equal(launch.checked, false);
    replies.login = { ...desktop(), login: { enabled: true, revision: "v2" } };
    await flip();
    assert.deepEqual(writes.at(-1), ["/ui/api/desktop/login", { id: "first", revision: "v1", enabled: true }, "t"]);
    assert.equal(launch.checked, true);
    replies.desktop = replies.login;
    replies.login = refused();
    await flip();
    assert.deepEqual(writes.at(-1)[1], { id: "first", revision: "v2", enabled: false });
    assert.equal(launch.checked, true);
    assert.match(overview.textContent, /The choice changed/);
    replies.desktop = { ...desktop(), login: { enabled: null, revision: null, message: "Could not read the launcher." } };
    await refresh();
    assert.match(overview.textContent, /Could not read the launcher/);
    assert.ok(launch.hidden || launch.disabled);
  });

  await t.test("a check installs nothing; only the official offer is reviewed, including work and unsaved input", async () => {
    await check();
    assert.deepEqual(writes.at(-1), ["/ui/api/desktop/check", { id: "first" }, "t"]);
    $("chat-input").value = "SECRET";
    replies.control = { ...control, running_requests: 2, signing_in: ["Second"], waiting: [{ label: "Port" }], after: { moves: true, message: "The address changes." } };
    await ask();
    const text = dialog().textContent;
    for (const part of [offer().installed, offer().sha, "get2work/qwen-proxy", "2 replies", "Second", "Port", "The address changes.", "Chat tab"]) assert.ok(text.includes(part), part);
    assert.doesNotMatch(text, /SECRET|ccccccc/);
    assert.equal(document.activeElement.textContent, "Cancel");
    assert.equal(button(dialog(), "Install update").disabled, true, "finish active work first");
    await press(dialog(), "Cancel");
    assert.equal(writes.length, 3);
    replies.control = control;
    $("chat-input").value = "";
  });

  await t.test("an expired or malformed offer cannot be used, even in the open question", async () => {
    await ask();
    const go = button(dialog(), "Install update");
    await tick(301000);
    go.click();
    await settle();
    assert.equal(writes.length, 3);
    if (dialog()) dialog().close();
    for (const invalid of [{ sha: "short" }, { installed: "" }, { offer: null }, { expires: "later" }, { expires: 0 }]) {
      replies.desktop = desktop(offer(invalid));
      await refresh();
      assert.ok(!button(overview, review));
    }
  });

  await t.test("old app, older server or denied: no active switch and no installation", async () => {
    for (const reply of [{ ...desktop(offer()), available: false, message: "Old app." }, refused("denied", 403), refused("missing", 404)]) {
      replies.desktop = reply;
      await refresh();
      assert.ok(!button(overview, review));
      assert.ok(launch.disabled || launch.hidden);
      assert.equal(overview.querySelector(".update-how").hidden, false);
    }
    replies.desktop = desktop(offer());
    await refresh();
  });

  await t.test("a new server or an unreadable status cannot be confirmed", async () => {
    for (const reply of [{ ...control, id: "changed" }, refused("busy")]) {
      replies.control = reply;
      await ask();
      assert.equal(button(dialog(), "Install update").disabled, true);
      await press(dialog(), "Cancel");
    }
    replies.control = control;
    assert.equal(writes.length, 3);
  });

  await t.test("the notice has the same confirmation; even a token refusal never repeats a write", async () => {
    notice.click();
    await settle();
    await press(dialog(), review);
    replies.install = refused("bad_ui_token", 403);
    await install();
    assert.equal(writes.length, 4);
    assert.deepEqual(writes.at(-1), ["/ui/api/desktop/install", { id: "first", offer: "opaque", sha: offer().sha, confirm: true }, "t"]);
    assert.equal(dialog(), undefined);
    assert.match(bar(), /choice changed|not confirmed/i);
    assert.equal(reloads, 0);
  });

  await t.test("a lost answer is not retried or proof of success; the old app can report a failure", async () => {
    replies.desktop = desktop(offer());
    await refresh();
    await ask();
    offline = true;
    await install();
    await tick(20000);
    assert.match(bar(), /app/i);
    assert.equal($("banner-offline").textContent, "");
    offline = false;
    replies.desktop = refused("busy");
    await tick(10000);
    assert.match(bar(), /No confirmation/);
    assert.ok(!button(overview, "Restart now"));
    replies.desktop = { ...desktop(), update: { offer: null, message: "Check Git." } };
    await tick(10000);
    assert.match(bar(), /Check Git/);
    assert.equal(writes.length, 5);
    assert.equal(reloads, 0);
  });

  await t.test("accepted once; long interruption, a server returning at another commit, and text typed meanwhile", async () => {
    replies.desktop = desktop(offer());
    replies.install = { id: "first", after: control.after };
    await refresh();
    await ask();
    const go = button(dialog(), "Install update");
    go.click();
    go.click();
    await settle();
    assert.equal(writes.length, 6);
    assert.match(bar(), /Installing/);
    assert.ok(!button(overview, "Restart now"));
    offline = true;
    await tick(600000);
    assert.match(bar(), /Show Window/);
    $("chat-input").value = "SECRET";
    offline = false;
    replies.control = { ...control, id: "second" };
    await tick(20000);
    assert.equal(reloads, 0);
    assert.match(bar(), /not running the requested|could not confirm/i);
    assert.match(bar(), /Chat tab/);
    assert.doesNotMatch(bar(), /SECRET/);
    assert.equal(writes.length, 6);
  });
});
