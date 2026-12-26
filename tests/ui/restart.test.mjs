// The restart from the page (restart.js) against a pretend server and a fake clock: what it asks before, how it waits, what
// it says when that goes wrong. How it sits in the page: restart_page.test.mjs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createRestart } = await load("restart.js");
const HERE = { url: "http://127.0.0.1:8090/ui", moves: false, message: null };
const MOVED = { url: "http://127.0.0.1:9000/ui", moves: true, message: "After a restart the dashboard is at http://127.0.0.1:9000/ui. This page cannot go there by itself." };
const NOWHERE = { url: null, moves: true, message: "The saved settings switch the dashboard off." };
const PORT = { key: "QWEN_PORT", label: "Port", secret: false, pending: "9000" };
const DEBUG = { key: "QWEN_DEBUG", label: "Debug", secret: false, pending: "1" };
const control = (more) => ({ id: "one", restart: { possible: true, reason: null, message: null, under_way: false }, running_requests: 0,
  waiting: [], after: HERE, put_back: [], ...more });
const no = (reason, message) => ({ possible: false, reason, message, under_way: false });
const refusal = (code, message, status = 409) => Response.json({ error: { code, message } }, { status });

async function settle() {
  for (let n = 0; n < 12; n++) await new Promise((resolve) => setImmediate(resolve));
}

/** `server.control` null: it does not answer. `server.restart`: what the POST gives, null for a connection that breaks. */
async function open(t, more = {}, unsaved = []) {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: Date.parse("2026-12-25T12:00:00Z") });
  const server = { control: control(more), restart: { id: "one", after: more.after ?? HERE }, session: { token: "t" }, calls: [], bodies: [] };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = url.replace("/ui/api/", "");
    server.calls.push(`${options.method} ${path}`);
    if (options.method === "POST") server.bodies.push(JSON.parse(options.body));
    const answer = path === "control/restart" ? server.restart : path === "control/put-back/seen" ? server.seen : path === "session" ? server.session
      : path === "settings" ? server.settings : server.control;
    if (!answer || !server.control) throw new TypeError("Failed to fetch");
    return answer instanceof Response ? answer.clone() : Response.json(answer);
  });
  const page = { reloads: 0, opened: [], unsaved, cleaning: false };
  globalThis.location = { hash: "#logs", reload() { page.reloads++; } };
  const slot = el("div");
  const section = el("div");
  document.body.append(slot, section);
  const restart = createRestart(slot, { openSettings: (key) => page.opened.push(key), unsaved: [() => page.first?.(), () => page.unsaved], cleaning: () => page.cleaning });
  section.append(...restart.overview);
  t.after(() => {
    document.listeners.delete("visibilitychange"); // in a browser the reload ends the page
    document.body.replaceChildren();
    document.activeElement = document.body;
    document.hidden = false;
    delete globalThis.location;
  });
  const seen = (node) => {
    for (let at = node; at !== document.body; at = at.parentNode) if (!at || at.hidden) return false;
    return true;
  };
  const buttons = () => document.body.querySelectorAll("button").filter(seen);
  const press = async (text, among = buttons()) => {
    among.find((node) => node.textContent === text).click();
    await settle();
  };
  const seconds = async (n) => {
    for (let i = 0; i < n; i++) {
      t.mock.timers.tick(1000);
      await settle();
    }
  };
  function hide(value) {
    document.hidden = value;
    document.dispatchEvent(new Event("visibilitychange"));
  }
  const posts = () => server.calls.filter((call) => call.startsWith("POST"));
  const dialog = () => document.querySelector("dialog");
  await restart.read();
  await settle();
  const names = () => buttons().map((node) => node.textContent);
  const says = () => slot.querySelectorAll(".banner-text").map((node) => node.textContent).join("\n");
  return { server, page, slot, section, restart, names, press, seconds, hide, posts, dialog, says, note: () => section.querySelector(".restart-note").textContent };
}

