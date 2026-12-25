// The Qwen chats tab's button for old chats: counts them, asks once, then deletes exactly those it showed, in the
// route's batches. The progress stands in the page, not in a dialog, so the captcha banner can be used meanwhile.

import { get, post, query } from "./api.js";
import { el, setText, fmtInt, fmtDate, plural } from "./dom.js";
import { openDialog } from "./dialog.js";

export const BATCH = 200; // dashboard.MAX_IDS
// The route waits up to 3 minutes for a captcha, and goes chat by chat, a second apart, when Qwen refuses the batch.
export const BATCH_TIMEOUT_MS = 15 * 60000;
const DAYS = 7;
const MAX_DAYS = 3650;
const LISTED = 8;
const CAPTCHA_HINT = "If Qwen asks for a captcha, the banner at the top says so, and this waits up to 3 minutes for you. You can use the other tabs meanwhile.";

const item = (chat) => el("li", {}, chat.title || "Untitled chat", el("span", { class: "muted", text: `, last used ${fmtDate(chat.last_used)}` }));

/** Why a batch is not done: what stopped the server (a login, a captcha), else what Qwen said of the first chat that failed. */
function trouble(result) {
  const errors = Array.isArray(result.errors) ? result.errors.map(String) : [];
  const stopped = errors.find((text) => text.startsWith("stopped: "));
  return (stopped ? stopped.slice("stopped: ".length) : errors[0]) || "Qwen did not delete all of them";
}

const ASKED = "as you asked";
const sentence = (text) => text.replace(/([^.!?])$/, "$1.");

/** Whose chats these are: apikey.default_login takes a stored login key before the browser's sign-in. */
async function whoseChats() {
  const rows = ((await get("/settings")).groups ?? []).flatMap((group) => group.settings ?? []);
  return rows.some((row) => (row.key === "QWEN_API_KEY" || row.key === "QWEN_TOKEN") && row.value)
    ? ["of your QWEN_API_KEY", ""] : ["default", ", the one qwen-proxy's Chrome is signed in to"];
}

/**
 * `project()`: the project the tab shows ("" for all), which also narrows this. `onChange()` after each batch and at the
 * end, `onBusy()` when it starts and ends.
 */
