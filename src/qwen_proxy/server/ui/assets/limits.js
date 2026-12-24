// Per-model limits: Qwen can stop one model (say Qwen4-Max) while the account's chat limit and the other models are
// fine. The usage object (GET /usage, /v1/usage, /health.usage) lists them in `models`; older servers leave it out.
// Pure helpers, so the strip, the overview, the Models tab, the chat and the Requests tab all read them the same way.

import { el, setText } from "./dom.js";

export const MODEL_LIMIT = "model_quota_exhausted";

// The thinking-mode variants the proxy lists for a base model (models._EFFORT_SUFFIXES).
const EFFORT = /-(?:thinking|fast|nothink)$/;
const NAME = /\blimit for (.{1,60}?)\.(?:\s|$)/i;

/** The limited models in a usage object: [{model, recovers_at, seen_at, message}]; [] without the field. */
export function modelLimits(usage) {
  const list = Array.isArray(usage?.models) ? usage.models : [];
  return list.filter((entry) => entry && typeof entry.model === "string" && entry.model && entry.exhausted !== false);
}

/** The Qwen model an id asks for ("qwen4-max-thinking@rt" -> "qwen4-max"); null for code/ ids (Qwen Code's limit). */
export function baseOf(id) {
  const value = String(id ?? "").trim().toLowerCase();
  if (!value || value.startsWith("code/")) return null;
  return value.split("@")[0].replace(EFFORT, "");
}

/** The limit entry that applies to a model id, or null. */
export function limitFor(id, limits) {
  const base = baseOf(id);
  if (!base) return null;
  const whole = String(id).trim().toLowerCase().split("@")[0];
  return limits.find((entry) => {
    const model = entry.model.toLowerCase();
    return model === whole || model === base || model.replace(EFFORT, "") === base;
  }) ?? null;
}

/** "Qwen4-Max" from Qwen's own message, else the model id. */
export function limitName(entry) {
  const found = NAME.exec(String(entry?.message ?? ""));
  return found ? found[1].trim() : String(entry?.model ?? "this model");
}

function toTime(value) {
  if (!value) return null;
  const t = new Date(value).getTime();
  return Number.isNaN(t) ? null : t;
}

/** "2d 4h", "11h 10m", "9m 05s", "40s" until `value`; "now" once it has passed; null when the time is unknown. */
export function untilText(value, now = Date.now()) {
  const at = toTime(value);
  if (at === null) return null;
  const s = Math.ceil((at - now) / 1000);
  if (s <= 0) return "now";
  const d = Math.floor(s / 86400);
  const h = Math.floor(s / 3600) % 24;
  const m = Math.floor(s / 60) % 60;
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${s}s`;
}

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
const day = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

/** "03:00", with the day when it is not today; "" when unknown. */
export function clockText(value, now = Date.now()) {
  const at = toTime(value);
  if (at === null) return "";
  const date = new Date(at);
  return date.toDateString() === new Date(now).toDateString() ? clock.format(date) : `${day.format(date)} ${clock.format(date)}`;
}

/** "back in 11h 10m", "resetting now" or "reset time unknown". */
export function backText(entry, now = Date.now()) {
  const until = untilText(entry?.recovers_at, now);
  if (until === null) return "reset time unknown";
  return until === "now" ? "resetting now" : `back in ${until}`;
}

/** The strip's words: [what, when], e.g. ["Qwen4-Max limit", "reached · back in 11h 10m"]; null when none. */
export function limitSummary(limits, now = Date.now()) {
  if (!limits.length) return null;
  if (limits.length === 1) return [`${limitName(limits[0])} limit`, `reached · ${backText(limits[0], now)}`];
  const known = limits.filter((entry) => toTime(entry.recovers_at) !== null)
    .sort((a, b) => toTime(a.recovers_at) - toTime(b.recovers_at));
  const next = known.length ? `next ${backText(known[0], now)}` : "reset times unknown";
  return [`${limits.length} model limits`, `reached · ${next}`];
}

/** True once every known reset time has passed: the next usage read should drop those models. */
export function anyDue(limits, now = Date.now()) {
  return limits.some((entry) => {
    const at = toTime(entry.recovers_at);
    return at !== null && at <= now;
  });
}

/** A Requests-tab row refused by a model limit: {model, message}, else null. The row's error is "CODE: message". */
export function rowLimit(req) {
  const error = String(req?.error ?? "");
  if (!error.startsWith(`${MODEL_LIMIT}:`) && req?.error_code !== MODEL_LIMIT) return null;
  const message = error.startsWith(`${MODEL_LIMIT}:`) ? error.slice(MODEL_LIMIT.length + 1).trim() : error;
  return { model: String(req.model_used || req.model || ""), message };
}

// One timer for every countdown on the page, running only while something listens and the page is shown.
const ticking = new Set();
let timer = null;

function sync() {
  const want = ticking.size > 0 && !document.hidden;
  if (want && timer === null) timer = setInterval(() => {
    for (const fn of [...ticking]) fn();
  }, 1000);
  else if (!want && timer !== null) {
    clearInterval(timer);
    timer = null;
  }
}

/** Calls fn every second while the page is shown; returns a function that stops it. */
export function everySecond(fn) {
  ticking.add(fn);
  sync();
  return () => {
    ticking.delete(fn);
    sync();
  };
}

document.addEventListener("visibilitychange", () => {
  sync();
  if (!document.hidden) for (const fn of [...ticking]) fn();
});

export const WEB_CHECK = "The next web request can check again.";
export const WEB_VERIFY = "Check the proxy's Qwen tab and verify manually if prompted.";

/** Local web cooldown, not a model limit. Each status poll replaces the previous deadline. */
export function watchWebCooldown(remaining, render) {
  if (!Number.isFinite(remaining) || remaining <= 0) {
    render(Number.isFinite(remaining) ? "now" : null);
    return null;
  }
  const until = Date.now() + remaining * 1000;
  function tick() {
    const left = Math.ceil((until - Date.now()) / 1000);
    if (left <= 0) stop();
    render(left <= 0 ? "now" : `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`);
  }
  const stop = everySecond(tick);
  tick();
  return stop;
}

// Countdown spans on the page; one that has left the page is dropped at the next tick.
const live = new Set();
const paused = new Set(); // tabs that were left: their spans stay but need no timer
let stopLive = null;

function tickLive() {
  const now = Date.now();
  let shown = 0;
  for (const item of live) {
    if (!item.node.isConnected) live.delete(item);
    else if (![...paused].some((tab) => tab.contains(item.node))) {
      setText(item.node, item.text(now));
      shown++;
    }
  }
  if (!shown && stopLive) {
    stopLive();
    stopLive = null;
  }
}

export function pauseLive(tab) {
  paused.add(tab);
  tickLive();
}

export function resumeLive(tab) {
  if (!paused.delete(tab) || !live.size) return;
  stopLive ??= everySecond(tickLive);
  tickLive();
}

/** A span whose text is text(now), redrawn every second while it is on the page (the text only, no motion). */
export function liveText(text, className = "num") {
  const node = el("span", { class: className, text: text(Date.now()) });
  live.add({ node, text });
  stopLive ??= everySecond(tickLive);
  return node;
}
