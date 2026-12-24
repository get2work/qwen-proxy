// For tests/test_captcha_chain.py, not a test of its own: opens the dashboard at `hash` with the `health` the real server
// gave (both as JSON on stdin), presses "Show the browser", and prints what the page says and what that sent.
import { readFileSync } from "node:fs";
import { loadDashboard } from "./assets.mjs";

const { hash, health } = JSON.parse(readFileSync(0, "utf8"));
const idle = () => new Promise((resolve) => setImmediate(resolve));
const context = { after() {}, mock: { method(object, name, replacement) { object[name] = replacement; } } };
await loadDashboard(context, { session: { token: "stub" }, status: { health }, focus: { ok: true } }, hash);

const page = document.getElementById("verify");
const text = page.textContent;
const answer = globalThis.fetch;
const sent = [];
globalThis.fetch = (url, options) => {
  if (options.method === "POST") sent.push([url, JSON.parse(options.body)]);
  return answer(url, options);
};
page.querySelectorAll("button").find((node) => node.textContent === "Show the browser").click();
await idle();
process.stdout.write(JSON.stringify({ text, sent }), () => process.exit(0)); // the page would go on polling