test("the bar names what waits, and the Overview has the button only while nothing does", async (t) => {
  const { server, says, names, section, restart } = await open(t);
  assert.equal(says(), "");
  assert.deepEqual(names(), ["Restart now"]);
  server.control = control({ waiting: [PORT] });
  await restart.read();
  assert.equal(says(), "1 change waits for a restart: Port");
  assert.deepEqual(names(), ["Restart now"]);
  assert.equal(section.querySelector("button").hidden, true, "it is the one in the bar");
  server.control = control({ waiting: [PORT, DEBUG] });
  await restart.read();
  assert.equal(says(), "2 changes wait for a restart: Port, Debug");
});

for (const [name, answer] of [["a 404", refusal("not_found", "nothing here", 404)], ["an answer without these fields", {}]]) {
  test(`${name} shows nothing and is not asked again`, async (t) => {
    const { server, restart, names, says, note } = await open(t);
    server.control = answer;
    await restart.read();
    assert.deepEqual([says(), names(), note()], ["", [], ""]);
    const asked = server.calls.length;
    await restart.read();
    assert.equal(server.calls.length, asked);
  });
}

test("where no restart is possible its reason stands in for the button, once", async (t) => {
  const { server, restart, says, names, note, press } = await open(t, { restart: no("no_app", "Nothing would start it again."), waiting: [PORT] });
  assert.equal(says(), "1 change waits for a restart: PortNothing would start it again.");
  assert.deepEqual([names(), note()], [["Dismiss"], ""]);
  await press("Dismiss");
  await restart.read();
  assert.deepEqual([says(), names(), note()], ["", [], "Nothing would start it again."]);
  server.control = control({ restart: no("no_app", "Nothing would start it again."), waiting: [PORT, DEBUG] });
  await restart.read();
  assert.match(says(), /^2 changes wait/, "something else waits now");
});

test("a restart that costs nothing is not asked about", async (t) => {
  const { server, press, dialog, posts, says, restart } = await open(t, { waiting: [DEBUG], signing_in: [] });
  await press("Restart now");
  assert.equal(dialog(), null);
  assert.deepEqual([posts(), server.bodies], [["POST control/restart"], [{ id: "one" }]]);
  assert.match(says(), /^Restarting… This usually takes 5 to 15 seconds/);
  assert.equal(restart.under(), true);
});

for (const [name, more, unsaved, text] of [
  ["one running reply", { running_requests: 1 }, [], "1 reply is running. It has 2 seconds, then it is cut off."],
  ["two running replies", { running_requests: 2 }, [], "2 replies are running. They have 2 seconds, then they are cut off."],
  ["a sign-in", { signing_in: ["spare"] }, [], "A sign-in is under way (spare). A restart cancels it and closes every Chrome that qwen-proxy started. Sign in again afterwards."],
  ["two sign-ins", { signing_in: ["Qwen Code", "spare"] }, [], "2 sign-ins are under way (Qwen Code, spare). A restart cancels them and closes every Chrome that qwen-proxy started. Sign in again afterwards."],
  ["another address", { after: MOVED }, [], MOVED.message],
  ["no address", { after: NOWHERE }, [], NOWHERE.message],
  ["what is not saved", {}, ["Port in Settings", "the open dialog"], "The page reloads. Not saved yet, and lost then: Port in Settings, the open dialog."],
]) {
  test(`it asks first because of ${name}`, async (t) => {
    const { press, dialog, posts } = await open(t, more, unsaved);
    const inDialog = () => dialog().querySelectorAll("button");
    await press("Restart now");
    assert.deepEqual(dialog().querySelectorAll("p").map((node) => node.textContent), [text]);
    assert.equal(document.activeElement.textContent, "Cancel");
    await press("Cancel", inDialog());
    assert.deepEqual([dialog(), posts()], [null, []]);
    await press("Restart now");
    await press("Restart now", inDialog());
    assert.deepEqual([dialog(), posts()], [null, ["POST control/restart"]]);
  });
}

