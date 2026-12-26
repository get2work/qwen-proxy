// The preview is local. Only its confirmed changes go to Qwen, one account at a time.
import { post } from "./api.js";
import { el, fill, fmtInt, plural, setText } from "./dom.js";
import { openDialog } from "./dialog.js";
import { BATCH, BATCH_TIMEOUT_MS, sentence } from "./chats_clean.js";
import { deletable, helpLink, nameOf, stayNotes, whyText } from "./chat_owners.js";

const REASONS = {
  __proto__: null,
  already_titled: "already has a title",
  no_source: "no saved request to make a title from",
  unchanged: "the same title would be used",
  titles_off: "titles are off in Settings (QWEN_PROXY_CHAT_TITLE)",
  invalid_id: "not a Qwen chat id",
  changed: "the record or proposed title changed; preview again",
  no_login: "without a browser, qwen-proxy needs QWEN_API_KEY to rename chats",
  refused: "Qwen refused the rename",
  unconfirmed: "no confirmation from Qwen",
  stopped: "stopped before this chat",
};
const reasonText = (reason, owner, message) => REASONS[reason] ?? whyText(reason, message, owner);

// Each requested id must occur exactly once in the answer, including after a stop.
function check(answer, account, ids, preview) {
  const left = new Set(ids);
  const take = ({ id, reason }) => typeof reason === "string" && left.delete(id);
  const valid = answer.account === account && Array.isArray(answer.skipped) && answer.skipped.every(take)
    && (answer.stopped == null || (typeof answer.stopped.reason === "string" && (answer.stopped.message == null || typeof answer.stopped.message === "string")))
    && (preview ? Array.isArray(answer.changes) && answer.changes.every(({ id, before, title, proof }) =>
      typeof before === "string" && typeof title === "string" && title && typeof proof === "string" && proof && left.delete(id))
      : Array.isArray(answer.renamed) && answer.renamed.every((id) => left.delete(id)) && Array.isArray(answer.failed) && answer.failed.every(take));
  if (!valid || left.size) throw new Error("The answer did not match these chats");
}

function problems(owner, items, stopped, close) {
  const byReason = new Map();
  for (const { id, reason } of items) {
    if (!byReason.has(reason)) byReason.set(reason, []);
    byReason.get(reason).push(id);
  }
  const lines = [...byReason].map(([reason, ids]) => el("li", {},
    el("details", { class: "fold" }, el("summary", { tabindex: "0", text: `${plural(ids.length, "chat")}: ${reasonText(reason, owner)}` }),
      el("ul", { class: "dialog-list mono" }, ids.map((id) => el("li", { text: id }))))));
  if (stopped) lines.unshift(el("li", {}, `Stopped: ${sentence(reasonText(stopped.reason, owner, stopped.message))} `, helpLink(stopped.reason, close)));
  return lines.length ? el("ul", { class: "dialog-list" }, lines) : null;
}

function pair({ before, title, id }) {
  return el("li", {}, el("span", { class: "mono muted small", text: id }),
    el("div", { class: "title-pair" },
      el("div", {}, el("span", { class: "muted small", text: "Recorded" }), el("bdi", { text: before || "(empty)" })),
      el("div", {}, el("span", { class: "muted small", text: "New title" }), el("bdi", { text: title }))));
}

