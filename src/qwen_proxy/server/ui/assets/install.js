// A 202 only means the app accepted the job. A new server may still be the old version after a failed install.

import { get, session } from "./api.js";
import { el, fill, setText, fmtFull, poller, dashboardVisible, watchDashboard } from "./dom.js";
import { openDialog } from "./dialog.js";
import { withLink } from "./restart.js";
import { onThisComputer } from "./offline.js";

const HELP = "Choose Show Window from the Qwen Proxy icon to check the result.";
const WAIT_MS = 8 * 60000;

export function createInstall(restart, once, finished) {
  let job = null;
  let reviewing = false;
  const waiting = () => Boolean(job && !job.back);
  const banner = el("div", { id: "banner-install", class: "banner-slot", "aria-live": "polite" });
  const dismiss = el("button", { class: "btn btn-sm", type: "button", text: "Dismiss", onclick: () => fill(banner) });

  function show(title, message, action, warn = false) {
    fill(banner, el("div", { class: `banner ${warn ? "banner-warn" : "banner-plain"}` },
      el("div", { class: "banner-text" }, el("strong", { text: title }), " ", message), action));
  }

  function progress(title, delayed = false) {
    const after = job.after;
    show(title, ["Keep the app open. ", delayed ? HELP : "This can take several minutes. Leave this page open; it checks again by itself.",
      after?.moves ? [" ", withLink(after)] : null,
      delayed && !onThisComputer() ? " Check WireGuard and the computer’s connection, or use Jump Desktop to see the app." : null], null, delayed);
  }

  function stop(message) {
    looking.stop();
    job = null;
    restart.installing(false);
    show("Update not confirmed.", [message, " ", HELP], dismiss, true);
    finished();
  }

  async function look() {
    try {
      const fresh = await get("/control", { timeout: 5000 });
      if (typeof fresh.id === "string" && fresh.id && fresh.id !== job.id) {
        await session(true);
        const report = await get("/update").catch(() => null);
        const installed = report?.installed?.commit === job.sha;
        restart.onReturn();
        const losses = restart.losses();
        looking.stop();
        job.back = true;
        if (installed && !losses && !job.edited && !restart.interruptions().length && dashboardVisible()) {
          location.reload();
          return;
        }
        const reload = el("button", { class: "btn btn-primary btn-sm", type: "button", text: "Reload", onclick: () => location.reload() });
        show(installed ? "Update installed." : "The server returned, but we could not confirm the requested version.",
          [installed ? null : `${HELP} `, "Reload to use the new server. Unsaved input will be lost. ", losses], reload, !installed);
        return;
      }
      // The app may have refused before stopping this server. While installing it reports busy instead.
      if (fresh.id === job.id && Date.now() - job.since >= 15000) {
        const app = await get("/desktop");
        if (app.id === job.id && app.available && app.update && !app.update.offer) return stop(app.update.message);
        if (app.id === job.id && job.delayed) return stop("The same server is still running.");
      }
    } catch {
      // The server normally goes away, sometimes for minutes. Never resend the install.
    }
    if (!job.delayed && Date.now() - job.since >= WAIT_MS) {
      job.delayed = true;
      progress("Still waiting for qwen-proxy.", true);
    }
  }
  const looking = poller(look, () => job?.delayed ? 15000 : 5000);
  const sync = () => {
    if (dashboardVisible() && waiting() && !job.sending) looking.start();
    else looking.stop();
  };
  watchDashboard(sync);
  document.addEventListener("input", () => { if (waiting()) job.edited = true; });

  async function send(id, bid, after, draw) {
    job = { id, sha: bid.sha, after, since: Date.now(), sending: true };
    restart.installing(true);
    draw();
    progress("Asking the Qwen Proxy app…");
    banner.scrollIntoView({ block: "center" });
    try {
      const accepted = await once("install", { id, offer: bid.offer, sha: bid.sha, confirm: true }, 15000);
      job.after = accepted.after ?? after;
      progress(`Installing ${bid.sha.slice(0, 7)}…`);
    } catch (error) {
      if (error.status === 409) return stop(error.message);
      if (error.status >= 400 && error.status < 500) return stop("The server refused the request. Check the app status before trying again.");
      progress("No confirmation yet.", true);
    }
    job.sending = false;
    sync();
  }

  function review(id, bid, current, draw) {
    reviewing = true;
    draw();
    openDialog("Install this update?", (dlg) => {
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const note = el("p", { class: "restart-cost", role: "status", text: "Checking for work in progress…" });
      const go = el("button", { class: "btn btn-primary", type: "button", text: "Install update", disabled: true });
      function refuse(message) {
        go.disabled = true;
        setText(note, message);
      }
      const expired = "This offer expired. Cancel and check for updates again.";
      const timer = setTimeout(() => refuse(expired), Math.min(300000, bid.expires * 1000 - Date.now() + 1));
      dlg.dialog.addEventListener("close", () => {
        clearTimeout(timer);
        reviewing = false;
        draw();
      });
      get("/control").then((control) => {
        if (!dlg.dialog.open || !current()) return refuse(expired);
        if (restart.busy() || control.id !== id || !control.restart?.possible || control.restart.under_way
            || !Number.isInteger(control.running_requests) || !Array.isArray(control.signing_in)) {
          return refuse("The server or app changed. Cancel and refresh the app status.");
        }
        const running = control.running_requests;
        const costs = [running === 1 ? "1 reply is running." : running ? `${running} replies are running.` : null,
          control.signing_in.length ? `Signing in: ${control.signing_in.join(", ")}.` : null,
          ...restart.interruptions()].filter(Boolean);
        const saved = control.waiting?.map((row) => row.label).join(", ");
        setText(note, [...costs, costs.length ? "Finish that work first, then review again." : null,
          saved ? `Saved settings waiting: ${saved}.` : null, control.after?.message, restart.losses()].filter(Boolean).join(" "));
        go.disabled = Boolean(costs.length);
        go.addEventListener("click", () => {
          if (go.disabled || job || !dlg.dialog.open) return;
          if (!current()) return refuse(expired);
          if (restart.busy() || restart.interruptions().length || !dashboardVisible()) return refuse("Cancel and review again once the server is free.");
          go.disabled = true;
          dlg.close();
          send(id, bid, control.after, draw);
        });
      }).catch(() => refuse("Could not check the server. Cancel and try again when it answers."));
      return { body: [
        el("p", { class: "restart-cost", text: "The Qwen Proxy app will replace qwen-proxy in its virtual environment with this exact commit from the official get2work/qwen-proxy repository on GitHub." }),
        el("dl", { class: "kv" }, el("dt", { text: "Installed" }), el("dd", { class: "mono", text: bid.installed }),
          el("dt", { text: "Install" }), el("dd", { class: "mono", text: bid.sha }),
          el("dt", { text: "Offer expires" }), el("dd", { text: fmtFull(bid.expires) })),
        el("p", { class: "restart-cost", text: "Keep the app open. It stops the server, interrupting replies and sign-ins, then relaunches with your saved settings. The page reloads if nothing is unsaved." }),
        note,
      ], actions: [cancel, go], focus: cancel };
    }, { wide: true });
  }

  return { banner, review, waiting, busy: () => Boolean(reviewing || job) };
}