export function createCleanup({ project, onChange, onBusy }) {
  const days = el("input", { class: "input input-narrow", type: "number", min: "1", max: String(MAX_DAYS), step: "1", inputmode: "numeric",
    value: String(DAYS), "aria-label": "Unused for this many days", oninput: () => count() });
  const button = el("button", { class: "btn btn-danger", type: "button", onclick: ask });
  const note = el("span", { class: "muted small", "aria-live": "polite" });
  const bar = el("progress", { class: "clean-bar", "aria-label": "Chats done" });
  const doing = el("span", { class: "num" });
  const stopButton = el("button", { class: "btn btn-small", type: "button", text: "Stop", onclick: stop });
  const progress = el("div", { class: "clean-progress", hidden: true }, el("div", { class: "toolbar" }, doing, stopButton), bar,
    el("p", { class: "inline-note", text: CAPTCHA_HINT }));
  const outcome = el("p", { class: "clean-outcome", role: "status", tabindex: "-1" });
  const node = el("section", { class: "card clean", "aria-label": "Delete old chats" },
    el("div", { class: "toolbar" }, el("label", { class: "check" }, "Unused for", days, "days or longer"), note, el("span", { class: "spacer" }), button),
    progress, outcome);

  let found = null; // how many there are, null while that is not known
  let counts = 0;
  let asking = false;
  let running = false;
  let stopping = false;

  const chosen = () => {
    const n = Number(days.value);
    return days.value !== "" && Number.isInteger(n) && n >= 1 && n <= MAX_DAYS ? n : null;
  };
  const old = async (n, where) => ((await get(`/chats${query({ older_than: `${n}d`, project: where })}`)).chats ?? []).filter((chat) => chat.prunable);
  const unused = (n) => `unused for ${plural(n, "day")}`;

  function sync() {
    const n = chosen();
    setText(button, n ? `Delete chats ${unused(n)}${found ? ` (${fmtInt(found)})` : ""}` : "Delete old chats");
    button.disabled = running || !found;
    days.disabled = running;
  }

  async function count() {
    if (running) return;
    const read = ++counts;
    const n = chosen();
    const where = project();
    found = null;
    if (!n) setText(note, `Enter a number of days from 1 to ${fmtInt(MAX_DAYS)}.`);
    sync();
    if (!n) return;
    try {
      const chats = await old(n, where);
      if (read !== counts) return;
      found = chats.length;
      setText(note, `${found ? plural(found, "chat") : "None"}${where ? ` in ${where}` : ""}`);
    } catch (error) {
      if (read === counts) setText(note, `Could not count them: ${error.message}`);
    }
    sync();
  }

  async function ask() {
    const n = chosen();
    if (asking || running || !n) return;
    asking = true;
    setText(outcome, "");
    const where = project();
    try {
      const [targets, [account, which]] = await Promise.all([old(n, where), whoseChats()]);
      if (targets.length) confirm(targets, { n, where, account, which });
      else count();
    } catch (error) {
      setText(outcome, `Nothing was deleted: ${error.message}`);
    } finally {
      asking = false;
    }
  }

  function confirm(targets, { n, where, account, which }) {
    const total = targets.length;
    const phrase = `DELETE ${total}`;
    openDialog(`Delete ${plural(total, "chat")} at Qwen`, (dlg) => {
      const input = el("input", { class: "input mono", id: "clean-confirm", autocomplete: "off", autocapitalize: "characters", spellcheck: "false" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const go = el("button", { class: "btn btn-danger btn-primary", type: "button", text: `Delete ${plural(total, "chat")}`, disabled: true, onclick: start });
      const ready = () => input.value.trim().toUpperCase() === phrase;
      input.addEventListener("input", () => {
        go.disabled = !ready();
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") start();
      });
      function start() {
        if (!ready() || running) return;
        dlg.close();
        run(targets.map((chat) => chat.id), n, where);
      }
      const rest = targets.slice(LISTED);
      return {
        body: el("div", {},
          el("p", {}, "This deletes ", el("strong", { text: `${plural(total, "chat")} ${unused(n)} or longer` }), " at Qwen, for good, from the account ",
            el("strong", { text: account }), `${which}. They are then gone on chat.qwen.ai too, and nobody can bring them back.`),
          el("p", { class: "muted", text: `Only chats that qwen-proxy made, ${where ? `in the project ${where}` : "in all projects"}. One that is used again before its turn stays.` }),
          total > BATCH ? el("p", { class: "muted", text: `They go ${BATCH} at a time; you can stop in between.` }) : null,
          el("ul", { class: "dialog-list" }, targets.slice(0, LISTED).map(item)),
          rest.length ? el("details", { class: "fold" }, el("summary", { text: `Show the other ${fmtInt(rest.length)}` }), el("ul", { class: "dialog-list" }, rest.map(item))) : null,
          el("div", { class: "field" }, el("label", { for: input.id }, "Type ", el("strong", { class: "mono", text: phrase }), " to confirm"), input)),
        actions: [cancel, go],
        focus: input,
      };
    });
  }

  function stop() {
    stopping = true;
    stopButton.disabled = true;
    setText(stopButton, "Stopping after this batch");
  }

  async function run(ids, n, where) {
    const total = ids.length;
    let left = ids;
    let deleted = 0;
    let gone = 0;
    let why = null;
    let unsure = 0;
    running = true;
    stopping = false;
    counts++; // a count under way is of a list that no longer holds
    stopButton.disabled = false;
    setText(stopButton, "Stop");
    setText(note, "");
    progress.hidden = false;
    bar.max = total;
    const draw = () => {
      bar.value = total - left.length;
      setText(doing, `${fmtInt(total - left.length)} of ${plural(total, "chat")} done`);
    };
    draw();
    sync();
    onBusy();
    stopButton.focus();

    while (left.length && !why) {
      if (stopping) {
        why = ASKED;
        break;
      }
      let batch = [];
      try {
        // Read again before each batch: a chat that was used meanwhile stays, and none is added. With older_than the
        // server looks once more right before Qwen is asked, as a batch can wait minutes for a captcha.
        const still = new Set((await old(n, where)).map((chat) => chat.id));
        left = left.filter((id) => still.has(id));
        draw();
        if (stopping || !left.length) continue;
        batch = left.slice(0, BATCH);
        const result = await post("/chats/prune", { ids: batch, confirm: `DELETE ${batch.length}`, older_than: `${n}d` }, { timeout: BATCH_TIMEOUT_MS });
        const done = (result.deleted ?? 0) + (result.gone ?? 0) + (result.kept ?? 0);
        deleted += result.deleted ?? 0;
        gone += result.gone ?? 0;
        if (done < batch.length || result.failed) {
          why = trouble(result);
          left = left.slice(done); // how many are left; which ones the list shows
        } else left = left.slice(batch.length);
      } catch (error) {
        why = error.message;
        if (error.network && batch.length) unsure = batch.length;
      }
      draw();
      onChange();
    }

    running = false;
    progress.hidden = true;
    const kept = total - left.length - deleted - gone;
    const facts = [why === ASKED ? `Stopped ${ASKED}.` : why ? `Stopped: ${sentence(why)}` : null,
      `Deleted ${why ? `${fmtInt(deleted)} of ${plural(total, "chat")}` : plural(deleted, "chat")}.`,
      gone ? `${fmtInt(gone)} ${gone === 1 ? "was" : "were"} already gone at Qwen.` : null,
      kept ? `${fmtInt(kept)} ${kept === 1 ? "was" : "were"} used again or removed elsewhere meanwhile, and not touched.` : null,
      unsure ? `Whether the last ${plural(unsure, "chat")} went is not known; the list below shows what is left.`
        : left.length ? `${plural(left.length, "chat")} ${left.length === 1 ? "is" : "are"} left; the button goes on with ${left.length === 1 ? "it" : "them"}.` : null];
    outcome.className = `clean-outcome${why && why !== ASKED ? " is-bad" : ""}`;
    setText(outcome, facts.filter(Boolean).join(" "));
    onBusy();
    onChange();
    count();
    if (document.activeElement === stopButton || document.activeElement === document.body) outcome.focus({ preventScroll: true });
  }

  sync();
  return { node, count, busy: () => running };
}
