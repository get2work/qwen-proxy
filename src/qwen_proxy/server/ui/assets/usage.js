// Qwen usage: the strip in the top bar (every tab), the Usage dialog, the Status tab's section, and reset cards.
// GET /usage is what the server read last; POST /usage/refresh reads Qwen when that is over 3 min old.

import { get, post } from "./api.js";
import { el, fill, setText, setTitle, badge, none, fmtInt, fmtFull, plural } from "./dom.js";
import { openDialog } from "./dialog.js";

const POLL_MS = 60000;
const STALE_MS = 180000;
const AGENT_ONLY = "It restores the weekly Agent limit only (Qwen Code, Agent, Coder, Deep Research). Ordinary chat has its own limit, which a reset card does not change.";
const PARTS = { plan: "Plan", agent: "Agent limit", credits: "Credits", credits_history: "Credit history", reset_cards: "Reset cards" };
const TIERS = { free: "Free", lite: "Lite", plus: "Plus", pro: "Pro" };

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
const day = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

function toDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** "14:32", with the day when it is not today. */
function fmtAt(value) {
  const date = toDate(value);
  if (!date) return value ? String(value) : "";
  return date.toDateString() === new Date().toDateString() ? clock.format(date) : `${day.format(date)} ${clock.format(date)}`;
}

