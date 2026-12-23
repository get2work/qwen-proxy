// Qwen's daily file-upload limit in the Usage dialog and the strip's label (usage.js) and in a request's details
// (requests.js); an older server without the field.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { el } = await load("dom.js");
const { createUsage } = await load("usage.js");
const { createRequests } = await load("requests.js");

async function shown(t, usage) {
  t.mock.method(globalThis, "fetch", async () => Response.json({ updated_at: new Date().toISOString(), ...usage }));
  const slot = el("div");
  document.body.append(slot);
  document.hidden = false;
  globalThis.window = el("div");
  globalThis.location = { hash: "#status" };
  t.after(() => {
    document.hidden = true; // stops the panel's timers
    document.dispatchEvent(new Event("visibilitychange"));
    document.body.replaceChildren();
  });
  const panel = createUsage(slot);
  await panel.refresh();
  panel.open();
  const terms = document.body.querySelectorAll("dt");
  const at = terms.findIndex((node) => node.textContent === "Upload limit");
  assert.notEqual(at, -1, "the dialog has the row");
  return { row: document.body.querySelectorAll("dd")[at].textContent, label: slot.querySelector(".usage-strip").getAttribute("aria-label") };
}

test("the upload limit is shown with its approximate time", async (t) => {
  const at = new Date(Date.now() + 5 * 3_600_000).toISOString();
  const { row, label } = await shown(t, { uploads: { exhausted: true, recovers_at: at, seen_at: null, message: "x" } });
  assert.match(row, /^reached, back at about .*images, PDFs and Office files of a new message are refused/);
  assert.match(label, /file-upload limit reached, back at about/);
});

test("without a limit, or on an older server, it is not reached", async (t) => {
  const { row, label } = await shown(t, {});
  assert.equal(row, "not reached in the files qwen-proxy sent");
  assert.doesNotMatch(label, /upload/);
});

const REQUEST = { id: "r1", t: new Date().toISOString(), endpoint: "/v1/chat/completions", model: "qwen4-max", chat: "new", status: 200, duration_ms: 900 };

async function details(t, request) {
  t.mock.method(globalThis, "fetch", async () => Response.json({ requests: [{ ...REQUEST, ...request }] }));
  document.hidden = false;
  globalThis.window = el("div");
  globalThis.location = { hash: "#requests" };
  const panel = el("section");
  document.body.append(panel);
  const requests = createRequests(panel);
  t.after(() => {
    requests.hide();
    document.body.replaceChildren();
  });
  requests.show();
  await new Promise((resolve) => setTimeout(resolve, 20));
  panel.querySelector(".expander").click();
  const at = panel.querySelectorAll("dt").findIndex((node) => node.textContent === "Upload limit");
  return at < 0 ? null : panel.querySelectorAll("dd")[at].textContent;
}

test("a request's details say what the upload limit did to it, and its uploads", async (t) => {
  const at = new Date(Date.now() + 5 * 3_600_000).toISOString();
  const text = await details(t, { upload_limit: { daily: true, recovers_at: at, inlined: 3, shortened: 1, left_out_chars: 51234, missing: 2, uploads: 1 } });
  assert.match(text, /^reached, back at about .+; 1 upload before it; 3 files sent as text, 1 of them shortened by 51,234 characters; 2 older files not attached$/);
});

test("a refused request, with no timing, still says so", async (t) => {
  const text = await details(t, { status: 429, error: "upload_quota_exhausted: x", upload_limit: { daily: true, recovers_at: null, uploads: 0 } });
  assert.equal(text, "reached, reset time unknown; 0 uploads before it");
});

test("a short rate limit is not called the daily limit, and other requests have no such row", async (t) => {
  assert.equal(await details(t, { upload_limit: { daily: false, recovers_at: null, inlined: 1, uploads: 0 } }),
    "a short rate limit on uploads; 0 uploads before it; 1 file sent as text");
});

test("without it there is no row", async (t) => {
  assert.equal(await details(t, {}), null);
});
