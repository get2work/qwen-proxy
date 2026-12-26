// Entry point: the navigation and the URL hash, the status heartbeat, the two banners, shortcuts and the palette.

import { get, post, session, getVersion, onConnection, lastAnswerAt } from "./api.js";
import { el, setText, poller, fmtTime, fmtSpan, syncDashboard } from "./dom.js";
import { icon } from "./icons.js";
import { createCaptchas } from "./captchas.js";
import { createStatus } from "./status.js";
import { createVerify } from "./verify.js";
import { createChat } from "./chat.js";
import { createRequests } from "./requests.js";
import { createRestart } from "./restart.js";
import { learnStatus } from "./rotation.js";
import { createLogs } from "./logs.js";
import { createAccounts } from "./accounts.js";
import { createProjects } from "./projects.js";
import { createChats } from "./chats.js";
import { createMcp } from "./mcp.js";
import { createSettings, SETTINGS_TABS } from "./settings.js";
import { createModels } from "./models.js";
import { initTheme, openAppearance, toggleMode } from "./theme.js";
import { initPalette, register } from "./palette.js";
import { createUsage } from "./usage.js";
import { watchWebCooldown, WEB_CHECK, WEB_VERIFY } from "./limits.js";
import { createUpdate } from "./update.js";
import { createDesktop } from "./desktop.js";
import { createCode } from "./code.js";
import { offlineHelp } from "./offline.js";
import { openHistory } from "./history.js";

const TABS = ["status", "chat", "requests", "logs", "accounts", "projects", "chats", "mcp", "models", "settings"];

const $ = (id) => document.getElementById(id);

const versionNode = $("version");
const conn = $("conn");
const connText = $("conn-text");
const tabButtons = TABS.map((id) => $(`tab-${id}`));
const panels = Object.fromEntries(TABS.map((id) => [id, $(`panel-${id}`)]));

let current = null;
let online = null;
let captchaNow = null;
let captchaOwn = null; // the default account's, which the chat tab's replies wait for
let captchaOf = { id: null, label: null, others: [] };
let lastHealth = null;
let opened = null; // the added account in the verification page's address
const captchaListeners = new Set();

// ---- banners ----

const captchaSlot = $("banner-captcha");
const offlineSlot = $("banner-offline");

const HUMAN_HEADLINE = "Qwen wants a captcha solved in the browser window.";
const LOGIN_HEADLINE = "Qwen needs you to log in in the browser window.";
const SOLVER_HEADLINE = "Qwen wants a captcha solved; the proxy is dragging the slider itself.";
const BLOCK_HEADLINE = "Verification blocked the proxy's web session.";
const STILL_PAUSED = "The local cooldown is still active.";
let stopCooldown = null;
let cooldownGeneration = 0;
let statusRevision = 0;

const captchaHeadline = el("strong", { text: HUMAN_HEADLINE });
const captchaWait = el("span", { class: "banner-sub" });
const retryTime = el("span", { class: "num", role: "timer", "aria-live": "off" });
const webHelp = el("span", { class: "banner-sub" });
const captchaNote = el("span", { class: "banner-note" });
const captchas = createCaptchas();
const captchaOthers = el("span", { class: "banner-sub" });
const captchaAsides = el("span", {}, captchaNote, captchaOthers);
const focusButton = el("button", { class: "btn btn-primary btn-sm", type: "button", text: "Show the browser", onclick: showBrowser });
const recheckButton = el("button", { class: "btn btn-sm", type: "button", text: "Recheck proxy tab", hidden: true,
  title: "Check again after you complete verification and refresh the proxy's Qwen tab", onclick: recheckTab });
const clearNotice = el("div", { class: "banner" },
  el("span", { class: "banner-text", text: `No local cooldown. ${WEB_CHECK}` }),
  el("button", { class: "btn btn-sm", type: "button", text: "Dismiss", onclick: () => clearNotice.remove() }));
const bannerText = el("div", { class: "banner-text" }, captchaHeadline, " ", captchaWait, retryTime, webHelp, captchaAsides);
const captchaLink = el("a", { class: "btn-link verify-link", href: "#verify", text: "Verification page" });
const bannerActions = el("div", { class: "banner-actions" }, focusButton, recheckButton);
const captchaBanner = el("div", { class: "banner banner-warn" },
  el("span", { class: "banner-icon" }, icon("alert", { size: 18 })), bannerText, bannerActions, captchaLink);
