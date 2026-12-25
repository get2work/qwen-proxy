// The addresses of the Settings tab through app.js: "#settings", "#settings/<sub-tab>", "#settings/<KEY>", and the ways that
// lead there (the palette, the links of the other tabs). Real history is not simulated: route() runs on each hashchange.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setTimeout(resolve, 10));
const setting = (key) => ({ key, label: `Label of ${key}`, help: "help", kind: "str", input: "text", value: "", default: "", source: "default" });
const GROUPS = { Login: "QWEN_API_KEY", Accounts: "QWEN_PROXY_ROTATE", "Qwen Code": "QWEN_CODE_MODE", Pacing: "QWEN_PROXY_MIN_INTERVAL", "Local assistance": "QWEN_PROXY_MLX_MODE",
  Server: "QWEN_PORT" };

test("the address opens a sub-tab or one setting, and follows the page", async (t) => {
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  await loadDashboard(t, {
    session: { token: "stub" }, status: { server: {}, health: {} }, usage: { updated_at: new Date().toISOString() },
    settings: { groups: Object.entries(GROUPS).map(([name, key]) => ({ name, settings: [setting(key)] })) },
  }, "#settings/QWEN_PROXY_MIN_INTERVAL");
  await idle();
  const panel = document.getElementById("panel-settings");
  const open = () => panel.querySelectorAll("[role=tab]").filter((node) => node.getAttribute("aria-selected") === "true").map((node) => node.textContent);
  const visit = async (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
    await idle();
  };
  // Assigning location.hash fires hashchange in a browser.
  const follow = () => visit(`#${location.hash.replace("#", "")}`);
  const found = () => panel.querySelectorAll(".is-found").map((node) => node.dataset.key);

  assert.deepEqual([panel.hidden, open(), found()], [false, ["Captchas & pacing"], ["QWEN_PROXY_MIN_INTERVAL"]]);
  assert.equal(document.activeElement.textContent, "Label of QWEN_PROXY_MIN_INTERVAL");
  assert.equal(location.hash, "#settings/QWEN_PROXY_MIN_INTERVAL", "a reload comes back to it");

  await visit("#settings/system");
  assert.deepEqual(open(), ["System"]);
  await visit("#settings"); // Back
  assert.deepEqual(open(), ["Accounts & login"]);
  await visit("#settings/system"); // Forward
  document.getElementById("tab-logs").click();
  assert.equal(location.hash, "#logs");
  document.getElementById("tab-settings").click();
  assert.deepEqual([location.hash, open()], ["#settings/system", ["System"]]);

  await visit("#settings/QWEN_GONE");
  assert.match(panel.textContent, /Nothing found for "QWEN_GONE"/);
  await visit("#settings/other");
  assert.deepEqual(open(), ["Accounts & login"], "there is no such sub-tab here, and the page is not empty");

  await visit("#status");
  panel.querySelector(".input-search").value = "port";
  const { openPalette } = await load("palette.js");
  openPalette();
  const input = document.querySelector(".palette-input");
  input.value = "pacing";
  input.dispatchEvent(new Event("input"));
  const [first] = document.querySelectorAll(".palette-item");
  assert.match(first.textContent, /Settings: Captchas & pacing/);
  first.click();
  await follow();
  assert.deepEqual([location.hash, open()], ["#settings/captchas", ["Captchas & pacing"]]);

  await visit("#verify/browser-0000000000aa");
  assert.equal(document.getElementById("verify").hidden, false);
  assert.equal(location.hash, "#verify/browser-0000000000aa");
});
