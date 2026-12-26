// The update notice and Overview share the last background check. Only desktop.js asks the app for an install offer.
// Older servers keep the steps for the app and POST /update/check (GitHub, at most every 30 s).

import { get, post } from "./api.js";
import { el, fill, setText, none, fmtFull, plural, copyText, dashboardVisible, watchDashboard } from "./dom.js";
import { openDialog } from "./dialog.js";
import { ICON, onThisComputer } from "./offline.js";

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

export function createUpdate(slot, desktop = null) {
  let data = null;
  const listeners = new Set();

  const behindNode = el("span", { class: "update-behind" });
  const notice = el("button", { class: "update-notice", type: "button", hidden: true, "aria-haspopup": "dialog", onclick: openPanel },
    "Update", el("span", { class: "update-word", text: " available" }), behindNode);
  slot.append(notice);

  function details(close = null) {
    const kv = el("dl", { class: "kv" });
    const command = el("code", { class: "mono update-command" });
    const copyNote = el("span", { class: "inline-note", "aria-live": "polite" });
    const copyButton = el("button", { class: "btn btn-small", type: "button", text: "Copy", onclick: () => copyText(command.textContent, copyNote) });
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
    const steps = el("div", {},
      el("div", { class: "subhead", text: "How to update" }),
      onThisComputer() ? null : el("p", { class: "muted", text: "It is installed on the computer that qwen-proxy runs on, not from here. Through Jump Desktop you can do it from this device." }),
      el("ol", {},
        el("li", {}, `Click ${ICON} and choose `, el("strong", { text: "Check for Updates" }), "."),
        el("li", {}, "In the same menu choose ", el("strong", { text: "Show Window" }), ", there ", el("strong", { text: "Install Update…" }), ", and confirm."),
        el("li", { text: "The app installs it and starts qwen-proxy again. This page comes back by itself." })));
    const how = el("div", { class: "update-how" }, steps,
      el("details", { class: "fold" }, el("summary", { text: "Manual update" }),
        el("p", {}, "On the computer running the proxy, stop qwen-proxy, run this in a terminal with the Python it is installed in, and start it again. ",
          el("code", { class: "mono", text: "qwen-proxy update" }), " prints the line with the full path of that Python."),
        el("div", { class: "update-command-row" }, command, copyButton, copyNote)));
    const legacy = el("div", { class: "toolbar" }, checkButton, checkNote);
    const fallback = el("div", {}, how, legacy);
    function showHow() {
      // The app can require a manual update even when the background check is off.
      how.hidden = !legacy.hidden && (!data?.latest || data.behind === 0);
    }
    const app = desktop?.actions(close, (available, hide) => {
      fallback.hidden = hide;
      steps.hidden = legacy.hidden = available;
      showHow();
    });
    const node = el("div", { class: "update-details" }, kv, app?.node, fallback,
      el("p", { class: "inline-note", text: "Checking never installs an update. Installation needs your confirmation." }));

    function render() {
      const mine = data?.installed;
      fill(kv,
        el("dt", { text: "Installed" }), el("dd", {}, mine
          ? [`qwen-proxy ${mine.version}`, mine.short ? el("span", { class: "mono", text: ` ${mine.short}` }) : null, el("span", { class: "muted", text: ` (${mine.kind})` })]
          : none("unknown")),
        el("dt", { text: "Latest on main" }), el("dd", {}, commitLine(data?.latest)),
        el("dt", { text: "Background check" }), el("dd", { text: statusText(data) }),
        el("dt", { text: "Checked" }), el("dd", {}, data?.checked_at ? fmtFull(data.checked_at) : none("never")),
      );
      setText(command, data?.command ?? "");
      copyButton.hidden = !data?.command;
      showHow();
    }
    render();
    listeners.add(render);
    return { node, stop() {
      app?.stop();
      listeners.delete(render);
    } };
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
    desktop?.read();
    openDialog("Update available", (dlg) => {
      const view = details(() => dlg.close());
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      dlg.dialog.addEventListener("close", view.stop);
      return { body: [view.node], actions: [close], focus: close };
    }, { wide: true });
  }

  const section = el("div", { class: "section card" }, el("h3", { text: "Update" }), details().node);

  let timer = null;
  function schedule() {
    clearTimeout(timer);
    timer = !dashboardVisible() ? null : setTimeout(async () => {
      await load();
      schedule();
    }, POLL_MS);
  }
  watchDashboard((visible) => {
    if (!visible) {
      clearTimeout(timer);
      timer = null;
    } else {
      load().then(schedule);
    }
  });

  return { section };
}
