// The update notice in the top bar and the Status tab's section. qwen-proxy never updates itself: this shows the
// pip command. GET /update is the last check; POST /update/check asks GitHub (at most every 30 s).

import { get, post } from "./api.js";
import { el, fill, setText, none, fmtFull, plural } from "./dom.js";
import { openDialog } from "./dialog.js";

const POLL_MS = 300000;

function commitLine(latest) {
  if (!latest) return none("not checked yet");
  return [el("span", { class: "mono", text: latest.short ?? "" }), " ", latest.message ?? "",
    latest.date ? el("span", { class: "muted", text: ` (${fmtFull(latest.date)})` }) : null];
}

function statusText(data) {
  if (!data) return "not checked yet";
  if (!data.enabled) return "the update check is off (QWEN_PROXY_UPDATE_CHECK=off)";
  if (data.behind > 0) return `${plural(data.behind, "commit")} behind main`;
  if (data.behind === 0) return "up to date with main";
  if (data.error) return data.error;
  if (data.latest && !data.installed?.commit) return "the installed commit is unknown";
  return "not checked yet";
}

async function copy(text, note) {
  try {
    await navigator.clipboard.writeText(text);
    setText(note, "Copied");
  } catch {
    setText(note, "Could not copy: select the command and copy it");
  }
}

export function createUpdate(slot) {
  let data = null;
  const listeners = new Set();

  const behindNode = el("span", { class: "update-behind" });
  const notice = el("button", { class: "update-notice", type: "button", hidden: true, "aria-haspopup": "dialog", onclick: openPanel },
    "Update available", behindNode);
  slot.append(notice);

  function details() {
    const kv = el("dl", { class: "kv" });
    const command = el("code", { class: "mono update-command" });
    const copyNote = el("span", { class: "inline-note", "aria-live": "polite" });
    const copyButton = el("button", { class: "btn btn-small", type: "button", text: "Copy", onclick: () => copy(command.textContent, copyNote) });
    const checkNote = el("span", { class: "inline-note", "aria-live": "polite" });
    const checkButton = el("button", { class: "btn btn-small", type: "button", text: "Check now" });
    checkButton.addEventListener("click", async () => {
      checkButton.disabled = true;
      setText(checkNote, "Asking GitHub");
      try {
        data = await post("/update/check");
        setText(checkNote, data.error ?? `Checked at ${fmtFull(data.checked_at)}`);
        changed();
      } catch (error) {
        setText(checkNote, error.message);
      } finally {
        checkButton.disabled = false;
      }
    });
    const node = el("div", { class: "update-details" }, kv,
      el("div", { class: "update-command-row" }, command, copyButton, copyNote),
      el("div", { class: "toolbar" }, checkButton, checkNote),
      el("p", { class: "inline-note", text: "qwen-proxy never updates itself. Run the command, then restart qwen-proxy." }));

    function render() {
      const mine = data?.installed;
      fill(kv,
        el("dt", { text: "Installed" }), el("dd", {}, mine
          ? [`qwen-proxy ${mine.version}`, mine.short ? el("span", { class: "mono", text: ` ${mine.short}` }) : null, el("span", { class: "muted", text: ` (${mine.kind})` })]
          : none("unknown")),
        el("dt", { text: "Latest on main" }), el("dd", {}, commitLine(data?.latest)),
        el("dt", { text: "Status" }), el("dd", { text: statusText(data) }),
        el("dt", { text: "Checked" }), el("dd", {}, data?.checked_at ? fmtFull(data.checked_at) : none("never")),
      );
      setText(command, data?.command ?? "");
    }
    render();
    listeners.add(render);
    return { node, stop: () => listeners.delete(render) };
  }

  function changed() {
    const behind = data?.enabled && data.behind > 0;
    notice.hidden = !behind;
    setText(behindNode, behind ? ` (${plural(data.behind, "commit")} behind)` : "");
    if (behind) notice.setAttribute("aria-label", `Update available, ${plural(data.behind, "commit")} behind`);
    for (const listener of listeners) listener();
  }

  async function load() {
    try {
      data = await get("/update");
      changed();
    } catch {
      // the heartbeat shows when the server is not answering
    }
  }

  function openPanel() {
    openDialog("Update available", (dlg) => {
      const view = details();
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      dlg.dialog.addEventListener("close", view.stop);
      return { body: [view.node], actions: [close], focus: close };
    }, { wide: true });
  }

  const section = el("div", { class: "section" }, el("h3", { text: "Update" }), details().node);

  let timer = null;
  function schedule() {
    clearTimeout(timer);
    timer = document.hidden ? null : setTimeout(async () => {
      await load();
      schedule();
    }, POLL_MS);
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(timer);
      timer = null;
    } else {
      load().then(schedule);
    }
  });
  if (!document.hidden) load().then(schedule);

  return { section };
}
