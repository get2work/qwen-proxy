// The Qwen chats tab's button for old chats: counts them, asks once, then deletes exactly those it showed, in the
// route's batches, one account after the other. The progress stands in the page, not in a dialog, so the captcha banner can
// be used meanwhile.

import { get, post, query } from "./api.js";
import { el, fill, setText, fmtInt, fmtDate, plural } from "./dom.js";
import { openDialog } from "./dialog.js";
import { ALL, DEFAULT, accountsOf, deletable, helpLink, nameOf, ownerOf, reasonOf, stayNotes, whyText } from "./chat_owners.js";

export const BATCH = 200; // dashboard.MAX_IDS
// The route waits up to 3 minutes for a captcha, and goes chat by chat, a second apart, when Qwen refuses the batch.
export const BATCH_TIMEOUT_MS = 15 * 60000;
const DAYS = 7;
const MAX_DAYS = 3650;
const LISTED = 8;
const CAPTCHA_HINT = "If Qwen asks for a captcha, the banner at the top says so, and this waits up to 3 minutes for you. You can use the other tabs meanwhile.";

const item = (chat, whose) => el("li", {}, chat.title || "Untitled chat", el("span", { class: "muted", text: `${whose ? `, ${whose}` : ""}, last used ${fmtDate(chat.last_used)}` }));

/** Why a batch is not done: what stopped the server (a login, a captcha), else what Qwen said of the first chat that failed. */
export function trouble(result, owner) {
  if (result.stopped) return whyText(result.stopped.reason, result.stopped.message, owner);
  const errors = Array.isArray(result.errors) ? result.errors.map(String) : [];
  const stopped = errors.find((text) => text.startsWith("stopped: "));
  const message = stopped ? stopped.slice("stopped: ".length) : errors[0];
  return message?.replace("Chrome window of qwen-proxy", () => `Chrome window for ${nameOf(owner)}`) || "Qwen did not delete all of them";
}

const ASKED = "as you asked";
export const sentence = (text) => text.replace(/([^.!?])$/, "$1.");

/** Whose the default account's chats are: apikey.default_login takes a stored login key before the browser's sign-in. */
async function whoseChats() {
  const rows = ((await get("/settings")).groups ?? []).flatMap((group) => group.settings ?? []);
  return rows.some((row) => (row.key === "QWEN_API_KEY" || row.key === "QWEN_TOKEN") && row.value)
    ? ["of your QWEN_API_KEY", ""] : ["default", ", the one qwen-proxy's Chrome is signed in to"];
}

/**
 * `project()` and `account()`: what the tab shows ("" and "all" for every one), which also narrows this. `onChange()` after
 * each batch and at the end, `onBusy()` when it starts and ends.
 */
