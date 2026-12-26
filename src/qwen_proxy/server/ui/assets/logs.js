// Logs tab: SSE live tail with polling as the fallback. The DOM holds at most MAX_DOM lines.

import { get, query, streamUrl } from "./api.js";
import { el, setText, stateBox, fmtTime, fmtFull, fmtInt, plural, fill } from "./dom.js";
import { icon } from "./icons.js";

const MAX_BUFFER = 4000;
const MAX_DOM = 1000;
const PAGE = 500;
const POLL_MS = 2000;
const STREAM_RETRY_MS = 30000;
const RANK = { __proto__: null, DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };

export function createLogs(panel, desktop = null) {
  // The lowest level shown, as a radio group of buttons (was a select): the value keeps the select's meaning.
  const level = { value: "INFO" };
  const levelButtons = [["DEBUG", "All"], ["INFO", "Info and up"], ["WARNING", "Warnings and up"], ["ERROR", "Errors"]].map(([value, text]) =>
    el("button", { class: "seg-btn", type: "button", role: "radio", "data-value": value, "aria-checked": String(value === level.value),
      tabindex: value === level.value ? "0" : "-1", onclick: () => setLevel(value) }, el("span", { class: `lvl-dot lvl-${value}`, "aria-hidden": "true" }), text));
  const levels = el("div", { class: "segmented", role: "radiogroup", "aria-label": "Lowest level shown" }, levelButtons);
  levels.addEventListener("keydown", (event) => {
    const index = levelButtons.indexOf(document.activeElement);
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (index < 0 || !step) return;
    event.preventDefault();
    const next = levelButtons[(index + step + levelButtons.length) % levelButtons.length];
    next.focus();
    setLevel(next.dataset.value);
  });
  function setLevel(value) {
    level.value = value;
    for (const button of levelButtons) {
      const on = button.dataset.value === value;
      button.setAttribute("aria-checked", String(on));
      button.tabIndex = on ? 0 : -1;
    }
    rebuild();
  }
  const filter = el("input", { class: "input input-search", type: "search", placeholder: "Filter text", "aria-label": "Filter log lines", "data-shortcut": "/", oninput: debounce(rebuild, 150) });
  const pause = el("button", { class: "btn", type: "button", "aria-pressed": "false", onclick: togglePause }, icon("pause", { size: 15 }), el("span", { text: "Pause" }));
  const wrapButton = el("button", { class: "btn", type: "button", "aria-pressed": "true", onclick: () => {
    const on = wrapButton.getAttribute("aria-pressed") !== "true";
    wrapButton.setAttribute("aria-pressed", String(on));
    view.classList.toggle("is-nowrap", !on);
  } }, icon("wrap", { size: 15 }), "Wrap");
  const copy = el("button", { class: "btn", type: "button", title: "Copy the lines shown", disabled: true, onclick: copyShown }, icon("copy", { size: 15 }), "Copy");
  const download = el("button", { class: "btn", type: "button", title: "Save the lines shown as a text file", disabled: true, onclick: downloadShown }, icon("download", { size: 15 }), "Download");
  const taken = el("span", { role: "status" });
  const live = el("span", { class: "live-dot", "aria-hidden": "true" });
  const mode = el("span", { "aria-live": "polite" });
  const counts = el("span", { class: "num" });
  const dropped = el("span", { class: "inline-error", hidden: true });
  const state = stateBox();
  const view = el("div", { class: "log-view", role: "log", "aria-live": "off", "aria-label": "Proxy log, newest at the bottom", tabindex: "0", hidden: true });
  const jump = el("button", { class: "btn btn-primary btn-sm jump", type: "button", hidden: true, onclick: jumpToNewest }, icon("down", { size: 15 }), "Jump to newest");

  panel.append(
    el("div", { class: "panel-head" },
      el("div", { class: "panel-title" }, el("h2", { text: "Logs" }), el("p", { class: "panel-sub", text: "The proxy's own log, live. Secrets are hidden before a line is kept; names of projects, accounts and folders are not." })),
      el("span", { class: "spacer" }), el("span", { class: "log-mode" }, live, mode)),
    ...(desktop ? [desktop.crash] : []),
    el("div", { class: "toolbar toolbar-panel" }, el("div", { class: "search-box" }, icon("search", { size: 16 }), filter), levels,
      el("span", { class: "spacer" }), el("div", { class: "toolbar log-tools" }, wrapButton, pause, copy, download)),
    state.node,
    el("div", { class: "log-wrap" }, view, jump),
    el("div", { class: "log-status" }, counts, dropped, taken),
  );

  let buffer = [];
  let lastSeq = -1;
  let queue = [];
  let frame = 0;
  let paused = false;
  let follow = true;
  let pending = 0;
  let droppedTotal = 0;
  let visible = false;
  let loaded = false;
  let source = null;
  let pollTimer = null;
  let retryTimer = null;

  view.addEventListener("scroll", () => {
    const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 30;
    if (!paused) follow = atBottom;
    jump.hidden = follow && !paused;
  });

  function matches(line) {
    if ((RANK[line.level] ?? 20) < RANK[level.value]) return false;
    const text = filter.value.trim().toLowerCase();
    return !text || `${line.message} ${line.logger}`.toLowerCase().includes(text);
  }

  // The message with the filter's matches marked: text nodes and <mark>, never markup from the line.
  function marked(text, needle) {
    if (!needle) return [text];
    const out = [];
    const lower = text.toLowerCase();
    let at = 0;
    for (let hit = lower.indexOf(needle); hit >= 0 && out.length < 40; hit = lower.indexOf(needle, at)) {
      if (hit > at) out.push(text.slice(at, hit));
      out.push(el("mark", { text: text.slice(hit, hit + needle.length) }));
      at = hit + needle.length;
    }
    out.push(text.slice(at));
    return out;
  }

  function lineNode(line) {
    try {
      return buildLine(line);
    } catch (error) {
      // One line the page cannot show must not stop the ones after it.
      console.error("logs: could not show a line", error);
      return el("div", { class: "log-line log-INFO" }, el("span", { class: "log-msg", text: "(a line that could not be shown)" }));
    }
  }

  function buildLine(line) {
    const name = String(line.level ?? "INFO").toUpperCase();
    const needle = filter.value.trim().toLowerCase();
    return el("div", { class: `log-line log-${RANK[name] ? name : "INFO"}` },
      el("span", { class: "log-time", title: fmtFull(line.t), text: fmtTime(line.t) }),
      el("span", { class: "log-level", text: name }),
      el("span", { class: "log-logger", title: line.logger ?? "", text: String(line.logger ?? "").replace(/^qwen_proxy\./, "") }),
      el("span", { class: "log-msg" }, marked(String(line.message ?? ""), needle)));
  }

  function scrollToBottom() {
    view.scrollTop = view.scrollHeight;
  }

  function trim() {
    const excess = view.childElementCount - MAX_DOM;
    if (excess <= 0) return;
    const before = view.scrollHeight;
    for (let i = 0; i < excess; i++) view.firstElementChild.remove();
    // Keep what the reader is looking at in place when lines leave the top.
    if (!follow) view.scrollTop -= before - view.scrollHeight;
  }

  function updateCounts() {
    const shown = view.childElementCount;
    setText(counts, `Showing ${fmtInt(shown)} of ${plural(buffer.length, "line")}${shown >= MAX_DOM ? " (newest 1,000 that match)" : ""}`);
    if (paused) setText(mode, pending ? `Paused, ${plural(pending, "new line")}` : "Paused");
    view.hidden = !loaded;
    copy.disabled = download.disabled = !shown;
  }

  function flush() {
    frame = 0;
    if (!queue.length) return;
    const fragment = document.createDocumentFragment();
    for (const line of queue.slice(-MAX_DOM)) fragment.append(lineNode(line));
    queue = [];
    view.append(fragment);
    trim();
    if (follow) scrollToBottom();
    updateCounts();
  }

  function ingest(lines) {
    let added = 0;
    for (const line of lines) {
      if (!line || typeof line !== "object") continue;
      const seq = line.seq === null || line.seq === undefined ? NaN : Number(line.seq);
      if (Number.isFinite(seq)) {
        if (seq <= lastSeq) continue;
        lastSeq = seq;
      }
      buffer.push(line);
      added++;
      if (!matches(line)) continue;
      if (paused) pending++;
      else queue.push(line);
    }
    if (buffer.length > MAX_BUFFER) buffer = buffer.slice(-MAX_BUFFER);
    if (added && !loaded) {
      loaded = true;
      state.hide();
    }
    if (queue.length && !frame) frame = requestAnimationFrame(flush);
    else if (added) updateCounts();
  }

  function rebuild() {
    queue = [];
    pending = 0;
    const fragment = document.createDocumentFragment();
    const shown = [];
    for (let i = buffer.length - 1; i >= 0 && shown.length < MAX_DOM; i--) {
      if (matches(buffer[i])) shown.push(buffer[i]);
    }
    for (let i = shown.length - 1; i >= 0; i--) fragment.append(lineNode(shown[i]));
    fill(view, fragment);
    follow = true;
    jump.hidden = !paused;
    updateCounts();
    scrollToBottom();
  }

  function togglePause() {
    paused = !paused;
    pause.setAttribute("aria-pressed", String(paused));
    pause.replaceChildren(icon(paused ? "play" : "pause", { size: 15 }), el("span", { text: paused ? "Resume" : "Pause" }));
    live.classList.toggle("is-paused", paused);
    if (paused) {
      jump.hidden = false;
      updateCounts();
    } else {
      rebuild();
      setModeText();
    }
  }

  // ---- the lines on the screen as text ----

  /** Read off the page itself, so Copy and Download are what is shown and nothing else. */
  function shownText() {
    return [...view.children].map((line) => `${[...line.children].map((part) => part.textContent).join(" ")}\n`).join("");
  }

  const shownLines = () => plural(view.childElementCount, "line");

  async function copyShown() {
    const lines = shownLines();
    setText(taken, await toClipboard(shownText()) ? `Copied ${lines}.` : "Could not copy. Use Download.");
  }

  function downloadShown() {
    const now = new Date();
    const stamp = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16).replace(/[T:]/g, "-");
    const url = URL.createObjectURL(new Blob([shownText()], { type: "text/plain;charset=utf-8" }));
    const link = el("a", { href: url, download: `qwen-proxy-log-${stamp}.txt`, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    setText(taken, `Saved ${shownLines()} as ${link.getAttribute("download")}.`);
  }

  function jumpToNewest() {
    if (paused) {
      togglePause();
    } else {
      follow = true;
      scrollToBottom();
      jump.hidden = true;
    }
    view.focus();
  }

  let currentMode = "idle";
  function setMode(value) {
    currentMode = value;
    live.dataset.mode = value;
    setModeText();
  }

  function setModeText() {
    if (paused) return updateCounts();
    setText(mode, {
      idle: "Not connected",
      stream: "Live",
      poll: "Polling every 2 s (live stream unavailable)",
      offline: "Disconnected, retrying",
    }[currentMode]);
  }

  async function backfill() {
    for (let page = 0; page < Math.ceil(MAX_BUFFER / PAGE); page++) {
      const first = lastSeq < 0;
      const data = await get(`/logs${query({ after: lastSeq >= 0 ? lastSeq : null, limit: PAGE })}`);
      const lines = Array.isArray(data.lines) ? data.lines : [];
      // The server restarted: its numbering began again at 1, below what this page has seen.
      const restarted = !first && ((lines.length && Number(lines[0].seq) <= lastSeq) || (!lines.length && Number(data.next) < lastSeq));
      if (restarted) {
        lastSeq = lines.length ? -1 : Number(data.next);
        ingest([{ seq: null, t: new Date().toISOString(), level: "WARNING", logger: "dashboard", message: "qwen-proxy restarted; the lines below are from the new process" }]);
      }
      // On the first read, lines the ring buffer lost before this page opened are not news.
      if (data.dropped && !first && !restarted) {
        droppedTotal += Number(data.dropped) || 0;
        dropped.hidden = false;
        setText(dropped, `${plural(droppedTotal, "line")} left the server's buffer before they could be shown`);
      }
      ingest(lines);
      if (lines.length < PAGE) break;
    }
    if (!loaded) {
      loaded = true;
      state.empty("No log lines yet", "Lines appear here as qwen-proxy logs them.");
      updateCounts();
    }
  }

  function stopAll() {
    source?.close();
    source = null;
    clearTimeout(pollTimer);
    clearTimeout(retryTimer);
    pollTimer = retryTimer = null;
  }

  function startStream() {
    stopAll();
    if (!visible || typeof EventSource !== "function") return startPolling();
    const stream = new EventSource(streamUrl(`/logs/stream${query({ after: lastSeq >= 0 ? lastSeq : null })}`));
    source = stream;
    stream.onopen = () => setMode("stream");
    stream.onmessage = (event) => {
      try {
        const line = JSON.parse(event.data);
        if (line && typeof line === "object") ingest([line]);
      } catch {
        // a keep-alive or a malformed event: nothing to show
      }
    };
    stream.onerror = () => {
      if (source !== stream) return;
      // Our own fallback instead of EventSource's reconnect, which would replay from the first `after`.
      startPolling();
    };
  }

  function startPolling() {
    stopAll();
    if (!visible) return;
    setMode("poll");
    const tick = async () => {
      try {
        await backfill();
        setMode("poll");
      } catch {
        setMode("offline");
      }
      if (visible && currentMode !== "stream") pollTimer = setTimeout(tick, POLL_MS);
    };
    pollTimer = setTimeout(tick, POLL_MS);
    if (typeof EventSource === "function") retryTimer = setTimeout(startStream, STREAM_RETRY_MS);
  }

  async function show() {
    visible = true;
    desktop?.read();
    if (!loaded) state.loading("Loading the log");
    try {
      await backfill();
    } catch (error) {
      if (!visible) return;
      if (!loaded) {
        state.error(error.message, () => {
          hide();
          show();
        });
        return;
      }
      setMode("offline");
    }
    if (visible) startStream();
  }

  function hide() {
    visible = false;
    stopAll();
    setMode("idle");
  }

  return { show, hide };
}

/** Over WireGuard the page is plain HTTP, where the browser has no navigator.clipboard: then the older way. */
export async function toClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const back = document.activeElement;
    const field = el("textarea", { class: "visually-hidden", readonly: true, "aria-hidden": "true", value: text });
    document.body.append(field);
    field.select();
    let done = false;
    try {
      done = document.execCommand("copy");
    } catch {
      // refused as well
    }
    field.remove();
    back?.focus?.();
    return done;
  }
}

function debounce(fn, ms) {
  let timer = null;
  return () => {
    clearTimeout(timer);
    timer = setTimeout(fn, ms);
  };
}
