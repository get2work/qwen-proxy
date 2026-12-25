// Adding, signing in and removing accounts on the Accounts tab (accounts.js, signin.js), over a fake server: every write
// of the page changes its accounts, and `sign` moves a sign-in on.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createAccounts, accountState } = await load("accounts.js");
const { failureText } = await load("signin.js");

const SPARE = "browser-aaaaaaaaaaaa";
const SPARE_CODE = "code-aaaaaaaaaaaa";
const FAMILY = "browser-bbbbbbbbbbbb";
const APPROVE = "https://chat.qwen.ai/authorize?user_code=WXYZ-1234";
const inMinutes = (minutes) => new Date(Date.now() + minutes * 60_000).toISOString();
const signin = (state, more) => ({ state, reason: null, message: null, since: inMinutes(0), until: inMinutes(10), url: null, code: null, ...more });
const browser = (id, label, more) => ({ id, label, default: id === "default", enabled: true, running: null, signed_in: id === "default" ? true : null, login_problem: null, group: null, limits: [], signin: null, ...more });
const code = (id, label, more) => ({ id, label, default: id === "default", enabled: true, logged_in: false, verified: null, linked_browser: "default", weekly_left_pct: null, group: null, limits: [], signin: null, ...more });
const one = () => ({ configured: false, error: null, rotation: { on: true, captcha: "never", order: "list", return: false, events: ["chat_limit"] }, browser: [browser("default", "default")], code: [code("default", "default")], groups: [], moves: [] });
const main = (...more) => ({ name: "main", browser: ["default", ...more], code: ["default"], projects: [], other_projects: true });
const two = (more) => ({ ...one(), configured: true, browser: [browser("default", "default", { group: "main" }), browser(SPARE, "spare", { group: "main", ...more })], groups: [main(SPARE)] });

const flush = async () => { for (let i = 0; i < 40; i++) await new Promise((resolve) => setImmediate(resolve)); };
const named = (root, name) => root.querySelectorAll("button").find((node) => (node.getAttribute("aria-label") ?? node.textContent) === name);
const refusal = (status, message, fields) => Response.json({ error: { message, fields } }, { status });