/** "2d 4h", "3h 10m", "5m" until a time; "" when unknown, "now" when past. */
function fmtUntil(value) {
  const date = toDate(value);
  if (!date) return "";
  const minutes = Math.floor((date.getTime() - Date.now()) / 60000);
  if (minutes <= 0) return "now";
  const d = Math.floor(minutes / 1440);
  const h = Math.floor(minutes / 60) % 24;
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${minutes % 60}m`;
  return `${minutes}m`;
}

function percent(agent) {
  const value = agent?.remaining_percent;
  return typeof value === "number" ? Math.round(value * 10) / 10 : null;
}

function meter(value, label) {
  // low/high/optimum colour the bar: under 25 % it is the kit's warn, under 10 % deny.
  return el("meter", { class: "usage-meter", min: "0", max: "100", low: "10.01", high: "25", optimum: "100", value: String(value ?? 0), "aria-label": label });
}

function stale(data) {
  const at = toDate(data?.updated_at);
  return !at || Date.now() - at.getTime() > STALE_MS;
}

export function createUsage(slot) {
  let data = null;
  let failure = null;
  const listeners = new Set();

  // ---- the strip ----

  const bar = meter(0, "Weekly Agent limit left");
  const pct = el("span", { class: "usage-pct" });
  const resets = el("span", { class: "usage-resets" });
  const creditsNode = el("span", { class: "usage-credits" });
  const cardsBadge = el("span", { class: "badge badge-accent usage-cards", hidden: true });
  const chatPill = el("span", { class: "usage-chat", hidden: true });
  const chatText = el("span", { class: "usage-chat-when" });
  chatPill.append(el("span", { class: "usage-chat-word", text: "Chat limit" }), chatText);
  const strip = el("button", { class: "usage-strip", type: "button", "aria-haspopup": "dialog", onclick: openPanel },
    el("span", { class: "usage-label", text: "Agent" }), bar, pct, resets, creditsNode, cardsBadge, chatPill);
  slot.append(strip);

  function renderStrip() {
    const agent = data?.agent;
    const left = percent(agent);
    bar.value = left ?? 0;
    setText(pct, left === null ? (data ? "n/a" : "...") : `${left}%`);
    const until = fmtUntil(agent?.resets_at);
    setText(resets, until ? `resets in ${until}` : "");
    const credits = data?.credits;
    setText(creditsNode, credits?.total !== null && credits?.total !== undefined ? `${fmtInt(credits.total)} credits` : "");
    const cards = Array.isArray(data?.reset_cards) ? data.reset_cards.length : 0;
    cardsBadge.hidden = cards === 0;
    setText(cardsBadge, plural(cards, "reset card"));
    const chat = data?.chat ?? {};
    chatPill.hidden = !chat.exhausted;
    setText(chatText, chat.recovers_at ? `reached, back at ${fmtAt(chat.recovers_at)}` : "reached");
    strip.classList.toggle("is-low", agent?.low === true || (left !== null && left < 10));
    const parts = [left === null ? "Agent limit unknown" : `Agent limit ${left}% left`];
    if (agent?.resets_at) parts.push(`resets ${fmtFull(agent.resets_at)}`);
    if (credits?.total !== null && credits?.total !== undefined) parts.push(`${fmtInt(credits.total)} credits`);
    if (cards) parts.push(plural(cards, "reset card"));
    if (chat.exhausted) parts.push(`chat limit reached${chat.recovers_at ? `, back at ${fmtFull(chat.recovers_at)}` : ""}`);
    if (failure) parts.push(`not updated: ${failure}`);
    setTitle(strip, `${parts.join("; ")}. Open the usage details.`);
    strip.setAttribute("aria-label", `Usage: ${parts.join("; ")}`);
  }

  // ---- details: the dialog and the Status tab show the same ----

  function details() {
    const root = el("div", { class: "usage-details" });
    const kv = el("dl", { class: "kv" });
    const cards = el("div", { class: "usage-card-list" });
    const history = el("div");
    const errors = el("ul", { class: "usage-errors", hidden: true });
    const note = el("p", { class: "inline-note", text: "Read from Qwen's usage service as chat.qwen.ai shows it (Settings, Usage)." });
    root.append(kv, el("div", { class: "subhead", text: "Reset cards" }), cards, el("div", { class: "subhead", text: "Latest credit changes" }), history, errors, note);

    function render() {
      if (!data) {
        fill(kv, el("dt", { text: "Usage" }), el("dd", {}, none(failure ?? "not read yet")));
        fill(cards);
        fill(history);
        return;
      }
      const plan = data.plan;
      const agent = data.agent;
      const credits = data.credits;
      const chat = data.chat ?? {};
      const left = percent(agent);
      fill(kv,
        el("dt", { text: "Plan" }), el("dd", {}, plan ? [TIERS[plan.tier] ?? plan.tier, plan.expires ? el("span", { class: "muted", text: `, renews or ends ${fmtFull(plan.expires)}` }) : null] : none("unknown")),
        el("dt", { text: "Agent limit" }), el("dd", { class: "usage-agent" }, agent
          ? [meter(left, "Weekly Agent limit left"), ` ${left === null ? "unknown" : `${left}% left`}`,
            agent.resets_at ? el("span", { class: "muted", text: `, resets in ${fmtUntil(agent.resets_at)} (${fmtFull(agent.resets_at)})` }) : null,
            agent.low ? badge("low", "warn") : null,
            el("div", { class: "inline-note", text: "Weekly, shared by Qwen Code, Agent, Coder and Deep Research." })]
          : none("unknown")),
        el("dt", { text: "Credits" }), el("dd", {}, credits
          ? [credits.total === null || credits.total === undefined ? "unknown" : `${fmtInt(credits.total)} total`,
            el("span", { class: "muted", text: ` (subscription ${fmtInt(credits.subscription ?? 0)}, bonus ${fmtInt(credits.bonus ?? 0)})` }),
            credits.any_left === false ? badge("none left", "bad") : null]
          : none("unknown")),
        el("dt", { text: "Chat limit" }), el("dd", {}, chat.exhausted
          ? badge(`reached${chat.recovers_at ? `, back at ${fmtAt(chat.recovers_at)}` : ""}`, "bad")
          : el("span", { class: "muted", text: "not reached in the chats qwen-proxy sent" })),
        el("dt", { text: "Read at" }), el("dd", {}, data.updated_at ? fmtFull(data.updated_at) : none("never")),
      );

      const list = data.reset_cards;
      if (!Array.isArray(list)) fill(cards, none("unknown"));
      else if (!list.length) fill(cards, none("The account has no reset cards."));
      else fill(cards, el("ul", { class: "usage-cards-ul" }, list.map((card) => el("li", { class: "usage-card" },
        el("span", { class: "mono", text: card.id }),
        el("span", { class: "muted", text: ` ${card.period ?? "?"}${card.expires ? `, expires ${fmtFull(card.expires)}` : ""}` }),
        el("button", { class: "btn btn-small", type: "button", text: "Use reset card", onclick: () => openReset(card) }),
      ))));

      const rows = Array.isArray(credits?.history) ? credits.history : [];
      fill(history, rows.length
        ? el("div", { class: "table-wrap" }, el("table", {},
          el("thead", {}, el("tr", {}, el("th", { text: "When" }), el("th", { text: "What" }), el("th", { class: "num", text: "Credits" }))),
          el("tbody", {}, rows.slice(0, 10).map((row) => el("tr", {},
            el("td", { class: "nowrap", text: row.date ? fmtFull(row.date) : "" }),
            el("td", { text: row.title ?? "" }),
            el("td", { class: "num", text: row.amount === null || row.amount === undefined ? "" : fmtInt(row.amount) }))))))
        : none(credits ? "No entries." : "unknown"));

      const problems = Object.entries(data.errors ?? {});
      errors.hidden = problems.length === 0;
      fill(errors, problems.map(([part, message]) => el("li", { class: "inline-error", text: `${PARTS[part] ?? part}: ${message}` })));
    }

    render();
    listeners.add(render);
    return { node: root, render, stop: () => listeners.delete(render) };
  }

  function changed() {
    renderStrip();
    for (const listener of listeners) listener();
  }

  // ---- loading ----

  async function load({ force = false } = {}) {
    try {
      let next = await get("/usage");
      if (force || stale(next)) next = await post("/usage/refresh", force ? { refresh: true } : {});
      data = next;
      failure = null;
    } catch (error) {
      failure = error.message;
    }
    changed();
  }

  let timer = null;
  function schedule() {
    clearTimeout(timer);
    timer = document.hidden ? null : setTimeout(async () => {
      await load();
      schedule();
    }, POLL_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(timer);
      timer = null;
    } else {
      load().then(schedule);
    }
  });

  // ---- the dialog ----

  function openPanel() {
    openDialog("Usage and limits", (dlg) => {
      const view = details();
      const note = el("span", { class: "inline-note", "aria-live": "polite" });
      const refresh = el("button", { class: "btn", type: "button", text: "Read again" });
      refresh.addEventListener("click", async () => {
        refresh.disabled = true;
        setText(note, "Reading");
        await load({ force: true });
        setText(note, failure ? `Not updated: ${failure}` : "");
        refresh.disabled = false;
      });
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      dlg.dialog.addEventListener("close", view.stop);
      return { body: [view.node], actions: [note, refresh, close], focus: close };
    }, { wide: true });
  }

  function openReset(card) {
    const phrase = `USE ${card.id}`;
    openDialog("Use a reset card", (dlg) => {
      const input = el("input", { class: "input mono", id: "reset-confirm", autocomplete: "off", spellcheck: "false", "aria-describedby": "reset-error" });
      const error = el("div", { class: "inline-error", id: "reset-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: "Use reset card", disabled: true });
      const body = el("div", {},
        el("p", {}, "This spends reset card ", el("strong", { class: "mono", text: card.id }),
          ` (${card.period ?? "?"}${card.expires ? `, expires ${fmtFull(card.expires)}` : ""}). It cannot be undone.`),
        el("p", { class: "callout", text: AGENT_ONLY }),
        el("div", { class: "field" }, el("label", { for: "reset-confirm" }, "Type ", el("strong", { class: "mono", text: phrase }), " to confirm"), input, error));

      const ready = () => input.value.trim() === phrase;
      input.addEventListener("input", () => {
        confirm.disabled = !ready();
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && ready()) run();
      });
      confirm.addEventListener("click", run);

      async function run() {
        confirm.disabled = cancel.disabled = input.disabled = true;
        dlg.setBusy(true);
        dlg.dialog.focus();
        setText(error, "");
        setText(confirm, "Using");
        try {
          const result = await post("/usage/reset", { grantId: card.id, confirm: phrase });
          data = result.usage ?? data;
          failure = null;
          changed();
          const left = percent(data?.agent);
          const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
          fill(body,
            el("p", { text: `Reset card ${card.id} was used.${left === null ? "" : ` The Agent limit now has ${left}% left.`}` }),
            el("p", { class: "muted", text: result.note ?? AGENT_ONLY }));
          cancel.replaceWith(close);
          confirm.remove();
          close.focus();
        } catch (failed) {
          setText(error, failed.fields?.confirm ?? failed.message);
          setText(confirm, "Use reset card");
          cancel.disabled = input.disabled = false;
          confirm.disabled = !ready();
          input.focus();
          load();
        } finally {
          dlg.setBusy(false);
        }
      }
      return { body, actions: [cancel, confirm], focus: input };
    });
  }

  // ---- the Status tab's section ----

  const section = el("div", { class: "section" });
  const sectionView = details();
  const sectionNote = el("span", { class: "inline-note", "aria-live": "polite" });
  const sectionRefresh = el("button", { class: "btn btn-small", type: "button", text: "Read again" });
  sectionRefresh.addEventListener("click", async () => {
    sectionRefresh.disabled = true;
    setText(sectionNote, "Reading");
    await load({ force: true });
    setText(sectionNote, failure ? `Not updated: ${failure}` : "");
    sectionRefresh.disabled = false;
  });
  section.append(el("div", { class: "panel-head" }, el("h3", { text: "Usage and limits" }), el("span", { class: "spacer" }), sectionNote, sectionRefresh), sectionView.node);

  renderStrip();
  if (!document.hidden) load().then(schedule);

  return { section };
}
