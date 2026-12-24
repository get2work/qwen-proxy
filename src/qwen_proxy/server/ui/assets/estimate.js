// The Usage dialog's estimate of the web chats' usage: qwen-proxy's own count against the limits it met before, so always
// a range. Qwen reports a percentage only for the weekly Agent limit (usage.js).

import { get } from "./api.js";
import { el, fill, badge, fmtInt, fmtTokens, fmtFull, plural } from "./dom.js";
import { rangeBar } from "./charts.js";
import { clockText } from "./limits.js";
import { DEFAULT, learnFor, nameOf } from "./rotation.js";

const CONFIDENCE = { __proto__: null, low: "low confidence" };

function pair(value) {
  if (!Array.isArray(value) || value.length !== 2 || !value.every((n) => typeof n === "number" && Number.isFinite(n))) return null;
  return value[0] <= value[1] ? value : [value[1], value[0]];
}

/** The share used as whole percents. Two ends nearly the same are moved apart, so it never reads as one exact figure;
 *  "0% to 1%" says that hardly anything was used and stays, and so do two equal ends, for usedText's "about". */
export function usedRange(value) {
  const range = pair(value);
  if (!range) return null;
  if (range[0] === range[1]) return range.map((n) => Math.max(0, Math.floor(n)));
  let [low, high] = [Math.max(0, Math.floor(range[0])), Math.max(0, Math.ceil(range[1]))];
  if (high - low < 2 && high > 1) [low, high] = [Math.max(0, low - 5), high > 100 ? high + 5 : Math.min(100, high + 5)];
  return [low, high];
}

/** "41% to 73%", "about 50%" or "under 1%"; past the limits met before only "100% or more". */
export function usedText([low, high]) {
  if (low === high && low <= 100) return low < 1 ? "under 1%" : `about ${low}%`;
  if (low >= 100) return "100% or more";
  return high > 100 ? `${low}% to over 100%` : `${low}% to ${high}%`;
}

/** What a row says of the share used: its words and the ends of its bar; null when it says nothing. With `at_least` only the
 *  low end is known, and one of 0 is no news. */
export function shareOf(row) {
  const range = usedRange(row.used_pct);
  if (!range) return null;
  if (row.at_least) return range[0] < 1 ? null : { words: `at least ${range[0]}%`, from: range[0], to: 100 };
  // One figure is still an estimate: its bar shows some room around it.
  const [from, to] = range[0] === range[1] ? [range[0] - 5, range[1] + (range[1] ? 5 : 1)] : range;
  return { words: usedText(range), from, to };
}

function sent(row) {
  const parts = [`${plural(Number(row.sends) || 0, "message")} sent`];
  if (typeof row.prompt_tokens !== "number") parts.push("tokens not reported");
  else parts.push(`${row.tokens_complete === false ? "at least " : ""}${fmtTokens(row.prompt_tokens)} tokens`);
  return parts.join(", ");
}

function basis(row) {
  const sends = pair(row.limit?.sends);
  const tokens = pair(row.limit?.prompt_tokens);
  const parts = [sends ? `${fmtInt(sends[0])} to ${fmtInt(sends[1])} messages` : null,
    tokens ? `${fmtTokens(tokens[0])} to ${fmtTokens(tokens[1])} tokens` : null].filter(Boolean);
  return parts.length ? `Qwen's limit came after ${parts.join(", or ")} before.` : null;
}

function item(row, several) {
  const share = shareOf(row);
  const reason = `${String(row.reason || "Not enough is recorded to estimate a limit").replace(/\.$/, "")}.`;
  return el("li", { class: "estimate" },
    el("div", { class: "limit-head" },
      el("strong", { class: "mono", text: row.model ?? "unknown model" }),
      several ? el("span", { class: "muted", text: `on ${nameOf(row.account)}` }) : null,
      row.period_start ? el("span", { class: "muted small num", title: fmtFull(row.period_start), text: `since ${clockText(row.period_start)}` }) : null),
    row.period_start || row.sends ? el("div", { class: "num", text: sent(row) }) : null,
    share
      ? [rangeBar(share.from, share.to, `Estimate: ${share.words} of the chat limit used`),
        el("div", { class: "estimate-line" }, el("span", { class: "num", text: `Estimate: ${share.words} of the limit used` }),
          badge(CONFIDENCE[row.confidence] ?? "confidence unknown", "outline")),
        el("div", { class: "inline-note" }, basis(row), " ", reason)]
      // With a limit but no share the reason says why, e.g. that the limit is reached now.
      : el("div", { class: "inline-note" }, basis(row) ?? "No estimate yet:", " ", reason));
}

export function createEstimate() {
  const body = el("div", { "aria-live": "polite" });
  const node = el("section", { class: "estimates", "aria-label": "Chat usage, estimated", hidden: true },
    el("div", { class: "subhead", text: "Chat usage, estimated" }),
    el("p", { class: "inline-note", text: "Counted by qwen-proxy from what it sent. Qwen does not say how much of the chat limit is left; chats you have in the browser are not counted." }),
    body);

  let reads = 0;

  /** Reads and draws it. An older server (404) or an answer without rows leaves the section out. */
  async function load() {
    const read = ++reads;
    let data;
    try {
      data = await get("/usage/estimate");
    } catch (error) {
      if (read !== reads) return;
      node.hidden = error.status === 404;
      fill(body, el("div", { class: "inline-error", text: `Could not read the estimate: ${error.message}` }));
      return;
    }
    if (read !== reads) return; // a later one is on its way
    node.hidden = !Array.isArray(data?.rows);
    if (node.hidden) return;
    // Qwen Code's weekly percentage is Qwen's own and stands above.
    const rows = data.rows.filter((row) => row && typeof row === "object" && row.route !== "code");
    draw(data, rows);
    if (await learnFor(rows.map((row) => row.account ?? DEFAULT)) && read === reads) draw(data, rows);
  }

  function draw(data, rows) {
    const several = rows.some((row) => (row.account ?? DEFAULT) !== DEFAULT);
    fill(body,
      data.recording === false ? el("p", { class: "callout", text: "The record of sends is off, so nothing new is counted. Turn on QWEN_PROXY_SEND_LOG in Settings." }) : null,
      rows.length ? el("ul", { class: "limit-list" }, rows.map((row) => item(row, several)))
        : data.recording === false ? null : el("span", { class: "muted", text: "No web chats counted yet." }),
      data.since ? el("div", { class: "inline-note estimate-since", text: `Recorded since ${fmtFull(data.since)}.` }) : null);
  }

  return { node, load };
}