test("a cleanup of old chats under way is named", async (t) => {
  const { page, press, dialog, posts } = await open(t);
  page.cleaning = true;
  await press("Restart now");
  assert.deepEqual(dialog().querySelectorAll("p").map((node) => node.textContent), ["Old chats are being deleted. That stops, and the ones not deleted yet stay."]);
  assert.deepEqual(posts(), []);
});

test("a tab that fails is told as not checked, beside what the others say, before and after the restart", async (t) => {
  t.mock.method(console, "error", () => {});
  const { server, page, press, dialog, posts, seconds, says } = await open(t, {}, ["your chat"]);
  const unchecked = "This page could not check for unsaved input. Anything typed and not saved is lost when it reloads.";
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  page.first = () => { throw new TypeError("broken"); }; // only once it restarts: he did not agree to that
  server.control = control({ id: "two" });
  await seconds(2);
  assert.deepEqual([page.reloads, posts().length], [0, 1]);
  assert.equal(says(), `qwen-proxy has restarted. Reload this page to go on. Not saved yet, and lost with the reload: your chat. ${unchecked}`);
});

test("a tab that fails does not take the restart away", async (t) => {
  const logged = t.mock.method(console, "error", () => {});
  const { server, page, press, dialog, posts, seconds } = await open(t, {}, ["your chat"]);
  page.first = () => { throw new TypeError("broken"); };
  Object.defineProperty(page, "cleaning", { get() { throw new TypeError("broken, too"); } });
  await press("Restart now");
  assert.deepEqual(dialog().querySelectorAll("p").map((node) => node.textContent), ["The page reloads. Not saved yet, and lost then: your chat.",
    "This page could not check for unsaved input. Anything typed and not saved is lost when it reloads."]);
  assert.match(String(logged.mock.calls[0].arguments[1]), /broken/);
  await press("Restart now", dialog().querySelectorAll("button"));
  assert.equal(posts().length, 1);
  server.control = control({ id: "two" });
  await seconds(2);
  assert.equal(page.reloads, 1, "he agreed to it");
});

for (const waiting of [[], [DEBUG]]) {
  test(`a press that nothing answers is said ${waiting.length ? "in the bar" : "on the Overview"} until something does`, async (t) => {
    const { server, press, note, says, posts, restart } = await open(t, { waiting });
    const real = server.control;
    server.control = null;
    await press("Restart now");
    assert.match(waiting.length ? says() : note(), /qwen-proxy is not responding$/);
    server.control = real;
    await restart.read();
    assert.doesNotMatch(says() + note(), /not responding/);
    assert.deepEqual(posts(), []);
  });
}

test("a press that the server refuses to answer is said, too", async (t) => {
  const { server, press, note, restart } = await open(t);
  server.control = refusal("internal", "Something broke.", 500);
  await press("Restart now");
  assert.equal(note(), "Something broke.");
  server.control = control();
  await restart.read();
  assert.equal(note(), "Something broke.", "it stays until he tries again");
});

test("the replies are counted when he asks, not at the last poll", async (t) => {
  const { server, press, dialog } = await open(t);
  server.control = control({ running_requests: 3 });
  await press("Restart now");
  assert.match(dialog().textContent, /3 replies are running/);
});

test("it asks every second until another id answers, reads the session again and reloads", async (t) => {
  const { server, page, press, seconds, says } = await open(t, { waiting: [DEBUG] });
  await press("Restart now");
  server.control = control({ restart: { ...control().restart, under_way: true } });
  await seconds(2);
  server.control = null;
  const before = server.calls.length;
  await seconds(5);
  assert.equal(server.calls.length - before, 5);
  assert.deepEqual([page.reloads, says().slice(0, 11)], [0, "Restarting…"]);
  server.control = control({ id: "two" });
  server.calls.length = 0;
  await seconds(1);
  assert.deepEqual([page.reloads, server.calls], [1, ["GET control", "GET session"]]);
  await seconds(5);
  assert.deepEqual([page.reloads, server.calls.length], [1, 2]);
});

