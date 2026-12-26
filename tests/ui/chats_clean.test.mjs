// The Qwen chats tab's "Delete chats unused for 7 days" (chats_clean.js), over a stand-in for the two routes that refuses what
// dashboard.chats_prune refuses. Not here: the real routes (test_dashboard_api.py) and Qwen.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createChats } = await load("chats.js");

const settle = async (rounds = 40) => {
  for (let n = 0; n < rounds; n++) await new Promise((resolve) => setImmediate(resolve));
};
const chat = (n, days = 30, more = {}) => ({ id: `chat-${n}`, title: `Chat ${n}`, project: n % 2 ? "odd" : "even", model: "qwen4-max", days, prunable: true, ...more });
const many = (count, days) => Array.from({ length: count }, (_, n) => chat(n, days));

/** `prune(ids, nth)` may answer in place of the route, or throw as a network that is gone does. */
async function open(t, records, { prune = null, key = null } = {}) {
  const server = { records, batches: [], ages: [], refused: [], listHeld: null };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const { pathname, searchParams } = new URL(url, "http://127.0.0.1");
    if (pathname.endsWith("/session")) return Response.json({ token: "t" });
    if (pathname.endsWith("/settings")) return Response.json({ groups: [{ name: "Login", settings: [{ key: "QWEN_API_KEY", value: key }] }] });
    if (pathname.endsWith("/chats/prune")) {
      if ("account" in JSON.parse(options.body)) return Response.json({ detail: "unknown field" }, { status: 400 });
      const { ids, confirm, older_than } = JSON.parse(options.body);
      server.ages.push(older_than);
      const known = new Set(server.records.map((record) => record.id));
      if (ids.length > 200 || new Set(ids).size !== ids.length || confirm !== `DELETE ${ids.length}` || !ids.every((id) => known.has(id))) {
        server.refused.push(ids);
        return Response.json({ error: { message: "refused" } }, { status: 400 });
      }
      server.batches.push(ids);
      const answer = await prune?.(ids, server.batches.length, server);
      if (answer) return Response.json(answer);
      server.records = server.records.filter((record) => !ids.includes(record.id));
      return Response.json({ deleted: ids.length, gone: 0, failed: 0, errors: [] });
    }
    const days = Number.parseInt(searchParams.get("older_than") ?? "0", 10);
    const project = searchParams.get("project");
    const rows = server.records.filter((record) => record.days >= days && (!project || record.project === project));
    const total = server.records.length;
    if (!searchParams.has("older_than")) await server.listHeld;
    return Response.json({ chats: rows.map((record) => ({ ...record, last_used: "2026-11-01T10:00:00Z", created: "2026-11-01T10:00:00Z", age_s: record.days * 86400 })), total, path: "chats.json" });
  });
  const panel = el("section");
  document.body.append(panel);
  t.after(() => document.body.replaceChildren());
  const page = createChats(panel);
  page.show();
  await settle();
  const card = panel.querySelector(".clean");
  const button = card.querySelector(".btn-danger");
  const dialogs = () => document.querySelectorAll("dialog");
  const days = card.querySelector("input");
  const type = (field, value) => {
    field.value = value;
    field.dispatchEvent(new Event("input"));
  };
  async function ask() {
    button.click();
    await settle();
    return dialogs().at(-1);
  }
  const go = (dialog) => dialog.querySelectorAll("button").at(-1);
  async function confirm(phrase) {
    const dialog = await ask();
    type(dialog.querySelector("#clean-confirm"), phrase);
    go(dialog).click();
  }
  return { server, panel, page, card, button, days, type, dialogs, ask, go, confirm, outcome: card.querySelector(".clean-outcome"), stop: card.querySelector(".clean-progress button") };
}

