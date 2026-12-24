// Requests tab: the recent-request ring buffer, polled while visible, rows updated in place.

import { get } from "./api.js";
import { el, setText, setTitle, setBadge, stateBox, trunc, none, poller, fmtTime, fmtFull, fmtDuration, fmtInt, fmtBytes, plural, fill, copyButton } from "./dom.js";
import { icon } from "./icons.js";
import { sparkline } from "./charts.js";
import { rowLimit, limitName } from "./limits.js";
import { movesOf, movesDetail, learnFor, nameOf, requestAccount } from "./rotation.js";

// [label, class, sort key]: a sort key makes the header a button that sorts by it.
const COLUMNS = [
  ["", "cell-expand"],
  ["Time", "", "time"],
  ["Endpoint", "hide-tiny"],
  ["Model", "", "model"],
  ["Project", "hide-medium"],
  ["Chat", "hide-medium"],
  ["Status", "", "status"],
  ["Duration", "num hide-tiny", "duration"],
  ["Tokens in / out", "num hide-medium", "tokens"],
];

const SORTS = {
  time: (req) => Date.parse(req.t) || 0,
  model: (req) => String(req.model ?? "").toLowerCase(),
  status: (req) => Number(req.status) || 0,
  duration: (req) => (req.duration_ms === null || req.duration_ms === undefined ? -1 : Number(req.duration_ms) || 0),
  tokens: (req) => (Number(req.tokens?.prompt) || 0) + (Number(req.tokens?.completion) || 0),
};

// The quick filters beside the search box: [value, label, test].
const VIEWS = [
  ["all", "All", () => true],
  ["errors", "Errors", (req) => statusKind(req) === "bad"],
  ["running", "Running", (req) => !req.status],
  ["web", "Web chat", (req) => req.backend === "web"],
  ["code", "Qwen Code", (req) => req.backend === "code"],
  // Shown only while some kept request has it (or it is the chosen view).
  ["limit", "Model limit", (req) => rowLimit(req) !== null],
];

// Both keyed by values from the server: nothing inherited.
const CHAT = { __proto__: null, new: ["new", "accent"], reused: ["reused", "ok"], none: ["none", "outline"] };
// The route that answered a chat request (code/router.py): [badge kind, name in the details].
const ROUTE = { __proto__: null, code: ["accent", "Qwen Code"], web: ["outline", "web (chat.qwen.ai)"] };

// The timing segments, in the order of the server's timing log line; they and "other" add up to total_ms
// (timing.Timing.as_dict). The colours are classes (seg-*) on theme variables, in app.css. Optional ones are
// rare or come from newer servers: the details and the legend list them only above 0.
const SEGMENTS = [
  ["queued_ms", "wait", "Waiting in the proxy: a concurrency slot and send pacing"],
  ["retry_ms", "retry", "Earlier attempts that did not answer (429s, backup models, refusals)"],
  ["rollover_ms", "rollover", "Asking the old chat for a summary before the conversation moved to a new chat", true],
  ["upload_ms", "upload", "Uploading the turn's large tool results and images, before the attempt", true],
  ["setup_ms", "setup", "From the start of the answering attempt to the send: creating the chat, the prompt and payload", true],
  ["first_byte_ms", "first byte", "From the send to Qwen's first byte"],
  ["waiting_ms", "model silent", "From Qwen's first byte to its first reasoning, answer or tool call: thinking it does not show, and reading the prompt", true],
  ["thinking_ms", "thinking", "From the first reasoning to the first answer"],
  ["answer_ms", "answer", "From the first answer (tool call, image or video) to the end"],
];
const SVG = "http://www.w3.org/2000/svg";

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "text") node.textContent = String(value);
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) if (child) node.append(child);
  return node;
}

const segClass = (name) => `seg seg-${name.replace(" ", "-")}`;

// Attempts the stall guard ended (QWEN_PROXY_STALL_TIMEOUT): their time is part of the retry segment.
const stallsOf = (timing) => Number(timing?.stalls) || 0;

