// Status tab: the health summary and the doctor checks. app.js owns the polling and feeds update().

import { post } from "./api.js";
import { el, setText, setTitle, setBadge, stateBox, fmtSpan, fmtTokens, fmtInt, fmtFull, fmtTime } from "./dom.js";

const STATE_TEXT = { ok: "OK", warn: "Warning", bad: "Problem", unknown: "Unknown" };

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
];

function findCheck(doctor, word) {
  return doctor.find((check) => check.id === word)
    ?? doctor.find((check) => `${check.id} ${check.label}`.toLowerCase().includes(word))
    ?? null;
}

export function createStatus(panel, { refresh, onChecks, sections = [] }) {
  const updated = el("span", { class: "muted small", "aria-live": "off" });
  const refreshButton = el("button", { class: "btn", type: "button", text: "Refresh", onclick: () => refresh() });
  const state = stateBox();
  const warning = el("div", { class: "callout", role: "note", hidden: true });

  const tiles = {};
  const tileList = el("dl", { class: "tiles" });
  for (const [key, label] of TILES) {
    const value = el("span", { class: "tile-value" });
    const sub = el("span", { class: "tile-sub trunc" });
    tiles[key] = { value, sub };
    tileList.append(el("div", { class: "tile" }, el("dt", { text: label }), el("dd", {}, el("div", { class: "trunc" }, value), sub)));
  }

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

  const serverList = el("dl", { class: "kv" });
  const server = {};
  for (const [key, label] of [["version", "Version"], ["base_url", "Base URL for agents"], ["started", "Started"]]) {
    server[key] = el("dd", { class: key === "base_url" ? "mono" : "" });
    serverList.append(el("dt", { text: label }), server[key]);
  }

  const content = el("div", { hidden: true },
    warning,
    el("div", { class: "section" }, el("h3", { text: "Overview" }), tileList),
    sections,
    el("div", { class: "section" },
      el("div", { class: "panel-head" }, el("h3", { text: "Checks" }), el("span", { class: "spacer" }), recheckNote, recheckButton),
      checks),
    el("div", { class: "section" }, el("h3", { text: "Server" }), serverList),
  );

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Status" }), el("span", { class: "spacer" }), updated, refreshButton),
    state.node,
    content,
  );
  state.loading("Reading the proxy status");

  let hasData = false;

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
      setText(node.fix, showFix ? `Fix: ${check.fix}` : "");
      checks.append(node.li);
    }
    for (const [id, node] of checkNodes) {
      if (!seen.has(id)) {
        node.li.remove();
        checkNodes.delete(id);
      }
    }
    if (doctor.length) noChecks.remove();
    else checks.append(noChecks);
    onChecks?.(doctor.filter((check) => check.state === "bad" || check.state === "warn").length);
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
    const doctor = Array.isArray(data.doctor) ? data.doctor : [];
    const info = data.server ?? {};
    const transport = info.transport ?? "unknown";

    const login = findCheck(doctor, "login");
    const loginState = login?.state ?? "unknown";
    const loginText = { ok: "Logged in", bad: "Not logged in", warn: "Check the login" }[loginState] ?? "Unknown";
    tile("login", loginText, login?.detail ?? "no login check reported", { ok: "ok", bad: "bad", warn: "warn" }[loginState]);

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
    const tabs = captcha.tab;
    tile("captcha", captcha.blocked ? "Blocked" : captcha.pending ? (solver.solving ? "Solving the slider" : "Waiting for you") : "None pending",
      [`${fmtInt(captcha.count ?? 0)} so far`, tabs ? `${fmtInt(tabs.hidden)} with the tab hidden, ${fmtInt(tabs.visible)} visible` : null,
        captcha.last_outcome ? `last: ${captcha.last_outcome}` : null].filter(Boolean).join(", "),
      captcha.blocked ? "bad" : captcha.pending ? "warn" : null);
    if (!solver.enabled && !solver.attempts) tile("solver", "Off", "QWEN_PROXY_CAPTCHA_SOLVE is off; every captcha waits for you");
    else tile("solver", `${fmtInt(solver.solved ?? 0)} solved, ${fmtInt(solver.failed ?? 0)} failed`,
      [`${fmtInt(solver.attempts ?? 0)} drags`, `${fmtInt(solver.handed_to_human ?? 0)} left to you`,
        solver.last ? `last: ${solver.last}` : null, solver.enabled ? null : "now off"].filter(Boolean).join(", "),
      solver.failed ? "warn" : null);

    warning.hidden = !project.warning;
    setText(warning, project.warning ?? "");

    renderChecks(doctor);

    setText(server.version, info.version ?? "");
    setText(server.base_url, info.base_url ?? "");
    setText(server.started, info.started_at ? fmtFull(info.started_at) : "");

    setText(updated, `Updated ${fmtTime(new Date())}`);
    if (!hasData) {
      hasData = true;
      state.hide();
      content.hidden = false;
    }
  }

  function fail(error) {
    if (hasData) setText(updated, `Not updated: ${error.message}`);
    else state.error(error.message, () => {
      state.loading("Reading the proxy status");
      refresh();
    });
  }

  return { update, fail };
}