test("the button says how many chats there are and asks before anything is deleted", async (t) => {
  const { server, button, card, ask, go, type, dialogs } = await open(t, [chat(1), chat(2), chat(3, 6), chat(4, 30, { prunable: false })]);
  assert.equal(button.textContent, "Delete chats unused for 7 days (2)");
  const dialog = await ask();
  const text = dialog.textContent;
  assert.match(text, /Delete 2 chats at Qwen/);
  assert.match(text, /at Qwen, for good, from the account default, the one qwen-proxy's Chrome is signed in to/);
  assert.match(text, /nobody can bring them back/);
  assert.match(text, /Chat 1.*Chat 2/);
  assert.doesNotMatch(text, /Chat 3|Chat 4/);
  assert.equal(go(dialog).disabled, true);
  type(dialog.querySelector("#clean-confirm"), "DELETE 3");
  assert.equal(go(dialog).disabled, true);
  dialog.querySelectorAll("button")[0].click();
  await settle();
  assert.equal(dialogs().length, 0);
  assert.deepEqual(server.batches, []);
  assert.equal(card.querySelector(".clean-progress").hidden, true);
});

test("the days and the project of the tab narrow it, and a day that is none deletes nothing", async (t) => {
  const { button, days, type, panel, card, ask } = await open(t, [chat(1, 3), chat(2, 3), chat(3, 40)]);
  type(days, "2");
  await settle();
  assert.equal(button.textContent, "Delete chats unused for 2 days (3)");
  const project = panel.querySelector("select");
  project.value = "odd";
  project.dispatchEvent(new Event("change"));
  await settle();
  assert.equal(button.textContent, "Delete chats unused for 2 days (2)");
  assert.match((await ask()).textContent, /in the project odd/);
  for (const bad of ["", "0", "-1", "1.5"]) {
    type(days, bad);
    await settle(5);
    assert.equal(button.disabled, true, bad);
    assert.match(card.textContent, /Enter a number of days/);
  }
});

test("a stored login key is named as the account", async (t) => {
  const { ask } = await open(t, [chat(1)], { key: "set" });
  assert.match((await ask()).textContent, /for good, from the account of your QWEN_API_KEY\. They/);
});

test("many go in batches of 200, each chat once, with one confirmation", async (t) => {
  const seen = [];
  const { server, confirm, outcome, button, card, dialogs } = await open(t, [...many(450, 30), chat(900, 1)], {
    prune: () => void seen.push([card.querySelector("progress").value, card.querySelector(".clean-progress").hidden, button.disabled]),
  });
  await confirm("DELETE 450");
  await settle(200);
  assert.deepEqual(server.batches.map((ids) => ids.length), [200, 200, 50]);
  assert.equal(new Set(server.batches.flat()).size, 450);
  assert.deepEqual(seen, [[0, false, true], [200, false, true], [400, false, true]]);
  assert.equal(outcome.textContent, "Deleted 450 chats.");
  assert.deepEqual(server.records.map((record) => record.id), ["chat-900"]);
  assert.equal(card.querySelector(".clean-progress").hidden, true);
  assert.equal(button.disabled, true, "none is left");
  assert.equal(dialogs().length, 0);
});

test("a captcha in the middle stops it, says why and how many are left, and the button goes on", async (t) => {
  const { server, confirm, outcome, button } = await open(t, many(450), {
    prune: (ids, nth, own) => {
      if (nth !== 2) return null;
      own.records = own.records.filter((record) => !ids.slice(0, 30).includes(record.id));
      return { deleted: 30, gone: 0, failed: 0, errors: ["stopped: a slider captcha waits for you in Chrome"] };
    },
  });
  await confirm("DELETE 450");
  await settle(200);
  assert.equal(server.batches.length, 2, "nothing is sent after it");
  assert.equal(outcome.textContent, "Stopped: a slider captcha waits for you in Chrome. Deleted 230 of 450 chats. 220 chats are left; the button goes on with them.");
  assert.equal(button.textContent, "Delete chats unused for 7 days (220)");
  await confirm("DELETE 220");
  await settle(200);
  assert.equal(server.records.length, 0);
});

test("one chat that Qwen refuses, or an error of the server, stops it too", async (t) => {
  const { server, confirm, outcome } = await open(t, many(250), {
    prune: (ids, nth, own) => {
      own.records = own.records.filter((record) => record.id === ids[0] || !ids.includes(record.id));
      return { deleted: ids.length - 1, gone: 0, failed: 1, errors: [`${ids[0]}: HTTP 500: try later`] };
    },
  });
  await confirm("DELETE 250");
  await settle(200);
  assert.equal(server.batches.length, 1);
  assert.match(outcome.textContent, /HTTP 500: try later\. Deleted 199 of 250 chats\. 51 chats are left/);
});

test("no answer: it stops, and does not say that the batch stayed or went", async (t) => {
  const { server, confirm, outcome } = await open(t, many(250), {
    prune: () => {
      throw new TypeError("connection lost");
    },
  });
  await confirm("DELETE 250");
  await settle(200);
  assert.equal(server.batches.length, 1);
  assert.match(outcome.textContent, /^Stopped: qwen-proxy is not responding\. Deleted 0 of 250 chats\. Whether the last 200 chats went is not known/);
});

test("a double click opens one question and starts one run", async (t) => {
  const { server, button, dialogs, type, go } = await open(t, many(3));
  button.click();
  button.click();
  await settle();
  assert.equal(dialogs().length, 1);
  const dialog = dialogs()[0];
  const field = dialog.querySelector("#clean-confirm");
  type(field, "delete 3");
  const enter = () => field.dispatchEvent(new Event("keydown", { key: "Enter" }));
  go(dialog).click();
  go(dialog).click();
  enter();
  await settle(100);
  assert.deepEqual(server.batches.map((ids) => ids.length), [3]);
  assert.deepEqual(server.refused, []);
});

test("a chat used or removed since the question stays out, and one that became old is not added", async (t) => {
  const { server, outcome, ask, type, go } = await open(t, many(5));
  const dialog = await ask();
  server.records = [chat(0, 0), chat(1), chat(2), chat(3), chat(77)]; // 0 was used again, 4 removed elsewhere, 77 is new in the list
  type(dialog.querySelector("#clean-confirm"), "DELETE 5");
  go(dialog).click();
  await settle(100);
  assert.deepEqual(server.batches, [["chat-1", "chat-2", "chat-3"]]);
  assert.deepEqual(server.records.map((record) => record.id), ["chat-0", "chat-77"]);
  assert.match(outcome.textContent, /^Deleted 3 chats\. 2 were used again or removed elsewhere meanwhile, and not touched\.$/);
});

test("the server is told the age, and what it kept is no failure: it goes on and counts them", async (t) => {
  const { server, days, type, confirm, outcome } = await open(t, many(250), {
    prune: (ids, nth, own) => {
      const kept = nth === 1 ? ids.slice(0, 3) : [];
      own.records = own.records.filter((record) => !ids.includes(record.id) || kept.includes(record.id));
      return { deleted: ids.length - kept.length, gone: 0, failed: 0, kept: kept.length, errors: [] };
    },
  });
  type(days, "9");
  await settle();
  await confirm("DELETE 250");
  await settle(200);
  assert.deepEqual(server.ages, ["9d", "9d"]);
  assert.deepEqual(server.batches.map((ids) => ids.length), [200, 50], "none of the kept ones is asked for again");
  assert.equal(outcome.textContent, "Deleted 247 chats. 3 were used again or removed elsewhere meanwhile, and not touched.");
});

test("a chat that is used between two batches stays", async (t) => {
  const { server, confirm } = await open(t, many(300), {
    prune: (ids, nth, own) => {
      if (nth === 1) own.records.find((record) => record.id === "chat-299").days = 0;
      return null;
    },
  });
  await confirm("DELETE 300");
  await settle(200);
  assert.deepEqual(server.batches.map((ids) => ids.length), [200, 99]);
  assert.deepEqual(server.records.map((record) => record.id), ["chat-299"]);
});

test("the list shows what is left, also when it was being read while the chats went", async (t) => {
  const { server, panel, confirm } = await open(t, [chat(1), chat(2), chat(3, 1)]);
  let release;
  server.listHeld = new Promise((resolve) => {
    release = resolve;
  });
  panel.querySelectorAll("button").find((node) => node.textContent === "Refresh").click();
  await settle();
  await confirm("DELETE 2");
  await settle(100);
  assert.equal(server.records.length, 1);
  server.listHeld = null;
  release();
  await settle();
  assert.equal(panel.querySelectorAll("tbody tr").length, 1);
  assert.match(panel.querySelector(".table-foot").textContent, /^1 chat shown of 1/);
});

test("Stop ends it after the batch that runs, and the other delete buttons wait meanwhile", async (t) => {
  let answer;
  const held = new Promise((resolve) => {
    answer = resolve;
  });
  const { server, confirm, stop, outcome, panel } = await open(t, many(450), { prune: async () => void await held });
  const others = () => panel.querySelectorAll("button").filter((node) => /^(Delete at Qwen|Forget locally)$/.test(node.textContent));
  panel.querySelectorAll("button").find((node) => node.textContent === "Select all shown").click();
  assert.deepEqual(others().map((node) => node.disabled), [false, false]);
  await confirm("DELETE 450");
  await settle();
  assert.deepEqual(others().map((node) => node.disabled), [true, true]);
  assert.equal(document.activeElement, stop);
  stop.click();
  answer();
  await settle(200);
  assert.equal(server.batches.length, 1);
  assert.equal(outcome.textContent, "Stopped as you asked. Deleted 200 of 450 chats. 250 chats are left; the button goes on with them.");
  assert.deepEqual(others().map((node) => node.disabled), [false, false]);
});

test("on an older server a selection still sends an age to protect chats in use", async (t) => {
  const { panel, server, type, dialogs, go } = await open(t, [chat(1)]);
  const click = (label) => panel.querySelectorAll("button").find((node) => node.textContent === label).click();
  click("Select all shown");
  click("Delete at Qwen");
  await settle();
  const question = dialogs()[0];
  type(question.querySelector("input"), "DELETE 1");
  go(question).click();
  await settle();
  assert.deepEqual(server.ages, ["0d"]);
  assert.deepEqual(server.batches, [["chat-1"]]);
});
