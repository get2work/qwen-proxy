// Overview: client connections, local assistance, limits, activity and health.
// app.js owns the polling and feeds update() and activity().

import { post } from "./api.js";
import { el, setText, setTitle, setBadge, stateBox, fmtSpan, fmtTokens, fmtInt, fmtFull, fmtTime, fmtDuration, plural } from "./dom.js";
import { sparkline } from "./charts.js";
import { watchWebCooldown, WEB_CHECK } from "./limits.js";
import { createLiveCheck } from "./live_check.js";
import { createConnections } from "./connections.js";
import { createAssistance } from "./assistance.js";
import { icon } from "./icons.js";

// Keyed by the server's check states: nothing inherited.
const STATE_TEXT = { __proto__: null, ok: "OK", warn: "Warning", bad: "Problem", unknown: "Unknown" };

const TILES = [
  ["login", "Login"],
  ["transport", "Transport"],
  ["uptime", "Uptime"],
  ["queue", "Queue"],
  ["reuse", "Chat reuse"],
  ["switches", "Backup-model switches"],
  ["refusals", "Refusals"],
  ["context", "Largest model context"],
  ["project", "Last project"],
  ["captcha", "Captcha"],
  ["solver", "Captcha auto-solve"],
  ["timing", "Typical chat turn"],
];

