// The restart in the whole page, through app.js: the bar on every tab, one GET per heartbeat, no second banner while it
// restarts, and what a reload would lose.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const { openDialog } = await load("dialog.js");
const { el } = await load("dom.js");
const settle = async () => {
  for (let n = 0; n < 12; n++) await new Promise((resolve) => setImmediate(resolve));
};
const setting = (key, more) => ({ key, label: `Label of ${key}`, help: "help", kind: "str", input: "text", value: "", default: "", source: "default", pending: null, ...more });
const control = (more) => ({ id: "one", restart: { possible: true, reason: null, message: null, under_way: false }, running_requests: 0,
  waiting: [{ key: "QWEN_PORT", label: "Port", secret: false, pending: "9000" }], after: { url: "http://127.0.0.1:8090/ui", moves: false, message: null }, put_back: [], ...more });

test("the restart in the page", async (t) => {
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });
  const responses = { session: { token: "stub" }, status: { server: {}, health: {} }, usage: { updated_at: new Date().toISOString() }, control: control(),
    restart: { id: "one", after: control().after }, code: { mode: "off", logged_in: false, login: { state: "idle" } },
    accounts: { configured: false, error: null, rotation: { on: true, events: [] }, groups: [], moves: [], code: [],
      browser: [{ id: "default", label: "default", default: true, enabled: true, signed_in: true, limits: [], signin: null }] },
    settings: { groups: [{ name: "Server", settings: [setting("QWEN_PORT", { value: "8090", pending: "9000", restart: true }), setting("QWEN_DEBUG")] }] } };
  const calls = await loadDashboard(t, responses);
  let reloads = 0;
  location.reload = () => { reloads++; };
  await settle();
  const answer = globalThis.fetch;
  let up = true;
  globalThis.fetch = (url, options) => (up ? answer(url, options) : Promise.reject(new TypeError("Failed to fetch")));
  const slot = document.getElementById("banner-restart");
  const offline = document.getElementById("banner-offline");
  const seconds = async (n) => {
    for (let i = 0; i < n; i++) {
      t.mock.timers.tick(1000);
      await settle();
    }
  };
  const visit = async (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
    await settle();
  };
  const asked = () => calls.filter(([, url]) => url === "/ui/api/control").length;
  const press = async (text, scope = slot) => {
    scope.querySelectorAll("button").find((node) => node.textContent === text && !node.hidden).click();
    await settle();
  };

  await t.test("the bar is outside the tabs, and each heartbeat asks once", async () => {
    for (const hash of ["#logs", "#chat", "#status"]) {
      await visit(hash);
      assert.match(slot.textContent, /1 change waits for a restart: Port/, hash);
    }
    const beats = () => calls.filter(([, url]) => url === "/ui/api/status").length;
    const [before, beaten] = [asked(), beats()];
    await seconds(20);
    assert.ok(beats() - beaten >= 3);
    assert.equal(asked() - before, beats() - beaten);
  });

  await t.test("neither a hidden page nor the verification page asks", async () => {
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    let before = asked();
    await seconds(20);
    assert.equal(asked(), before);
    document.hidden = false;
    document.dispatchEvent(new Event("visibilitychange"));
    await settle();
    await visit("#verify");
    before = asked();
    await seconds(20);
    assert.equal(asked(), before);
    await visit("#status");
    assert.ok(asked() > before);
  });

  await t.test("the row of a waiting setting offers the same, and the button is on the Overview without one", async () => {
    await visit("#settings/QWEN_PORT");
    await seconds(1);
    const row = document.getElementById("panel-settings").querySelectorAll(".setting").find((node) => node.dataset.key === "QWEN_PORT");
    const link = () => row.querySelectorAll("button").find((node) => node.textContent === "Restart now");
    assert.match(row.textContent, /waits for a restart/);
    assert.equal(link().hidden, false);
    responses.control = control({ restart: { possible: false, reason: "no_app", message: "Nobody would start it.", under_way: false } });
    await visit("#status");
    assert.equal(link().hidden, true, "no button that cannot work");
    responses.control = control({ waiting: [] });
    await seconds(10);
    const button = document.getElementById("panel-status").querySelectorAll("button").find((node) => node.textContent === "Restart now");
    assert.equal(button.hidden, false);
    responses.control = control();
    await seconds(10);
    assert.equal(button.hidden, true);
  });

  await t.test("typed settings, the chat and an open dialog are named before they are lost", async () => {
    await visit("#settings");
    const field = document.getElementById("set-QWEN_DEBUG");
    field.value = "typed";
    field.dispatchEvent(new Event("input"));
    const chat = document.getElementById("chat-input");
    chat.value = "typed";
    const mode = document.getElementById("code-mode");
    mode.value = "prefer";
    await visit("#accounts");
    const name = document.getElementById("panel-accounts").querySelectorAll("input").find((node) => node.dataset.key === "new-name");
    const offered = name.value;
    name.value = "work";
    const other = openDialog("Another", () => ({ body: [el("input")], focus: document.body }));
    await press("Restart now");
    const question = document.querySelectorAll("dialog").at(-1);
    assert.match(question.textContent, /lost then: Label of QWEN_DEBUG in Settings, when to use Qwen Code on the Overview, the new account in Accounts, your chat in the Chat tab, the open dialog\./);
    await press("Cancel", question);
    other.close();
    chat.value = "";
    mode.value = "off";
    name.value = offered;
    field.value = "";
    field.dispatchEvent(new Event("input"));
  });

  await t.test("a cleanup of old chats under way is named", async () => {
    const old = { accounts: [{ id: "default", label: "default", chats: 1 }], chats: [{ id: "c1", account: "default", title: "Old", prunable: true }] };
    responses["chats?account=all"] = old;
    await visit("#chats");
    const panel = document.getElementById("panel-chats");
    const days = panel.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === "Unused for this many days");
    for (const id of ["all", "default"]) responses[`chats?older_than=${days.value}d&account=${id}`] = old;
    days.dispatchEvent(new Event("input"));
    await seconds(2);
    panel.querySelector(".clean .btn-danger").click();
    await settle();
    const typed = document.getElementById("clean-confirm");
    typed.value = "DELETE 1";
    typed.dispatchEvent(new Event("input"));
    let finish;
    const before = globalThis.fetch;
    globalThis.fetch = (url, options) => (url.endsWith("/prune") ? new Promise((resolve) => { finish = () => resolve(Response.json({ deleted: 1 })); }) : before(url, options));
    await press("Delete 1 chat", document.querySelector("dialog"));
    await press("Restart now");
    const question = document.querySelector("dialog");
    assert.deepEqual(question.querySelectorAll("p").map((node) => node.textContent), ["Old chats are being deleted. That stops, and the ones not deleted yet stay."]);
    await press("Cancel", question);
    finish();
    await settle();
    globalThis.fetch = before;
  });

  await t.test("without a restart the ordinary banner still comes", async () => {
    up = false;
    await seconds(12);
    assert.match(offline.textContent, /not responding/);
    up = true;
    await seconds(12);
    assert.equal(offline.textContent, "");
  });

  await t.test("while it restarts the ordinary banner stays away, afterwards the same tab is loaded again", async () => {
    await visit("#logs");
    openDialog("Sign in to spare", () => ({ focus: document.body })); // its steps: nothing in it is lost
    await press("Restart now");
    assert.match(slot.textContent, /Restarting…/);
    up = false;
    await seconds(30);
    assert.equal(offline.textContent, "");
    assert.match(slot.textContent, /Restarting…/);
    up = true;
    responses.control = control({ id: "two", waiting: [] });
    await seconds(2);
    assert.deepEqual([reloads, location.hash.replace("#", "")], [1, "logs"]);
  });
});
