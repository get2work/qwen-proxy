// The way to the setup through app.js: the Overview's warning, the palette, and the heartbeat that tells the cards of Settings.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Event } from "./dom_stub.mjs";
import { load, loadDashboard } from "./assets.mjs";

const idle = () => new Promise((resolve) => setTimeout(resolve, 10));

test("the Overview says when the phone does not get in, and it and the palette lead to the setup", async (t) => {
  globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
  t.after(() => { delete globalThis.history; });
  const wireguard = { address: "10.77.0.5", url: "http://10.77.0.5:8090/ui", state: "waiting", message: "This computer does not have <b>10.77.0.5</b> yet." };
  const row = (key) => ({ key, label: key, help: "", kind: "str", input: "text", value: "", default: "", source: "default", locked: false, locked_why: null });
  const responses = {
    session: { token: "stub" }, status: { server: { wireguard }, health: { mlx: { state: "off" } } }, usage: { updated_at: new Date().toISOString() },
    settings: { locked_note: "Only for experts.", groups: [{ name: "Captchas", settings: [row("QWEN_PROXY_NTFY_URL"), row("QWEN_PROXY_BACKOFF")] }, { name: "Server", settings: [row("QWEN_PROXY_WIREGUARD")] },
      { name: "Local assistance", settings: [row("QWEN_PROXY_MLX_MODE")] }] },
    alerts: { on: false, server: null, changeable: true, message: null, target: "verify", targets: [] },
    "local-model": { changeable: true, managed: { possible: false, message: "Not here." }, settings: { mode: "off", review: "off" }, overridden: {}, state: "off", says: "It is off." },
  };
  const calls = await loadDashboard(t, responses);
  await idle();
  const overview = document.getElementById("panel-status");
  const settings = document.getElementById("panel-settings");
  const line = () => overview.querySelectorAll(".callout").filter((node) => !node.hidden).map((node) => node.textContent);
  assert.deepEqual(line(), [`${wireguard.message} WireGuard in Settings`]);
  assert.equal(overview.querySelector(".callout b"), null);
  assert.equal(calls.some(([, path]) => /alerts|local-model/.test(path)), false, "nothing is asked before Settings is open");

  const visit = async (hash) => {
    location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
    await idle();
  };
  const { openPalette } = await load("palette.js");
  for (const [text, place, card] of [["ntfy", "settings/phone", "Phone alerts"], ["vpn", "settings/phone", "WireGuard"], ["llama", "settings/models", "Local assistance"]]) {
    await visit("#status");
    openPalette();
    const input = document.querySelector(".palette-input");
    input.value = text;
    input.dispatchEvent(new Event("input"));
    document.querySelector(".palette-item").click();
    assert.equal(location.hash, place);
    await visit(`#${place}`);
    assert.ok(document.activeElement.textContent.startsWith(card), document.activeElement.textContent);
  }
  const says = () => settings.querySelectorAll(".group").find((node) => node.dataset.name === "WireGuard").querySelector(".setup-state").textContent;
  assert.ok(says().includes(wireguard.message));
  const link = settings.querySelectorAll(".group-link").find((node) => node.textContent === "Get an alert on your phone");
  assert.equal(link.href, "#settings/phone");

  responses.status = { server: { wireguard: { ...wireguard, state: "listening", message: null } }, health: { mlx: { state: "off" } } };
  await visit("#status");
  assert.deepEqual(line(), []);
  assert.match(says(), /^On/);
  assert.deepEqual(calls.filter(([method]) => method !== "GET"), []);
});
