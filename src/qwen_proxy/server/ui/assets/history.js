// The Usage history dialog: what qwen-proxy sent per account and model, and the limits it met (GET /usage/history).
// Only qwen-proxy's own record; nothing is asked of Qwen.

import { get, query } from "./api.js";
import { el, fill, setText, stateBox, badge, fmtInt, fmtTokens, fmtBytes, fmtFull, fmtDate, plural } from "./dom.js";
import { openDialog } from "./dialog.js";
import { clockText } from "./limits.js";

const PERIODS = [[1, "Last 24 hours"], [7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"], [180, "Last 180 days"]];
const START = 7;
const SHOWN_PERIODS = 10;
const ROUTES = { __proto__: null, web: "web chat", code: "Qwen Code" };
// Keyed by the kinds of send_log's limits.
const LIMITS = {
  __proto__: null, chat: "Chat limit", upload: "Daily upload limit", code_quota: "Weekly Qwen Code limit", code_rate: "Qwen Code rate limit",
  captcha: "Captcha that stopped a request", block: "Block by Qwen",
};

const limitName = (limit) => (limit.kind === "model" ? `${limit.model ?? "Model"} limit` : LIMITS[limit.kind] ?? String(limit.kind ?? "Limit").replaceAll("_", " "));

function accountName(account) {
  if (account.account === "default") return "Account default";
  if (account.account === "api-key") return "Programs with an API key of their own";
  return account.label ? `Account ${account.label}` : "A removed account";
}

const when = (value) => el("span", { class: "nowrap", title: fmtFull(value), text: clockText(value) });

function tokensCell(count, complete) {
  if (count === null || count === undefined) return el("td", { class: "num" }, el("span", { class: "muted", text: "not told" }));
  return el("td", { class: "num", title: `${fmtInt(count)} tokens` }, fmtTokens(count), complete === false ? el("span", { class: "cell-sub", text: "at least" }) : null);
}

function sentTable(account, name) {
  return el("div", { class: "table-wrap" }, stacked(el("table", { class: "history-table table-stack is-three", "aria-label": `${name}: what was sent` },
    el("thead", {}, el("tr", {},
      el("th", { scope: "col", text: "Model" }),
      el("th", { scope: "col", class: "num", text: "Sent" }),
      el("th", { scope: "col", class: "num" }, "Tokens", el("span", { class: "hide-tiny", text: " sent" })),
      el("th", { scope: "col", class: "num" }, "Reply", el("span", { class: "hide-tiny", text: " tokens" })))),
    el("tbody", {}, account.models.map((row) => el("tr", {},
      el("td", {}, el("span", { class: "mono history-model", text: row.model ?? "unknown model" }),
        el("span", { class: "cell-sub" }, ROUTES[row.route] ?? row.route ?? "", row.last ? [", last ", when(row.last)] : null)),
      el("td", { class: "num" }, fmtInt(row.sends ?? 0),
        row.refused ? el("span", { class: "cell-sub", text: `${fmtInt(row.refused)} refused` }) : null),
      tokensCell(row.prompt_tokens, row.tokens_complete),
      tokensCell(row.completion_tokens, row.tokens_complete)))))));
}

/** On a phone the rows are drawn as blocks (.table-stack), which takes a table's meaning away from screen readers: say it. */
export function stacked(table) {
  table.setAttribute("role", "table");
  for (const [selector, role] of [["thead, tbody", "rowgroup"], ["tr", "row"], ["th", "columnheader"], ["td", "cell"]]) {
    for (const node of table.querySelectorAll(selector)) node.setAttribute("role", role);
  }
  return table;
}

/** When a limit was over: seen by a message that got through, else as Qwen had said. */
function overCell(limit) {
  if (limit.ended) return el("td", {}, when(limit.ended));
  if (!limit.recovers_at) return el("td", {}, el("span", { class: "muted", text: "not known" }), el("span", { class: "cell-sub", text: "nothing got through since" }));
  if (Date.parse(limit.recovers_at) > Date.now()) return el("td", {}, badge("still on", "warn"), el("span", { class: "cell-sub" }, "until ", when(limit.recovers_at)));
  return el("td", {}, when(limit.recovers_at), el("span", { class: "cell-sub", text: "as Qwen said; nothing sent since" }));
}

function limitsTable(limits, name) {
  return el("div", { class: "table-wrap" }, stacked(el("table", { class: "history-table table-stack", "aria-label": `${name}: limits met` },
    el("thead", {}, el("tr", {},
      el("th", { scope: "col", text: "Limit" }), el("th", { scope: "col", text: "Last met" }), el("th", { scope: "col", text: "Over" }))),
    el("tbody", {}, limits.map((limit) => el("tr", {},
      el("td", {}, el("span", { class: "history-model", text: limitName(limit) }), el("span", { class: "cell-sub", text: `met ${plural(limit.times ?? 1, "time")}` })),
      el("td", {}, when(limit.last_met)),
      overCell(limit)))))));
}

function amount(totals) {
  const tokens = totals.prompt_tokens === null || totals.prompt_tokens === undefined ? null
    : `${totals.tokens_complete === false ? "at least " : ""}${fmtTokens(totals.prompt_tokens)} tokens`;
  return [plural(totals.sends ?? 0, "message"), tokens].filter(Boolean).join(", ");
}

/** How much went out between one limit and the next, newest first: it shows about how much Qwen allows. */
function between(limits) {
  const lists = limits.filter((limit) => limit.periods?.length || limit.since_then?.sends);
  if (!lists.length) return null;
  return el("details", { class: "fold" }, el("summary", { text: "How much went out before each limit" }),
    lists.map((limit) => el("div", { class: "history-between" }, el("strong", { text: limitName(limit) }),
      el("ul", { class: "dialog-list" },
        limit.since_then ? el("li", { text: `Since the last one: ${amount(limit.since_then)}` }) : null,
        (limit.periods ?? []).slice(-SHOWN_PERIODS).reverse().map((period) => el("li", {}, when(period.start), " to ", when(period.end), `: ${amount(period)}`))))));
}

function accountSection(account) {
  const name = accountName(account);
  const files = account.uploads ?? {};
  const uploads = [files.accepted ? `${plural(files.accepted, "file")} uploaded (${fmtBytes(files.bytes ?? 0)})` : null,
    files.refused ? `${fmtInt(files.refused)} refused` : null, files.unsure ? `${fmtInt(files.unsure)} unclear` : null].filter(Boolean);
  return el("section", { class: "history-account", "aria-label": name }, el("h3", { text: name }),
    account.models?.length ? sentTable(account, name) : el("p", { class: "muted small", text: "Nothing sent in this time." }),
    uploads.length ? el("p", { class: "inline-note", text: `Files: ${uploads.join(", ")}.` }) : null,
    account.limits?.length
      ? [el("div", { class: "subhead", text: "Limits met, as far back as the record goes" }), limitsTable(account.limits, name), between(account.limits)]
      : el("p", { class: "inline-note", text: "No limit met." }));
}

export function openHistory() {
  openDialog("Usage history", (dlg) => {
    const days = el("select", { class: "select", "aria-label": "Period", onchange: () => load() },
      PERIODS.map(([value, text]) => el("option", { value: String(value), text })));
    days.value = String(START);
    const note = el("span", { class: "inline-note", "aria-live": "polite" });
    const state = stateBox();
    const body = el("div", { class: "history" });
    let reads = 0;

    async function load() {
      const read = ++reads;
      if (!body.childElementCount) state.loading("Reading the record");
      setText(note, "Reading");
      try {
        const data = await get(`/usage/history${query({ days: days.value })}`);
        if (read === reads) draw(data);
      } catch (error) {
        if (read !== reads) return; // a later one is on its way
        fill(body);
        setText(note, "");
        state.error(error.message, load);
      }
    }

    function draw(data) {
      const accounts = Array.isArray(data.accounts) ? data.accounts : [];
      state.hide();
      setText(note, data.since ? `Since ${fmtDate(data.since)}` : "");
      if (!accounts.length) state.empty("Nothing recorded in this time", "Choose a longer period, or send something first.");
      fill(body,
        data.recording === false ? el("p", { class: "callout" }, "The record is off, so nothing new is written. ",
          el("a", { class: "btn-link", href: "#settings/QWEN_PROXY_SEND_LOG", text: "Turn it on in Settings", onclick: () => dlg.close() })) : null,
        accounts.map(accountSection));
    }

    load();
    return {
      body: [
        el("p", { class: "muted small", text: "What went to Qwen through qwen-proxy, times and amounts only. Chats you have on Qwen's own page or app are not in it." }),
        el("div", { class: "toolbar toolbar-gap" }, days, note), state.node, body],
      actions: [el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() })],
      focus: days,
    };
  }, { wide: true });
}