const verifyPanel = $("verify");
const verify = createVerify(verifyPanel, { focusButton, recheckButton, note: captchaAsides, refresh: () => heartbeat.now() });

const offlineSince = el("span", { class: "banner-sub" });
const offlineBanner = el("div", { class: "banner banner-bad" },
  el("span", { class: "banner-icon" }, icon("bolt", { size: 18 })),
  el("div", { class: "banner-text" }, el("strong", { text: "qwen-proxy is not responding." }), " ", offlineSince, offlineHelp()));

const whose = () => (captchaOf.id ? { account: captchaOf.id } : {});
const headline = (text) => setText(captchaHeadline, captchaOf.label ? `Account ${captchaOf.label}: ${text}` : text);

async function showBrowser() {
  if (focusButton.disabled || focusButton.hidden || (!captchaNow?.pending && !captchaNow?.blocked)) return;
  const generation = cooldownGeneration;
  focusButton.disabled = recheckButton.disabled = true;
  setText(captchaNote, "Bringing Chrome to the front…");
  try {
    const result = await post("/captcha/focus", whose()).catch(() => null);
    if (generation !== cooldownGeneration) return;
    setText(captchaNote, result?.ok ? "The browser window should be in front now." : "Could not bring the browser window to the front.");
  } finally {
    focusButton.disabled = recheckButton.disabled = false;
  }
}

async function recheckTab() {
  if (!captchaNow?.blocked || recheckButton.disabled || recheckButton.hidden) return;
  focusButton.disabled = recheckButton.disabled = true;
  setText(captchaNote, "Checking the proxy tab…");
  const checked = captchaNow;
  const generation = cooldownGeneration;
  try {
    const result = await post("/captcha/recheck", whose()).catch(() => null);
    if (generation !== cooldownGeneration) return;
    // Without a generation identifier, defer to any newer snapshot.
    if (checked !== captchaNow && checked.blocks == null && checked.blocked.since == null && checked.blocked.until == null) {
      setText(captchaNote, "");
      return;
    }
    if (result?.state === "clear") {
      const cleared = { ...captchaNow, blocked: null };
      updateCaptcha(cleared);
      if (!captchaOf.id) status.showCaptcha(cleared);
      if (!cleared.pending) captchaSlot.append(clearNotice);
    } else {
      setText(captchaNote, result?.state === "cooldown" ? STILL_PAUSED
        : result?.state === "verification" ? "Verification is still required in the proxy tab." : "Could not check the proxy tab.");
    }
  } finally {
    focusButton.disabled = recheckButton.disabled = false;
    statusRevision++;
    heartbeat.now();
  }
}

function updateCaptchas(health) {
  lastHealth = health;
  const next = captchas.pick(health, opened);
  updateCaptcha(next.captcha, next.id ? null : health?.code, next);
}

function listOthers() {
  const also = captchaNow?.pending || captchaNow?.blocked ? " Also waiting for you:" : " Now waiting for you:";
  const key = JSON.stringify([also, ...captchaOf.others.map(({ id, label }) => [id, label])]);
  if (captchaOthers.dataset.key === key) return; // a poll must not take the focus off a button
  captchaOthers.dataset.key = key;
  captchaOthers.replaceChildren(...(captchaOf.others.length ? [also] : []),
    ...captchaOf.others.flatMap(({ id, label }) => [" ", el("button", { class: "btn-link", type: "button", text: label, onclick() {
      captchas.choose(id);
      if (current === "verify") select("verify", { account: id });
      updateCaptchas(lastHealth);
      focusButton.focus();
      heartbeat.now();
    } })]));
}

