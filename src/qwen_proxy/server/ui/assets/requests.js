// Requests tab: the recent-request ring buffer, polled while visible, rows updated in place.

import { get } from "./api.js";
import { el, setText, setTitle, setBadge, stateBox, trunc, none, poller, fmtTime, fmtFull, fmtDuration, fmtInt, plural, fill } from "./dom.js";

const COLUMNS = [
  ["", "cell-expand"],
  ["Time", ""],
  ["Endpoint", "hide-tiny"],
  ["Model", ""],
  ["Project", "hide-narrow"],
  ["Chat", "hide-medium"],
  ["Status", ""],
  ["Duration", "num hide-tiny"],
  ["Tokens in / out", "num hide-medium"],
];

const CHAT = { new: ["new", "accent"], reused: ["reused", "ok"], none: ["none", "outline"] };

function statusKind(req) {
  if (req.error || req.status >= 400) return "bad";
  if (!req.status) return "accent";
  return "ok";
}

function tokensText(tokens) {
  if (!tokens) return "";
  return `${fmtInt(tokens.prompt ?? 0)} / ${fmtInt(tokens.completion ?? 0)}`;
}

export function createRequests(panel) {
  const search = el("input", { class: "input input-search", type: "search", placeholder: "Filter: model, project, endpoint", "aria-label": "Filter requests", oninput: applyFilter });
  const errorsOnly = el("input", { type: "checkbox", onchange: applyFilter });
  const updated = el("span", { class: "muted small" });
  const state = stateBox();
  const tbody = el("tbody");
  const table = el("table", { "aria-label": "Recent requests" },
    el("thead", {}, el("tr", {}, COLUMNS.map(([label, cls]) =>
      el("th", { class: cls, scope: "col" }, label || el("span", { class: "visually-hidden", text: "Details" }))))),
    tbody);
  const wrap = el("div", { class: "table-wrap", hidden: true }, table);
  const foot = el("div", { class: "table-foot", hidden: true });
  const filteredEmpty = el("div", { class: "state", hidden: true, text: "No request matches the filter" });

  panel.append(
    el("div", { class: "panel-head" },
      el("h2", { text: "Requests" }),
      el("span", { class: "spacer" }),
      search,
      el("label", { class: "check" }, errorsOnly, "Errors only"),
      updated),
    state.node, wrap, filteredEmpty, foot,
  );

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
    const answered = req.model_used && req.model_used !== req.model ? `answered by ${req.model_used}` : "";
    setText(c.modelUsed, answered);
    setTitle(c.modelUsed, answered);
    c.modelUsed.hidden = !answered;

    fill(c.project, req.project ? trunc(req.project, "mono") : none());
    const [chatText, chatKind] = CHAT[req.chat] ?? [req.chat ?? "", "unknown"];
    setBadge(c.chat, chatText, chatKind);

    const kind = statusKind(req);
    setBadge(c.status, req.status ? String(req.status) : "running", kind);
    setText(c.error, req.error ?? "");
    setTitle(c.error, req.error);
    c.error.hidden = !req.error;

    setText(c.duration, fmtDuration(req.duration_ms));
    fill(c.tokens, req.tokens ? tokensText(req.tokens) : none("n/a"));
    row.tr.classList.toggle("is-error", kind === "bad");
  }

  function detailFor(req) {
    const items = [
      ["Request id", el("span", { class: "mono", text: req.id ?? "" })],
      ["Time", fmtFull(req.t)],
      ["Endpoint", el("span", { class: "mono", text: req.endpoint ?? "" })],
      ["Model asked", el("span", { class: "mono", text: req.model ?? "" })],
      ["Model that answered", req.model_used ? el("span", { class: "mono", text: req.model_used }) : none("not recorded")],
      ["Project", req.project ? `${req.project}${req.project_source ? ` (from ${req.project_source})` : ""}` : none()],
      ["Chat", req.chat_id ? el("span", { class: "mono", text: `${req.chat ?? ""} ${req.chat_id}` }) : req.chat ?? ""],
      ["Streamed", req.stream ? "yes" : "no"],
      ["Status", req.status ? String(req.status) : "running"],
      ["Duration", fmtDuration(req.duration_ms) || none("n/a")],
      ["Tokens", req.tokens ? `${fmtInt(req.tokens.prompt ?? 0)} prompt, ${fmtInt(req.tokens.completion ?? 0)} completion` : none("not reported")],
    ];
    if (Array.isArray(req.switches) && req.switches.length) {
      items.push(["Model switches", el("ul", { class: "dialog-list" },
        req.switches.map((s) => el("li", {}, el("span", { class: "mono", text: s.from }), " to ", el("span", { class: "mono", text: s.to }), ` (${s.reason})`)))]);
    }
    if (req.error) items.push(["Error", el("div", { class: "err-text", text: req.error })]);
    return el("dl", { class: "details" }, items.map(([label, value]) => [el("dt", { text: label }), el("dd", {}, value)]));
  }

  function toggle(row) {
    const open = row.button.getAttribute("aria-expanded") !== "true";
    row.button.setAttribute("aria-expanded", String(open));
    if (open) {
      row.detail = el("tr", { class: "detail", id: `req-detail-${row.key}` },
        el("td", { colspan: COLUMNS.length }, detailFor(row.data)));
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
      error: el("span", { class: "cell-err" }),
      duration: el("span", { class: "nowrap" }),
      tokens: el("span", { class: "nowrap" }),
    };
    const row = { key, data: req, cells, detail: null, json: "" };
    row.button = el("button", {
      class: "expander", type: "button", "aria-expanded": "false",
      "aria-controls": `req-detail-${key}`, "aria-label": `Details for the request at ${fmtTime(req.t)}`,
      onclick: () => toggle(row),
    });
    row.tr = el("tr", {},
      el("td", { class: "cell-expand" }, row.button),
      el("td", {}, cells.time),
      el("td", { class: "cell-max hide-tiny" }, cells.endpoint, cells.stream),
      el("td", { class: "cell-wide" }, cells.model, cells.modelUsed),
      el("td", { class: "hide-narrow" }, cells.project),
      el("td", { class: "hide-medium" }, cells.chat),
      el("td", {}, cells.status, cells.error),
      el("td", { class: "num hide-tiny" }, cells.duration),
      el("td", { class: "num hide-medium" }, cells.tokens),
    );
    return row;
  }

  function matches(req) {
    if (errorsOnly.checked && statusKind(req) !== "bad") return false;
    const text = search.value.trim().toLowerCase();
    if (!text) return true;
    return [req.endpoint, req.model, req.model_used, req.project, req.error, req.chat, String(req.status)]
      .some((value) => value && String(value).toLowerCase().includes(text));
  }

  function applyFilter() {
    let shown = 0;
    for (const row of rows.values()) {
      const visible = matches(row.data);
      row.tr.hidden = !visible;
      if (row.detail) row.detail.hidden = !visible;
      shown += visible;
    }
    filteredEmpty.hidden = !rows.size || shown > 0;
    const errors = [...rows.values()].filter((row) => statusKind(row.data) === "bad").length;
    setText(foot, `${plural(total, "request")} kept (the newest 200), ${plural(errors, "error")}${shown !== total ? `, ${fmtInt(shown)} shown` : ""}`);
  }

  function render(list) {
    total = list.length;
    const seen = new Set();
    let ref = tbody.firstChild;
    list.forEach((req, index) => {
      const id = String(req.id ?? `${req.t}-${index}`);
      seen.add(id);
      let row = rows.get(id);
      if (!row) {
        row = makeRow(req);
        rows.set(id, row);
      }
      const json = JSON.stringify(req);
      if (json !== row.json) {
        row.data = req;
        row.json = json;
        cellsFor(row, req);
        if (row.detail) fill(row.detail.firstChild, detailFor(req));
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

  async function load() {
    try {
      const data = await get("/requests?limit=200");
      const list = Array.isArray(data.requests) ? data.requests : [];
      hasData = true;
      if (!list.length) {
        render([]);
        wrap.hidden = true;
        foot.hidden = true;
        state.empty("No requests yet", "Requests from your agents show up here as they arrive. Prompts and replies are never kept.");
      } else {
        state.hide();
        wrap.hidden = false;
        foot.hidden = false;
        render(list);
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