/** The tab over `body` with a faked clock; `refuse(method, path, sent)` may answer a write itself. */
async function page(t, body, { refuse = () => null, hostname = "127.0.0.1", said = {} } = {}) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = { body, writes: [], gets: 0, login: null };
  const rows = () => [...server.body.browser, ...server.body.code];
  const find = (id) => rows().find((row) => row.id === id && !(row.default && "logged_in" in row));
  function put(name, group) {
    server.body.groups = [...server.body.groups.filter((other) => other.name !== name), { name, ...group }];
    for (const kind of ["browser", "code"]) for (const row of server.body[kind]) row.group = server.body.groups.find((other) => other[kind].includes(row.id))?.name ?? null;
  }
  /** What the server does with take_over. */
  function takeOver(kind, id) {
    const { name, ...group } = server.body.groups.find((other) => other.browser.includes("default")) ?? main();
    put(name, { ...group, [kind]: [...group[kind], id] });
  }
  function write(method, path, sent) {
    if (path === "/code/login") return server.login = { state: "pending", user_code: "WXYZ-1234", authorization_url: APPROVE, expires_at: Date.now() / 1000 + 600, opened: "chrome" };
    if (path === "/code/login/cancel") return server.login = { state: "idle" };
    if (path === "/settings") {
      server.body.rotation.on = sent.value === "true";
      return { ok: true, applied: true };
    }
    if (method === "POST" && path === "/accounts") {
      if (sent.kind === "browser") server.body.browser.push(browser(server.body.browser.length > 1 ? FAMILY : SPARE, sent.label, { signin: signin("opening") }));
      else server.body.code.push(code(SPARE_CODE, sent.label, { linked_browser: sent.browser, signin: signin("waiting", { url: APPROVE, code: "WXYZ-1234" }) }));
      const added = server.body[sent.kind].at(-1).id;
      if (sent.take_over) takeOver(sent.kind, added);
      return { ...server.body, added };
    }
    if (path.startsWith("/accounts/groups/")) {
      put(path.split("/").at(-1), sent);
      return server.body;
    }
    const id = path.split("/")[2];
    if (method === "DELETE") {
      for (const kind of ["browser", "code"]) {
        server.body[kind] = server.body[kind].filter((row) => row.id !== id);
        for (const group of server.body.groups) group[kind] = group[kind].filter((other) => other !== id);
      }
      const added = [...server.body.browser, ...server.body.code].some((row) => !row.default);
      if (!added) Object.assign(server.body, { groups: [], configured: false });
      if (!added) for (const row of [...server.body.browser, ...server.body.code]) row.group = null;
      return { ...server.body, notice: said[id] ?? "3 chats stay on chat.qwen.ai." };
    }
    if (sent.take_over) {
      takeOver(id.split("-")[0], id);
      return server.body;
    }
    find(id).signin = path.endsWith("/cancel") ? signin("failed", { reason: "cancelled" }) : signin("waiting");
    return server.body;
  }
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const path = decodeURIComponent(url.replace("/ui/api", ""));
    if (path === "/session") return Response.json({ token: "t" });
    if (options.method === "GET") {
      if (path === "/code") return Response.json({ login: server.login });
      if (path === "/accounts") server.gets++;
      return path === "/accounts" ? Response.json(server.body) : Response.json({});
    }
    const sent = JSON.parse(options.body);
    server.writes.push([options.method, path, sent]);
    return refuse(options.method, path, sent) ?? Response.json(write(options.method, path, sent));
  });
  document.hidden = false;
  document.activeElement = document.body;
  globalThis.window = el("div");
  globalThis.location = { hash: "#accounts", hostname };
  const panel = el("section");
  document.body.append(panel);
  const accounts = createAccounts(panel);
  t.after(() => {
    accounts.hide();
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.body.replaceChildren();
  });
  accounts.show();
  await flush();
  const p = {
    panel, server, accounts, find,
    dialog: () => document.body.querySelector("dialog"),
    press: async (name) => {
      const button = named(p.dialog() ?? panel, name);
      assert.ok(button, `no button "${name}"`);
      assert.equal(button.disabled, false, `"${name}" is off`);
      button.focus();
      button.click();
      await flush();
    },
    /** Time passes and the page polls. */
    pass: async (ms) => {
      t.mock.timers.tick(ms);
      await flush();
    },
    sign: async (id, state, more) => {
      find(id).signin = signin(state, more);
      await p.pass(2000);
    },
    /** How often the accounts are read in a minute. */
    minute: async () => {
      const before = server.gets;
      for (let s = 0; s < 60; s++) await p.pass(1000);
      return server.gets - before;
    },
    remove: async (name) => {
      await p.press(`Remove ${name}`);
      const typed = p.dialog().querySelector("#account-remove-confirm");
      typed.value = name;
      typed.dispatchEvent(new Event("input"));
      await p.press("Remove account");
    },
    card: (name) => panel.querySelectorAll("article").find((node) => node.getAttribute("aria-label") === `Account ${name}`),
  };
  return p;
}

