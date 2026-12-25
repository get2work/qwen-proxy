// The Status tab's Qwen Code card: the api.qwen.ai route's login, its share of the weekly Agent limit and its counters.
// GET /code never reaches Qwen; POST /code/login opens Qwen's approval page in a new Chrome window. An older server
// has no /code route (404): the card stays hidden.

import { get, post } from "./api.js";
import { el, fill, setText, setBadge, badge, none, fmtInt, fmtFull, fmtAge, plural, dashboardVisible, watchDashboard } from "./dom.js";
import { openDialog } from "./dialog.js";

const PENDING_MS = 2000;
const POLL_MS = 60000;
// Only Qwen's own page becomes a link: the address comes from the server, which read it from auth.qwen.ai.
export const APPROVE_PREFIX = "https://chat.qwen.ai/";
// QWEN_CODE_MODE's choices, named as on the Settings tab.
const MODE = "QWEN_CODE_MODE";
const MODES = {
  __proto__: null,
  off: ["Off", "Every turn uses the web chat."],
  explicit: ["Only code/… models", "Only requests for a code/<model> id use it."],
  prefer: ["Qwen Code first", "Every turn tries it first, until the weekly Agent limit is down to the reserve."],
  fallback: ["Only when the web chat is blocked", "Only while the web chat has a captcha or a block."],
};

function approvalUrl(login) {
  const url = typeof login?.authorization_url === "string" ? login.authorization_url : "";
  return url.startsWith(APPROVE_PREFIX) ? url : null;
}