/** A stacked bar scaled to the request's total; what no segment covers ("other") stays empty. */
function timingBar(timing, wide = false) {
  const stalls = stallsOf(timing);
  const parts = SEGMENTS.map(([key, name]) => [name === "retry" && stalls ? `retry (${plural(stalls, "stall")})` : name, Math.max(0, Number(timing[key]) || 0)]);
  const total = Math.max(Number(timing.total_ms) || 0, parts.reduce((sum, [, ms]) => sum + ms, 0), 1);
  let x = 0;
  const rects = [];
  for (const [name, ms] of parts) {
    if (!ms) continue;
    const width = (ms / total) * 1000;
    // The hollow wait segment is drawn inside its share, so its outline is not clipped by the bar's edges.
    const inset = name === "wait" && width > 16 ? 4 : 0;
    rects.push(svg("rect", { class: segClass(name.split(" (")[0]), x: (x + inset).toFixed(1), y: inset ? 0.15 : 0, width: (width - 2 * inset).toFixed(1), height: inset ? 0.7 : 1 },
      svg("title", { text: `${name}: ${fmtDuration(ms)}` })));
    x += width;
  }
  const label = parts.filter(([, ms]) => ms).map(([name, ms]) => `${name} ${fmtDuration(ms)}`).join(", ");
  return svg("svg", { class: wide ? "tbar tbar-wide" : "tbar", viewBox: "0 0 1000 1", preserveAspectRatio: "none", role: "img", "aria-label": label || "no timing" },
    svg("rect", { class: "seg-track", width: 1000, height: 1 }), rects);
}

/** The legend, and its optional items by field so the summary can show them only when a request has them. */
function legend() {
  const optional = new Map();
  const node = el("span", { class: "tlegend" }, SEGMENTS.map(([key, name, title, isOptional]) => {
    const item = el("span", { class: "tlegend-item", title, hidden: Boolean(isOptional) },
      el("span", { class: `swatch ${segClass(name)}`, "aria-hidden": "true" }), name);
    if (isOptional) optional.set(key, item);
    return item;
  }));
  return { node, optional };
}

/** A segment's note in the details: how many uploads and stalls, and how the conversation moved (`rollover`). */
function segmentNote(key, timing, rollover) {
  if (key === "upload_ms") return ` (${plural(Number(timing.uploads) || 0, "upload")})`;
  if (key === "rollover_ms" && rollover) return ` (${rollover})`;
  if (key === "retry_ms" && stallsOf(timing)) return ` (${plural(stallsOf(timing), "stalled attempt")})`;
  return null;
}

/** What came down the web route's streams (timing.bytes and the chunk counters), or null on an older server. */
function streamDetail(t) {
  if (typeof t.bytes !== "number") return null;
  if (!t.bytes && !t.empty_chunks && !t.alternative_chunks) return none("nothing from the web route");
  const parts = [`${fmtBytes(t.bytes)} from Qwen`];
  const empty = Number(t.empty_chunks) || 0;
  const other = Number(t.alternative_chunks) || 0;
  parts.push(`${plural(empty, "chunk")} with nothing to show (status and usage chunks, search phases)`);
  if (other) parts.push(`${plural(other, "chunk")} of an A/B alternative, set aside`);
  return parts.join(", ");
}