function updateCaptcha(captcha, code, who = captchaOf) {
  const previous = captchaNow?.blocked;
  const blocked = captcha?.blocked ?? null;
  if (who.id !== captchaOf.id || captchaNow?.pending !== captcha?.pending || captchaNow?.since !== captcha?.since
      || Boolean(previous) !== Boolean(blocked) || captchaNow?.blocks !== captcha?.blocks
      || previous?.since !== blocked?.since || previous?.until !== blocked?.until) {
    cooldownGeneration++;
    setText(captchaNote, who.left && who.id !== captchaOf.id ? `Account ${who.left}: solved.` : "");
  }
  stopCooldown?.();
  stopCooldown = null;
  captchaNow = captcha ?? null;
  captchaOf = who;
  captchaOwn = who.id || captcha?.login ? who.own ?? null : captchaNow;
  captchaLink.href = who.id ? `#verify/${who.id}` : "#verify";
  listOthers();
  for (const listener of captchaListeners) listener(captchaOwn);
  const pending = Boolean(captcha?.pending);
  recheckButton.hidden = !blocked;
  if (current === "verify") verify.update(captcha, who);
  if (blocked || pending) clearNotice.remove();
  const className = blocked ? "banner banner-bad" : "banner banner-warn";
  if (captchaBanner.className !== className) captchaBanner.className = className;
  if (blocked) {
    headline(BLOCK_HEADLINE);
    const exhausted = typeof code?.exhausted_until === "string" ? Date.parse(code.exhausted_until) : null;
    stopCooldown = watchWebCooldown(blocked.remaining, (left) => {
      if (current === "verify") verify.countdown(left);
      const elapsed = left === "now";
      if (elapsed && captchaNote.textContent === STILL_PAUSED) setText(captchaNote, "");
      setText(captchaWait, elapsed ? `Local cooldown elapsed. ${WEB_CHECK}` : "Web sends are paused locally.");
      setText(retryTime, left && !elapsed ? ` Retry in ${left}.` : "");
      const quota = exhausted > Date.now() ? "Qwen Code's separate quota is used up." : "Qwen Code has a separate quota.";
      setText(webHelp, ` Your regular Chrome window may use a different profile. ${WEB_VERIFY} Recheck after refreshing that tab. ${quota}`);
    });
  } else if (pending) {
    setText(retryTime, "");
    setText(webHelp, "");
    // No solver key (app.py's fallback snapshot) reads as not solving: the human banner, unchanged.
    const solving = Boolean(captcha.solver?.solving);
    headline(captcha.login ? LOGIN_HEADLINE : solving ? SOLVER_HEADLINE : HUMAN_HEADLINE);
    const parts = [];
    if (captcha.waited) parts.push(`Waiting ${fmtSpan(captcha.waited)}`);
    if (captcha.remaining) parts.push(`the request gives up in ${fmtSpan(captcha.remaining)}`);
    const wait = parts.join(", ");
    setText(captchaWait, solving ? `You don't need to do anything yet; if it fails, this banner will ask you.${wait ? ` ${wait}` : ""}` : wait);
  } else {
    captchaBanner.remove();
    return;
  }
  if (!captchaBanner.isConnected) {
    setText(captchaNote, "");
    captchaSlot.append(captchaBanner);
  }
}

