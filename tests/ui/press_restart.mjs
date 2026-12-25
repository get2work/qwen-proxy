// For restart_fresh.test.mjs, not a test of its own: a process of its own, so that no other tab was ever open. Builds the
// real index.html with all its modules at the address argv[2], presses the "Restart now" that is shown, lets the new server
// answer, and prints what was seen. argv[3]: the id of a field that
// throws when it is read.
import { readFileSync } from "node:fs";
import path from "node:path";
import { mock } from "node:test";
import "./dom_stub.mjs";
import { ASSETS, load } from "./assets.mjs";

const [, , hash, broken] = process.argv;
const errors = [];
console.error = (...what) => errors.push(what.map(String).join(" "));
process.on("unhandledRejection", (error) => errors.push(`unhandled: ${error}`));
mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: Date.now() });

const { el } = await load("dom.js");
const html = readFileSync(path.join(ASSETS, "..", "index.html"), "utf8");
const open = [document.body];
for (const [, end, tag, attributes, text] of html.slice(html.indexOf("<body>") + 6, html.indexOf("</body>")).matchAll(/<(\/?)([a-z]\w*)([^>]*)>|([^<]+)/g)) {
  if (text) open.at(-1).append(text);
  else if (end) open.pop();
  else open.push(open.at(-1).appendChild(el(tag, Object.fromEntries([...attributes.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, name, value]) => [name, value ?? true])))));
}

const control = { id: "one", restart: { possible: true, reason: null, message: null, under_way: false }, running_requests: 0, signing_in: [],
  waiting: [{ key: "QWEN_DEBUG", label: "Debug", secret: false, pending: "1" }], after: { url: "http://127.0.0.1:8090/ui", moves: false, message: null }, put_back: [] };
const answers = {
  session: { token: "stub" }, status: { server: {}, health: {} }, usage: { updated_at: new Date().toISOString() }, control, "control/restart": { id: "one", after: control.after },
  code: { mode: "off", logged_in: false, login: { state: "idle" } }, chats: { chats: [] }, models: { models: [] }, requests: { requests: [] }, logs: { lines: [], next: 0 }, mcp: { servers: [] },
  projects: { entries: [], models: [], allowed: [], map: {} }, settings: { groups: [{ name: "Server", settings: [{ key: "QWEN_DEBUG", label: "Debug", kind: "bool", input: "toggle", value: "0", default: "0", pending: "1", source: "default" }] }] },
  accounts: { configured: false, error: null, rotation: { on: true, events: [] }, groups: [], moves: [], code: [],
    browser: [{ id: "default", label: "default", default: true, enabled: true, signed_in: true, limits: [], signin: null }] },
};
const posts = [];
globalThis.fetch = async (url, options) => {
  const asked = url.replace("/ui/api/", "").split("?")[0];
  if (options.method === "POST" && asked.startsWith("control")) posts.push(asked);
  return Response.json(answers[asked] ?? {});
};
let reloads = 0;
globalThis.window = Object.assign(el("div"), { matchMedia });
globalThis.location = { hash, hostname: "127.0.0.1", reload() { reloads++; } };
globalThis.history = { replaceState(_state, _title, now) { location.hash = now; } };
const settle = async () => {
  for (let n = 0; n < 20; n++) await new Promise((resolve) => setImmediate(resolve));
};
await load("app.js");
await settle();

if (broken) Object.defineProperty(document.getElementById(broken), "value", { get() { throw new TypeError("broken on purpose"); } });
const slot = document.getElementById("banner-restart");
const press = async (scope) => {
  scope.querySelectorAll("button").find((node) => node.textContent === "Restart now" && !node.hidden).click();
  await settle();
};
const tab = document.querySelectorAll(".panel").filter((node) => !node.hidden).map((node) => node.id);
await press(slot);
const question = document.querySelector("dialog")?.querySelectorAll("p").map((node) => node.textContent) ?? null;
if (question) await press(document.querySelector("dialog"));
const said = slot.textContent;
Object.assign(control, { id: "two" });
mock.timers.tick(1000);
await settle();
process.stdout.write(JSON.stringify({ tab, question, posts, said, reloads, errors }), () => process.exit(0)); // the page would go on polling