test("what was typed since is not lost with the reload; what he agreed to lose is", async (t) => {
  const { server, page, press, seconds, says, names, dialog, restart, slot } = await open(t, {}, ["Port in Settings"]);
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  page.unsaved = ["Port in Settings", "your chat"];
  server.control = control({ id: "two", put_back: [] });
  await seconds(2);
  assert.equal(page.reloads, 0);
  assert.equal(says(), "qwen-proxy has restarted. Reload this page to go on. Not saved yet, and lost with the reload: Port in Settings, your chat.");
  assert.equal(restart.under(), false);
  const told = slot.querySelector("strong");
  await restart.read();
  assert.equal(slot.querySelector("strong"), told, "a heartbeat does not say it again to a screen reader");
  page.unsaved = [];
  await restart.read();
  assert.equal(says(), "qwen-proxy has restarted. Reload this page to go on.");
  assert.deepEqual(names(), ["Reload"]);
  await press("Reload");
  assert.equal(page.reloads, 1);
});

test("typing again in the same unsaved field during restart needs a manual reload", async (t) => {
  const { server, page, press, seconds, dialog, names } = await open(t, {}, ["the local model in Settings"]);
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  document.dispatchEvent(new Event("input"));
  server.control = control({ id: "two" });
  await seconds(2);
  assert.equal(page.reloads, 0);
  assert.deepEqual(names(), ["Reload"]);
});

test("what he agreed to lose does not hold the reload up", async (t) => {
  const { server, page, press, seconds, dialog } = await open(t, {}, ["Port in Settings"]);
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  server.control = control({ id: "two" });
  await seconds(2);
  assert.equal(page.reloads, 1);
});

test("a new address is a link, and the page still looks here", async (t) => {
  const { server, page, press, seconds, dialog, slot, says } = await open(t, { after: MOVED });
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  assert.equal(says(), `Restarting… ${MOVED.message}`);
  const link = slot.querySelector("a");
  assert.deepEqual([link.href, link.textContent], [MOVED.url, MOVED.url]);
  server.control = null;
  await seconds(60);
  assert.equal(slot.querySelector("a"), link, "a poll must not take the focus off it");
  await seconds(65);
  assert.match(says(), /^qwen-proxy is no longer at this address\. After a restart the dashboard is at .*If that does not open: Look at the Qwen Proxy icon/);
  assert.equal(slot.querySelector("a").href, MOVED.url);
  server.control = control({ id: "two", put_back: [] }); // the new address did not work
  await seconds(6);
  assert.equal(page.reloads, 1);
});

test("the answer of the restart says where it goes on, and only a web address becomes a link", async (t) => {
  const { server, press, says, slot } = await open(t);
  server.restart = { id: "one", after: { url: "javascript:x", moves: true, message: "It is at javascript:x." } };
  await press("Restart now");
  assert.equal(says(), "Restarting… It is at javascript:x.");
  assert.equal(slot.querySelector("a"), null);
});

test("with the dashboard switched off there is no reload into an error page", async (t) => {
  const { server, page, press, seconds, dialog, says, slot } = await open(t, { after: NOWHERE });
  await press("Restart now");
  await press("Restart now", dialog().querySelectorAll("button"));
  assert.equal(slot.querySelector("a"), null);
  server.control = server.session = refusal("not_found", "the dashboard is off", 404);
  await seconds(3);
  assert.equal(page.reloads, 0);
  assert.equal(says(), `qwen-proxy is no longer at this address. ${NOWHERE.message}`);
});

test("an older version that comes back is reloaded, too", async (t) => {
  const { server, page, press, seconds } = await open(t);
  await press("Restart now");
  server.control = refusal("not_found", "nothing here", 404);
  await seconds(2);
  assert.equal(page.reloads, 1);
});