function timingDetail(timing, rollover) {
  const parts = SEGMENTS.map(([key, name, title, optional]) => [key, name, Number(timing[key]) || 0, title, optional]);
  const covered = parts.reduce((sum, [, , ms]) => sum + ms, 0);
  const other = Math.max(0, (Number(timing.total_ms) || 0) - covered);
  const setup = typeof timing.setup_ms === "number";
  const shown = ([key, , ms, , optional]) => !optional || ms > 0 || (key === "upload_ms" && Number(timing.uploads) > 0);
  return el("div", { class: "tdetail" },
    timingBar(timing, true),
    el("ul", { class: "tnumbers" },
      parts.filter(shown).map(([key, name, ms, title]) => el("li", { title },
        el("span", { class: `swatch ${segClass(name)}`, "aria-hidden": "true" }), `${name} `, el("span", { class: "mono", text: fmtDuration(ms) }),
        segmentNote(key, timing, rollover))),
      el("li", { title: setup ? "The login and project lookup, the end of the response and the proxy's own work: the part of the total no segment covers"
        : "New chat, uploads and the proxy's own work: the part of the total no segment covers" },
        el("span", { class: "swatch seg-track", "aria-hidden": "true" }), "other ", el("span", { class: "mono", text: fmtDuration(other) }))));
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function statusKind(req) {
  if (req.error || req.status >= 400) return "bad";
  if (!req.status) return "accent";
  return "ok";
}

function tokensText(tokens) {
  if (!tokens) return "";
  return `${fmtInt(tokens.prompt ?? 0)} / ${fmtInt(tokens.completion ?? 0)}`;
}

function tokensDetail(tokens) {
  const prompt = tokens.prompt ?? 0;
  const cached = typeof tokens.cached === "number"
    ? ` (${fmtInt(tokens.cached)} cached${prompt > 0 ? `, ${Math.round((tokens.cached / prompt) * 100)}%` : ""})` : "";
  return `${fmtInt(prompt)} prompt${cached}, ${fmtInt(tokens.completion ?? 0)} completion`;
}

/** What Qwen's refusal of an upload did to a request (`upload_limit`): the reset, the uploads made and what went without. */
function uploadLimitDetail(limit) {
  const parts = [!limit.daily ? "a short rate limit on uploads"
    : limit.recovers_at ? `reached, back at about ${fmtFull(limit.recovers_at)}` : "reached, reset time unknown"];
  parts.push(`${plural(Number(limit.uploads) || 0, "upload")} before it`);
  const inlined = Number(limit.inlined) || 0;
  const shortened = Number(limit.shortened) || 0;
  const missing = Number(limit.missing) || 0;
  if (inlined) parts.push(`${plural(inlined, "file")} sent as text${shortened ? `, ${fmtInt(shortened)} of them shortened by ${plural(Number(limit.left_out_chars) || 0, "character")}` : ""}`);
  if (missing) parts.push(`${plural(missing, "older file")} not attached`);
  return parts.join("; ");
}

/** A Qwen Code turn's repeated tool results (`history`), or null when it had none and none were removed. */
function historyDetail(history) {
  const duplicate = Number(history.duplicate) || 0;
  const deduped = Number(history.deduped) || 0;
  if (duplicate <= 0 && deduped <= 0) return null;
  const chars = Number(history.chars) || 0;
  const parts = [];
  const share = chars > 0 ? ` (${Math.round((duplicate / chars) * 100)}% of ${fmtInt(chars)})` : "";
  if (duplicate > 0) parts.push(`${plural(duplicate, "character")} repeated${share}`);
  if (deduped > 0) parts.push(`${plural(deduped, "character")} removed`);
  return parts.join(", ");
}

export function createRequests(panel) {
  const search = el("input", { class: "input input-search", type: "search", placeholder: "Filter: model, project, endpoint, error", "aria-label": "Filter requests", "data-shortcut": "/", oninput: applyFilter });
  let view = "all";
  const viewButtons = VIEWS.map(([value, label]) => el("button", { class: "seg-btn", type: "button", "aria-pressed": String(value === view), "data-value": value, hidden: value === "limit",
    onclick: () => {
      view = value;
      for (const button of viewButtons) button.setAttribute("aria-pressed", String(button.dataset.value === view));
      applyFilter();
    } }, label, el("span", { class: "seg-count num" })));
  const views = el("div", { class: "segmented", role: "group", "aria-label": "Show" }, viewButtons);
  const updated = el("span", { class: "muted small num live-note" });
  const state = stateBox();
  const tbody = el("tbody");
  let sortKey = "time";
  let sortDir = -1;
  const sortHeads = new Map();
  const table = el("table", { class: "table-requests", "aria-label": "Recent requests" },
    el("thead", {}, el("tr", {}, COLUMNS.map(([label, cls, key]) => {
      if (!label) return el("th", { class: cls, scope: "col" }, el("span", { class: "visually-hidden", text: "Details" }));
      if (!key) return el("th", { class: cls, scope: "col", text: label });
      const th = el("th", { class: cls, scope: "col" },
        el("button", { class: "sort-btn", type: "button", onclick: () => sortBy(key) }, label, el("span", { class: "sort-icon" })));
      sortHeads.set(key, th);
      return th;
    }))),
    tbody);
  const wrap = el("div", { class: "table-wrap", hidden: true }, table);
  const summaryText = el("span", { class: "summary-text" });
  const summarySpark = sparkline({ width: 140, height: 28, className: "spark-inline" });
  const tlegend = legend();
  const summary = el("div", { class: "timing-summary", hidden: true }, el("div", { class: "summary-top" }, summarySpark.node, summaryText), tlegend.node);
  const foot = el("div", { class: "table-foot num", hidden: true });
  const filteredEmpty = el("div", { class: "state", hidden: true },
    el("div", { class: "state-title", text: "No request matches the filter" }),
    el("button", { class: "btn btn-sm", type: "button", text: "Show all", onclick: clearFilter }));
  const fresh = el("button", { class: "fresh-pill", type: "button", hidden: true, onclick: () => {
    fresh.hidden = true;
    panel.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  } });

  panel.append(
    el("div", { class: "panel-head" },
      el("div", { class: "panel-title" }, el("h2", { text: "Requests" }),
        el("p", { class: "panel-sub", text: "The newest 200 requests from your agents. Prompts and replies are never kept." })),
      el("span", { class: "spacer" }), updated),
    el("div", { class: "toolbar toolbar-panel" }, el("div", { class: "search-box" }, icon("search", { size: 16 }), search), views),
    state.node, summary, wrap, filteredEmpty, foot, fresh,
  );

  window.addEventListener("scroll", () => {
    if (!fresh.hidden && wrap.getBoundingClientRect().top >= 0) fresh.hidden = true;
  }, { passive: true });

  function clearFilter() {
    search.value = "";
    viewButtons[0].click();
    search.focus();
  }

  function sortBy(key) {
    sortDir = key === sortKey ? -sortDir : key === "model" ? 1 : -1;
    sortKey = key;
    syncSort();
    render(lastList);
  }

  function syncSort() {
    for (const [key, th] of sortHeads) {
      const on = key === sortKey;
      if (on) th.setAttribute("aria-sort", sortDir < 0 ? "descending" : "ascending");
      else th.removeAttribute("aria-sort");
      fill(th.querySelector(".sort-icon"), icon(on ? (sortDir < 0 ? "down" : "up") : "sort", { size: 14 }));
    }
  }
  syncSort();

  const rows = new Map();
  let hasData = false;
  let total = 0;
  let nextKey = 0;

  function cellsFor(row, req) {
    const c = row.cells;
    setText(c.time, fmtTime(req.t));
    setTitle(c.time, fmtFull(req.t));
    setText(c.endpoint, req.endpoint ?? "");
    setTitle(c.endpoint, req.endpoint);
    setText(c.stream, req.stream ? "stream" : "");

    setText(c.model, req.model ?? "");
    setTitle(c.model, req.model);
    // A refused request was answered by no model; its model_used is only the Qwen model that was refused.
    const answered = req.model_used && req.model_used !== req.model && !rowLimit(req) ? `answered by ${req.model_used}` : "";
    setText(c.modelUsed, answered);
    setTitle(c.modelUsed, answered);
    c.modelUsed.hidden = !answered;

    fill(c.project, req.project ? trunc(req.project, "mono") : none());
    const [chatText, chatKind] = CHAT[req.chat] ?? [req.chat ?? "", "unknown"];
    setBadge(c.chat, chatText, chatKind);

    const kind = statusKind(req);
    const limit = rowLimit(req);
    // A 429 for one model is not the account's rate limit: say which, so it does not read as a generic 429.
    if (limit) setBadge(c.status, "model limit", "warn");
    else setBadge(c.status, req.status ? String(req.status) : "running", kind);
    setTitle(c.status, limit ? `${req.status ?? 429}: Qwen refused ${limitName(limit)} for now; the other models still work` : null);
    const stalls = stallsOf(req.timing);
    setBadge(c.stall, stalls > 1 ? `${stalls} stalls` : "stalled", "warn");
    setTitle(c.stall, stalls ? `The stall guard ended ${plural(stalls, "attempt")}: Qwen sent nothing usable for too long after its first byte` : null);
    c.stall.hidden = !stalls;
    setBadge(c.route, req.backend ?? "", ROUTE[req.backend]?.[0] ?? "unknown");
    c.route.classList.add("route-badge");
    setTitle(c.route, req.backend ? `Answered by ${ROUTE[req.backend]?.[1] ?? req.backend}${req.backend_reason ? `: ${req.backend_reason}` : ""}` : null);
    c.route.hidden = !req.backend;
    const errorText = limit ? (limitName(limit) === limit.model ? `${limit.model}: ${limit.message}` : limit.message) : req.error ?? "";
    setText(c.error, errorText);
    setTitle(c.error, req.error);
    c.error.hidden = !req.error;

    setText(c.duration, fmtDuration(req.duration_ms));
    fill(c.timing, req.timing ? timingBar(req.timing) : null);
    fill(c.tokens, req.tokens ? tokensText(req.tokens) : none("n/a"));
    row.tr.classList.toggle("is-error", kind === "bad");
  }

  function tabText(tab) {
    const shown = tab.window === "minimized" || tab.hidden ? "hidden" : tab.hidden === false ? "visible" : "unknown";
    const parts = [`${shown}${tab.window ? ` (window ${tab.window})` : ""}`];
    if (typeof tab.focus === "boolean") parts.push(tab.focus ? "focused" : "not focused");
    if (tab.input_s != null) parts.push(`last input ${tab.input_s} s before`);
    if (tab.tick_s != null) parts.push(`last proxy mouse move ${tab.tick_s} s before`);
    return parts.join(", ");
  }

  function detailFor(req) {
    const items = [
      ["Request id", req.id ? [el("span", { class: "mono", text: req.id }), copyButton(req.id, "Copy the request id")] : none()],
      ["Time", fmtFull(req.t)],
      ["Endpoint", el("span", { class: "mono", text: req.endpoint ?? "" })],
      ["Model asked", el("span", { class: "mono", text: req.model ?? "" })],
      ["Model that answered", req.model_used ? el("span", { class: "mono", text: req.model_used }) : none("not recorded")],
      ["Project", req.project ? `${req.project}${req.project_source ? ` (from ${req.project_source})` : ""}` : none()],
      ["Chat", req.chat_id ? [el("span", { class: "mono", text: `${req.chat ?? ""} ${req.chat_id}` }), copyButton(req.chat_id, "Copy the chat id")] : req.chat ?? ""],
      ["Streamed", req.stream ? "yes" : "no"],
      ["Status", req.status ? String(req.status) : "running"],
      ["Duration", fmtDuration(req.duration_ms) || none("n/a")],
    ];
    if (req.backend) {
      const route = ROUTE[req.backend]?.[1] ?? req.backend;
      items.push(["Route", req.backend_reason ? `${route}: ${req.backend_reason}` : route]);
    }
    const account = requestAccount(req);
    if (account) items.push(["Account", account]);
    if (req.tab) items.push(["Qwen tab at send", tabText(req.tab)]);
    const t = req.timing;
    if (t) {
      items.push(
        ["Time split", timingDetail(t, req.rollover)],
        ["Thinking mode", t.thinking_mode ? el("span", { class: "mono", text: t.thinking_mode }) : none("not recorded")],
        ["Attempts", t.retry_ms ? `${fmtInt(t.attempts)} (${fmtDuration(t.retry_ms)} before the one that counts)` : fmtInt(t.attempts)],
        ["Captcha wait", t.captcha_ms ? `${fmtDuration(t.captcha_ms)} (inside the phase it interrupted)` : none()],
        ["Characters", `${fmtInt(t.reasoning_chars)} reasoning, ${fmtInt(t.answer_chars)} answer`],
      );
      if (typeof t.tool_calls === "number") items.push(["Tool calls", fmtInt(t.tool_calls)]);
      if (t.finish_reason) items.push(["Finish reason", el("span", { class: "mono", text: t.finish_reason })]);
      const stream = streamDetail(t);
      if (stream) items.push(["Web stream", stream]);
      if (stallsOf(t)) {
        items.push(["Stall guard", `ended ${plural(stallsOf(t), "attempt")} after Qwen went quiet; ${stallsOf(t) > 1 ? "their" : "its"} time is in retry`]);
      }
    }
    items.push(["Tokens", req.tokens ? tokensDetail(req.tokens) : none("not reported")]);
    const repeated = req.history ? historyDetail(req.history) : null;
    if (repeated) items.push(["Repeated tool results", repeated]);
    if (Array.isArray(req.switches) && req.switches.length) {
      items.push(["Model switches", el("ul", { class: "dialog-list" },
        req.switches.map((s) => el("li", {}, el("span", { class: "mono", text: s.from }), " to ", el("span", { class: "mono", text: s.to }), ` (${s.reason})`)))]);
    }
    const limit = rowLimit(req);
    if (limit) {
      items.push(["Model limit", [el("strong", { text: limitName(limit) }), " ", el("span", { class: "mono", text: limit.model }),
        ": Qwen refuses this model until its reset; the other models and the chat limit are not affected"]]);
    }
    if (req.upload_limit) items.push(["Upload limit", uploadLimitDetail(req.upload_limit)]);
    const moves = movesOf(req);
    if (moves.length) items.push(["Moved", movesDetail(moves)]);
    if (req.error) items.push(["Error", el("div", { class: "err-text", text: req.error })]);
    return el("dl", { class: "details" }, items.map(([label, value]) => [el("dt", { text: label }), el("dd", {}, value)]));
  }

  function toggle(row) {
    const open = row.button.getAttribute("aria-expanded") !== "true";
    row.button.setAttribute("aria-expanded", String(open));
    row.tr.classList.toggle("is-open", open);
    if (open) {
      row.detail = el("tr", { class: "detail", id: `req-detail-${row.key}` },
        el("td", { colspan: COLUMNS.length }, safeDetail(row.data)));
      row.tr.after(row.detail);
      row.detail.hidden = row.tr.hidden;
    } else {
      row.detail?.remove();
      row.detail = null;
    }
  }

  function makeRow(req) {
    const key = String(nextKey++);
    const cells = {
      time: el("span", { class: "nowrap mono" }),
      endpoint: el("span", { class: "trunc mono" }),
      stream: el("span", { class: "cell-sub" }),
      model: el("span", { class: "trunc mono" }),
      modelUsed: el("span", { class: "cell-sub trunc" }),
      project: el("div", { class: "cell-name" }),
      chat: el("span", { class: "badge" }),
      status: el("span", { class: "badge" }),
      route: el("span", { class: "badge", hidden: true }),
      stall: el("span", { class: "badge", hidden: true }),
      error: el("span", { class: "cell-err" }),
      duration: el("span", { class: "nowrap" }),
      timing: el("span", { class: "cell-sub" }),
      tokens: el("span", { class: "nowrap" }),
    };
    const row = { key, data: req, cells, detail: null, json: "" };
    row.button = el("button", {
      class: "expander", type: "button", "aria-expanded": "false",
      "aria-controls": `req-detail-${key}`, "aria-label": `Details for the request at ${fmtTime(req.t)}`,
      onclick: () => toggle(row),
    }, icon("chevron", { size: 16 }));
    // A click anywhere on the row opens it too; the button stays the keyboard's way in.
    row.tr = el("tr", { class: "row-click", onclick: (event) => {
      if (event.target.closest("button, a, input") || String(getSelection()).length) return;
      toggle(row);
    } },
      el("td", { class: "cell-expand" }, row.button),
      el("td", {}, cells.time),
      el("td", { class: "cell-max hide-tiny" }, cells.endpoint, cells.stream),
      el("td", { class: "cell-wide" }, cells.model, cells.modelUsed),
      el("td", { class: "hide-medium" }, cells.project),
      el("td", { class: "hide-medium" }, cells.chat),
      el("td", {}, cells.status, cells.route, cells.stall, cells.error),
      el("td", { class: "num hide-tiny" }, cells.duration, cells.timing),
      el("td", { class: "num hide-medium" }, cells.tokens),
    );
    return row;
  }

  function matches(req, test = VIEWS.find(([value]) => value === view)[2]) {
    if (!test(req)) return false;
    const text = search.value.trim().toLowerCase();
    if (!text) return true;
    return [req.endpoint, req.model, req.model_used, req.project, req.error, req.chat, req.backend, String(req.status),
      stallsOf(req.timing) ? "stalled" : null, rowLimit(req) ? "model limit" : null, movesOf(req).length ? "moved" : null]
      .some((value) => value && String(value).toLowerCase().includes(text));
  }

  /** The summary line over the shown requests that have a timing (`turns`, the requests themselves). */
  function summarise(turns) {
    const timings = turns.map((req) => req.timing);
    summary.hidden = !timings.length;
    if (!timings.length) return;
    const series = [...turns].sort((a, b) => (Date.parse(a.t) || 0) - (Date.parse(b.t) || 0)).map((req) => Number(req.timing.total_ms) || 0);
    summarySpark.update(series, `Total time of the ${plural(series.length, "shown request")}, oldest on the left`);
    for (const [field, item] of tlegend.optional) item.hidden = !timings.some((t) => Number(t[field]) > 0);
    const captchas = timings.filter((t) => t.captcha_ms > 0).length;
    const stalled = timings.filter((t) => stallsOf(t) > 0).length;
    let text = `${plural(timings.length, "chat request")} shown: median total ${fmtDuration(median(timings.map((t) => t.total_ms)))}, ` +
      `first byte ${fmtDuration(median(timings.map((t) => t.first_byte_ms)))}, ${fmtInt(captchas)} with a captcha wait` +
      (stalled ? `, ${fmtInt(stalled)} stalled` : "");
    // "Model silent" is the thinking the web chat hides; a Qwen Code turn's silence is something else, so it stays out.
    const web = turns.filter((req) => req.backend !== "code" && typeof req.timing.waiting_ms === "number").map((req) => req.timing);
    if (web.length) {
      const total = median(web.map((t) => Number(t.total_ms) || 0));
      const part = (field) => {
        const ms = median(web.map((t) => Number(t[field]) || 0));
        return `${fmtDuration(ms)}${total > 0 ? ` (${Math.round((ms / total) * 100)}%)` : ""}`;
      };
      text += `; on the web chat (${plural(web.length, "turn")}, median ${fmtDuration(total)}): ` +
        `model silent ${part("waiting_ms")}, thinking ${part("thinking_ms")}`;
    }
    setText(summaryText, text);
    setTitle(summaryText, web.length
      ? "Web chat figures are medians over the web chat turns that report \"model silent\"; Qwen Code turns are left out. " +
        "\"Model silent\" is from Qwen's first byte to its first visible output (thinking it does not show, and reading " +
        "the prompt), \"thinking\" the reasoning it shows. In brackets: each one's share of those turns' median total."
      : null);
  }

  function applyFilter() {
    let shown = 0;
    const turns = [];
    for (const row of rows.values()) {
      const visible = matches(row.data);
      row.tr.hidden = !visible;
      if (row.detail) row.detail.hidden = !visible;
      shown += visible;
      if (visible && row.data.timing) turns.push(row.data);
    }
    try {
      summarise(turns);
    } catch (error) {
      console.error("requests: could not sum up the requests", error);
      summary.hidden = true;
    }
    filteredEmpty.hidden = !rows.size || shown > 0;
    for (const button of viewButtons) {
      const test = VIEWS.find(([value]) => value === button.dataset.value)[2];
      const count = [...rows.values()].filter((row) => test(row.data)).length;
      setText(button.querySelector(".seg-count"), button.dataset.value === "all" ? "" : fmtInt(count));
      if (button.dataset.value === "limit") button.hidden = !count && view !== "limit";
    }
    const errors = [...rows.values()].filter((row) => statusKind(row.data) === "bad").length;
    setText(foot, `${plural(total, "request")} kept (the newest 200), ${plural(errors, "error")}${shown !== total ? `, ${fmtInt(shown)} shown` : ""}`);
  }

  let lastList = [];
  let topId = null;

  function safeDetail(req) {
    try {
      return detailFor(req);
    } catch (error) {
      console.error("requests: could not show a request's details", error);
      return el("p", { class: "muted", text: "These details could not be shown." });
    }
  }

  /** Fills a row's cells; a request the page cannot show gets a note in its row and the others still update. */
  function showRow(row, req) {
    try {
      cellsFor(row, req);
    } catch (error) {
      console.error("requests: could not show a request", error);
      setText(row.cells.error, "This request could not be shown in full.");
      row.cells.error.hidden = false;
    }
    if (row.detail) fill(row.detail.firstChild, safeDetail(req));
  }

  function render(all) {
    const list = all.filter((req) => req && typeof req === "object");
    lastList = list;
    total = list.length;
    const seen = new Set();
    let ref = tbody.firstChild;
    const keyed = list.map((req, index) => [req, index]);
    const value = SORTS[sortKey];
    keyed.sort(([a, i], [b, j]) => {
      const x = value(a);
      const y = value(b);
      return (x < y ? -1 : x > y ? 1 : 0) * sortDir || i - j;
    });
    // Arrivals while the reader is further down: say so instead of moving what they read (the browser's scroll
    // anchoring keeps the rows in place).
    const newest = list[0] ? String(list[0].id ?? list[0].t) : null;
    if (topId !== null && newest !== topId && wrap.getBoundingClientRect().top < 0) {
      const count = list.findIndex((req) => String(req.id ?? req.t) === topId);
      setText(fresh, count > 0 ? `${plural(count, "new request")} above` : "New requests above");
      fresh.hidden = false;
    }
    if (wrap.getBoundingClientRect().top >= 0) fresh.hidden = true;
    topId = newest;
    keyed.forEach(([req, index]) => {
      const id = String(req.id ?? `${req.t}-${index}`);
      seen.add(id);
      let row = rows.get(id);
      if (!row) {
        row = makeRow(req);
        rows.set(id, row);
      }
      // With the names in it: a renamed or removed account changes details that are open.
      const json = JSON.stringify([req, requestAccount(req), movesOf(req).map((move) => [nameOf(move.from), nameOf(move.to)])]);
      if (json !== row.json) {
        row.data = req;
        row.json = json;
        showRow(row, req);
      }
      if (row.tr !== ref) tbody.insertBefore(row.tr, ref);
      ref = row.tr.nextSibling;
      if (row.detail) {
        if (row.detail !== ref) tbody.insertBefore(row.detail, ref);
        ref = row.detail.nextSibling;
      }
    });
    for (const [id, row] of rows) {
      if (!seen.has(id)) {
        row.tr.remove();
        row.detail?.remove();
        rows.delete(id);
      }
    }
    applyFilter();
  }

  let latest = []; // what the last read brought

  async function load() {
    try {
      const data = await get("/requests?limit=200");
      const list = Array.isArray(data.requests) ? data.requests : [];
      latest = list;
      hasData = true;
      if (!list.length) {
        render([]);
        summary.hidden = true;
        wrap.hidden = true;
        foot.hidden = true;
        state.empty("No requests yet", "Requests from your agents show up here as they arrive. Prompts and replies are never kept.");
      } else {
        state.hide();
        wrap.hidden = false;
        foot.hidden = false;
        render(list);
        learnFor(list.flatMap((req) => [req?.account, ...movesOf(req).flatMap((move) => [move.from, move.to])]).filter(Boolean))
          .then((learned) => learned && render(latest));
      }
      setText(updated, `Updated ${fmtTime(new Date())}`);
    } catch (error) {
      if (hasData) setText(updated, `Not updated: ${error.message}`);
      else state.error(error.message, () => {
        state.loading();
        polling.now();
      });
      throw error;
    }
  }

  const polling = poller(load, 5000);
  state.loading("Loading recent requests");

  return {
    show: () => polling.start(),
    hide: () => polling.stop(),
  };
}
