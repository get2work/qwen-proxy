// Loads the dashboard's real modules (src/qwen_proxy/server/ui/assets) under the DOM stand-in. QP_UI_ASSETS points
// the tests at another copy of the folder, e.g. an older one to show that a test fails without a fix.
import { Event } from "./dom_stub.mjs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const ASSETS = path.resolve(process.env.QP_UI_ASSETS
  ?? fileURLToPath(new URL("../../src/qwen_proxy/server/ui/assets/", import.meta.url)));

export function load(name) {
  return import(pathToFileURL(path.join(ASSETS, name)).href);
}

/** Start the real entry point once per test file. Change responses in place for later polls. */
export async function loadDashboard(t, responses, hash = "#status") {
  const { el } = await load("dom.js");
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([options.method ?? "GET", url]);
    const result = responses[url.split("/").at(-1)] ?? {};
    return result instanceof Response ? result : Response.json(result);
  });
  const dashboard = el("div", { id: "dashboard" });
  document.body.append(el("main", { id: "verify", hidden: true }), dashboard);
  const tabs = ["status", "chat", "requests", "logs", "accounts", "projects", "chats", "mcp", "models", "settings"];
  for (const id of tabs) dashboard.append(el("button", { id: `tab-${id}` }, el("span", { class: "tab-text", text: id })), el("section", { id: `panel-${id}` }));
  document.getElementById("tab-chat").append(el("span", { id: "chat-busy", hidden: true }));
  for (const id of ["nav", "version", "conn", "conn-text", "topbar", "palette-button", "banner-captcha", "banner-offline", "banner-restart", "status-count", "status-count-n", "status-count-text"]) {
    dashboard.append(el("div", { id }));
  }
  globalThis.window = Object.assign(el("div"), { matchMedia });
  globalThis.location = { hash };
  t.after(() => {
    document.hidden = true;
    document.dispatchEvent(new Event("visibilitychange"));
    document.body.replaceChildren();
    delete globalThis.window;
    delete globalThis.location;
  });
  await load("app.js");
  await new Promise((resolve) => setImmediate(resolve));
  return calls;
}

/** Milliseconds `fn` takes. */
export function timed(fn) {
  const start = performance.now();
  fn();
  return performance.now() - start;
}