export function createRetitle({ onBusy, onChange }) {
  const doing = el("span", { class: "num", role: "status", tabindex: "-1" });
  const bar = el("progress", { class: "clean-bar", "aria-label": "Chats checked for renaming" });
  const stop = el("button", { class: "btn btn-small", type: "button", text: "Stop", onclick() {
    stopping = true;
    stop.disabled = true;
    setText(stop, "Stopping after this batch");
  } });
  const hint = el("p", { class: "inline-note" });
  const progress = el("div", { class: "clean-progress", hidden: true }, el("div", { class: "toolbar" }, doing, stop), bar, hint);
  const outcome = el("div", { class: "clean-outcome", role: "status", tabindex: "-1" });
  const node = el("div", { class: "retitle" }, progress, outcome);
  let running = false;
  let stopping = false;

  async function ask(accounts, chosen) {
    const groups = deletable(accounts, chosen);
    const parts = [];
    const body = el("div", { class: "chat-choice" });
    const status = el("p", { role: "status", class: "chat-choice", text: "Checking the recorded titles…" });
    const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
    const dlg = openDialog("Preview titles", ({ dialog }) => {
      dialog.setAttribute("autofocus", "");
      return { body: [status, body], actions: [cancel], focus: dialog };
    }, { wide: true });
    try {
      for (const [owner, own] of groups) {
        const account = owner.id;
        const part = { owner, changes: [], skipped: [] };
        parts.push(part);
        for (let i = 0; i < own.length; i += BATCH) {
          const ids = own.slice(i, i + BATCH).map((chat) => chat.id);
          setText(status, `Checking the recorded titles for ${nameOf(owner)}: ${fmtInt(i)} of ${plural(own.length, "chat")} checked.`);
          const answer = await post("/chats/retitle/preview", { account, ids });
          if (!dlg.dialog.open) return;
          check(answer, account, ids, true);
          part.changes.push(...answer.changes);
          part.skipped.push(...answer.skipped);
          if (answer.stopped) {
            part.stopped = answer.stopped;
            part.skipped.push(...own.slice(i + BATCH).map(({ id }) => ({ id, reason: "stopped" })));
            break;
          }
        }
      }
    } catch (error) {
      setText(status, `Could not preview titles: ${sentence(error.message)} Nothing was renamed. Refresh the list and try again.`);
      setText(cancel, "Close");
      return;
    }
    const total = parts.reduce((sum, part) => sum + part.changes.length, 0);
    const stay = stayNotes(accounts, chosen, dlg.close);
    setText(status, `${total ? `${fmtInt(total)} of ${plural(chosen.length, "selected chat")} to rename at Qwen.` : "Nothing to rename."} Only empty titles, “Untitled chat” and titles starting with “[” qualify.`);
    fill(body,
      total ? el("p", { class: "muted", text: "These titles come from the local record, not a live check. Renaming can replace edits you made on chat.qwen.ai." }) : null,
      stay.length ? el("div", { class: "callout clean-stay" }, "Not included:", el("ul", {}, stay)) : null,
      parts.map(({ owner, changes, skipped, stopped }) => el("section", { class: "title-account" },
        el("h3", {}, nameOf(owner), el("span", { class: "muted", text: `: ${fmtInt(changes.length)} to rename${skipped.length ? `, ${fmtInt(skipped.length)} not included` : ""}` })),
        problems(owner, skipped, stopped, dlg.close),
        changes.length ? el("ul", { class: "title-changes" }, changes.map(pair)) : null)));
    if (!total) {
      setText(cancel, "Close");
      return;
    }
    const confirm = el("button", { class: "btn btn-primary", type: "button", text: `Rename ${plural(total, "chat")}`, onclick() {
      if (!dlg.dialog.open || running) return;
      dlg.close();
      run(parts.filter((part) => part.changes.length), total);
    } });
    cancel.parentNode.append(confirm);
  }

  async function run(parts, total) {
    running = true;
    stopping = false;
    onBusy();
    setText(stop, "Stop");
    stop.disabled = false;
    outcome.className = "clean-outcome";
    setText(outcome, "");
    progress.hidden = false;
    let lost = false;
    let stale = false;
    let warning = false;
    let done = 0;
    let count = 0;
    bar.max = total;
    const results = [];
    for (const [index, { owner, changes }] of parts.entries()) {
      const account = owner.id;
      let renamed = 0;
      const skipped = [];
      const failed = [];
      let stopped = null;
      for (let i = 0; i < changes.length && !stopping && !lost && !stale && !stopped; i += BATCH) {
        const batch = changes.slice(i, i + BATCH);
        bar.value = done;
        stop.hidden = index === parts.length - 1 && i + BATCH >= changes.length;
        setText(doing, `Renaming ${plural(batch.length, "chat")} for ${nameOf(owner)}. ${fmtInt(count)} of ${plural(total, "chat")} renamed so far.`);
        setText(hint, `Allow about a second per title, longer for a captcha. Keep this page open.${stop.hidden ? "" : " Stop takes effect after this batch."}`);
        if (!done) (stop.hidden ? doing : stop).focus();
        try {
          const answer = await post("/chats/retitle", { account, changes: batch, confirm: true }, { timeout: BATCH_TIMEOUT_MS, retryToken: false });
          check(answer, account, batch.map(({ id }) => id), false);
          renamed += answer.renamed.length;
          count += answer.renamed.length;
          skipped.push(...answer.skipped);
          failed.push(...answer.failed);
          stopped = answer.stopped;
        } catch (error) {
          stale = error.code === "bad_ui_token";
          stopped = { reason: "error", message: error.message };
          if (error.status >= 400 && error.status < 500) skipped.push(...batch.map(({ id }) => ({ id, reason: "stopped" })));
          else {
            lost = true;
            failed.push(...batch.map(({ id }) => ({ id, reason: "unconfirmed" })));
          }
        }
        done += batch.length;
      }
      const left = changes.length - renamed - skipped.length - failed.length;
      if (stopped) warning = true;
      results.push(el("li", { class: stopped || failed.length ? "is-bad" : null }, el("strong", { text: nameOf(owner) }), `: Renamed ${fmtInt(renamed)} of ${plural(changes.length, "chat")}.`,
        skipped.length ? ` ${fmtInt(skipped.length)} skipped.` : null, failed.length ? ` ${fmtInt(failed.length)} unconfirmed. Check Qwen before trying again.` : null,
        left ? ` ${fmtInt(left)} not sent.` : null, problems(owner, [...skipped, ...failed], stopped)));
    }
    running = false;
    progress.hidden = true;
    outcome.classList.toggle("is-bad", warning || count < total);
    fill(outcome, `Renamed ${fmtInt(count)} of ${plural(total, "chat")} at Qwen.`,
      stale ? " The server changed. Preview again before renaming." : lost ? " The last batch may still have changed titles." : stopping && done < total ? " Stopped as you asked." : null,
      el("ul", { class: "dialog-list" }, results));
    onBusy();
    onChange();
    if (document.activeElement === stop || document.activeElement === doing || document.activeElement === document.body) outcome.focus({ preventScroll: true });
  }

  return { node, ask, busy: () => running };
}
