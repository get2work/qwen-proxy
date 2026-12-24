// DOM helpers. Everything from the API goes in as text; nothing here ever sets innerHTML.

import { icon } from "./icons.js";

const PROPS = new Set(["checked", "disabled", "value", "hidden", "indeterminate", "open"]);

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (PROPS.has(key)) node[key] = value;
    else if (value === false) continue;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  append(node, children);
  return node;
}

export function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

/** replaceChildren that skips null and false like el() does (the DOM's own would insert the text "null"). */
export function fill(node, ...children) {
  node.replaceChildren();
  return append(node, children);
}

/** Set text only when it changed, so polling does not churn the DOM. */
export function setText(node, text) {
  const value = text === null || text === undefined ? "" : String(text);
  if (node.textContent !== value) node.textContent = value;
}

export function setTitle(node, title) {
  if (title) node.title = String(title);
  else node.removeAttribute("title");
}

/** A truncating span with the full value as its tooltip. */
export function trunc(text, className = "") {
  const value = text === null || text === undefined ? "" : String(text);
  return el("span", { class: `trunc ${className}`.trim(), title: value || null, text: value });
}

export function none(text = "none") {
  return el("span", { class: "muted", text });
}

const BADGE = { __proto__: null, ok: "badge-ok", warn: "badge-warn", bad: "badge-bad", unknown: "", accent: "badge-accent", outline: "badge-outline" };

export function badge(text, kind = "unknown", title) {
  return el("span", { class: `badge ${BADGE[kind] ?? ""}`.trim(), text, title });
}

export function setBadge(node, text, kind = "unknown") {
  setText(node, text);
  const className = `badge ${BADGE[kind] ?? ""}`.trim();
  if (node.className !== className) node.className = className;
}

/** Copies text and says so in `note` (the clipboard needs a secure context; 127.0.0.1 is one). */
export async function copyText(text, note) {
  try {
    await navigator.clipboard.writeText(text);
    setText(note, "Copied");
  } catch {
    setText(note, "Could not copy: select the command and copy it");
  }
}

/**
 * An icon button that copies `text` (a string or a function returning one) and shows a tick for a moment. When the
 * clipboard is refused it swaps itself for a selected read-only field, so the value can still be copied by hand.
 */
export function copyButton(text, label = "Copy", { small = true } = {}) {
  const value = () => (typeof text === "function" ? text() : String(text ?? ""));
  const tip = el("span", { class: "visually-hidden", "aria-live": "polite" });
  const button = el("button", { class: `icon-btn copy-btn${small ? " icon-btn-sm" : ""}`, type: "button", "aria-label": label, title: label },
    icon("copy", { size: small ? 15 : 17 }), tip);
  let timer = null;
  button.addEventListener("click", async (event) => {
    event.stopPropagation();
    try {
      await navigator.clipboard.writeText(value());
    } catch {
      const input = el("input", { class: "input mono copy-fallback", value: value(), readonly: true, "aria-label": `${label}: select and copy` });
      button.replaceWith(input);
      input.select();
      return;
    }
    button.classList.add("is-done");
    button.replaceChild(icon("check", { size: small ? 15 : 17 }), button.firstChild);
    setText(tip, "Copied");
    clearTimeout(timer);
    timer = setTimeout(() => {
      button.classList.remove("is-done");
      button.replaceChild(icon("copy", { size: small ? 15 : 17 }), button.firstChild);
      setText(tip, "");
    }, 1400);
  });
  return button;
}

/** A checkbox drawn as a switch. */
export function toggle(label, checked, onchange, extra = {}) {
  return el("input", { type: "checkbox", role: "switch", class: "switch", "aria-label": label, checked, onchange, ...extra });
}

/** Loading / empty / error box shared by every tab. */
export function stateBox() {
  const box = el("div", { class: "state", hidden: true });
  return {
    node: box,
    loading(text = "Loading") {
      box.className = "state";
      fill(box, el("div", { class: "skeleton", "aria-hidden": "true" }, el("span"), el("span"), el("span")),
        el("div", { class: "state-line" }, el("span", { class: "spinner", "aria-hidden": "true" }), ` ${text}`));
      box.setAttribute("role", "status");
      box.hidden = false;
    },
    empty(title, text) {
      box.className = "state";
      box.removeAttribute("role");
      fill(box, el("div", { class: "state-title", text: title }), text ? el("div", { class: "state-text", text }) : null);
      box.hidden = false;
    },
    error(message, retry) {
      box.className = "state state-error";
      box.setAttribute("role", "alert");
      fill(box, 
        el("div", { class: "state-title" }, icon("alert", { size: 16 }), " Could not load this"),
        el("div", { class: "state-text", text: message }),
        retry ? el("button", { class: "btn", type: "button", text: "Try again", onclick: retry }) : null,
      );
      box.hidden = false;
    },
    hide() {
      box.hidden = true;
    },
  };
}