function findCheck(doctor, word) {
  return doctor.find((check) => check.id === word)
    ?? doctor.find((check) => `${check.id} ${check.label}`.toLowerCase().includes(word))
    ?? null;
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

export function createStatus(panel, { refresh, onChecks, openSettings, hero = null, usageSection = null, sections = [], restart = null, replacing }) {
  const updated = el("span", { class: "muted small num", "aria-live": "off" });
  const refreshButton = el("button", { class: "btn btn-sm", type: "button", onclick: () => refresh() }, icon("refresh", { size: 15 }), "Refresh");
  const state = stateBox();
  const warning = el("div", { class: "callout", role: "note", hidden: true });
  const tunnelSays = el("span");
  const tunnel = el("div", { class: "callout", role: "note", hidden: true }, tunnelSays, " ", el("a", { href: "#settings/phone", text: "WireGuard in Settings" }));

  const tiles = {};
  const tileList = el("dl", { class: "tiles" });
  for (const [key, label] of TILES) {
    const value = el("span", { class: "tile-value" });
    const sub = el("span", { class: "tile-sub trunc" });
    tiles[key] = { value, sub };
    tileList.append(el("div", { class: "tile" }, el("dt", { text: label }), el("dd", {}, el("div", { class: "trunc" }, value), sub)));
  }

  // Recent activity: the last chat requests' total time as a sparkline, with the medians beside it.
  const spark = sparkline({ width: 320, height: 56 });
  const actFigures = {};
  const figure = (key, label) => {
    actFigures[key] = el("div", { class: "act-value num" });
    return el("div", { class: "act-figure" }, el("div", { class: "act-label", text: label }), actFigures[key]);
  };
  const actNote = el("div", { class: "act-note", text: "Reading recent requests" });
  const actFiguresRow = el("div", { class: "act-figures", hidden: true },
    figure("total", "Median total"), figure("first", "Median first byte"), figure("errors", "Errors"));
  const chart = el("div", { class: "act-chart", hidden: true }, spark.node);
  const activityCard = el("section", { class: "card activity", "aria-labelledby": "act-title" },
    el("div", { class: "card-head" }, el("h3", { id: "act-title", text: "Recent chat requests" }), el("span", { class: "spacer" }),
      el("a", { class: "btn-link", href: "#requests", text: "All requests" })),
    el("div", { class: "act-body" }, actFiguresRow, chart, actNote));

  const live = createLiveCheck(replacing);
  const checks = el("ul", { class: "checks", "aria-label": "Checks" });
  const checkNodes = new Map();
  const noChecks = el("li", { class: "check-item muted", text: "No checks reported yet" });
  const recheckNote = el("span", { class: "inline-note", "aria-live": "polite" });
  const recheckButton = el("button", {
    class: "btn btn-small",
    type: "button",
    text: "Re-read the account",
    title: "Reads the Qwen account settings again (at most every 30 s)",
    onclick: recheck,
  });

  const connections = createConnections();
  const assistance = createAssistance(openSettings);
  const access = el("div", { class: "card proxy-access", hidden: true }, connections.node, assistance.node);
  const server = el("span", { class: "muted small num" });

  const content = el("div", { class: "overview", hidden: true },
    el("div", { class: "overview-top" }, activityCard,
      el("section", { class: "card checks-card", "aria-labelledby": "checks-title" },
        el("div", { class: "card-head" }, el("h3", { id: "checks-title", text: "Checks" }), el("span", { class: "spacer" }), recheckNote, recheckButton),
        checks, live.entry)),
    live.panel,
    el("section", { class: "section", "aria-labelledby": "health-title" },
      el("div", { class: "section-head" }, el("h3", { id: "health-title", text: "Health" }), server, restart), tileList),
    sections,
    usageSection,
  );

  panel.append(
    el("div", { class: "panel-head" },
      el("h2", { text: "Overview" }), el("span", { class: "spacer" }), updated,
      el("a", { class: "btn-link verify-link", href: "#verify", text: "Verification" }), refreshButton),
    state.node,
    warning,
    tunnel,
    access,
    hero,
    content,
  );
  state.loading("Reading the proxy status");

  let hasData = false;
  let stopCooldown = null;

  function tile(key, value, sub, tone = null, subTitle = null) {
    const { value: valueNode, sub: subNode } = tiles[key];
    setText(valueNode, value);
    const className = `tile-value${tone ? ` is-${tone}` : ""}`;
    if (valueNode.className !== className) valueNode.className = className;
    setTitle(valueNode.parentElement, value);
    setText(subNode, sub ?? "");
    setTitle(subNode, subTitle ?? sub);
  }

  function renderChecks(doctor) {
    const seen = new Set();
    for (const check of doctor) {
      try {
        renderCheck(check, seen);
      } catch (error) {
        // One check the page cannot show must not keep the others (and the tiles) from updating.
        console.error("overview: could not show a check", error);
      }
    }
    for (const [id, node] of checkNodes) {
      if (!seen.has(id)) {
        node.li.remove();
        checkNodes.delete(id);
      }
    }
    if (doctor.length) noChecks.remove();
    else checks.append(noChecks);
    onChecks?.(doctor.filter((check) => check?.state === "bad" || check?.state === "warn").length);
  }

  function renderCheck(check, seen) {
    const id = String(check.id ?? check.label);
    seen.add(id);
    let node = checkNodes.get(id);
    if (!node) {
      node = {
        li: el("li", { class: "check-item" }),
        badge: el("span", { class: "badge" }),
        label: el("span", { class: "check-label" }),
        detail: el("span", { class: "check-detail" }),
        fix: el("div", { class: "check-fix" }),
      };
      node.li.append(node.badge, el("div", {}, node.label, " ", node.detail), node.fix);
      checkNodes.set(id, node);
    }
    const kind = STATE_TEXT[check.state] ? check.state : "unknown";
    setBadge(node.badge, STATE_TEXT[kind], kind);
    setText(node.label, check.label ?? id);
    setText(node.detail, check.detail ?? "");
    const showFix = kind !== "ok" && Boolean(check.fix);
    node.fix.hidden = !showFix;
    // The server names the pip command here, and does not know whether it runs under the app, which does it without a terminal.
    setText(node.fix, !showFix ? "" : id === "update" ? "Fix: see Update below to check and install with the Qwen Proxy app, or for steps without it." : `Fix: ${check.fix}`);
    checks.append(node.li);
  }

  async function recheck() {
    recheckButton.disabled = true;
    setText(recheckNote, "Reading the account");
    try {
      const answer = await post("/account/recheck");
      const doctor = Array.isArray(answer) ? answer : answer.doctor ?? [];
      renderChecks(doctor);
      setText(recheckNote, `Checked at ${fmtTime(new Date())}`);
    } catch (error) {
      setText(recheckNote, error.message);
    } finally {
      recheckButton.disabled = false;
    }
  }

  function update(data) {
    const health = data.health ?? {};
    const doctor = Array.isArray(data.doctor) ? data.doctor.filter((check) => check && typeof check === "object") : [];
    const info = data.server ?? {};
    // Each part on its own: one the page cannot show leaves the others updating.
    try {
      showTiles(health, doctor, info);
    } catch (error) {
      console.error("overview: could not show the tiles", error);
    }
    renderChecks(doctor);
    setText(tunnelSays, info.wireguard?.message);
    tunnel.hidden = !info.wireguard?.message;

    connections.update(info.base_url, health.mcp_url);
    assistance.update(health.mlx, health.tool_calls);
    setText(server, [info.version ? `Server v${info.version}` : null, info.started_at ? `Started ${fmtFull(info.started_at)}` : null].filter(Boolean).join(" · "));

    setText(updated, `Updated ${fmtTime(new Date())}`);
    if (!hasData) {
      hasData = true;
      state.hide();
      access.hidden = false;
      content.hidden = false;
    }
  }

  function showTiles(health, doctor, info) {
    const transport = info.transport ?? "unknown";

    const login = findCheck(doctor, "login");
    const loginState = login?.state ?? "unknown";
    const loginText = { __proto__: null, ok: "Logged in", bad: "Not logged in", warn: "Check the login" }[loginState] ?? "Unknown";
    tile("login", loginText, login?.detail ?? "no login check reported", { __proto__: null, ok: "ok", bad: "bad", warn: "warn" }[loginState]);

    const how = findCheck(doctor, "transport");
    tile("transport", transport === "http" ? "HTTP (browser-less)" : transport === "browser" ? "Browser" : transport,
      how?.detail ?? "", how?.state === "warn" || how?.state === "bad" ? how.state : null);
    tile("uptime", fmtSpan(info.uptime_s), info.started_at ? `since ${fmtFull(info.started_at)}` : "");

    const queue = health.concurrency ?? {};
    tile("queue", `${fmtInt(queue.active ?? 0)} active, ${fmtInt(queue.queued ?? 0)} queued`,
      `limit ${fmtInt(queue.limit ?? 0)}, peak ${fmtInt(queue.peak ?? 0)}`, queue.queued > 0 ? "warn" : null);

    const reuse = health.chat_reuse ?? {};
    if (reuse.enabled === false) tile("reuse", "Off", "every request opens a new chat");
    else tile("reuse", `${fmtInt(reuse.reused ?? 0)} reused, ${fmtInt(reuse.new ?? 0)} new`,
      [`${fmtInt(reuse.cached_chats ?? 0)} cached`, reuse.last_reason ? `last: ${reuse.last_reason}` : null].filter(Boolean).join(", "));

    const fallback = health.fallback ?? {};
    const switches = Object.values(fallback.by_reason ?? {}).reduce((sum, n) => sum + (Number(n) || 0), 0);
    const last = fallback.last;
    const retries = fallback.retries ? `${fmtInt(fallback.retries)} same-model retries` : null;
    tile("switches", fmtInt(switches),
      [last ? `last: ${last.from} to ${last.to} (${last.reason})` : "none yet", retries].filter(Boolean).join(", "));

    const refusals = health.refusals ?? {};
    const paused = refusals.undo_in_chat === false
      ? `edit branches paused${refusals.undo_back_in ? `, back in ${fmtSpan(refusals.undo_back_in)}` : ""}`
      : null;
    tile("refusals", fmtInt(refusals.seen ?? 0),
      [`${fmtInt(refusals.recovered ?? 0)} recovered`, `${fmtInt(refusals.retried ?? 0)} retried`, paused].filter(Boolean).join(", "),
      paused ? "warn" : null);

    const largest = health.models?.largest;
    if (largest && largest.id) tile("context", `${fmtTokens(largest.context)} tokens`, largest.id);
    else tile("context", "Unknown", "the live model list was not read yet");

    const project = health.project ?? {};
    const lastProject = project.last;
    tile("project", lastProject ? lastProject.name ?? lastProject.id ?? "unnamed" : "None yet",
      [lastProject?.source ? `from ${lastProject.source}` : null, project.name ? `default ${project.name}` : "no default"].filter(Boolean).join(", "),
      null);

    const captcha = health.captcha ?? {};
    const solver = captcha.solver ?? {};
    showCaptcha(captcha);
    if (!solver.enabled && !solver.attempts) tile("solver", "Off", "QWEN_PROXY_CAPTCHA_SOLVE is off; every captcha waits for you");
    else tile("solver", `${fmtInt(solver.solved ?? 0)} solved, ${fmtInt(solver.failed ?? 0)} failed`,
      [`${fmtInt(solver.attempts ?? 0)} drags`, `${fmtInt(solver.handed_to_human ?? 0)} left to you`,
        solver.last ? `last: ${solver.last}` : null, solver.enabled ? null : "now off"].filter(Boolean).join(", "),
      solver.failed ? "warn" : null);

    // /health.timing: medians over the latest 50 chat requests with a timing; null fields before the first.
    const timing = health.timing ?? {};
    if (timing.requests && typeof timing.total === "number") {
      tile("timing", fmtDuration(timing.total),
        [`first byte ${fmtDuration(timing.first_byte)}`, typeof timing.waiting === "number" ? `model silent ${fmtDuration(timing.waiting)}` : null,
          `median of ${fmtInt(timing.requests)}`].filter(Boolean).join(", "));
    } else {
      tile("timing", "None yet", "medians appear after the first chat request");
    }

    warning.hidden = !project.warning;
    setText(warning, project.warning ?? "");
  }

  function showCaptcha(captcha) {
    const tabs = captcha.tab;
    const history = [`${fmtInt(captcha.count ?? 0)} so far`, tabs ? `${fmtInt(tabs.hidden)} with the tab hidden, ${fmtInt(tabs.visible)} visible` : null,
      captcha.last_outcome ? `last: ${captcha.last_outcome}` : null].filter(Boolean).join(", ");
    stopCooldown?.();
    stopCooldown = null;
    if (captcha.blocked) {
      stopCooldown = watchWebCooldown(captcha.blocked.remaining, (left) => {
        if (left === "now") tile("captcha", "Web cooldown elapsed", WEB_CHECK, "warn", `${WEB_CHECK} ${history}`);
        else tile("captcha", "Web cooldown", `${left ? `Retry in ${left}` : "Web sends paused"} · ${history}`, "bad");
      });
    } else {
      tile("captcha", captcha.pending ? (captcha.solver?.solving ? "Solving the slider" : "Waiting for you") : "None pending",
        history, captcha.pending ? "warn" : null);
    }
  }

  /** The newest requests from /ui/api/requests (newest first); only finished chat turns with a timing count. */
  function activity(list) {
    if (!list) {
      setText(actNote, "Could not update recent requests.");
      return;
    }
    const turns = list.filter((req) => req.timing && req.status).reverse();
    const totals = turns.map((req) => Number(req.timing.total_ms) || 0);
    const errors = list.filter((req) => req.endpoint === "/v1/chat/completions" && (req.error || req.status >= 400)).length;
    const chats = list.filter((req) => req.endpoint === "/v1/chat/completions" && req.status).length;
    actFiguresRow.hidden = !turns.length && !chats;
    chart.hidden = turns.length < 2;
    setText(actFigures.total, turns.length ? fmtDuration(median(totals)) : "n/a");
    setText(actFigures.first, turns.length ? fmtDuration(median(turns.map((req) => Number(req.timing.first_byte_ms) || 0))) : "n/a");
    setText(actFigures.errors, chats ? `${fmtInt(errors)} of ${fmtInt(chats)}` : "n/a");
    actFigures.errors.classList.toggle("is-bad", errors > 0);
    spark.update(totals, turns.length ? `Total time of the last ${plural(turns.length, "chat request")}, oldest on the left; the longest ${fmtDuration(Math.max(...totals))}` : "");
    setText(actNote, turns.length > 1 ? `Last ${plural(turns.length, "turn")} · Oldest first · Peak ${fmtDuration(Math.max(...totals))}`
      : turns.length || chats ? "The chart appears after two timed requests." : "No completed chats yet. Send a message to see timing here.");
  }

  function fail(error) {
    if (hasData) setText(updated, `Not updated: ${error.message}`);
    else state.error(error.message, () => {
      state.loading("Reading the proxy status");
      refresh();
    });
  }

  return { update, fail, activity, showCaptcha, show: live.show, hide: live.hide, checking: live.busy, hasReport: live.hasReport,
    serverChanged: live.serverChanged };
}
