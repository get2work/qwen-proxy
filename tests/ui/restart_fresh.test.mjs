// "Restart now" right after the page was loaded at one address, with no other tab ever opened: what a tab has not read yet
// must not keep the button from working.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const script = fileURLToPath(new URL("./press_restart.mjs", import.meta.url));
const pressed = async (...args) => JSON.parse((await promisify(execFile)(process.execPath, [script, ...args], { timeout: 60000 })).stdout);

const TABS = ["status", "chat", "requests", "logs", "accounts", "projects", "chats", "mcp", "models", "settings"];
for (const [hash, tab] of [["", "status"], ["#overview", "status"], ["#settings/QWEN_DEBUG", "settings"], ...TABS.map((id) => [`#${id}`, id])]) {
  test(`a page loaded at "${hash}" restarts at once and is loaded again`, async () => {
    const seen = await pressed(hash);
    assert.deepEqual(seen.errors, []);
    assert.deepEqual([seen.tab, seen.question, seen.posts, seen.reloads], [[`panel-${tab}`], null, ["control/restart"], 1]);
    assert.match(seen.said, /^Restarting…/);
  });
}

test("a tab that cannot say what is unsaved does not take the restart away", async () => {
  const seen = await pressed("#status", "chat-input");
  assert.deepEqual(seen.question, ["This page could not check for unsaved input. Anything typed and not saved is lost when it reloads."]);
  assert.deepEqual([seen.posts, seen.reloads], [["control/restart"], 1]);
  assert.match(seen.errors.join("\n"), /broken on purpose/);
});
