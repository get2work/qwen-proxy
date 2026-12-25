// Qwen usage: the strip in the top bar (every tab), the Usage dialog, the Status tab's section, and reset cards.
// GET /usage is what the server read last; POST /usage/refresh reads Qwen when that is over 3 min old.

import { get, post } from "./api.js";
import { el, fill, setText, setTitle, badge, none, fmtInt, fmtFull, plural, copyButton, dashboardVisible, watchDashboard } from "./dom.js";
import { openDialog } from "./dialog.js";
import { ring } from "./charts.js";
import { icon } from "./icons.js";
import { createEstimate } from "./estimate.js";
import { openHistory } from "./history.js";
import { modelLimits, limitName, limitSummary, backText, anyDue, everySecond, liveText } from "./limits.js";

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

/** ok above 25 %, warn from 25 %, bad under 10 % or when Qwen says low: the meters' own thresholds. */
function tone(agent, left) {
  if (left === null) return null;
  if (left < 10) return "bad";
  if (agent?.low === true || left < 25) return "warn";
  return "ok";
}

function stale(data) {
  const at = toDate(data?.updated_at);
  return !at || Date.now() - at.getTime() > STALE_MS;
}

/** One model limit as a list item: the name, the countdown and the exact time, and Qwen's own message. */
function limitItem(entry) {
  return el("li", { class: "limit-item" },
    el("div", { class: "limit-head" },
      el("strong", { text: limitName(entry) }), el("span", { class: "mono muted small", text: entry.model }),
      el("span", { class: "badge badge-warn" }, liveText((now) => backText(entry, now))),
      entry.recovers_at ? el("span", { class: "muted small num", text: fmtFull(entry.recovers_at) }) : null),
    entry.message ? el("div", { class: "limit-message", text: entry.message }) : null);
}

