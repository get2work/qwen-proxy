// The Qwen Proxy app. Read on opening Overview, Logs or the update notice, not on the status heartbeat:
// even a read talks to the app. Only the app can make an install offer, never the background update reporter.

import { get, post } from "./api.js";
import { el, fill, setText, toggle, fmtFull, fmtTime, dashboardVisible } from "./dom.js";
import { createInstall } from "./install.js";

const SHA = /^[0-9a-f]{40}$/;
const commit = (value) => typeof value === "string" && SHA.test(value);
const valid = (bid) => typeof bid?.offer === "string" && bid.offer && commit(bid.sha) && commit(bid.installed)
  && bid.sha !== bid.installed && Number.isFinite(bid.expires) && bid.expires * 1000 > Date.now();

// Never repeat a write to the app, not even across a change of server.
const once = (path, body, timeout) => post(`/desktop/${path}`, body, { timeout, retryToken: false });

export function createDesktop(restart) {
  let data = null;
  let busy = "";
  let problem = "";
  let expiry = null;
  const listeners = new Set();
  const install = createInstall(restart, once, finished);
  const available = () => data?.available === true && typeof data.id === "string" && data.id !== "";
  const blocked = () => Boolean(busy || install.busy());
  const offer = () => available() && valid(data.update?.offer) ? data.update.offer : null;

  const launch = toggle("Launch at Login", false, () => change("login"), { id: "launch-at-login", "aria-describedby": "launch-hint" });
  const hint = el("div", { id: "launch-hint", class: "setting-hint" });
  const result = el("div", { role: "status", class: "inline-note" });
  const refresh = () => el("button", { class: "btn btn-small", type: "button", text: "Refresh app status", onclick: () => read() });
  const refreshStatus = refresh();
  const section = el("section", { class: "section card" },
    el("div", { class: "section-head" }, el("h3", { text: "Qwen Proxy app" }), el("span", { class: "spacer" }), refreshStatus),
    el("div", { class: "route-switch" }, launch, el("div", {}, el("label", { for: launch.id, text: "Launch at Login" }), hint, result)));

  const refreshCrash = refresh();
  const last = el("span", { role: "status" });
  const crash = el("div", { class: "toolbar toolbar-panel small" }, el("strong", { text: "Last app error" }), last, refreshCrash);

  function draw() {
    const login = data?.login;
    const known = available() && typeof login?.enabled === "boolean";
    launch.disabled = !known || typeof login.revision !== "string" || !login.revision || blocked();
    launch.checked = known && login.enabled;
    refreshStatus.disabled = refreshCrash.disabled = blocked();
    const reason = data?.message || problem || (busy ? "Reading the app status…" : "App status unavailable. Choose Show Window from the Qwen Proxy icon.");
    setText(hint, known ? (login.enabled ? "On. The app starts" : "Off. The app won’t start") + " when you next log in on the computer running qwen-proxy."
      : `Unknown. ${login?.message || reason}`);
    setText(result, busy === "login" ? "Saving…" : problem && known ? problem : "");
    const error = data?.crash;
    setText(last, error ? `${fmtFull(error.at)} · ${error.message} This may be from an earlier start.`
      : error === null ? "None recorded." : reason);
    clearTimeout(expiry);
    const bid = offer();
    if (bid) expiry = setTimeout(draw, Math.min(300000, bid.expires * 1000 - Date.now() + 1));
    for (const listener of listeners) listener();
  }

  async function read(keep = "") {
    if (blocked() || !dashboardVisible()) return;
    busy = "read";
    problem = keep;
    draw();
    try {
      data = await get("/desktop");
    } catch (error) {
      data = null;
      problem ||= error.status === 404 ? "This server has no app controls. Use the Qwen Proxy icon."
        : error.status === 403 ? "App controls are not available to this device." : "No answer from the app. Choose Show Window from the Qwen Proxy icon.";
    } finally {
      busy = "";
      draw();
    }
  }

  async function change(action) {
    if (!available() || blocked()) return;
    const login = action === "login";
    if (login && launch.disabled) return;
    const body = { id: data.id };
    if (login) Object.assign(body, { revision: data.login.revision, enabled: launch.checked });
    busy = action;
    problem = "";
    draw();
    try {
      data = await once(action, body, login ? 15000 : 40000);
    } catch (error) {
      data = null;
      problem = error.status === 409 ? error.message : "The app did not confirm the change. Check its status before trying again.";
    } finally {
      busy = "";
      draw();
    }
    if (problem) await read(problem);
    if (login && document.activeElement === document.body) launch.focus({ preventScroll: true });
  }

  function finished() {
    data = null;
    draw();
    read();
  }

  /** One view on Overview and, while open, one in the notice. */
  function actions(close, fallback) {
    const check = el("button", { class: "btn btn-small", type: "button", text: "Check for updates", onclick: () => change("check") });
    const note = el("span", { class: "inline-note", role: "status" });
    const review = el("button", { class: "btn btn-primary btn-small", type: "button", text: "Review update…", "aria-haspopup": "dialog", onclick() {
      const bid = offer();
      if (!bid || blocked()) return;
      close?.();
      install.review(data.id, bid, () => offer() === bid, draw);
    } });
    const node = el("div", { class: "toolbar toolbar-gap" }, check, review, note);
    function render() {
      const bid = offer();
      fallback(available(), Boolean(bid) || busy === "read");
      check.hidden = !available();
      check.disabled = review.disabled = blocked();
      review.hidden = !bid;
      const message = busy === "check" ? "The app is checking GitHub…" : busy === "read" ? "Reading the app status…"
        : available() ? [problem, data.update?.message, bid ? `${bid.sha.slice(0, 7)} · review by ${fmtTime(bid.expires)}`
          : data.update?.offer ? "This offer is no longer valid. Check again." : null].filter(Boolean).join(" ") : data?.message || problem;
      setText(note, message);
    }
    render();
    listeners.add(render);
    return { node, stop: () => listeners.delete(render) };
  }

  draw();
  return { read, actions, section, crash, banner: install.banner, installing: install.waiting };
}
