// Loads the dashboard's real modules (src/qwen_proxy/server/ui/assets) under the DOM stand-in. QP_UI_ASSETS points
// the tests at another copy of the folder, e.g. an older one to show that a test fails without a fix.
import "./dom_stub.mjs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const ASSETS = path.resolve(process.env.QP_UI_ASSETS
  ?? fileURLToPath(new URL("../../src/qwen_proxy/server/ui/assets/", import.meta.url)));

export function load(name) {
  return import(pathToFileURL(path.join(ASSETS, name)).href);
}

/** Milliseconds `fn` takes. */
export function timed(fn) {
  const start = performance.now();
  fn();
  return performance.now() - start;
}
