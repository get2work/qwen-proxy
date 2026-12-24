// The names of the accounts on a server without GET /accounts: they come with the status. The real page, no network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { load, loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setImmediate(resolve));
const WORK = "browser-aaaaaaaaaaaa";
const HOME = "browser-bbbbbbbbbbbb";
const GONE = "browser-cccccccccccc";
const CODE = "code-aaaaaaaaaaaa";
const CODE_TWO = "code-bbbbbbbbbbbb";

test("the page names the accounts by the status while the server has no list of them", async (t) => {
  const clock = t.mock.timers;
  clock.enable({ apis: ["setInterval", "setTimeout", "Date"], now: Date.now() });
  const both = { browser: [{ id: WORK, label: "work" }, { id: HOME, label: "home" }], code: [{ id: CODE, label: "work code" }, { id: CODE_TWO, label: "spare code" }] };
  const health = { accounts: both };
  const request = (id, from, to, event, more) => ({ id, t: new Date().toISOString(), model: "qwen4-max", status: 200, account: to, account_label: "as sent", moves: [{ from, to, event }], ...more });
  const list = [request("r1", WORK, HOME, "chat_limit"), request("r2", CODE, CODE_TWO, "code_quota"), request("r3", GONE, "default", "chat_limit"),
    request("r4", "default", GONE, "chat_limit")];
  let accounts = null;
  const calls = await loadDashboard(t, {
    session: { token: "stub" }, status: { health }, usage: { updated_at: new Date().toISOString() }, "requests?limit=200": { requests: list },
    get accounts() { return accounts ?? Response.json({ detail: "Not Found" }, { status: 404 }); },
  }, "#requests");
  const panel = document.getElementById("panel-requests");
  const asked = () => calls.filter(([, url]) => url.endsWith("/accounts")).length;
  /** The next status, then the next read of the requests. */
  const poll = async () => {
    for (let n = 0; n < 3; n++) {
      clock.tick(5000);
      await idle();
    }
  };
  await poll();
  for (const button of panel.querySelectorAll(".expander")) button.click();
  const shown = (name) => panel.querySelectorAll("dt").filter((node) => node.textContent === name).map((node) => node.parentNode.querySelectorAll("dd")[node.parentNode.querySelectorAll("dt").indexOf(node)].textContent);

  await t.test("in what moved, for both kinds of account; an id the status does not have stays the id", () => {
    assert.deepEqual(shown("Moved"), [
      "from work to home because work reached its chat limit",
      "from work code to spare code because work code reached its weekly Qwen Code limit",
      `from ${GONE} to default because ${GONE} reached its chat limit`,
      `from default to ${GONE} because default reached its chat limit`,
    ]);
    assert.deepEqual(shown("Account"), ["home", "spare code", "default", "as sent"]);
  });

  await t.test("in the estimate", async () => {
    const { createEstimate } = await load("estimate.js");
    const answer = globalThis.fetch;
    t.mock.method(globalThis, "fetch", async (url, options) => (url.endsWith("/usage/estimate")
      ? Response.json({ recording: true, rows: [{ account: WORK, route: "web", model: "qwen4-max", sends: 1 }] }) : answer(url, options)));
    const estimate = createEstimate();
    await estimate.load();
    assert.match(estimate.node.textContent, /on work/);
  });

  await t.test("a rename shows after the next status, as text; a list that could not be read changes nothing", async () => {
    health.accounts = { ...both, browser: [{ id: WORK, label: "<b>office</b>" }, both.browser[1]] };
    await poll();
    assert.equal(shown("Moved")[0], "from <b>office</b> to home because <b>office</b> reached its chat limit");
    assert.equal(panel.querySelector("b"), null);
    health.accounts = { error: "accounts.json: not JSON", browser: [], code: [] };
    await poll();
    assert.match(shown("Moved")[0], /^from <b>office<\/b> to home /);
  });

  await t.test("an account removed meanwhile is its id again and not called removed", async () => {
    health.accounts = { browser: [both.browser[0]], code: both.code };
    await poll();
    assert.equal(shown("Moved")[0], `from work to ${HOME} because work reached its chat limit`);
    health.accounts = undefined; // the last one went
    await poll();
    assert.equal(shown("Moved")[0], `from ${WORK} to ${HOME} because ${WORK} reached its chat limit`);
    assert.doesNotMatch(panel.textContent, /removed account/);
  });

  await t.test("the list was asked for once, not at every draw or for every row", () => assert.equal(asked(), 1));

  await t.test("with GET /accounts its names count, whatever the status says", async () => {
    health.accounts = { browser: [{ id: WORK, label: "status work" }, { id: HOME, label: "status home" }, { id: GONE, label: "status gone" }], code: both.code };
    accounts = { browser: [{ id: "default", label: "default" }, { id: WORK, label: "listed work" }], code: [] };
    list.push(request("r5", WORK, "browser-dddddddddddd", "chat_limit")); // an id not asked for yet
    await poll();
    assert.equal(asked(), 2);
    assert.deepEqual(shown("Moved").slice(0, 3), [
      "from listed work to a removed account because listed work reached its chat limit",
      "from a removed account to a removed account because a removed account reached its weekly Qwen Code limit",
      "from a removed account to default because a removed account reached its chat limit",
    ]);
  });
});

test("a list that fails for another reason than 404 leaves the ids, as before; a 404 brings the status's names", async (t) => {
  const { learn, learnFor, learnStatus, nameOf, requestAccount } = await load("rotation.js");
  const id = "browser-eeeeeeeeeeee";
  learn({ browser: [{ id: "default", label: "default" }, { id: WORK, label: "work" }], code: [] });
  learnStatus({ browser: [{ id, label: "from the status" }], code: [] });
  let status = 503;
  t.mock.method(globalThis, "fetch", async () => Response.json({ error: { message: "no list" } }, { status }));
  assert.equal(await learnFor([id]), false);
  assert.deepEqual([nameOf(id), requestAccount({ account: id, account_label: "as sent" })], [id, "as sent"]);
  status = 404;
  assert.equal(await learnFor([id]), true, "so what was drawn with the id is drawn again");
  assert.deepEqual([nameOf(id), requestAccount({ account: id, account_label: "as sent" })], ["from the status", "from the status"]);
});
