// Standalone #verify view. The heartbeat, cooldown clock and both write buttons belong to app.js.
import { el, setText, fmtTime } from "./dom.js";
import { icon } from "./icons.js";
import { WEB_CHECK } from "./limits.js";

function phoneAlerts() {
  return el("details", { class: "verify-alerts" },
    el("summary", { text: "Phone alerts" }),
    el("p", {}, "To opt in, open ",
      el("a", { href: "https://ntfy.sh/app", target: "_blank", rel: "noopener noreferrer", text: "ntfy web" }),
      " or the ntfy mobile app. Manually subscribe to the same topic configured on the server and allow notifications."),
    el("p", {}, el("strong", { text: "iOS 16.4+: " }),
      "In Safari, choose Share → Add to Home Screen. Open ntfy from there before subscribing."),
    el("p", {}, el("strong", { text: "Android: " }), "In Chrome or Firefox, enable background notifications."),
    el("p", { class: "muted" }, "Server CLI: Set ", el("code", { text: "QWEN_PROXY_NTFY_URL" }),
      " to the secret topic URL. Without a phone VPN, set ", el("code", { text: "QWEN_PROXY_NTFY_TARGET" }),
      " to ", el("code", { text: "jump" }), "."));
}

export function createVerify(panel, { focusButton, recheckButton, note, refresh }) {
  const heading = el("h1");
  const detail = el("p", { class: "muted" });
  const timer = el("div", { class: "verify-retry num", role: "timer", "aria-live": "off" });
  const updated = el("span", { class: "muted num" });
  const start = el("div", { class: "verify-start" },
    el("a", { class: "btn btn-primary", href: "https://app.jumpdesktop.com/", target: "_blank", rel: "noopener noreferrer" },
      "Open Jump Desktop", icon("external", { size: 17 }), el("span", { class: "visually-hidden", text: " (new tab)" })),
    el("p", { class: "muted", text: "No phone app needed. Requires Jump Desktop Connect 7+ on your Mac." }));
  const finish = el("div");
  const feedback = el("div", { class: "verify-feedback", role: "status" });
  const refreshLabel = el("span", { text: "Refresh status" });
  const refreshButton = el("button", { class: "btn", type: "button", onclick() {
    refreshButton.disabled = true;
    setText(refreshLabel, "Refreshing…");
    refresh();
  } }, icon("refresh"), refreshLabel);
  const lastStep = el("li");
  const steps = el("ol", { class: "verify-steps" },
    el("li", {}, "Choose ", el("strong", { text: "My Computers → your Mac" }), " or use your remote desktop app."),
    el("li", {}, "In Chrome, finish verification in ", el("strong", { text: "the proxy’s Qwen tab" }), " if prompted."),
    lastStep);
  panel.append(el("div", { class: "verify-wrap" },
    el("div", { class: "verify-brand" }, el("span", { class: "brand-mark is-small", "aria-hidden": "true" }),
      el("span", { class: "brand-name", text: "qwen-proxy" }), el("span", { class: "muted", text: "Verification" })),
    el("div", { class: "card verify-card" },
      el("div", { role: "status", "aria-atomic": "true" }, heading, detail), timer,
      start, feedback, steps, finish, refreshButton, phoneAlerts()),
    el("div", { class: "verify-foot" },
      el("a", { href: "#status", class: "btn-link" }, icon("overview", { size: 16 }), "Dashboard"), updated)));

  let who = "";
  let waiting = false; // for other accounts

  function render(state, title, text) {
    panel.dataset.state = state;
    setText(heading, title);
    setText(detail, text);
    const blocked = state === "cooldown";
    if (!blocked) setText(timer, "");
    const manual = blocked || state === "waiting";
    focusButton.hidden = start.hidden = steps.hidden = !manual;
    feedback.hidden = !manual && !waiting;
    recheckButton.hidden = !blocked;
    refreshButton.hidden = blocked || state === "connecting";
    refreshButton.disabled = false;
    setText(refreshLabel, "Refresh status");
    setText(lastStep, blocked ? "Refresh that tab, then return here and tap Recheck proxy tab."
      : "Return here. The status refreshes automatically.");
  }

  function connecting() {
    who = "";
    waiting = false;
    setText(updated, "");
    render("connecting", "Connecting…", "Checking the proxy for a verification request.");
  }

  function enter() {
    focusButton.classList.remove("btn-primary");
    start.prepend(focusButton);
    finish.append(recheckButton);
    feedback.append(note);
    connecting();
  }

  /** `label`: the account it is about, when there are several; `solved`: that one is done; `others` wait too. */
  function update(captcha, { label = null, solved = false, others = [] } = {}) {
    who = label ? `Account ${label}. ` : "";
    waiting = others.length > 0;
    setText(updated, `Updated ${fmtTime(new Date())}`);
    if (captcha?.blocked) {
      render("cooldown", "Web cooldown", `${who}The proxy paused web requests. Check Chrome for a verification prompt.`);
    } else if (captcha?.solver?.solving) {
      render("checking", "Check in progress", `${who}Wait for the proxy to finish. This page will tell you if it needs your help.`);
    } else if (captcha?.pending === true) {
      render("waiting", "Waiting for you", `${who}${captcha.login ? "Qwen needs you to log in. " : ""}Show Chrome on your Mac, then open Jump Desktop.`);
    } else if (solved) {
      render("solved", "Solved", `${who}There is nothing left to do for it.`);
    } else if (captcha?.pending === false) {
      render("idle", "No verification pending", `${who}No local cooldown. ${WEB_CHECK}`);
    } else {
      render("unknown", "Status unknown", "The proxy didn’t report a verification state. Checking again in 5 seconds.");
    }
  }

  function countdown(left) {
    if (panel.dataset.state !== "cooldown") return;
    if (left === "now") render("elapsed", "Cooldown elapsed", `${who}${WEB_CHECK}`);
    else setText(timer, left ? `Retry in ${left}` : "Retry time unknown");
  }

  function fail() {
    render("offline", "Proxy offline", "Check WireGuard and make sure qwen-proxy is running. Retrying every 5 seconds.");
  }

  return { enter, connecting, update, countdown, fail };
}
