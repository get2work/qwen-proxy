// Entry point: tabs and the URL hash, the status heartbeat, and the two banners.

import { get, post, session, getVersion, onConnection, lastAnswerAt } from "./api.js";
import { el, setText, poller, fmtTime, fmtSpan } from "./dom.js";
import { createStatus } from "./status.js";
import { createRequests } from "./requests.js";
import { createLogs } from "./logs.js";
import { createProjects } from "./projects.js";
import { createChats } from "./chats.js";
import { createMcp } from "./mcp.js";
import { createSettings } from "./settings.js";
import { createModels } from "./models.js";
import { initTheme } from "./theme.js";
import { createUsage } from "./usage.js";
import { createUpdate } from "./update.js";
import { createCode } from "./code.js";

const TABS = ["status", "requests", "logs", "projects", "chats", "mcp", "settings", "models"];

const $ = (id) => document.getElementById(id);

const versionNode = $("version");
const conn = $("conn");
const connText = $("conn-text");
const tabButtons = TABS.map((id) => $(`tab-${id}`));
const panels = Object.fromEntries(TABS.map((id) => [id, $(`panel-${id}`)]));

let current = null;
let online = null;

// ---- banners ----

const captchaSlot = $("banner-captcha");
const offlineSlot = $("banner-offline");

const HUMAN_HEADLINE = "Qwen wants a captcha solved in the browser window.";
const SOLVER_HEADLINE = "Qwen wants a captcha solved; the proxy is dragging the slider itself.";
const BLOCK_HEADLINE = "Qwen is blocking requests for now (a hard block on its captcha).";

const captchaHeadline = el("strong", { text: HUMAN_HEADLINE });
const captchaWait = el("span", { class: "muted" });
const captchaNote = el("span", { class: "small" });
const focusButton = el("button", { class: "btn btn-primary", type: "button", text: "Show the browser", onclick: showBrowser });
const captchaBanner = el("div", { class: "banner banner-warn" },
  el("div", { class: "banner-text" }, captchaHeadline, " ", captchaWait),
  captchaNote, focusButton);

const offlineSince = el("span", { class: "muted" });
const offlineBanner = el("div", { class: "banner banner-bad" },
  el("div", { class: "banner-text" }, el("strong", { text: "qwen-proxy is not responding." }), " ", offlineSince));

async function showBrowser() {
  focusButton.disabled = true;
  setText(captchaNote, "");
  try {
    const result = await post("/captcha/focus");
    setText(captchaNote, result.ok ? "The browser window should be in front now." : "Could not bring the browser window to the front.");
  } catch (error) {
    setText(captchaNote, error.message);
  } finally {
    focusButton.disabled = false;
  }
}

function updateCaptcha(captcha) {
  const pending = Boolean(captcha?.pending);
  const blocked = captcha?.blocked ?? null;
  const className = blocked ? "banner banner-bad" : "banner banner-warn";
  if (captchaBanner.className !== className) captchaBanner.className = className;
  if (blocked) {
    setText(captchaHeadline, BLOCK_HEADLINE);
    setText(captchaWait, `Requests get 503 at once, without reaching Qwen, for ${fmtSpan(blocked.remaining)} more; reloading the Qwen tab ends it sooner.`);
    if (!captchaBanner.isConnected) {
      setText(captchaNote, "");
      captchaSlot.append(captchaBanner);
    }
  } else if (pending) {
    // No solver key (app.py's fallback snapshot) reads as not solving: the human banner, unchanged.
    const solving = Boolean(captcha.solver?.solving);
    setText(captchaHeadline, solving ? SOLVER_HEADLINE : HUMAN_HEADLINE);
    const parts = [];
    if (captcha.waited) parts.push(`Waiting ${fmtSpan(captcha.waited)}`);
    if (captcha.remaining) parts.push(`the request gives up in ${fmtSpan(captcha.remaining)}`);
    const wait = parts.join(", ");
    setText(captchaWait, solving ? `You don't need to do anything yet; if it fails, this banner will ask you.${wait ? ` ${wait}` : ""}` : wait);
    if (!captchaBanner.isConnected) {
      setText(captchaNote, "");
      captchaSlot.append(captchaBanner);
    }
  } else if (captchaBanner.isConnected) {
    captchaBanner.remove();
  }
}