test("after two minutes it says where to look, and goes on looking", async (t) => {
  const { server, page, press, seconds, says, restart } = await open(t);
  await press("Restart now");
  server.control = null;
  await seconds(118);
  assert.match(says(), /^Restarting…/);
  await seconds(4);
  assert.equal(says(), "qwen-proxy did not come back. Look at the Qwen Proxy icon (menu bar on a Mac, notification area on Windows): it says why. Start there tries again.");
  assert.equal(restart.under(), true, "its own words, not the ordinary banner's");
  server.control = control({ id: "two" });
  await seconds(6);
  assert.equal(page.reloads, 1);
});

test("a connection that breaks during the request can still mean a restart", async (t) => {
  const { server, page, press, seconds, says } = await open(t);
  server.restart = null;
  await press("Restart now");
  assert.match(says(), /^Restarting…/);
  server.control = control({ id: "two" });
  await seconds(1);
  assert.equal(page.reloads, 1);
});

test("or none: the same server that is not about to go away was not restarted", async (t) => {
  const { server, press, seconds, says, names, note, posts } = await open(t, { waiting: [DEBUG] });
  server.restart = null;
  await press("Restart now");
  await seconds(13);
  assert.match(says(), /^Restarting…/, "the app may still say yes");
  await seconds(3);
  assert.equal(says(), "1 change waits for a restart: Debugqwen-proxy was not restarted.");
  assert.deepEqual([names(), note(), posts().length], [["Restart now"], "", 1]);
});

test("while the app has said yes the old server is waited for", async (t) => {
  const { server, press, seconds, says } = await open(t);
  await press("Restart now");
  server.control = control({ restart: { ...control().restart, under_way: true } });
  await seconds(29);
  assert.match(says(), /^Restarting…/);
});

for (const waiting of [[], [DEBUG]]) {
  test(`a refusal gives the button back with the server's sentence, ${waiting.length ? "in the bar" : "on the Overview"}`, async (t) => {
    const { server, press, names, says, note, posts, page, restart } = await open(t, { waiting });
    server.restart = refusal("busy", "The app is busy. Try again in a moment.");
    await press("Restart now");
    assert.equal(waiting.length ? says() : note(), `${waiting.length ? "1 change waits for a restart: Debug" : ""}The app is busy. Try again in a moment.`);
    assert.deepEqual([names(), posts().length, page.reloads, restart.under()], [["Restart now"], 1, 0, false]);
    assert.equal(document.activeElement.textContent, "Restart now");
    await restart.read();
    assert.match(says() + note(), /busy/, "it stays until he tries again");
  });
}

test("a server that was restarted meanwhile is not restarted again", async (t) => {
  const { server, press, note, posts } = await open(t);
  server.control = control({ id: "two" }); // seen before asking
  await press("Restart now");
  assert.deepEqual([posts(), note()], [[], "qwen-proxy was restarted since this page last looked."]);
  server.restart = refusal("other_start", "Restarted since this page last looked.");
  const old = server.control;
  t.mock.method(globalThis, "fetch", ((real) => async (url, options) => {
    if (options.method === "POST") server.control = control({ id: "three" });
    return real(url, options);
  })(globalThis.fetch));
  await press("Restart now"); // seen while asking
  assert.notEqual(server.control, old);
  assert.deepEqual([posts().length, note()], [1, "Restarted since this page last looked."]);
  await press("Restart now");
  assert.deepEqual(server.bodies.at(-1), { id: "three" });
});

test("a button that is gone after the refusal leaves the reason of now", async (t) => {
  const { server, press, note, names } = await open(t);
  server.restart = refusal("no_app", "Nothing runs it.");
  t.mock.method(globalThis, "fetch", ((real) => async (url, options) => {
    if (options.method === "POST") server.control = control({ restart: no("no_app", "Nothing would start it again.") });
    return real(url, options);
  })(globalThis.fetch));
  await press("Restart now");
  assert.deepEqual([names(), note()], [[], "Nothing would start it again."]);
});

