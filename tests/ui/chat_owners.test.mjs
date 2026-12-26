// The Qwen chats tab with several accounts (chat_owners.js, chats.js, chats_clean.js), over a stand-in for the routes that refuses
// what dashboard.chats_prune refuses: a chat of another account above all. Not here: the real routes (test_chat_accounts.py) and Qwen.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createChats } = await load("chats.js");

const settle = async (rounds = 60) => {
  for (let n = 0; n < rounds; n++) await new Promise((resolve) => setImmediate(resolve));
};
const WORK = "browser-aaaaaaaaaaaa";
const HOME = "browser-bbbbbbbbbbbb";
const GONE = "browser-cccccccccccc";
const some = (account, count, days = 30) => Array.from({ length: count }, (_, n) => ({ id: `${account}-${n}`, account, title: `Chat ${account} ${n}`, days }));
const LABELS = { default: "default", [WORK]: "work", [HOME]: "home", [GONE]: null };

/** `prune(account, ids, own)` may answer in place of the route, or throw as a network that is gone does. */
async function open(t, records, { ids = ["default", WORK, HOME], reasons = {}, prune = null, error = null } = {}) {
  const own = { records, ids, reasons, sent: [], refused: 0, asked: [] };
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const { pathname, searchParams } = new URL(url, "http://127.0.0.1");
    if (pathname.endsWith("/session")) return Response.json({ token: "t" });
    if (pathname.endsWith("/settings")) return Response.json({ groups: [] });
    if (pathname.endsWith("/chats/prune")) {
      const body = JSON.parse(options.body);
      const mine = new Set(own.records.filter((record) => record.account === body.account).map((record) => record.id));
      if (body.confirm !== `DELETE ${body.ids.length}` || !body.ids.every((id) => mine.has(id)) || own.reasons[body.account] === "removed") {
        own.refused++;
        return Response.json({ error: { message: "refused" } }, { status: 400 });
      }
      own.sent.push([body.account, body.ids.length, body.older_than]);
      const answer = await prune?.(body.account, body.ids, own);
      if (answer instanceof Response) return answer;
      if (answer) return Response.json({ deleted: 0, gone: 0, failed: 0, kept: 0, errors: [], stopped: null, ...answer });
      own.records = own.records.filter((record) => !body.ids.includes(record.id));
      return Response.json({ deleted: body.ids.length, gone: 0, failed: 0, kept: 0, errors: [], stopped: null });
    }
    if (pathname.endsWith("/chats/forget")) {
      own.forgot = JSON.parse(options.body).ids;
      const before = own.records.length;
      const kept = own.records.filter((record) => own.forgot.includes(record.id) && record.reason === "running").length;
      own.records = own.records.filter((record) => !own.forgot.includes(record.id) || record.reason === "running");
      return Response.json({ forgotten: before - own.records.length, ...(kept ? { kept } : {}) });
    }
    const account = searchParams.get("account");
    own.asked.push(account);
    const days = Number.parseInt(searchParams.get("older_than") ?? "0", 10);
    const shown = own.records.filter((record) => (account === "all" || record.account === account) && record.days >= days);
    return Response.json({
      chats: shown.map((record) => ({ ...record, model: "qwen4-max", project: null, prunable: record.prunable ?? own.reasons[record.account] !== "removed", last_used: "2026-11-01T10:00:00Z", created: "2026-11-01T10:00:00Z", age_s: 1 })),
      total: shown.length, path: "chats.json", accounts_error: error,
      accounts: own.ids.map((id) => ({ id, label: LABELS[id], chats: own.records.filter((record) => record.account === id).length, reason: own.reasons[id] ?? null })),
    });
  });
  const panel = el("section");
  document.body.append(panel);
  t.after(() => document.body.replaceChildren());
  createChats(panel).show();
  await settle();
  const find = (name, root = panel) => root.querySelectorAll("button").find((node) => node.textContent.startsWith(name));
  const type = (field, value) => {
    field.value = value;
    field.dispatchEvent(new Event("input"));
  };
  async function confirm(name, field, phrase) {
    find(name).click();
    await settle();
    const dialog = document.querySelector("dialog");
    if (phrase) {
      type(dialog.querySelector(field), phrase);
      dialog.querySelectorAll("button").at(-1).click();
      await settle(200);
    }
    return dialog;
  }
  return { own, panel, find, account: panel.querySelectorAll("select")[1], stays: panel.querySelectorAll(".callout")[0], outcome: panel.querySelector(".clean-outcome"),
    clean: (phrase) => confirm("Delete chats unused", "#clean-confirm", phrase), selected: (phrase) => confirm("Delete at Qwen", "#prune-confirm", phrase) };
}