export function createCleanup({ project, account = () => ALL, onChange, onBusy, retitling = () => false }) {
  const days = el("input", { class: "input input-narrow", type: "number", min: "1", max: String(MAX_DAYS), step: "1", inputmode: "numeric",
    value: String(DAYS), "aria-label": "Unused for this many days", oninput: () => count() });
  const button = el("button", { class: "btn btn-danger", type: "button", onclick: ask });
  const note = el("span", { class: "muted small", "aria-live": "polite" });
  const bar = el("progress", { class: "clean-bar", "aria-label": "Chats done" });
  const doing = el("span", { class: "num" });
  const stopButton = el("button", { class: "btn btn-small", type: "button", text: "Stop", onclick: stop });
  const progress = el("div", { class: "clean-progress", hidden: true }, el("div", { class: "toolbar" }, doing, stopButton), bar,
    el("p", { class: "inline-note", text: CAPTCHA_HINT }));
  const outcome = el("div", { class: "clean-outcome", role: "status", tabindex: "-1" });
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
  async function old(n, where, whose) {
    const data = await get(`/chats${query({ older_than: `${n}d`, project: where, account: whose })}`);
    const accounts = accountsOf(data);
    return { accounts, chats: data.chats ?? [], groups: deletable(accounts, data.chats ?? []) };
  }
  const countOf = (groups) => groups.reduce((sum, [, own]) => sum + own.length, 0);
  const unused = (n) => `unused for ${plural(n, "day")}`;

  function sync() {
    const n = chosen();
    setText(button, n ? `Delete chats ${unused(n)}${found ? ` (${fmtInt(found)})` : ""}` : "Delete old chats");
    button.disabled = asking || running || retitling() || !found;
    days.disabled = running;
  }

  async function count() {
    if (running) return;
    const read = ++counts;
    const n = chosen();
    const where = project();
    const whose = account();
    found = null;
    if (!n) setText(note, `Enter a number of days from 1 to ${fmtInt(MAX_DAYS)}.`);
    sync();
    if (!n) return;
    try {
      const { accounts, chats, groups } = await old(n, where, whose);
      if (read !== counts) return;
      found = countOf(groups);
      const howMany = found < chats.length ? `${fmtInt(found)} of ${plural(chats.length, "chat")} can be deleted` : found ? plural(found, "chat") : "None";
      const which = groups.length > 1 ? ` across ${fmtInt(groups.length)} accounts` : accounts.length > 1 && found ? ` for ${nameOf(groups[0][0])}` : "";
      setText(note, `${howMany}${which}${where ? ` in ${where}` : ""}`);
    } catch (error) {
      if (read === counts) setText(note, `Could not count them: ${error.message}`);
    }
    sync();
  }

  async function ask() {
    const n = chosen();
    if (asking || running || retitling() || !n) return;
    asking = true;
    sync();
    onBusy();
    setText(outcome, "");
    const where = project();
    const selected = account();
    try {
      const { accounts, chats, groups } = await old(n, where, selected);
      const whose = groups.length === 1 && groups[0][0].id === DEFAULT ? await whoseChats() : null;
      if (chosen() !== n || where !== project() || selected !== account()) return;
      if (groups.length) confirm(groups, { n, where, whose, accounts, chats });
      else {
        setText(outcome, "None of these chats can be deleted now. The list has been refreshed.");
        onChange();
        count();
      }
    } catch (error) {
      setText(outcome, `Nothing was deleted: ${error.message}`);
    } finally {
      asking = false;
      sync();
      onBusy();
    }
  }

  function confirm(groups, { n, where, whose, accounts, chats }) {
    const targets = groups.flatMap(([, own]) => own);
    const total = targets.length;
    const [name, which] = whose ?? [nameOf(groups[0][0]), ""];
    const names = new Map(groups.flatMap(([owner, own]) => own.map((chat) => [chat.id, nameOf(owner)])));
    const line = (chat) => item(chat, groups.length > 1 ? names.get(chat.id) : null);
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
        run(groups.map(([owner, own]) => ({ owner, ids: own.map((chat) => chat.id) })), n, where, accounts.length > 1);
      }
      const rest = targets.slice(LISTED);
      const stay = stayNotes(accounts, chats, () => dlg.close());
      dlg.dialog.setAttribute("autofocus", "");
      return {
        body: el("div", { class: "chat-choice" },
          el("p", {}, "This deletes ", el("strong", { text: `${plural(total, "chat")} ${unused(n)} or longer` }), ` at Qwen, for good, from ${groups.length > 1 ? `${fmtInt(groups.length)} accounts` : "the account "}`,
            groups.length > 1 ? null : el("strong", { text: name }), `${groups.length > 1 ? "" : which}. They are then gone on chat.qwen.ai too, and nobody can bring them back.`),
          groups.length > 1 ? el("ul", { class: "dialog-list" }, groups.map(([owner, own]) => el("li", {}, el("strong", { text: nameOf(owner) }), `: ${plural(own.length, "chat")}`))) : null,
          stay.length ? el("div", { class: "callout clean-stay" }, "Not included:", el("ul", {}, stay)) : null,
          el("p", { class: "muted", text: `Only chats that qwen-proxy made, ${where ? `in the project ${where}` : "in all projects"}. One that is used again before its turn stays.` }),
          total > BATCH ? el("p", { class: "muted", text: `They go ${BATCH} at a time; you can stop in between.` }) : null,
          el("ul", { class: "dialog-list" }, targets.slice(0, LISTED).map(line)),
          rest.length ? el("details", { class: "fold" }, el("summary", { text: `Show the other ${fmtInt(rest.length)}` }), el("ul", { class: "dialog-list" }, rest.map(line))) : null,
          el("div", { class: "field" }, el("label", { for: input.id }, "Type ", el("strong", { class: "mono", text: phrase }), " to confirm"), input)),
        actions: [cancel, go],
        focus: dlg.dialog,
      };
    });
  }

  function stop() {
    stopping = true;
    stopButton.disabled = true;
    setText(stopButton, "Stopping after this batch");
  }

  /** `parts`: { owner, ids } per account. What stops one account does not stop the next; a server that is gone, and Stop, do. */
  async function run(parts, n, where, several) {
    const total = parts.reduce((sum, part) => sum + part.ids.length, 0);
    const states = parts.map(({ owner, ids }) => ({ owner, total: ids.length, left: ids, skipped: new Map(), deleted: 0, gone: 0, unsure: 0, why: null, reason: null }));
    const doneOf = () => total - states.reduce((sum, state) => sum + state.left.length, 0);
    let lost = false;
    running = true;
    stopping = false;
    counts++; // a count under way is of a list that no longer holds
    stopButton.disabled = false;
    setText(stopButton, "Stop");
    setText(note, "");
    progress.hidden = false;
    bar.max = total;
    const draw = (state) => {
      bar.value = doneOf();
      setText(doing, `${fmtInt(doneOf())} of ${plural(total, "chat")} done${parts.length > 1 ? `, now ${nameOf(state.owner)}` : ""}`);
    };
    draw(states[0]);
    sync();
    onBusy();
    stopButton.focus();

    for (const state of states) {
      if (stopping || lost) state.why = lost ? "qwen-proxy did not answer before its turn" : ASKED;
      else await clean(state);
    }

    async function clean(state) {
      while (state.left.length && !state.why) {
        if (stopping) {
          state.why = ASKED;
          break;
        }
        let batch = [];
        try {
          // Read again before each batch: a chat that was used meanwhile stays, and none is added. With older_than the
          // server looks once more right before Qwen is asked, as a batch can wait minutes for a captcha.
          const now = await old(n, where, state.owner.id);
          const current = now.accounts.find((owner) => owner.id === state.owner.id);
          state.reason = current ? current.reason : "removed";
          if (state.reason) {
            state.why = whyText(state.reason, null, state.owner);
            break;
          }
          const still = new Map(now.chats.filter((chat) => ownerOf(chat) === current.id).map((chat) => [chat.id, chat]));
          state.left = state.left.filter((id) => {
            if (!still.has(id)) return false;
            const reason = reasonOf(still.get(id), current);
            if (reason) state.skipped.set(reason, (state.skipped.get(reason) ?? 0) + 1);
            return !reason;
          });
          draw(state);
          if (stopping || !state.left.length) continue;
          batch = state.left.slice(0, BATCH);
          const result = await post("/chats/prune", { ids: batch, confirm: `DELETE ${batch.length}`, older_than: `${n}d`, account: current.legacy ? undefined : current.id }, { timeout: BATCH_TIMEOUT_MS });
          const done = (result.deleted ?? 0) + (result.gone ?? 0) + (result.kept ?? 0);
          state.deleted += result.deleted ?? 0;
          state.gone += result.gone ?? 0;
          if (done < batch.length || result.failed || result.stopped) {
            state.why = trouble(result, state.owner);
            state.reason = result.stopped?.reason ?? null;
            state.left = state.left.slice(done); // how many are left; which ones the list shows
          } else state.left = state.left.slice(batch.length);
        } catch (error) {
          state.why = error.message;
          lost = Boolean(error.network);
          if (lost && batch.length) state.unsure = batch.length;
        }
        draw(state);
        onChange();
      }
    }

    running = false;
    progress.hidden = true;
    outcome.className = `clean-outcome${states.some((state) => state.why && state.why !== ASKED) ? " is-bad" : ""}`;
    const help = (state) => (state.left.length && helpLink(state.reason) ? [" ", helpLink(state.reason)] : null);
    if (!several) fill(outcome, factsOf(states[0], true), help(states[0]));
    else {
      const deleted = states.reduce((sum, state) => sum + state.deleted, 0);
      fill(outcome, `Deleted ${deleted < total ? `${fmtInt(deleted)} of ` : ""}${plural(total, "chat")}.`,
        el("ul", { class: "dialog-list" }, states.map((state) => el("li", { class: state.why && state.why !== ASKED ? "is-bad" : null }, el("strong", { text: nameOf(state.owner) }), `: ${factsOf(state, false)}`, help(state)))));
    }
    onBusy();
    onChange();
    count();
    if (document.activeElement === stopButton || document.activeElement === document.body) outcome.focus({ preventScroll: true });
  }

  /** What came of one account's chats, in sentences. `goesOn`: say that the button takes the rest. */
  function factsOf({ why, total, left, deleted, gone, unsure, reason, owner, skipped }, goesOn) {
    const kept = total - left.length - deleted - gone - [...skipped.values()].reduce((a, b) => a + b, 0);
    return [why === ASKED ? `Stopped ${ASKED}.` : why ? `Stopped: ${sentence(why)}` : null,
      `Deleted ${why ? `${fmtInt(deleted)} of ${plural(total, "chat")}` : plural(deleted, "chat")}.`,
      gone ? `${fmtInt(gone)} ${gone === 1 ? "was" : "were"} already gone at Qwen.` : null,
      ...[...skipped].map(([cause, count]) => `Kept ${plural(count, "chat")}: ${whyText(cause, null, owner)}.`),
      kept ? `${fmtInt(kept)} ${kept === 1 ? "was" : "were"} used again or removed elsewhere meanwhile, and not touched.` : null,
      unsure ? `Whether the last ${plural(unsure, "chat")} went is not known; the list below shows what is left.`
        : left.length ? `${plural(left.length, "chat")} ${left.length === 1 ? "is" : "are"} left${goesOn && !reason ? `; the button goes on with ${left.length === 1 ? "it" : "them"}` : ""}.` : null,
    ].filter(Boolean).join(" ");
  }

  sync();
  return { node, count, sync, busy: () => running, asking: () => asking };
}