test("a restart from another tab or device shows here, closes the question and reloads", async (t) => {
  const { server, page, press, dialog, seconds, restart, says, posts } = await open(t, { running_requests: 1 });
  await press("Restart now");
  assert.ok(dialog());
  server.control = control({ restart: { ...control().restart, under_way: true } });
  await restart.read();
  await settle();
  assert.equal(dialog(), null);
  assert.match(says(), /^Restarting…/);
  server.control = control({ id: "two" });
  await seconds(1);
  assert.deepEqual([page.reloads, posts()], [1, []]);
});

test("a hidden page does not ask, and looks at once when it is shown again", async (t) => {
  const { server, page, press, seconds, hide } = await open(t);
  await press("Restart now");
  await seconds(2);
  hide(true);
  await settle();
  server.calls.length = 0;
  await seconds(30);
  assert.deepEqual(server.calls, []);
  server.control = control({ id: "two" });
  hide(false);
  await settle();
  assert.equal(page.reloads, 1);
});

test("what was put back is told line by line, leads to its setting and goes with OK", async (t) => {
  const row = (more) => ({ key: "QWEN_PORT", label: "Port", secret: false, refused: "80", back: "8090", why: "Port 80 is in use by another program.", at: "2026-12-25T04:10:00-05:00", ...more });
  const { server, page, press, slot, says, restart, names } = await open(t, { put_back: [row({ back: null })] });
  const lines = () => slot.querySelectorAll("li").map((node) => node.textContent.replace(/ \(.*/, ""));
  assert.match(says(), /^qwen-proxy did not start with a new setting, so it was put back\./);
  assert.deepEqual(lines(), ["Port: 80 was refused, it is the default again. Port 80 is in use by another program."], "the values as they came");
  server.settings = { groups: [{ name: "Server", settings: [
    { key: "QWEN_PORT", input: "number", kind: "int", default: "8080" },
    { key: "QWEN_DEBUG", input: "toggle", kind: "bool", default: "false" },
    { key: "QWEN_PROXY_MLX_MODE", input: "select", default: "off", choices: [{ value: "off", label: "Off" }, { value: "external", label: "A server of yours" }] }] }] };
  await press("Open the setting");
  assert.deepEqual(page.opened, ["QWEN_PORT"]);
  server.control = control({ waiting: [DEBUG], put_back: [row({ refused: null, why: "It ended." }), row({ key: "QWEN_DEBUG", label: "Debug", refused: "1", back: null, why: "It ended." }),
    row({ key: "QWEN_PROXY_MLX_MODE", label: "MLX", refused: "external", back: "off", why: "It ended." }),
    row({ key: "QWEN_API_KEY", label: "API key", secret: true, refused: "set", back: "set", why: "It ended." })] });
  await restart.read();
  await settle();
  assert.match(says(), /did not start with new settings, so they were put back\..*\n1 change waits for a restart: Debug$/);
  assert.deepEqual(lines(), ["Port: 8080 was refused, it is 8090 again. It ended.", "Debug: On was refused, it is Off again. It ended.",
    "MLX: A server of yours was refused, it is Off again. It ended.", "API key: a new value was put back; type it again to use it. It ended."]);
  const reads = server.calls.filter((call) => call === "GET settings").length;
  await restart.read();
  await settle();
  assert.equal(server.calls.filter((call) => call === "GET settings").length, reads, "read once for the same rows");
  const link = slot.querySelector(".btn-link");
  await restart.read();
  assert.equal(slot.querySelector(".btn-link"), link, "a poll must not take the focus off it");
  server.seen = refusal("not_allowed", "Only this computer can.", 403);
  await press("OK");
  assert.match(says(), /Only this computer can\./);
  server.seen = control();
  await press("OK");
  assert.deepEqual([says(), server.calls.at(-1), names()], ["", "POST control/put-back/seen", ["Restart now"]]);
});