export function createUsage(slot) {
  let data = null;
  let failure = null;
  let limits = [];
  let dueAsked = false;
  const listeners = new Set();

  // ---- the strip ----

  const bar = meter(0, "Weekly Agent limit left");
  const pct = el("span", { class: "usage-pct num" });
  const resets = el("span", { class: "usage-resets num" });
  const leftWord = el("span", { class: "usage-left", text: "left", hidden: true });
  // Everything here is about the default account: said once there are others.
  let several = false;
  const accountNode = el("span", { class: "usage-label usage-account", text: "default", hidden: true });
  const planNode = el("span", { class: "usage-plan" });
  const creditsNode = el("span", { class: "usage-credits num" });
  const cardsBadge = el("span", { class: "badge badge-outline usage-cards usage-wide", hidden: true });
  const chatPill = el("span", { class: "usage-chat" });
  const chatText = el("span", { class: "usage-chat-when num" });
  chatPill.append(el("span", { class: "usage-dot", "aria-hidden": "true" }), el("span", { class: "usage-chat-word", text: "Chat" }), chatText);
  // Beside the chat limit, not over it: one model being out says nothing about the others.
  const modelSep = el("span", { class: "usage-sep", "aria-hidden": "true", hidden: true });
  const modelWhat = el("span", { class: "usage-model-what" });
  const modelWhen = el("span", { class: "usage-model-when" });
  const modelPill = el("span", { class: "usage-model", hidden: true },
    el("span", { class: "usage-dot", "aria-hidden": "true" }), modelWhat, modelWhen);
  const strip = el("button", { class: "usage-strip", type: "button", "aria-haspopup": "dialog", onclick: openPanel },
    accountNode,
    el("span", { class: "usage-agent-block" },
      el("span", { class: "usage-label", text: "Agent limit" }), el("span", { class: "usage-agent-line" }, pct, leftWord, bar), resets),
    el("span", { class: "usage-sep", "aria-hidden": "true" }),
    chatPill,
    modelSep, modelPill,
    el("span", { class: "usage-sep usage-wide", "aria-hidden": "true" }),
    el("span", { class: "usage-wide usage-planline" }, planNode, creditsNode), cardsBadge);
  slot.append(strip);

  // With a model limit the strip may not fit the top bar: drop its time first, then the Agent limit's reset time.
  function fit() {
    strip.classList.remove("is-tight", "is-tighter");
    if (!limits.length || strip.scrollWidth <= strip.clientWidth) return;
    strip.classList.add("is-tight");
    if (strip.scrollWidth > strip.clientWidth) strip.classList.add("is-tighter");
  }
  // The slot's width comes from the top bar, not from the strip, so fit() cannot set this off again.
  if (typeof ResizeObserver === "function") new ResizeObserver(() => fit()).observe(slot);

  function renderStrip() {
    const agent = data?.agent;
    const left = percent(agent);
    bar.value = left ?? 0;
    setText(pct, left === null ? (data ? "n/a" : "...") : `${left}%`);
    accountNode.hidden = !several;
    leftWord.hidden = !several || left === null;
    strip.classList.toggle("says-left", !leftWord.hidden);
    const until = fmtUntil(agent?.resets_at);
    setText(resets, until ? `resets in ${until}` : "");
    const credits = data?.credits;
    setText(planNode, data?.plan ? TIERS[data.plan.tier] ?? data.plan.tier : "");
    setText(creditsNode, credits?.total !== null && credits?.total !== undefined ? `${fmtInt(credits.total)} credits` : "");
    const cards = Array.isArray(data?.reset_cards) ? data.reset_cards.length : 0;
    cardsBadge.hidden = cards === 0;
    setText(cardsBadge, plural(cards, "reset card"));
    const chat = data?.chat ?? {};
    chatPill.classList.toggle("is-bad", Boolean(chat.exhausted));
    setText(chatText, chat.exhausted ? (chat.recovers_at ? `limit reached, back at ${fmtAt(chat.recovers_at)}` : "limit reached") : data ? "available" : "...");
    strip.classList.toggle("is-low", agent?.low === true || (left !== null && left < 10));
    strip.dataset.tone = tone(agent, left) ?? "none";
    const summary = limitSummary(limits);
    modelPill.hidden = modelSep.hidden = !summary;
    strip.classList.toggle("has-model-limit", Boolean(summary));
    setText(modelWhat, summary?.[0] ?? "");
    fill(modelWhen, summary ? liveText((now) => ` ${limitSummary(limits, now)?.[1] ?? ""}`, "num") : null);
    fit();
    renderHero();
    const parts = [left === null ? "Agent limit unknown" : `Agent limit ${left}% left`];
    if (agent?.resets_at) parts.push(`resets ${fmtFull(agent.resets_at)}`);
    if (credits?.total !== null && credits?.total !== undefined) parts.push(`${fmtInt(credits.total)} credits`);
    if (cards) parts.push(plural(cards, "reset card"));
    if (chat.exhausted) parts.push(`chat limit reached${chat.recovers_at ? `, back at ${fmtFull(chat.recovers_at)}` : ""}`);
    const uploads = data?.uploads ?? {};
    if (uploads.exhausted) parts.push(`file-upload limit reached${uploads.recovers_at ? `, back at about ${fmtFull(uploads.recovers_at)}` : ""}`);
    for (const entry of limits) {
      parts.push(`${limitName(entry)} limit reached, ${entry.recovers_at ? `back at ${fmtFull(entry.recovers_at)}` : "reset time unknown"}`);
    }
    if (limits.length) parts.push("other models still work");
    if (failure) parts.push(`not updated: ${failure}`);
    setTitle(strip, `${several ? "Default account: " : ""}${parts.join("; ")}. Open the usage details.`);
    strip.setAttribute("aria-label", `Usage${several ? " of the default account" : ""}: ${parts.join("; ")}`);
  }

  // ---- details: the dialog and the Status tab show the same ----

  function details({ summary = true } = {}) {
    const root = el("div", { class: "usage-details" });
    const kv = el("dl", { class: "kv", hidden: !summary });
    const cards = el("div", { class: "usage-card-list" });
    const history = el("div");
    const errors = el("ul", { class: "usage-errors", hidden: true });
    const note = el("p", { class: "inline-note", text: "Read from Qwen's usage service as chat.qwen.ai shows it (Settings, Usage)." });
    root.append(kv,
      el("div", { class: "usage-columns" },
        el("div", {}, el("div", { class: "subhead", text: "Reset cards" }), cards),
        el("div", {}, el("div", { class: "subhead", text: "Latest credit changes" }), history)),
      errors, note);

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
      const uploads = data.uploads ?? {};
      const left = percent(agent);
      fill(kv,
        several ? [el("dt", { text: "Account" }), el("dd", {}, "default", el("span", { class: "muted", text: "; the limits of the others are on the Accounts page" }))] : null,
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
        el("dt", { text: "Upload limit" }), el("dd", {}, uploads.exhausted
          ? [badge(`reached${uploads.recovers_at ? `, back at about ${fmtAt(uploads.recovers_at)}` : ""}`, "bad"),
            el("div", { class: "inline-note", text: "Text goes into the prompt meanwhile; images, PDFs and Office files of a new message are refused." })]
          : el("span", { class: "muted", text: "not reached in the files qwen-proxy sent" })),
        el("dt", { text: "Model limits" }), el("dd", {}, limits.length
          ? [el("ul", { class: "limit-list" }, limits.map(limitItem)),
            el("div", { class: "inline-note", text: "Only these models are refused until then; the other models and the chat limit are not affected." })]
          : el("span", { class: "muted", text: "none reached in the chats qwen-proxy sent" })),
        el("dt", { text: "Read at" }), el("dd", {}, data.updated_at ? fmtFull(data.updated_at) : none("never")),
      );

      const list = data.reset_cards;
      if (!Array.isArray(list)) fill(cards, none("unknown"));
      else if (!list.length) fill(cards, none("The account has no reset cards."));
      else fill(cards, el("ul", { class: "usage-cards-ul" }, list.map((card) => el("li", { class: "usage-card" },
        el("span", { class: "usage-card-period num", text: card.period ?? "?" }),
        el("span", { class: "usage-card-text" }, el("span", { class: "mono", text: card.id }), copyButton(card.id, `Copy ${card.id}`),
          el("span", { class: "muted small", text: card.expires ? `expires ${fmtFull(card.expires)}` : "no expiry given" })),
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

  // A model whose reset time has passed: read once more, so its mark goes when the server no longer lists it.
  everySecond(() => {
    // the countdown's width changes as it ticks
    if (limits.length && !strip.classList.contains("is-tight") && strip.scrollWidth > strip.clientWidth) fit();
    if (!dashboardVisible() || dueAsked || !anyDue(limits)) return;
    dueAsked = true;
    load();
  });

  // ---- loading ----

  async function load({ force = false } = {}) {
    if (!dashboardVisible()) return;
    try {
      let next = await get("/usage");
      // The user may have switched away while we were reading the cache.
      if (!dashboardVisible()) return;
      if (force || stale(next)) {
        next = await post("/usage/refresh", force ? { refresh: true } : {}, { shouldSend: dashboardVisible });
        if (next === undefined) return;
      }
      data = next;
      limits = modelLimits(data);
      dueAsked = false;
      failure = null;
    } catch (error) {
      failure = error.message;
    }
    changed();
  }

  let timer = null;
  function schedule() {
    clearTimeout(timer);
    timer = !dashboardVisible() ? null : setTimeout(async () => {
      await load();
      schedule();
    }, POLL_MS);
  }

  watchDashboard((visible) => {
    if (!visible) {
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
      const estimate = createEstimate();
      view.node.insertBefore(estimate.node, view.node.querySelector(".usage-columns"));
      estimate.load();
      const note = el("span", { class: "inline-note", "aria-live": "polite" });
      const refresh = el("button", { class: "btn", type: "button", text: "Read again" });
      refresh.addEventListener("click", async () => {
        refresh.disabled = true;
        setText(note, "Reading");
        await Promise.all([load({ force: true }), estimate.load()]);
        setText(note, failure ? `Not updated: ${failure}` : "");
        refresh.disabled = false;
      });
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      const history = el("button", { class: "btn", type: "button", text: "History", "aria-haspopup": "dialog", onclick: () => { dlg.close(); openHistory(); } });
      dlg.dialog.addEventListener("close", view.stop);
      return { body: [view.node], actions: [note, history, refresh, close], focus: close };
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

  // ---- the Status tab: the hero (the limits at a glance) and the section (cards, credits) ----

  const gauge = ring({ size: 132, stroke: 11 });
  const heroPct = el("span", { class: "hero-pct num" });
  const heroUnit = el("span", { class: "hero-unit", text: "left" });
  const heroResets = el("div", { class: "hero-resets num" });
  const heroLow = el("span", { class: "badge badge-warn", text: "low", hidden: true });
  const stat = (label) => {
    const value = el("div", { class: "hero-stat-value num" });
    const sub = el("div", { class: "hero-stat-sub" });
    return { value, sub, node: el("div", { class: "hero-stat" }, el("div", { class: "hero-stat-label", text: label }), value, sub) };
  };
  const heroChat = stat("Chat limit");
  const heroPlan = stat("Plan");
  const heroCredits = stat("Credits");
  const heroCards = stat("Reset cards");
  const heroRead = el("span", { class: "inline-note num", "aria-live": "polite" });
  const heroRefresh = el("button", { class: "btn btn-sm", type: "button" }, icon("refresh", { size: 15 }), "Read again");
  heroRefresh.addEventListener("click", async () => {
    heroRefresh.disabled = true;
    setText(heroRead, "Reading");
    await load({ force: true });
    heroRefresh.disabled = false;
    renderHero();
  });
  // Per-model limits: a row across the hero, only while Qwen refuses some model.
  const heroModelList = el("ul", { class: "limit-list" });
  let heroShown = "[]";
  const heroModels = el("div", { class: "hero-models", role: "group", "aria-labelledby": "hero-models-title", hidden: true },
    el("div", { class: "hero-models-head" }, icon("alert", { size: 16 }),
      el("h3", { id: "hero-models-title", class: "hero-models-title", text: "Model limits" }),
      el("span", { class: "hero-models-note", text: "Qwen refuses these models until their reset; the others and the chat limit still work." })),
    heroModelList);
  const heroTitle = el("h2", { id: "hero-title", class: "hero-title" });
  const hero = el("section", { class: "hero card", "aria-labelledby": "hero-title" },
    el("div", { class: "hero-gauge" }, gauge.node,
      el("div", { class: "hero-gauge-text" }, heroPct, heroUnit)),
    el("div", { class: "hero-main" },
      el("div", { class: "hero-head" }, heroTitle, heroLow),
      heroResets,
      el("p", { class: "hero-note", text: "Shared by Qwen Code, Agent, Coder and Deep Research. Ordinary chat has its own limit." }),
      el("div", { class: "hero-actions" }, heroRefresh,
        el("button", { class: "btn btn-sm", type: "button", text: "Details", "aria-haspopup": "dialog", onclick: openPanel }),
        el("button", { class: "btn btn-sm", type: "button", text: "History", "aria-haspopup": "dialog", onclick: openHistory }),
        heroRead)),
    el("div", { class: "hero-stats" }, heroChat.node, heroPlan.node, heroCredits.node, heroCards.node),
    heroModels);

  function renderHero() {
    const agent = data?.agent;
    const left = percent(agent);
    setText(heroTitle, several ? "Weekly Agent limit, default account" : "Weekly Agent limit");
    gauge.update(left ?? NaN, tone(agent, left));
    gauge.node.parentElement.className = `hero-gauge${tone(agent, left) ? ` is-${tone(agent, left)}` : ""}`;
    setText(heroPct, left === null ? (data ? "n/a" : "...") : `${left}%`);
    heroUnit.hidden = left === null;
    heroLow.hidden = !agent?.low;
    const until = fmtUntil(agent?.resets_at);
    setText(heroResets, agent?.resets_at ? `Resets in ${until} · ${fmtFull(agent.resets_at)}` : data ? "Reset time unknown" : "");
    const chat = data?.chat ?? {};
    setText(heroChat.value, !data ? "..." : chat.exhausted ? "Reached" : "Available");
    heroChat.value.className = `hero-stat-value num${chat.exhausted ? " is-bad" : data ? " is-ok" : ""}`;
    setText(heroChat.sub, chat.exhausted ? (chat.recovers_at ? `back at ${fmtAt(chat.recovers_at)}` : "back time unknown") : "not reached in the chats sent");
    const plan = data?.plan;
    setText(heroPlan.value, plan ? TIERS[plan.tier] ?? plan.tier : data ? "unknown" : "...");
    setText(heroPlan.sub, plan?.expires ? `renews or ends ${fmtAt(plan.expires)}` : "");
    const credits = data?.credits;
    setText(heroCredits.value, credits?.total !== null && credits?.total !== undefined ? fmtInt(credits.total) : data ? "unknown" : "...");
    setText(heroCredits.sub, credits ? `${fmtInt(credits.subscription ?? 0)} plan, ${fmtInt(credits.bonus ?? 0)} bonus` : "");
    const list = Array.isArray(data?.reset_cards) ? data.reset_cards : null;
    setText(heroCards.value, list ? fmtInt(list.length) : data ? "unknown" : "...");
    setText(heroCards.sub, list?.length ? "restore the Agent limit only" : "");
    heroModels.hidden = !limits.length;
    const shown = JSON.stringify(limits);
    if (heroShown !== shown) {
      heroShown = shown;
      fill(heroModelList, limits.map(limitItem));
    }
    if (!heroRefresh.disabled) setText(heroRead, failure ? `Not updated: ${failure}` : data?.updated_at ? `Read ${fmtAt(data.updated_at)}` : "");
  }

  const section = el("div", { class: "section card" });
  const sectionView = details({ summary: false });
  section.append(el("div", { class: "section-head" }, el("h3", { text: "Reset cards and credits" })), sectionView.node);

  renderStrip();

  return {
    section, hero, open: openPanel, reload: () => load({ force: true }), refresh: () => load(),
    /** The models Qwen refuses now (limits.js modelLimits). */
    limits: () => limits,
    /** Whether there are accounts besides the default one, which everything here is about. */
    setSeveral(value) {
      if (several === value) return;
      several = value;
      changed();
    },
    /** listener() after every read; returns a function that stops it. */
    onChange(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