test("from the page with one account to one that takes over: one button, then only the sign-in", async (t) => {
  const p = await page(t, one());
  assert.match(p.panel.textContent, /may be against Qwen's terms/);
  assert.equal(p.panel.querySelectorAll("code").length, 1, "the terminal is one line at the end");
  assert.equal(p.panel.querySelector("input").value, "spare");
  await p.press("Add and open Chrome");
  assert.deepEqual(p.server.writes, [["POST", "/accounts", { kind: "browser", label: "spare", take_over: true }]]);
  assert.match(p.dialog().textContent, /Sign in to spare.*A Chrome window opens.*Sign in to Qwen in that window.*Qwen confirms it/);
  await p.sign(SPARE, "waiting");
  assert.match(p.dialog().textContent, /Chrome is open.*This page notices by itself.*left/);
  await p.sign(SPARE, "confirmed");
  assert.match(p.dialog().textContent, /Signed in\. Leave its Chrome window open.*It takes over when default meets a limit\. There is nothing else to do/);
  assert.equal(p.dialog().querySelector('[role="status"]').textContent, "spare is signed in.");
  await p.press("Done");
  assert.equal(p.dialog(), null);
  assert.equal(document.activeElement, p.card("spare"));
  assert.match(p.card("spare").textContent, /ready/);
});

test("closing the dialog or reloading the page ends nothing: the card shows the same steps", async (t) => {
  const p = await page(t, one());
  await p.press("Add and open Chrome");
  await p.sign(SPARE, "waiting");
  await p.press("Close");
  assert.match(p.card("spare").textContent, /waiting for your sign-in.*Sign in to Qwen in that window/);
  assert.equal(p.server.writes.length, 1, "nothing was cancelled");
  p.accounts.hide();
  p.panel.replaceChildren();
  const again = createAccounts(p.panel);
  t.after(() => again.hide());
  again.show();
  await flush();
  assert.match(p.card("spare").textContent, /Sign in to Qwen in that window/);
  await p.sign(SPARE, "confirmed");
  assert.match(p.card("spare").textContent, /Signed in/);
});

test("it looks every 2 s while something waits, and as before otherwise", async (t) => {
  const p = await page(t, two({ signin: signin("waiting") }));
  const start = p.server.gets;
  await p.pass(2000);
  await p.pass(2000);
  assert.equal(p.server.gets, start + 2);
  p.find(SPARE).signin = signin("confirmed");
  await p.pass(2000);
  const after = p.server.gets;
  await p.pass(2000);
  await p.pass(12_000);
  assert.equal(p.server.gets, after);
  await p.pass(1000);
  assert.equal(p.server.gets, after + 1);
});

test("Qwen Code chosen with it follows by itself once somebody is signed in, also with the dialog closed", async (t) => {
  const p = await page(t, one());
  p.panel.querySelectorAll("input").find((node) => node.dataset.key === "new-code").checked = true;
  await p.press("Add and open Chrome");
  assert.match(p.dialog().textContent, /Qwen Code follows after this/);
  await p.press("Close");
  await p.sign(SPARE, "waiting");
  assert.equal(p.server.writes.length, 1);
  await p.sign(SPARE, "confirmed");
  assert.deepEqual(p.server.writes.slice(1), [["POST", "/accounts", { kind: "code", label: "spare-code", browser: SPARE, take_over: true }]]);
  assert.match(p.card("spare-code").textContent, /Approve it in the Chrome window of spare.*WXYZ-1234/);
  assert.equal(p.card("spare-code").querySelector("a"), null, "a link would open where another login may be signed in");
  await p.pass(2000);
  assert.equal(p.server.writes.length, 2, "it is asked for once");
});

test("the page can say what a reload would lose: the form that was changed, and a wish for Qwen Code", async (t) => {
  assert.deepEqual(createAccounts(el("section")).unsaved(), [], "the tab was never opened");
  const p = await page(t, one());
  assert.deepEqual(p.accounts.unsaved(), [], "the name that was offered is nobody's work");
  p.panel.querySelectorAll("input").find((node) => node.dataset.key === "new-code").checked = true;
  assert.deepEqual(p.accounts.unsaved(), ["the new account"]);
  await p.press("Add and open Chrome");
  await p.sign(SPARE, "waiting");
  assert.deepEqual(p.accounts.unsaved(), ["Qwen Code for spare"]);
  await p.sign(SPARE, "confirmed");
  assert.deepEqual(p.accounts.unsaved(), [], "the server has it now");
});

/** A new account with Qwen Code ticked, whose sign-in is waited for; the dialog is closed. */
async function withWish(t, options) {
  const p = await page(t, one(), options);
  p.panel.querySelectorAll("input").find((node) => node.dataset.key === "new-code").checked = true;
  await p.press("Add and open Chrome");
  await p.press("Close");
  await p.sign(SPARE, "waiting");
  return p;
}

test("with Qwen Code still to come, a sign-in that is over is not looked at every 2 s, however it ended", async (t) => {
  for (const [how, end] of [
    ["the time ran out", (p) => p.sign(SPARE, "failed", { reason: "timeout" })],
    ["cancelled here", (p) => p.press("Cancel the sign-in to spare")],
    ["cancelled in another tab", (p) => p.sign(SPARE, "failed", { reason: "cancelled" })],
    ["forgotten by the server", async (p) => {
      p.find(SPARE).signin = null;
      await p.pass(2000);
    }],
    ["removed here", (p) => p.remove("spare")],
    ["removed in another tab", async (p) => {
      p.server.body = one();
      await p.pass(2000);
    }],
  ]) {
    await t.test(how, async (t) => {
      const p = await withWish(t);
      await end(p);
      assert.ok(await p.minute() <= 5, "it still looks every 2 s");
      assert.equal(p.server.writes.filter(([, , sent]) => sent.kind === "code").length, 0);
    });
  }
});

test("a sign-in that ended while another dialog is open is not looked at every 2 s either", async (t) => {
  const p = await page(t, two({ signin: signin("waiting") }));
  await p.press("Rename spare");
  p.find(SPARE).signin = signin("failed", { reason: "timeout" });
  await p.pass(2000);
  assert.ok(await p.minute() <= 5);
});

test("the wish for Qwen Code holds over a failed or cancelled sign-in, until somebody is signed in", async (t) => {
  const p = await withWish(t);
  await p.sign(SPARE, "failed", { reason: "timeout" });
  await p.press("Try again: spare");
  await p.press("Cancel the sign-in to spare");
  await p.press("Try again: spare");
  assert.ok(p.server.writes.every(([, , sent]) => sent.kind !== "code"));
  await p.sign(SPARE, "confirmed");
  assert.deepEqual(p.server.writes.at(-1), ["POST", "/accounts", { kind: "code", label: "spare-code", browser: SPARE, take_over: true }]);
  assert.match(p.card("spare-code").textContent, /WXYZ-1234/);
});

test("the wish also holds when the server no longer keeps how the sign-in ended", async (t) => {
  const p = await withWish(t);
  Object.assign(p.find(SPARE), { signin: null, signed_in: true });
  await p.pass(2000);
  assert.equal(p.server.writes.at(-1)[2].kind, "code");
});

test("Qwen Code that was refused is not asked for again by itself: the card says why, and offers it", async (t) => {
  const p = await page(t, one(), { refuse: (method, path, sent) => (sent.kind === "code" ? refusal(409, "accounts.json is locked") : null) });
  p.panel.querySelectorAll("input").find((node) => node.dataset.key === "new-code").checked = true;
  await p.press("Add and open Chrome");
  await p.sign(SPARE, "confirmed");
  assert.match(p.dialog().textContent, /Qwen Code was not added: accounts\.json is locked/);
  await p.pass(2000);
  await p.pass(15_000);
  assert.equal(p.server.writes.length, 2);
  await p.press("Done");
  assert.ok(named(p.panel, "Use Qwen Code with spare"));
});

test("a poll does not redraw the page under any other dialog", async (t) => {
  const p = await page(t, two());
  const card = p.card("spare");
  await p.press("Rename spare");
  p.server.body.browser[0].limits = [{ kind: "chat", until: inMinutes(60) }];
  await p.pass(15_000);
  assert.equal(p.card("spare"), card);
  p.dialog().close();
  await p.pass(15_000);
  assert.match(p.card("default").textContent, /Chat limit reached/);
});

test("a group that exists already gets the account at its end; with several, the person picks", async (t) => {
  const body = two();
  body.groups[0] = { ...main(SPARE), name: "ours", projects: ["site"] };
  for (const row of body.browser) row.group = "ours";
  const p = await page(t, body);
  await p.press("Add account");
  assert.equal(p.dialog().querySelector("input").value, "spare 2");
  assert.match(p.dialog().textContent, /when another account of group ours meets a limit/);
  await p.press("Add and open Chrome");
  assert.deepEqual(p.server.writes, [["POST", "/accounts", { kind: "browser", label: "spare 2", take_over: true }]]);
  await p.press("Close");
  p.server.body.groups.push({ name: "private", browser: [], code: [], projects: ["diary"], other_projects: false });
  await p.pass(15_000);
  await p.press("Add account");
  const pick = p.dialog().querySelector("select");
  assert.equal(pick.value, "ours");
  assert.deepEqual(pick.querySelectorAll("option").map((node) => node.textContent), ["Group ours", "Group private", "No group for now"]);
  pick.value = "private";
  p.server.body.browser = p.server.body.browser.filter((row) => row.id !== FAMILY);
  p.dialog().querySelector("input").value = "third";
  await p.press("Add and open Chrome");
  assert.deepEqual(p.server.writes.slice(1), [["POST", "/accounts", { kind: "browser", label: "third", take_over: false }],
    ["PUT", "/accounts/groups/private", { browser: [p.server.body.browser.at(-1).id], code: [], projects: ["diary"], other_projects: false }]]);
});

test("an account that takes over for nobody is offered the step that is left, in the dialog and on its card", async (t) => {
  let locked = true;
  const p = await page(t, one(), { refuse: (method) => (method === "PATCH" && locked ? refusal(409, "accounts.json is locked") : null) });
  p.panel.querySelectorAll("input").find((node) => node.dataset.key === "new-over").checked = false;
  await p.press("Add and open Chrome");
  assert.equal(p.server.writes[0][2].take_over, false);
  await p.sign(SPARE, "confirmed", { message: "Whether it is another login is checked later." });
  assert.match(p.dialog().textContent, /is checked later.*Let it take over when default meets a limit\?.*terms/);
  await p.press("Let spare take over at a limit");
  assert.match(p.dialog().textContent, /Not saved: accounts\.json is locked/);
  locked = false;
  await p.press("Let spare take over at a limit");
  assert.deepEqual(p.server.writes.at(-1), ["PATCH", `/accounts/${SPARE}`, { take_over: true }]);
  assert.match(p.dialog().textContent, /It takes over when default meets a limit/);
  await p.press("Done");
  assert.equal(named(p.panel, "Let spare take over at a limit"), undefined);
});

test("moving at a limit is switched on the page itself", async (t) => {
  const body = two({ signin: signin("confirmed") });
  body.rotation.on = false;
  const p = await page(t, body);
  const box = p.panel.querySelector('[role="switch"]');
  box.checked = true;
  box.dispatchEvent(new Event("change"));
  await flush();
  assert.deepEqual(p.server.writes, [["POST", "/settings", { key: "QWEN_PROXY_ROTATE", value: "true" }]]);
  assert.match(p.panel.querySelector(".rotation-line").textContent, /on.*A turn goes to the next account/);
});

test("every account that needs it can be signed in, shown again and cancelled with a button", async (t) => {
  const body = two({ signed_in: false });
  body.browser[0].signed_in = false;
  body.browser.push(browser(FAMILY, "family", { running: false, signed_in: true }));
  const p = await page(t, body);
  await p.press("Sign in: default");
  await p.press("Sign in: spare");
  await p.press("Open Chrome: family");
  assert.deepEqual(p.server.writes.map(([, path]) => path), ["/accounts/default/login", `/accounts/${SPARE}/login`, `/accounts/${FAMILY}/login`]);
  assert.equal(document.activeElement.getAttribute("aria-label"), "Cancel the sign-in to family");
  await p.press("Show that window: spare");
  assert.deepEqual(p.server.writes.at(-1), ["POST", `/accounts/${SPARE}/login`, {}]);
  await p.press("Cancel the sign-in to spare");
  assert.match(p.card("spare").textContent, /You stopped the sign-in.*Try again/);
  assert.equal(document.activeElement.getAttribute("aria-label"), "Try again: spare");
  assert.doesNotMatch(p.panel.textContent, /accounts login|warmup/);
});

test("the default Qwen Code login runs on this page too", async (t) => {
  const p = await page(t, two());
  await p.press("Log in to Qwen Code: default");
  const card = () => p.panel.querySelectorAll("section").find((node) => node.getAttribute("aria-label") === "Qwen Code accounts");
  assert.match(card().textContent, /WXYZ-1234.*That page just opened/);
  assert.equal(card().querySelector("a").getAttribute("href"), APPROVE);
  await p.press("Cancel the sign-in to default");
  assert.deepEqual(p.server.writes.map(([, path]) => path), ["/code/login", "/code/login/cancel"]);
  assert.doesNotMatch(card().textContent, /WXYZ/);
});

test("only Qwen's own page becomes a link or an address to copy", async (t) => {
  const body = two();
  body.code.push(code(SPARE_CODE, "loose", { linked_browser: null, signin: signin("waiting", { url: "https://evil.example/x", code: "WXYZ-1234" }) }));
  const p = await page(t, body);
  assert.match(p.card("loose").textContent, /WXYZ-1234/);
  assert.equal(p.card("loose").querySelector("a"), null);
  assert.equal(p.card("loose").querySelector(".copy-btn"), null);
});

test("every reason says what to do next; the server's words count where it knows more, and for a new reason", () => {
  globalThis.location = { hostname: "10.0.0.5" };
  const say = (kind, reason, message = null) => failureText(kind, { id: SPARE, label: "spare", signin: signin("failed", { reason, message }) });
  for (const kind of ["browser", "code"]) {
    for (const reason of ["timeout", "cancelled", "closed", "wrong_login", "same_login", "no_answer", "no_chrome", "refused"]) {
      const [what, next] = say(kind, reason);
      assert.notEqual(what, "The sign-in did not work.", `${kind} ${reason}`);
      assert.match(next, /[Tt]ry again|until you/, `${kind} ${reason}`);
    }
    assert.deepEqual(say(kind, "new_one", "Said so."), ["Said so.", "Press Try again."]);
    assert.equal(say(kind, "same_login", "That is the login of family. Use the other one and try again.")[1], "That is the login of family. Use the other one and try again.");
    assert.match(say(kind, "refused", "The plan has no Qwen Code.")[1], /The plan has no Qwen Code\. Press Try again/);
    assert.doesNotMatch(say(kind, "timeout", "Nobody came.")[1], /Nobody came/);
  }
});

test("a rebuild behind the dialog neither closes it nor takes the focus, and a limit met meanwhile shows in it", async (t) => {
  const p = await page(t, one());
  await p.press("Add and open Chrome");
  await p.sign(SPARE, "waiting");
  const dialog = p.dialog();
  const cancel = named(dialog, "Cancel the sign-in to spare");
  cancel.focus();
  p.server.body.browser[0].limits = [{ kind: "chat", until: inMinutes(60) }];
  p.find(SPARE).limits = [{ kind: "captcha", until: null }];
  await p.pass(2000);
  assert.equal(p.dialog(), dialog);
  assert.match(dialog.textContent, /A captcha waits for you in its Chrome/);
  assert.match(p.card("default").textContent, /Chat limit reached/);
  assert.ok(dialog.contains(document.activeElement));
  assert.equal(document.activeElement.getAttribute("aria-label"), "Cancel the sign-in to spare");
  await p.sign(SPARE, "failed", { reason: "closed" });
  assert.ok(dialog.contains(document.activeElement), "Cancel is gone, the focus stays in the dialog");
  await p.press("Try again: spare");
  assert.equal(p.find(SPARE).signin.state, "waiting");
});

test("the form for a new account is not cleared by a poll and keeps the focus", async (t) => {
  const p = await page(t, one());
  const name = p.panel.querySelector("input");
  name.value = "family";
  name.focus();
  p.server.body.browser[0].limits = [{ kind: "chat", until: inMinutes(60) }];
  await p.pass(15_000);
  assert.match(p.panel.textContent, /Chat limit reached/);
  assert.equal(p.panel.querySelector("input").value, "family");
  assert.equal(document.activeElement, name);
});

test("a name that is taken or refused is said at the field", async (t) => {
  const p = await page(t, two(), { refuse: (method, path) => (path === "/accounts" ? refusal(400, "bad", { label: "This name is not allowed." }) : null) });
  await p.press("Add account");
  const name = p.dialog().querySelector("input");
  for (const [value, words] of [["SPARE", /already has this name/], ["default", /the account you already have/], ["a@b", /A name has/], ["fine", /This name is not allowed/]]) {
    name.value = value;
    await p.press("Add and open Chrome");
    assert.match(p.dialog().textContent, words);
    assert.equal(document.activeElement, name);
  }
  assert.equal(p.server.writes.length, 1, "only the last one was sent");
});

test("on another device the steps say where the Chrome opened", async (t) => {
  const p = await page(t, two({ signin: signin("waiting") }), { hostname: "10.0.0.5" });
  assert.match(p.card("spare").textContent, /Chrome is open on the computer where qwen-proxy runs.*You are on another device/);
});

test("removing says what stays and what goes, and wants the name typed", async (t) => {
  let busy = true;
  const p = await page(t, two({ chats: 3, deletable: true }), { refuse: (method) => (method === "DELETE" && busy ? refusal(409, "spare is answering a request. Try again when it is done.") : null) });
  await p.press("Remove spare");
  const text = p.dialog().textContent;
  assert.match(text, /takes it out of group main\. At Qwen nothing is deleted/);
  assert.match(text, /Group main then has one browser account left/);
  assert.match(text, /qwen-proxy's list of its 3 chats/);
  assert.equal(named(p.dialog(), "Remove account").disabled, true);
  const typed = p.dialog().querySelector("#account-remove-confirm");
  typed.value = "spare";
  typed.dispatchEvent(new Event("input"));
  p.dialog().querySelectorAll("input").find((node) => node.getAttribute("type") === "checkbox" && node.checked).checked = false;
  await p.press("Remove account");
  assert.match(p.dialog().textContent, /spare is answering a request/);
  busy = false;
  await p.press("Remove account");
  assert.deepEqual(p.server.writes.at(-1), ["DELETE", `/accounts/${SPARE}`, { delete_profile: false, forget_chats: true }]);
  assert.equal(p.dialog(), null);
  assert.match(p.panel.textContent, /Removed spare\..*3 chats stay on chat\.qwen\.ai/);
  assert.notEqual(document.activeElement, document.body);
});

test("its Qwen Code account goes along, and is not asked for twice when the second removal is refused", async (t) => {
  let busy = true;
  const body = two();
  body.code.push(code(SPARE_CODE, "spare-code", { linked_browser: SPARE, logged_in: true, group: "main" }));
  const p = await page(t, body, { refuse: (method, path) => (method === "DELETE" && path.endsWith(SPARE) && busy ? refusal(409, "spare is answering a request.") : null) });
  await p.press("Remove spare");
  const typed = p.dialog().querySelector("#account-remove-confirm");
  typed.value = "spare";
  typed.dispatchEvent(new Event("input"));
  await p.press("Remove account");
  assert.match(p.dialog().textContent, /spare is answering a request/);
  busy = false;
  await p.press("Remove account");
  assert.deepEqual(p.server.writes.map(([, path]) => path), [`/accounts/${SPARE_CODE}`, `/accounts/${SPARE}`, `/accounts/${SPARE}`]);
  assert.deepEqual(p.server.writes[0][2], { delete_credentials: true });
  assert.equal(p.card("spare-code"), undefined);
});

test("removing says once that the Chrome window closes, whatever is ticked, and only when it is open", async (t) => {
  for (const [more, closes] of [
    [{ running: true }, 1], [{ running: true, deletable: false }, 1], [{ signin: signin("waiting") }, 1], [{ signin: signin("confirmed") }, 1],
    [{ running: false, signin: signin("confirmed") }, 0], [{ running: false }, 0], [{}, 0], [{ signin: signin("failed", { reason: "closed" }) }, 0],
  ]) {
    await t.test(JSON.stringify(more).slice(0, 60), async (t) => {
      const p = await page(t, two(more));
      await p.press("Remove spare");
      assert.equal(p.dialog().textContent.match(/closes/g)?.length ?? 0, closes);
      if (closes) assert.match(p.dialog().textContent, /qwen-proxy forgets this account, closes its Chrome window and takes it out of group main\./);
    });
  }
});

test("what the server could not delete is said after the dialog, in the place that gets the focus", async (t) => {
  const left = "Some files of its Chrome profile could not be deleted.";
  const p = await page(t, two(), { said: { [SPARE]: left } });
  await p.remove("spare");
  assert.equal(p.dialog(), null);
  assert.equal(document.activeElement.textContent, left);
  assert.equal(document.activeElement.hidden, false);
  await p.pass(15_000);
  assert.match(p.panel.textContent, /could not be deleted/, "a poll takes it away");
});

test("with its Qwen Code account the words of both removals are shown, also when only the first one worked", async (t) => {
  let busy = false;
  const body = () => {
    const made = two();
    made.code.push(code(SPARE_CODE, "spare-code", { linked_browser: SPARE, logged_in: true, group: "main" }));
    return made;
  };
  const options = { said: { [SPARE_CODE]: "Its login file could not be deleted.", [SPARE]: "Its Chrome profile was deleted." },
    refuse: (method, path) => (method === "DELETE" && path.endsWith(SPARE) && busy ? refusal(409, "spare is answering a request.") : null) };
  await t.test("both", async (t) => {
    const p = await page(t, body(), options);
    await p.remove("spare");
    assert.equal(document.activeElement.textContent, "spare-code: Its login file could not be deleted. Its Chrome profile was deleted.");
  });
  await t.test("the first, then Cancel", async (t) => {
    busy = true;
    const p = await page(t, body(), options);
    await p.remove("spare");
    assert.match(p.dialog().textContent, /spare is answering a request\. spare-code is removed already\./);
    await p.press("Cancel");
    assert.equal(p.card("spare-code"), undefined, "the page still shows it");
    assert.ok(p.card("spare"));
    assert.match(p.panel.textContent, /spare-code: Its login file could not be deleted/);
  });
});

test("after the last added account the page is that of somebody with one account again, with a fresh form", async (t) => {
  const p = await page(t, one());
  const [content, notice] = [p.panel.lastChild, p.panel.querySelectorAll(".callout")[0]];
  const words = () => content.textContent;
  const before = words();
  p.panel.querySelector("input").value = "family";
  await p.press("Add and open Chrome");
  await p.sign(SPARE, "confirmed");
  await p.press("Done");
  assert.notEqual(words(), before);
  await p.remove("family");
  assert.equal(words(), before);
  assert.equal(p.panel.querySelector("input").value, "spare");
  assert.equal(notice.hidden, false);
  assert.equal(named(p.panel, "Add account").hidden, true);
  assert.equal(named(p.panel, "Add and open Chrome").disabled, false);
});

test("removing offers nothing that the server would refuse or that is not there", async (t) => {
  const p = await page(t, two({ chats: 0, deletable: false }));
  await p.press("Remove spare");
  assert.equal(p.dialog().querySelectorAll("input").length, 1);
  assert.match(p.dialog().textContent, /is one you chose yourself, so it stays/);
});

test("a caller that may not change the accounts gets no buttons for it", async (t) => {
  const body = { ...one(), error: "added accounts are only shown to this computer" };
  body.browser[0].signed_in = false;
  const p = await page(t, body);
  assert.match(p.panel.textContent, /Sign in from the computer where qwen-proxy runs/);
  assert.equal(named(p.panel, "Sign in: default"), undefined);
  assert.equal(named(p.panel, "Add and open Chrome"), undefined);
});

test("the state of the sign-in comes before what was known of the account", () => {
  assert.deepEqual(accountState(browser(SPARE, "s", { running: false, signin: signin("waiting") })), ["waiting for your sign-in", "warn"]);
  assert.deepEqual(accountState(browser(SPARE, "s", { signin: signin("confirmed") })), ["ready", "ok"]);
  assert.deepEqual(accountState(browser(SPARE, "s", { signed_in: false, signin: signin("confirmed") })), ["needs sign-in", "warn"]);
  assert.deepEqual(accountState(browser(SPARE, "s", { signin: signin("failed", { reason: "timeout" }) })), ["needs sign-in", "warn"]);
  assert.deepEqual(accountState(browser(SPARE, "s", { signin: signin("failed", { reason: "no_answer" }) })), ["sign-in not confirmed", "warn"]);
});