test("with one account there is no choice and no name, as before", async (t) => {
  const { panel, account, stays, clean } = await open(t, some("default", 2), { ids: ["default"] });
  assert.equal(account.hidden, true);
  assert.equal(stays.hidden, true);
  assert.equal(panel.querySelectorAll("tbody .cell-sub").length, 0);
  assert.match((await clean()).textContent, /from the account default, the one qwen-proxy's Chrome is signed in to\. They/);
});

test("with several each row says whose chat it is, and one account can be chosen", async (t) => {
  const { own, panel, account, find } = await open(t, [...some("default", 1), ...some(WORK, 2), ...some(GONE, 1)], { ids: ["default", WORK, GONE], reasons: { [GONE]: "removed" } });
  assert.deepEqual(panel.querySelectorAll("tbody tr").map((row) => row.querySelector(".cell-sub").textContent),
    ["Account: default", "Account: work", "Account: work", "Account: removed account cccc"]);
  assert.deepEqual(account.options.map((option) => option.textContent), ["All accounts", "default (1)", "work (2)", "removed account cccc (1)"]);
  account.value = WORK;
  account.dispatchEvent(new Event("change"));
  await settle();
  assert.equal(panel.querySelectorAll("tbody tr").length, 2);
  assert.equal(account.value, WORK);
  assert.match(find("Delete chats unused").textContent, /\(2\)$/);
  own.ids = ["default"]; // it was removed meanwhile, and its chats forgotten
  own.records = some("default", 1);
  find("Refresh").click();
  await settle();
  assert.equal(account.value, "all");
  assert.equal(panel.querySelectorAll("tbody tr").length, 1);
});

test("an account whose chats have to stay is named with the reason and the way there, and the others go", async (t) => {
  const { own, stays, clean, outcome, find } = await open(t, [...some("default", 3), ...some(WORK, 2), ...some(GONE, 1)],
    { ids: ["default", WORK, GONE], reasons: { [WORK]: "closed", [GONE]: "removed" } });
  assert.match(stays.textContent, /work: its Chrome is not open\. 2 chats stay\. Open it on the Accounts page/);
  assert.match(stays.textContent, /removed account cccc: it was removed from qwen-proxy, so its chats can only be forgotten here\. 1 chat stays\./);
  assert.equal(stays.querySelectorAll("a").length, 1);
  assert.equal(stays.querySelector("a").getAttribute("href"), "#accounts");
  assert.equal(find("Delete chats unused").textContent, "Delete chats unused for 7 days (3)");
  const dialog = await clean("DELETE 3");
  assert.match(dialog.textContent, /Not included:work: its Chrome is not open/);
  assert.deepEqual(own.sent, [["default", 3, "7d"]]);
  assert.match(outcome.textContent, /^Deleted 3 chats\.default: Deleted 3 chats\.$/);
});

test("one confirmation counts every account, and each batch is of one account", async (t) => {
  const { own, clean, outcome } = await open(t, [...some("default", 250), ...some(WORK, 201), ...some(HOME, 1)]);
  const dialog = await clean("DELETE 452");
  assert.match(dialog.textContent, /for good, from 3 accounts\. They are then gone/);
  assert.match(dialog.textContent, /default: 250 chatswork: 201 chatshome: 1 chat/);
  await settle(300);
  assert.deepEqual(own.sent.map(([account, count]) => [account, count]), [["default", 200], ["default", 50], [WORK, 200], [WORK, 1], [HOME, 1]]);
  assert.equal(own.refused, 0);
  assert.equal(outcome.textContent, "Deleted 452 chats.default: Deleted 250 chats.work: Deleted 201 chats.home: Deleted 1 chat.");
});

test("a captcha, a limit or a sign-in stops that account only, and the result says so for each", async (t) => {
  const { clean, outcome, own } = await open(t, [...some("default", 2), ...some(WORK, 3), ...some(HOME, 2)], {
    prune: (account, ids, server) => {
      if (account === "default") return { stopped: { reason: "limit", message: "deleting chats: Qwen answered 429" }, errors: ["stopped: deleting chats: Qwen answered 429"] };
      if (account !== WORK) return null;
      server.records = server.records.filter((record) => record.id !== ids[0]);
      return { deleted: 1, stopped: { reason: "wrong_login", message: null } };
    },
  });
  await clean("DELETE 7");
  assert.deepEqual(own.sent.map(([account]) => account), ["default", WORK, HOME]);
  assert.equal(outcome.querySelectorAll("li").map((node) => node.textContent).join("|"),
    "default: Stopped: deleting chats: Qwen answered 429. Deleted 0 of 2 chats. 2 chats are left."
    + "|work: Stopped: the current login is not the one that created the chat. Deleted 1 of 3 chats. 2 chats are left. Check the sign-in on the Accounts page"
    + "|home: Deleted 2 chats.");
  assert.match(outcome.textContent, /^Deleted 3 of 7 chats\./);
  assert.match(outcome.className, /is-bad/);
  assert.deepEqual(outcome.querySelectorAll("li").map((node) => node.className), ["is-bad", "is-bad", ""]);
});

test("a server that is gone ends it for every account, and an account that closed since is not asked", async (t) => {
  const lost = await open(t, [...some("default", 1), ...some(WORK, 1)], {
    prune: () => {
      throw new TypeError("connection lost");
    },
  });
  await lost.clean("DELETE 2");
  assert.equal(lost.own.sent.length, 1);
  assert.match(lost.outcome.textContent, /default: .*Whether the last 1 chat went is not known.*work: Stopped: qwen-proxy did not answer before its turn\. Deleted 0 of 1 chat\./);
  document.body.replaceChildren();
  t.mock.restoreAll();

  const closed = await open(t, [...some("default", 1), ...some(WORK, 1)], {
    prune: (account, ids, server) => {
      server.reasons[WORK] = "closed";
      return null;
    },
  });
  await closed.clean("DELETE 2");
  assert.deepEqual(closed.own.sent.map(([account]) => account), ["default"]);
  assert.match(closed.outcome.textContent, /work: Stopped: its Chrome is not open\. Deleted 0 of 1 chat\. 1 chat is left\. Open it on the Accounts page$/);
});

test("Delete at Qwen sends each account its own chats, skips those that have to stay and says what was in use", async (t) => {
  const { own, panel, find, selected } = await open(t, [...some("default", 2), ...some(WORK, 2), ...some(HOME, 1)], {
    reasons: { [HOME]: "signed_out" },
    prune: (account) => (account === WORK ? { deleted: 1, kept: 1 } : null),
  });
  find("Select all shown").click();
  assert.match(panel.textContent, /5 chats selected, 4 can be deleted/);
  const dialog = await selected("DELETE 4");
  assert.deepEqual(own.sent, [["default", 2, undefined], [WORK, 2, undefined]]);
  assert.equal(own.refused, 0);
  assert.match(dialog.textContent, /default: Deleted 2, already gone 0, failed 0\.work: Deleted 1, already gone 0, failed 0\. 1 chat was in use and stays\./);
  assert.match(panel.textContent, /Deleted 3 chats, 1 in use and kept\./);
});

test("one account: a selected chat that is answering stays, the dialog says so before and after", async (t) => {
  const { selected, find } = await open(t, some("default", 2), { ids: ["default"], prune: () => ({ deleted: 1, kept: 1 }) });
  find("Select all shown").click();
  const dialog = await selected();
  assert.match(dialog.textContent, /from your Qwen account\. It cannot be undone\. A chat that is answering right now stays\./);
  const input = dialog.querySelector("#prune-confirm");
  input.value = "DELETE 2";
  input.dispatchEvent(new Event("input"));
  dialog.querySelectorAll("button").at(-1).click();
  await settle();
  assert.match(dialog.textContent, /Deleted 1, already gone 0, failed 0\. 1 chat was in use and stays\./);
});

test("an accounts file that cannot be read is said, and an older server still works", async (t) => {
  const broken = await open(t, some("default", 1), { ids: ["default"], error: "accounts.json: invalid JSON" });
  assert.match(broken.stays.textContent, /Only the chats of the default account are shown: accounts\.json: invalid JSON/);
  document.body.replaceChildren();
  t.mock.restoreAll();
  t.mock.method(globalThis, "fetch", async () => Response.json({ chats: [{ id: "x", title: "Old", prunable: true, age_s: 1 }], total: 1, path: "p" }));
  const panel = el("section");
  document.body.append(panel);
  createChats(panel).show();
  await settle();
  assert.equal(panel.querySelectorAll("tbody tr").length, 1);
  assert.equal(panel.querySelectorAll("select")[1].hidden, true);
  assert.match(panel.querySelector(".clean").textContent, /\(1\)/);
});

const blocked = (account, reason, prunable = false) => ({ ...some(account, 1)[0], id: `blocked-${account}-${reason}`, title: `Blocked ${reason}`, reason, prunable });

test("old records with no confirmed login stay visible and can only be forgotten here, even with just default", async (t) => {
  const record = blocked("default", "owner_unknown");
  const { panel, find, stays, own } = await open(t, [record], { ids: ["default"] });
  assert.match(stays.textContent, /default: .*original login.*older records/i);
  assert.match(panel.querySelector("tbody").textContent, /Owner unknown/);
  assert.doesNotMatch(panel.querySelector("tbody").textContent, /not one of Qwen/);
  find("Select all shown").click();
  assert.equal(find("Delete at Qwen").disabled, true);
  assert.equal(find("Delete chats unused").disabled, true);
  find("Forget locally").click();
  await settle();
  const dialog = document.querySelector("dialog");
  assert.match(dialog.textContent, /local record only\. Nothing is deleted at Qwen/);
  assert.doesNotMatch(dialog.textContent, /will not reuse/);
  find("Forget locally", dialog).click();
  await settle();
  assert.deepEqual(own.forgot, [record.id]);
  assert.deepEqual(own.sent, []);
  assert.match(panel.textContent, /No chats yet/);
  assert.equal(panel.querySelector(".inline-note[role=status]").textContent, "Forgot 1 chat locally.");
});

test("only eligible chats are counted, named, confirmed and sent, even when an account has both kinds", async (t) => {
  const { clean, own, stays, find, panel } = await open(t, [blocked("default", "wrong_login", true), blocked(WORK, "owner_unknown"),
    blocked(WORK, "running"), blocked(HOME, "unchecked", true), ...some(WORK, 1), ...some("default", 1)]);
  assert.match(stays.textContent, /default: the current login is not the one/);
  assert.match(stays.textContent, /work: .*original login/);
  assert.match(stays.textContent, /home: .*confirm the current login/);
  assert.match(panel.querySelector("tbody").textContent, /In use/);
  assert.match(panel.querySelector(".clean").textContent, /2 of 6 chats can be deleted/);
  find("Select all shown").click();
  assert.match(panel.textContent, /6 chats selected, 2 can be deleted/);
  const question = await clean("DELETE 2");
  assert.doesNotMatch(question.textContent, /Blocked/);
  assert.match(question.textContent, /Not included:.*in use/);
  assert.deepEqual(own.sent, [["default", 1, "7d"], [WORK, 1, "7d"]]);
  assert.deepEqual(own.records.map((chat) => chat.reason), ["wrong_login", "owner_unknown", "running", "unchecked"]);
});

test("a selection is checked again before asking; no running chat in either confirmation", async (t) => {
  const { selected, own, find } = await open(t, [...some("default", 1), ...some(WORK, 1), blocked(WORK, "owner_unknown")]);
  find("Select all shown").click();
  own.records[0].reason = "running";
  const question = await selected();
  assert.match(question.textContent, /DELETE 1/);
  assert.match(question.textContent, /in use/);
  assert.doesNotMatch(question.textContent, /Chat default|Blocked owner_unknown/);
  find("Cancel", question).click();
  find("Forget locally").click();
  await settle();
  const forget = document.querySelector("dialog");
  assert.doesNotMatch(forget.textContent, /Chat default/);
  assert.match(forget.textContent, /Blocked owner_unknown/);
  assert.match(forget.textContent, /Not included: 1 chat in use\./);
});

for (const [reason, words] of [["wrong_login", /not the one that created/], ["unchecked", /confirm the current login/], ["owner_unknown", /original login/]]) {
  test(`the ${reason} stop is explained for default too and does not affect the next account`, async (t) => {
    const { clean, outcome } = await open(t, [...some("default", 2), ...some(WORK, 1)], {
      prune: (account) => account === "default" ? { stopped: { reason, message: null } } : null,
    });
    await clean("DELETE 3");
    assert.match(outcome.textContent, words);
    assert.match(outcome.textContent, /2 chats are left.*work: Deleted 1 chat/);
  });
}

const captcha = "a slider captcha waits for you in the Chrome window of qwen-proxy";
for (const mode of ["selected", "clean"]) {
  test(`a ${mode} deletion names the Chrome window even for one targeted account`, async (t) => {
    const page = await open(t, some(WORK, 1), { prune: () => ({ stopped: { reason: "captcha", message: captcha }, errors: [`stopped: ${captcha}`] }) });
    page.find("Select all shown").click();
    const dialog = await page[mode]("DELETE 1");
    const text = mode === "selected" ? dialog.textContent : page.outcome.textContent;
    assert.match(text, /captcha.*Chrome window for work/);
    assert.doesNotMatch(text, /window of qwen-proxy/);
  });
}

test("a change of owner after confirmation keeps those chats and says why", async (t) => {
  const { clean, own, outcome } = await open(t, [...some("default", 1), ...some(WORK, 2)], {
    prune: (account, ids, server) => {
      if (account === "default") server.records[1].reason = "wrong_login";
    },
  });
  await clean("DELETE 3");
  assert.deepEqual(own.sent, [["default", 1, "7d"], [WORK, 1, "7d"]]);
  assert.match(outcome.textContent, /work: Deleted 1 chat.*not the one that created/);
});

test("one account's HTTP error does not stop the selected chats of another", async (t) => {
  const { selected, own, find } = await open(t, [...some("default", 1), ...some(WORK, 1)], {
    prune: (account) => account === "default" ? Response.json({ detail: "account unavailable" }, { status: 400 }) : null,
  });
  find("Select all shown").click();
  const dialog = await selected("DELETE 2");
  assert.equal(own.sent.length, 2);
  assert.match(dialog.textContent, /default: account unavailable.*work: Deleted 1/);
});

test("a partial stop after selection counts the untouched chats separately from chats kept in use", async (t) => {
  const { selected, find } = await open(t, some("default", 5), { ids: ["default"],
    prune: () => ({ deleted: 1, gone: 1, kept: 1, stopped: { reason: "unchecked", message: null } }),
  });
  find("Select all shown").click();
  const dialog = await selected("DELETE 5");
  assert.match(dialog.textContent, /Deleted 1, already gone 1, failed 0\. 1 chat was in use and stays\. Stopped: .*confirm the current login\. 2 chats untouched\./);
});

test("Forget locally reports chats that came into use while the question was open", async (t) => {
  const { find, own, panel } = await open(t, [blocked("default", "owner_unknown"), ...some(WORK, 2)]);
  find("Select all shown").click();
  find("Forget locally").click();
  await settle();
  const dialog = document.querySelector("dialog");
  assert.match(dialog.textContent, /Forget 3 chats locally/);
  own.records[0].reason = own.records[1].reason = "running";
  find("Forget locally", dialog).click();
  await settle();
  assert.match(panel.textContent, /Forgot 1 chat locally\. Kept 2 chats in use\./);
  assert.equal(panel.querySelectorAll("tbody tr").length, 2);
  assert.deepEqual(own.sent, []);
});

test("Forget locally confirms no more than the route accepts", async (t) => {
  const { find, own } = await open(t, some(WORK, 205));
  find("Select all shown").click();
  find("Forget locally").click();
  await settle();
  const dialog = document.querySelector("dialog");
  assert.match(dialog.textContent, /Forget 200 chats locally/);
  assert.doesNotMatch(dialog.textContent, /Chat browser-aaaaaaaaaaaa 200/);
  find("Forget locally", dialog).click();
  await settle();
  assert.equal(own.forgot.length, 200);
  assert.equal(own.records.length, 5);
  assert.deepEqual(own.sent, []);
});

test("a reason alone rules out deletion, whether it belongs to the chat or the account", async (t) => {
  const { stays, panel, find } = await open(t, [blocked("default", "owner_unknown", true), blocked("default", "running", true), ...some(WORK, 2)],
    { reasons: { [WORK]: "unchecked" } });
  assert.match(stays.textContent, /work: Qwen could not confirm the current login\. 2 chats stay/);
  find("Select all shown").click();
  assert.match(panel.textContent, /4 chats selected, 0 can be deleted/);
  assert.equal(find("Delete at Qwen").disabled, true);
  assert.equal(find("Delete chats unused").disabled, true);
  assert.equal(find("Forget locally").disabled, false);
});