/** "4:05" until an epoch-seconds time; "0:00" once past. */
function countdown(expiresAt) {
  const left = Math.max(0, Math.round(Number(expiresAt) - Date.now() / 1000));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

function meter(value) {
  return el("meter", { class: "usage-meter", min: "0", max: "100", low: "10.01", high: "25", optimum: "100",
    value: String(value ?? 0), "aria-label": "Weekly Agent limit left" });
}

/** `openSettings(groupName)` (optional) switches to the Settings tab at that group, for the dedupe hint's link. */
export function createCode({ openSettings = null } = {}) {
  let data = null;
  let gone = false;
  let failure = null;
  let lastState = null;
  let timer = null;
  let ticker = null;
  let flowKey = "";

  const heading = el("h3", { id: "qwen-code-title", tabindex: "-1", text: "Qwen Code" });
  const stateBadge = el("span", { class: "badge" });
  const note = el("span", { class: "inline-note", "aria-live": "polite" });
  const loginButton = el("button", { class: "btn btn-small btn-primary", type: "button", text: "Log in to Qwen Code", onclick: () => startLogin() });
  const logoutButton = el("button", { class: "btn btn-small btn-danger", type: "button", text: "Log out", onclick: confirmLogout });
  const flow = el("div", { class: "code-login", hidden: true, role: "region", "aria-label": "Qwen Code login" });
  const kv = el("dl", { class: "kv" });
  const about = el("p", { class: "inline-note" }, "Turns that go to Qwen Code count against the weekly Agent limit instead of the chat limit.",
    openSettings ? [" ", el("button", { class: "btn-link", type: "button", text: "Reserve, models and more in Settings", onclick: () => openSettings("Qwen Code") })] : null);

  // Outside `kv`, which every poll builds anew. Saved by the button: arrow keys on a closed list already change it.
  const mode = el("select", { class: "select", id: "code-mode", "aria-describedby": "code-mode-hint", onchange: () => { setText(modeNote, ""); syncMode(); } },
    Object.entries(MODES).map(([value, [text]]) => el("option", { value, text })));
  const modeSave = el("button", { class: "btn btn-small", type: "button", text: "Save", disabled: true, onclick: saveMode });
  const modeHint = el("div", { class: "setting-hint", id: "code-mode-hint" });
  const modeNote = el("div", { class: "setting-msg", role: "status" });
  const modeRow = el("div", { class: "field code-mode" }, el("label", { for: mode.id, text: "When to use it" }),
    el("div", { class: "setting-row" }, mode, modeSave), modeHint, modeNote);
  let modeShown = null; // what the server uses; the list shows something else only while a choice is not saved
  let modeSaving = false;

  const section = el("div", { class: "section code-card", id: "qwen-code", hidden: true, "aria-labelledby": heading.id },
    el("div", { class: "panel-head" }, heading, stateBadge, el("span", { class: "spacer" }), note, loginButton, logoutButton),
    flow, modeRow, kv, about);

  const pending = () => data?.login?.state === "pending";

  // ---- the login flow ----

  function renderFlow() {
    const login = data?.login ?? {};
    const loginState = login.state ?? "idle";
    // Rebuilt only when the login changes, so a 2 s poll does not take the focus off Cancel or the link.
    const key = JSON.stringify([loginState, login.user_code, login.authorization_url, login.expires_at, login.opened, login.error]);
    if (key === flowKey) return loginState;
    flowKey = key;
    clearInterval(ticker);
    ticker = null;

    if (loginState === "pending") {
      const url = approvalUrl(login);
      const where = { chrome: "the Chrome window that just opened", browser: "the page that just opened in your browser" }[login.opened];
      const left = el("span", { class: "code-left" });
      const tick = () => setText(left, `expires in ${countdown(login.expires_at)}`);
      tick();
      if (dashboardVisible()) ticker = setInterval(tick, 1000);
      const link = url
        ? el("a", { class: `btn ${where ? "btn-small" : "btn-primary"}`, href: url, target: "_blank", rel: "noopener noreferrer",
          text: where ? "Open the page again" : "Open the approval page" })
        : null;
      flow.className = "code-login";
      fill(flow,
        el("strong", { text: where ? `Approve the login in ${where}.` : "qwen-proxy could not open the page. Open Qwen's approval page and approve the login there." }),
        el("div", { class: "code-line" }, el("span", { class: "muted", text: "Code" }),
          el("span", { class: "code-user mono", text: login.user_code ?? "" }), left),
        url ? null : el("div", { class: "inline-error", text: "The approval address is not on chat.qwen.ai, so it is not offered as a link. Cancel and try again." }),
        el("div", { class: "toolbar" }, link,
          el("button", { class: "btn btn-small", type: "button", text: "Cancel", onclick: cancel })),
        el("div", { class: "inline-note", text: "Check that the page shows the same code. This card updates by itself once you approve." }));
      flow.hidden = false;
    } else if (loginState === "failed" || loginState === "expired") {
      flow.className = "code-login is-bad";
      fill(flow,
        el("strong", { text: loginState === "expired" ? "The login code expired before it was approved." : "The Qwen Code login failed." }),
        login.error ? el("div", { class: "code-error", text: login.error }) : null,
        el("div", { class: "toolbar" },
          el("button", { class: "btn btn-small btn-primary", type: "button", text: "Try again", onclick: () => startLogin() })));
      flow.hidden = false;
    } else {
      flow.hidden = true;
      fill(flow);
    }

    return loginState;
  }

  // ---- when to use it ----

  function syncMode() {
    setText(modeHint, MODES[mode.value]?.[1] ?? "");
    mode.disabled = modeSaving;
    modeSave.disabled = modeSaving || mode.value === modeShown;
  }

  function showMode(value) {
    const edited = modeShown !== null && mode.value !== modeShown;
    modeShown = value;
    if (!edited) {
      if (!MODES[value] && !mode.querySelector("[data-unknown]")) mode.append(el("option", { value, text: value, "data-unknown": true }));
      mode.value = value;
    }
    syncMode();
  }

  async function saveMode() {
    modeSaving = true;
    syncMode();
    modeNote.className = "setting-msg inline-note";
    setText(modeNote, "Saving");
    const value = mode.value;
    try {
      const result = await post("/settings", { key: MODE, value });
      const live = result.applied !== false;
      modeNote.className = `setting-msg ${live ? "inline-ok" : "inline-note"}`;
      setText(modeNote, !live ? `Saved, but not in use: ${String(result.note ?? "another source of this setting wins").replace(/^note: /, "")}.`
        : `Saved. It applies from the next turn on.${value !== "off" && !data?.logged_in ? " Log in to Qwen Code too: until then turns stay on the web chat." : ""}`);
      if (live) modeShown = value;
      else mode.value = modeShown;
      await load();
    } catch (error) {
      modeNote.className = "setting-msg inline-error";
      setText(modeNote, `Not saved: ${error.message.replace(`${MODE}: `, "")}`);
    } finally {
      modeSaving = false;
      syncMode();
      if (document.activeElement === document.body) mode.focus({ preventScroll: true });
    }
  }

  // ---- the card ----

  function render() {
    if (!data) return;
    const loginState = renderFlow();
    if (lastState === "pending" && loginState === "ok") {
      note.className = "inline-ok";
      setText(note, `Logged in${data.login.plan ? ` (${data.login.plan})` : ""}.`);
    }
    lastState = loginState;
    const loggedIn = Boolean(data.logged_in);
    setBadge(stateBadge, loggedIn ? "logged in" : loginState === "pending" ? "waiting for approval" : "not logged in",
      loggedIn ? "ok" : loginState === "pending" ? "warn" : "outline");
    const flowShown = loginState === "pending" || loginState === "failed" || loginState === "expired";
    loginButton.hidden = loggedIn || flowShown;
    logoutButton.hidden = !loggedIn;

    showMode(String(data.mode ?? "off"));
    const pct = typeof data.remaining_pct === "number" ? Math.round(data.remaining_pct * 10) / 10 : null;
    const reserve = typeof data.reserve === "number" ? data.reserve : null;
    const exhausted = data.exhausted_until ? fmtFull(data.exhausted_until) : null;
    const prompt = Number(data.prompt_tokens) || 0;
    const cached = Number(data.cached_tokens) || 0;
    const empty = Number(data.empty_replies) || 0;
    const history = Number(data.history_chars) || 0;
    const repeated = Number(data.duplicate_chars) || 0;
    const removed = Number(data.deduped_chars) || 0;
    fill(kv,
      el("dt", { text: "Login" }), el("dd", {}, loggedIn
        ? [`Logged in${data.plan ? `, ${data.plan} plan` : ""}`]
        : "Not logged in"),
      el("dt", { text: "Weekly Agent limit" }), el("dd", { class: "usage-agent" }, pct === null
        ? none("not read yet")
        : [meter(pct), ` ${pct}% left`,
          data.remaining_pct_age_s !== null && data.remaining_pct_age_s !== undefined
            ? el("span", { class: "muted", text: `, read ${fmtAge(data.remaining_pct_age_s)} ago` }) : null,
          exhausted ? badge(`used up until ${exhausted}`, "bad") : reserve !== null && pct <= reserve ? badge("at the reserve", "warn") : null]),
      el("dt", { text: "Reserve" }), el("dd", {}, reserve === null ? none("unknown") : [`${fmtInt(reserve)}% kept for you`,
        el("span", { class: "muted", text: ": at or below it, turns stay on the web route" })]),
      el("dt", { text: "Turns" }), el("dd", {}, `${plural(data.requests ?? 0, "turn")} through Qwen Code, `,
        `${fmtInt(data.fallbacks ?? 0)} moved to the web chat`),
      prompt > 0 ? [el("dt", { text: "Cached input" }), el("dd", {}, `${Math.round((cached / prompt) * 100)}% of ${plural(prompt, "token")}`,
        el("span", { class: "muted", text: ": served from Qwen's prompt cache, since qwen-proxy started" }))] : null,
      history > 0 ? [el("dt", { text: "Repeated tool results" }), el("dd", {},
        `${Math.round((repeated / history) * 100)}% of history (${fmtInt(repeated)} of ${plural(history, "character")})`,
        removed > 0 ? `, removed: ${plural(removed, "character")}` : null,
        repeated > 0 && removed === 0 ? dedupeHint() : null)] : null,
      empty > 0 ? [el("dt", { text: "Empty replies" }), el("dd", {}, fmtInt(empty),
        el("span", { class: "muted", text: ": replies with no text and no tool call, asked again or moved to the web chat" }))] : null,
      el("dt", { text: "Last error" }), el("dd", { class: data.last_error ? "code-error" : null }, data.last_error ? data.last_error : none()),
    );
    if (failure) {
      note.className = "inline-error";
      setText(note, `Not updated: ${failure}`);
    }
  }

  function dedupeHint() {
    // The Settings tab loads its rows only when opened: this is dashboard._label("QWEN_CODE_DEDUPE").
    const name = "Code dedupe";
    return el("span", { class: "muted" }, ": the setting ",
      openSettings ? el("button", { class: "btn-link", type: "button", text: name, onclick: () => openSettings("Qwen Code") }) : name,
      " (QWEN_CODE_DEDUPE) on the Settings tab turns the removal on");
  }

  function goneNow() {
    gone = true;
    section.hidden = true;
    clearTimeout(timer);
    clearInterval(ticker);
  }

  async function load() {
    try {
      data = await get("/code");
      failure = null;
      if (note.className === "inline-error") setText(note, "");
      section.hidden = false;
    } catch (error) {
      if (error.status === 404) return goneNow();
      failure = error.message;
    }
    render();
  }

  function schedule() {
    clearTimeout(timer);
    timer = null;
    if (!dashboardVisible() || gone) return;
    timer = setTimeout(async () => {
      await load();
      schedule();
    }, pending() ? PENDING_MS : POLL_MS);
  }

  function refresh() {
    if (!gone) load().then(schedule);
  }

  // ---- actions ----

  function busy(value) {
    loginButton.disabled = logoutButton.disabled = value;
    for (const button of flow.querySelectorAll("button")) button.disabled = value;
  }

  async function act(text, run) {
    busy(true);
    note.className = "inline-note";
    setText(note, text);
    try {
      await run();
      setText(note, "");
    } catch (error) {
      if (error.status === 404) return goneNow();
      note.className = "inline-error";
      setText(note, error.message);
    } finally {
      busy(false);
    }
    render();
    schedule();
  }

  function startLogin() {
    return act("Starting the login", async () => {
      const answer = await post("/code/login");
      data = { ...(data ?? {}), login: answer };
    });
  }

  function cancel() {
    return act("Cancelling", async () => {
      const answer = await post("/code/login/cancel");
      if (answer && typeof answer.state === "string") data = { ...data, login: answer };
      await load();
    });
  }

  function confirmLogout() {
    openDialog("Log out of Qwen Code", (dlg) => {
      const error = el("div", { class: "inline-error", role: "alert" });
      const cancelButton = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: "Log out" });
      confirm.addEventListener("click", async () => {
        confirm.disabled = cancelButton.disabled = true;
        dlg.setBusy(true);
        setText(error, "");
        try {
          await post("/code/logout");
          dlg.setBusy(false);
          dlg.close();
          note.className = "inline-note";
          setText(note, "Logged out.");
          refresh();
        } catch (failed) {
          setText(error, failed.message);
          confirm.disabled = cancelButton.disabled = false;
          dlg.setBusy(false);
        }
      });
      return {
        body: [el("p", { text: "qwen-proxy forgets its Qwen Code login. Turns go to the web chat until you log in again." }), error],
        actions: [cancelButton, confirm],
        focus: cancelButton,
      };
    });
  }

  /** Shows the card: switches to the Status tab (app.js selects it on hashchange), then scrolls to it. */
  function reveal() {
    const go = () => {
      section.scrollIntoView({ block: "start" });
      heading.focus({ preventScroll: true });
    };
    if (location.hash === "#status") go();
    else {
      // app.js's own hashchange listener, added first, has shown the panel by the time this one runs.
      window.addEventListener("hashchange", go, { once: true });
      location.hash = "status";
    }
  }

  watchDashboard((visible) => {
    if (!visible) {
      clearTimeout(timer);
      timer = null;
      clearInterval(ticker);
      ticker = null;
    } else {
      flowKey = "";
      refresh();
    }
  });

  return { section, reveal, refresh, available: () => !gone && data !== null, unsaved: () => modeShown !== null && mode.value !== modeShown };
}