function updateOffline() {
  if (online === false && !restart.under() && !desktop.installing()) {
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
const openSettings = (name) => tabs.settings.reveal(name);
const code = createCode({ openSettings });
const restart = createRestart($("banner-restart"), {
  openSettings,
  unsaved: [
    () => tabs.settings.unsaved().map((name) => `${name} in Settings`),
    () => code.unsaved() && "when to use Qwen Code on the Overview",
    () => tabs.accounts.unsaved().map((name) => `${name} in Accounts`),
    () => chat.kept() && "your chat in the Chat tab",
    () => status.hasReport() && "the Live check report on the Overview",
    // One without a field, like the steps of a sign-in, has nothing to lose.
    () => [...document.querySelectorAll("dialog")].some((dialog) => dialog.open && dialog.querySelector("input, select, textarea")) && "the open dialog",
  ],
  cleaning: () => tabs.chats.cleaning(),
  retitling: () => tabs.chats.retitling(),
  checking: () => status.checking(),
  onReturn: () => status.serverChanged(),
});

const desktop = createDesktop(restart);
$("banner-restart").after(desktop.banner);
const update = createUpdate(topbar, desktop);

// ---- tabs ----

const status = createStatus(panels.status, {
  refresh: () => heartbeat.now(),
  openSettings,
  hero: usage.hero,
  usageSection: usage.section,
  sections: [code.section, update.section, desktop.section],
  restart: restart.overview,
  replacing: restart.replacing,
  onChecks(count) {
    const badgeNode = $("status-count");
    badgeNode.hidden = count === 0;
    setText($("status-count-n"), String(count));
    setText($("status-count-text"), count === 1 ? " check needs attention)" : " checks need attention)");
  },
});

const chat = createChat(panels.chat, {
  onCaptcha: (listener) => {
    captchaListeners.add(listener);
    listener(captchaOwn);
  },
  onBusy(busy) {
    $("chat-busy").hidden = !busy;
    heartbeat.now();
  },
  onLimit: () => usage.refresh(),
  usage,
  showRequests: () => select("requests"),
});

const tabs = {
  verify: { show() {}, hide() {} },
  status: { show() { status.show(); desktop.read(); }, hide: status.hide },
  chat,
  requests: createRequests(panels.requests),
  logs: createLogs(panels.logs, desktop),
  accounts: createAccounts(panels.accounts, { openSettings }),
  projects: createProjects(panels.projects),
  chats: createChats(panels.chats),
  mcp: createMcp(panels.mcp),
  models: createModels(panels.models, { usage }),
  settings: createSettings(panels.settings, { code, restart }),
};

/** `account`: the added one whose verification page it is. `place`: what the address names inside the tab (Settings). */
function select(id, { focus = false, account = null, place = null } = {}) {
  const verifying = id === "verify";
  if (!verifying && !TABS.includes(id)) id = "status";
  const other = verifying && account !== opened;
  opened = verifying ? account : null;
  if (verifying) captchas.choose(account);
  const hash = opened ? `${id}/${opened}` : id !== "settings" ? id : place === null ? tabs.settings.address() : location.hash.slice(1);
  if (id === current) {
    if (id === "settings" && place !== null) tabs.settings.go(place);
    if (!other) return;
    if (location.hash.slice(1) !== hash) history.replaceState(null, "", `#${hash}`);
    if (lastHealth) updateCaptchas(lastHealth);
    heartbeat.now();
    return;
  }
  const leaving = current === "verify";
  if (current) tabs[current].hide();
  current = id;
  $("dashboard").hidden = verifying;
  verifyPanel.hidden = !verifying;
  if (verifying || leaving) statusRevision++;
  if (verifying) {
    // Native modals sit outside the dashboard and keep the rest of the page inert.
    for (const dialog of [...document.querySelectorAll("dialog")].reverse()) {
      if (dialog.open) dialog.close();
    }
    verify.enter();
    verifyPanel.focus();
    verifyPanel.scrollIntoView({ block: "start" });
  } else if (leaving) {
    focusButton.classList.add("btn-primary");
    bannerText.append(captchaAsides);
    bannerActions.append(focusButton, recheckButton);
    focusButton.hidden = false;
    recheckButton.hidden = !captchaNow?.blocked;
  }
  TABS.forEach((name, index) => {
    const active = name === id;
    tabButtons[index].setAttribute("aria-selected", String(active));
    tabButtons[index].tabIndex = active ? 0 : -1;
    panels[name].hidden = !active;
  });
  document.body.dataset.tab = id;
  // In the narrow top bar the tabs scroll sideways: keep the chosen one in view.
  if (!verifying && narrow.matches) $(`tab-${id}`).scrollIntoView({ block: "nearest", inline: "nearest" });
  if (focus || leaving) $(`tab-${id}`).focus();
  if (location.hash.slice(1) !== hash) history.replaceState(null, "", `#${hash}`);
  // replaceState, unlike back/forward, does not fire hashchange.
  if (verifying || leaving) syncDashboard();
  document.title = `${verifying ? "Verification" : $(`tab-${id}`).dataset.label} · qwen-proxy`;
  if (id === "settings" && place !== null) tabs.settings.go(place);
  if (!document.hidden) tabs[id].show();
  heartbeat.now();
}

tabButtons.forEach((button, index) => {
  button.dataset.label = button.querySelector(".tab-text").textContent.trim();
  button.prepend(icon(button.dataset.icon, { size: 18, className: "tab-icon" }));
  button.addEventListener("click", () => select(TABS[index]));
  button.addEventListener("keydown", (event) => {
    // Both arrow pairs: the list is vertical in the rail and horizontal in a narrow window.
    const moves = { ArrowRight: index + 1, ArrowDown: index + 1, ArrowLeft: index - 1, ArrowUp: index - 1, Home: 0, End: TABS.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    const next = (moves[event.key] + TABS.length) % TABS.length;
    select(TABS[next], { focus: true });
  });
});

/** The tab in the address, in "#verify/<id>" the account, and in "#settings/<place>" a sub-tab or a setting. */
function route() {
  const [id, rest = ""] = location.hash.slice(1).split("/");
  select(id, { account: rest || null, place: rest });
}

window.addEventListener("hashchange", route);

// Matches the 900px breakpoint in app.css where the rail turns into a top bar.
const narrow = window.matchMedia("(max-width: 900px)");
const orient = () => $("nav").setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
narrow.addEventListener("change", orient);
orient();

// ---- shortcuts and the palette ----

const typing = (node) => node && (node.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(node.tagName));

document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
  if (document.querySelector("dialog[open]")) return;
  if (event.key === "/") {
    // The open tab's own filter (or the chat's composer), as on most sites.
    const target = panels[current]?.querySelector("[data-shortcut='/']");
    if (target) {
      event.preventDefault();
      target.focus();
      target.select?.();
    }
  }
});

TABS.forEach((id, index) => register({
  id: `go-${id}`, group: "Go to", label: tabButtons[index].dataset.label, iconName: tabButtons[index].dataset.icon,
  keywords: id === "status" ? "status health checks" : id === "chats" ? "history prune delete" : id === "accounts" ? "accounts groups rotation login" : id,
  run: () => select(id, { focus: true }),
}));
for (const { id, name, groups } of SETTINGS_TABS) {
  register({ id: `settings-${id}`, group: "Settings", label: `Settings: ${name}`, iconName: "settings", keywords: groups.join(" "), run: () => openSettings(id) });
}
for (const [name, label, keywords] of [
  ["Phone alerts", "Phone alerts", "ntfy notification topic android iphone captcha"],
  ["WireGuard", "Open the dashboard on the phone (WireGuard)", "vpn network address remote"],
  ["Local assistance", "Local model", "mlx llama install review"],
]) register({ id: `setup-${name}`, group: "Settings", label, iconName: "settings", keywords, run: () => openSettings(name) });
register({ id: "mode", group: "Appearance", label: "Switch between light and dark", iconName: "moon", keywords: "theme dark light mode", run: toggleMode });
register({ id: "system", group: "Appearance", label: "Follow the system's light or dark setting", iconName: "monitor", keywords: "theme mode auto", run: () => window.qpTheme.setMode("system") });
register({ id: "appearance", group: "Appearance", label: "Appearance and accent colour", iconName: "palette", keywords: "theme accent colour color", run: openAppearance });
register({ id: "usage", group: "Usage", label: "Usage and limits", iconName: "overview", keywords: "agent limit reset card credits plan quota", run: () => usage.open() });
register({ id: "usage-read", group: "Usage", label: "Read the usage from Qwen again", iconName: "refresh", keywords: "refresh limit", run: () => usage.reload() });
register({ id: "usage-history", group: "Usage", label: "Usage history", iconName: "requests", keywords: "sent tokens limits met record days", run: openHistory });
register({ id: "chat-new", group: "Chat", label: "New chat", iconName: "plus", keywords: "conversation clear", run: () => { select("chat"); chat.reset(); } });
register({ id: "chat-attach", group: "Chat", label: "Attach files to a chat message", iconName: "attach", keywords: "upload image file picture document", run: () => { select("chat"); chat.attach(); } });
initPalette();

// ---- heartbeat ----

async function beat() {
  const revision = statusRevision;
  let data;
  try {
    data = await get("/status");
  } catch (error) {
    if (revision !== statusRevision) return;
    if (current === "verify") verify.fail();
    else status.fail(error);
    if (online === false) updateOffline();
    return;
  }
  // Rechecks and returning from another app require a fresh read, never a pre-switch snapshot.
  if (revision !== statusRevision) return;
  // The captcha state first and on its own: a reply in the chat waits on it, whatever the overview makes of the rest.
  try {
    updateCaptchas(data.health);
  } catch (error) {
    console.error("could not show the captcha state", error);
  }
  if (current === "verify") return;
  try {
    const others = data.health?.accounts;
    learnStatus(others);
    status.update(data);
    usage.setSeveral(Boolean(others?.browser?.length || others?.code?.length));
    tabs.mcp.updateEndpoint(data.health?.mcp_url);
    tabs.settings.learn(data);
    const version = data.server?.version ?? getVersion();
    if (version) setText(versionNode, `v${version}`);
  } catch (error) {
    console.error("could not show the status", error);
    status.fail(error);
  }
  restart.read();
  // The overview's latency chart: the same ring buffer the Requests tab reads, only while the overview shows.
  if (current === "status") {
    try {
      status.activity((await get("/requests?limit=60")).requests ?? []);
    } catch {
      status.activity(null);
    }
  }
}

// Status every 5 s on Overview, verification and while a chat streams; elsewhere every 10 s.
const heartbeat = poller(beat, () => (current === "status" || current === "verify" || online === false || chat.busy() ? 5000 : 10000));

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    statusRevision++;
    heartbeat.stop();
    if (current) tabs[current].hide();
  } else {
    if (current === "verify") verify.connecting();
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
route();
if (!document.hidden) heartbeat.start();