// ---- formatting ----

const numberFormat = new Intl.NumberFormat();

export function fmtInt(value) {
  return value === null || value === undefined || Number.isNaN(Number(value)) ? "" : numberFormat.format(Number(value));
}

export function fmtTokens(value) {
  if (value === null || value === undefined || value === "") return "";
  const n = Number(value);
  if (!Number.isFinite(n)) return String(value);
  // Context sizes are usually powers of two: 131072 reads as 128k, 1048576 as 1M.
  const unit = n % 1024 === 0 ? 1024 : 1000;
  if (n >= unit * unit) return `${+(n / (unit * unit)).toFixed(2)}M`;
  if (n >= unit) return `${+(n / unit).toFixed(1)}k`;
  return String(n);
}

/** Bytes in binary units, as file managers show them: 0 B, 812 B, 14.2 KB, 3.1 MB. */
export function fmtBytes(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ["KB", "MB", "GB"];
  let size = n / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit++;
  }
  return `${size >= 100 ? Math.round(size) : +size.toFixed(1)} ${units[unit]}`;
}

export function fmtDuration(ms) {
  if (ms === null || ms === undefined) return "";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 2 : 1)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

export function fmtSpan(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ${m % 60} min`;
  const d = Math.floor(h / 24);
  return `${d} d ${h % 24} h`;
}

export function fmtAge(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const s = Math.max(0, seconds);
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

function toDate(value) {
  if (value === null || value === undefined || value === "") return null;
  const date = typeof value === "number" ? new Date(value < 1e12 ? value * 1000 : value) : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const fullFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

/** Time of day; the date is added when it is not today. */
export function fmtTime(value) {
  const date = toDate(value);
  if (!date) return value ? String(value) : "";
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  return sameDay ? timeFormat.format(date) : `${dateFormat.format(date)} ${timeFormat.format(date)}`;
}

export function fmtFull(value) {
  const date = toDate(value);
  return date ? fullFormat.format(date) : value ? String(value) : "";
}

export function fmtDate(value) {
  const date = toDate(value);
  return date ? `${dateFormat.format(date)} ${date.getFullYear()}` : "";
}

export function plural(n, word, many = `${word}s`) {
  return `${fmtInt(n)} ${n === 1 ? word : many}`;
}

// ---- polling ----

/** The standalone verification page: "#verify", or "#verify/<account id>" for one added account. */
export const verifying = () => /^#verify(\/|$)/.test(location.hash);

/** Only the status heartbeat belongs on the standalone verification page. */
export function dashboardVisible() {
  return !document.hidden && !verifying();
}

const dashboardWatchers = new Set();

export function syncDashboard() {
  for (const sync of dashboardWatchers) sync();
}

export function watchDashboard(render) {
  let shown;
  function sync() {
    const visible = dashboardVisible();
    if (visible === shown) return;
    shown = visible;
    render(visible);
  }
  document.addEventListener("visibilitychange", sync);
  dashboardWatchers.add(sync);
  sync();
}

/** Runs fn every `interval` ms without overlapping runs. `interval` may be a function. */
export function poller(fn, interval) {
  let timer = null;
  let running = false;
  let queued = false;
  let active = false;

  async function tick() {
    timer = null;
    if (!active) return;
    if (running) {
      queued = true;
      return;
    }
    queued = false;
    running = true;
    try {
      await fn();
    } catch {
      // fn reports its own errors
    } finally {
      running = false;
    }
    if (queued) tick();
    else if (active) timer = setTimeout(tick, typeof interval === "function" ? interval() : interval);
  }

  return {
    start() {
      if (active) return;
      active = true;
      tick();
    },
    stop() {
      active = queued = false;
      if (timer) clearTimeout(timer);
      timer = null;
    },
    now() {
      if (!active) return;
      if (timer) clearTimeout(timer);
      tick();
    },
    get active() {
      return active;
    },
  };
}