function updateOffline() {
  if (online === false) {
    const last = lastAnswerAt();
    setText(offlineSince, `${last ? `Last answer at ${fmtTime(last)}. ` : ""}Retrying every 5 s; this clears by itself when it answers again.`);
    if (!offlineBanner.isConnected) offlineSlot.append(offlineBanner);
  } else if (offlineBanner.isConnected) {
    offlineBanner.remove();
  }
}

onConnection((value) => {
  const recovered = value && online === false;
  online = value;
  conn.classList.toggle("is-online", value);
  conn.classList.toggle("is-offline", !value);
  setText(connText, value ? "Connected" : "Not responding");
  updateOffline();
  if (recovered && current && !document.hidden) tabs[current].show();
});

// ---- the top bar: usage on every tab, and the update notice ----

const topbar = $("topbar");
const usage = createUsage(topbar);
const update = createUpdate(topbar);
const code = createCode({ openSettings: (name) => tabs.settings.reveal(name) });

// ---- tabs ----

const status = createStatus(panels.status, {
  refresh: () => heartbeat.now(),
  sections: [usage.section, code.section, update.section],
  onChecks(count) {
    const badgeNode = $("status-count");
    badgeNode.hidden = count === 0;
    setText($("status-count-n"), String(count));
    setText($("status-count-text"), count === 1 ? " check needs attention)" : " checks need attention)");
  },
});

const tabs = {
  status: { show() {}, hide() {} },
  requests: createRequests(panels.requests),
  logs: createLogs(panels.logs),
  projects: createProjects(panels.projects),
  chats: createChats(panels.chats),
  mcp: createMcp(panels.mcp),
  settings: createSettings(panels.settings, { code }),
  models: createModels(panels.models),
};

function select(id, { focus = false } = {}) {
  if (!TABS.includes(id)) id = "status";
  if (id === current) return;
  if (current) tabs[current].hide();
  current = id;
  TABS.forEach((name, index) => {
    const active = name === id;
    tabButtons[index].setAttribute("aria-selected", String(active));
    tabButtons[index].tabIndex = active ? 0 : -1;
    panels[name].hidden = !active;
  });
  if (focus) $(`tab-${id}`).focus();
  if (location.hash.slice(1) !== id) history.replaceState(null, "", `#${id}`);
  document.title = `${$(`tab-${id}`).dataset.label} · qwen-proxy`;
  if (!document.hidden) tabs[id].show();
  heartbeat.now();
}

tabButtons.forEach((button, index) => {
  button.dataset.label = button.firstChild.textContent.trim();
  button.addEventListener("click", () => select(TABS[index]));
  button.addEventListener("keydown", (event) => {
    // Both arrow pairs: the list is vertical in the sidebar and horizontal in a narrow window.
    const moves = { ArrowRight: index + 1, ArrowDown: index + 1, ArrowLeft: index - 1, ArrowUp: index - 1, Home: 0, End: TABS.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    const next = (moves[event.key] + TABS.length) % TABS.length;
    select(TABS[next], { focus: true });
  });
});

window.addEventListener("hashchange", () => select(location.hash.slice(1)));

// Matches the 900px breakpoint in app.css where the sidebar turns into a top bar.
const narrow = window.matchMedia("(max-width: 900px)");
const orient = () => $("tab-status").parentElement.setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
narrow.addEventListener("change", orient);
orient();

// ---- heartbeat ----

async function beat() {
  try {
    const data = await get("/status");
    status.update(data);
    updateCaptcha(data.health?.captcha);
    const version = data.server?.version ?? getVersion();
    if (version) setText(versionNode, `v${version}`);
  } catch (error) {
    status.fail(error);
    if (online === false) updateOffline();
  }
}

// Status every 5 s on its tab; elsewhere every 10 s, only for the banners. Nothing while the page is hidden.
const heartbeat = poller(beat, () => (current === "status" || online === false ? 5000 : 10000));

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    heartbeat.stop();
    if (current) tabs[current].hide();
  } else {
    heartbeat.start();
    if (current) tabs[current].show();
  }
});

session().then(() => {
  const version = getVersion();
  if (version) setText(versionNode, `v${version}`);
}).catch(() => {
  // reads still work; a write fetches the token again
});

initTheme();
select(location.hash.slice(1));
if (!document.hidden) heartbeat.start();
