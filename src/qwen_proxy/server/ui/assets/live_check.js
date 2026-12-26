// One check for the whole server. Opening the panel only reads; only the buttons can start or answer it.
import { get, post } from "./api.js";
import { el, fill, poller, setText } from "./dom.js";
import { field, openDialog } from "./dialog.js";

const PATH = "/live-check";
const STATES = { __proto__: null, idle: "Choose a check", running: "Running", asking: "Waiting for you", stopping: "Stopping",
  done: "Finished", failed: "Could not run", cancelled: "Stopped" };
const AGAIN = "After restarting, open Overview → Checks → Live check and choose after-restart with the same account 2 within an hour. Nothing continues by itself.";
const FINISH = "Choose undo to check your settings and find test chats to delete, even if you stopped early.";
const COST = {
  __proto__: null,
  look: "Start here. Checks the setup without sending messages.",
  chrome: "No messages. Use another browser for this page: you’ll be asked to quit your everyday Chrome. Tests can bring windows forward and open example.com.",
  all: "Runs look, accounts, side-by-side and followup. Normally 6 short messages. Look in both Chrome windows to confirm which login got them.",
  restart: "Starts a short conversation to test a restart. Only quit qwen-proxy if the check asks you to.",
  "after-restart": "Only within an hour of the restart check. Choose the same account 2. Continues the conversation and tests whether Chrome reopens signed in.",
  move: "Normally 2 messages and 4 small uploads. Tests a move back to account 1 with a file, a picture and a project instruction.",
  alerts: "No messages to Qwen. Tests the captcha sound and, if set up, a test alert on your phone.",
  code: "Uses the first group with two Qwen Code logins, not the browser choice. Normally 2 or 3 messages against the weekly Agent limit.",
  summary: "2 or 3 long messages, about 36,000 tokens. This uses a noticeable part of account 2’s allowance.",
  happened: "No messages. After a real limit or captcha, do this before restarting. Don’t try to cause one.",
  undo: "No messages. Follow the steps to put settings back and delete test chats yourself. Go by their addresses, not their names.",
  accounts: "Normally 2 short messages, one per account.",
  "side-by-side": "2 short messages at once, one per account.",
  followup: "2 short messages on account 2.",
};

function guidance(name) {
  return [COST[name], ["move", "code", "summary"].includes(name)
    ? "Close other programs that use qwen-proxy until you’ve put the settings back. Changes affect all conversations." : null].filter(Boolean).join(" ");
}

const button = (text, onclick, style = "") => el("button", { type: "button", class: `btn ${style}`.trim(), text, onclick });
const option = (value, text) => el("option", { value, text });
const active = (data) => ["running", "asking", "stopping"].includes(data?.state);
const words = (text) => typeof text === "string" && text.trim();

function valid(data) {
  const q = data?.question;
  return words(data?.id) && STATES[data.state] && Array.isArray(data.lines) && data.lines.every((line) => typeof line === "string")
    && (data.state !== "asking" || (words(q?.id) && words(q.text) && Array.isArray(q.choices) && q.choices.length
      && q.choices.every((choice) => words(choice?.value) && words(choice.label))))
    && (active(data) || (words(data.terms) && Array.isArray(data.checks) && data.checks.length
      && data.checks.every((step) => words(step?.name) && words(step.title))));
}

/** This has no access to the private directions. */
function report(text, earlier = false) {
  const note = el("span", { class: "inline-note", role: "status" });
  const fallback = el("textarea", { class: "textarea", readonly: true, hidden: true, "aria-label": "Report to copy", rows: 6, value: text });
  const view = el("pre", { class: "live-text", tabindex: "0", text });
  const copy = button("Copy report", async () => {
    try {
      await navigator.clipboard.writeText(text);
      setText(note, "Copied");
    } catch {
      view.hidden = true;
      fallback.hidden = false;
      fallback.focus();
      fallback.select();
      setText(note, "Select and copy the report below.");
    }
  }, "btn-sm");
  return el("div", {}, el("div", { class: "toolbar toolbar-gap" }, el("h4", { text: earlier ? "Earlier report" : "Report to share" }), copy, note),
    el("p", { class: "inline-note", text: earlier ? "Kept on this page only. Copy before reloading."
      : "Only this report is copied. Nothing is shared automatically. Copy before restarting or starting another check." }), view, fallback);
}

export function createLiveCheck(replacing = () => false) {
  const open = button("Live check", reveal, "btn-small");
  open.setAttribute("aria-controls", "live-check");
  open.setAttribute("aria-expanded", "false");
  const entry = el("div", { class: "toolbar live-entry" }, open, el("span", { class: "inline-note", text: "Guided tests with real accounts" }));
  const title = el("h3", { id: "live-title", tabindex: "-1", text: "Live check" });
  const note = el("span", { class: "muted", role: "status", "aria-atomic": "true" });
  const error = el("p", { class: "inline-error", role: "alert" });
  const refresh = button("Refresh", () => {
    setText(error, "");
    if (poll.active) poll.now();
    else poll.start();
  }, "btn-small");
  const directions = el("div", { class: "live-text", tabindex: "0", role: "region", "aria-label": "Private directions" });
  const privatePart = el("div", { hidden: true }, el("h4", { text: "Only for you · Don’t share these directions" }), directions);
  const work = el("div");
  const earlier = el("div", { hidden: true });
  const kept = [];
  const panel = el("section", { class: "section card live-check", hidden: true, id: "live-check", "aria-labelledby": title.id },
    el("div", { class: "section-head" }, title, note, el("span", { class: "spacer" }), refresh, button("Hide", close, "btn-small")),
    error, earlier, privatePart, work,
    el("div", { class: "toolbar live-links" }, "Open separately:", ...["Accounts", "Settings"].map((text) =>
      el("a", { href: `#${text.toLowerCase()}`, target: "_blank", rel: "noopener", text }))));

  let current = null;
  let shown = false;
  let busy = false;
  let revision = 0;
  let drawn = "";
  let confirmation = null;
  let second = "";
  let selected = "";
  const poll = poller(read, 1500);

  // Only the shareable text, never directions or answers. Keep the first and most recent if the report changes mid-update.
  function remember(next) {
    const text = current?.report;
    if (text === next) return;
    if (replacing() && words(text) && !kept.includes(text)) {
      if (kept.length === 2) kept.pop();
      kept.push(text);
    }
    const previous = kept.filter((value) => value !== next);
    earlier.hidden = !previous.length;
    fill(earlier, previous.map((value) => report(value, true)));
  }

  function clear() {
    confirmation?.close();
    remember();
    current = null;
    drawn = "";
    privatePart.hidden = true;
    setText(directions, "");
    fill(work);
  }

  function serverChanged() {
    revision++;
    poll.stop();
    clear();
    setText(error, "");
    setText(note, "");
    if (shown && !busy) poll.start();
    return kept.length > 0;
  }

  function reveal() {
    if (panel.hidden) {
      panel.hidden = false;
      open.setAttribute("aria-expanded", "true");
      show();
    }
    title.focus();
    panel.scrollIntoView({ block: "start" });
  }

  function close() {
    hide();
    panel.hidden = true;
    open.setAttribute("aria-expanded", "false");
    open.focus();
  }

  function show() {
    if (panel.hidden) return;
    shown = true;
    if (!busy) poll.start();
  }

  function hide() {
    shown = false;
    revision++;
    poll.stop();
  }

  async function read() {
    if (busy || !shown) return;
    const began = ++revision;
    refresh.disabled = true;
    if (!current) setText(note, "Reading…");
    try {
      const data = await get(PATH);
      if (began !== revision) return;
      if (!valid(data)) throw new Error("Could not read the live check. Update qwen-proxy and reload this page.");
      const rows = active(data) ? null : await get("/accounts").catch(() => null);
      if (began !== revision) return;
      draw(data, rows);
    } catch (problem) {
      if (began !== revision) return;
      const retry = active(current) && problem.network;
      setText(note, retry ? "Reconnecting…" : "Unavailable");
      if (retry) return;
      setText(error, problem.status === 404 ? "Update qwen-proxy and restart to use Live check."
        : problem.status === 403 ? "Open this page on the proxy computer or a trusted WireGuard device." : problem.message);
      poll.stop();
      clear();
    } finally {
      if (began === revision) refresh.disabled = false;
    }
  }

  async function send(data, action, body) {
    if (busy || !shown || current !== data) return;
    busy = refresh.disabled = true;
    revision++; // a poll from before the click cannot bring its question back
    poll.stop();
    setText(error, "");
    setText(note, action === "cancel" ? "Stopping…" : "Waiting for qwen-proxy…");
    if (work.contains(document.activeElement)) title.focus();
    for (const item of work.querySelectorAll("button, select")) item.disabled = true;
    try {
      const fresh = await post(`${PATH}/${action}`, { id: data.id, ...body });
      if (current !== data) return;
      if (!valid(fresh)) throw new Error("Could not read the answer.");
      draw(fresh);
    } catch (problem) {
      if (current !== data) return;
      clear();
      setText(error, problem.network ? "No reply. The click may have worked. Check the latest state before trying again." : problem.message);
    } finally {
      busy = refresh.disabled = false;
      if (shown) poll.start();
    }
  }

  function draw(data, rows) {
    const { check, question, state } = data;
    setText(note, [check, STATES[state]].filter(Boolean).join(" · "));
    const lines = data.lines.join("\n");
    privatePart.hidden = !lines;
    if (lines !== directions.textContent || question?.id !== current?.question?.id) {
      setText(directions, lines);
      directions.scrollTop = directions.scrollHeight;
    }
    if (!active(data)) poll.stop();
    // A steady question must keep keyboard focus and a report must keep its selection.
    const available = (Array.isArray(rows?.browser) ? rows.browser : []).filter((row) => row?.id && !row.default && row.id !== "default" && row.enabled !== false);
    const key = active(data) ? JSON.stringify([data.id, state, question])
      : JSON.stringify([data, Boolean(rows), available.map(({ id, label }) => [id, label])]);
    if (!busy && current && drawn === key) return;
    drawn = key;
    confirmation?.close();
    remember(data.report);
    current = data;
    const focused = work.contains(document.activeElement);
    if (active(data)) {
      const stop = button("Stop check", () => send(data, "cancel", {}), "btn-danger");
      fill(work, state === "asking" ? [el("h4", { id: "live-question", "aria-live": "polite", text: question.text }),
        el("div", { class: "toolbar toolbar-gap", role: "group", "aria-labelledby": "live-question" },
          question.choices.map(({ label, value }) => button(label, () => send(data, "answer", { question: question.id, answer: value })))),
        el("p", { class: "inline-note", text: "Each question waits up to 15 minutes. If you’re not sure, say so." })] : null,
      el("div", { class: "toolbar toolbar-gap" }, state === "stopping" ? null : stop,
        el("span", { class: "inline-note", text: "Hiding doesn’t stop the check. Messages already on their way may still count." })));
    } else {
      fill(work, check === "restart" && state === "done" && data.restart_ready === true ? el("p", { text: AGAIN }) : null,
        words(data.report) ? report(data.report) : null,
        state !== "idle" ? el("p", { text: FINISH }) : null,
        rows ? picker(data, available) : el("p", { class: "inline-note", text: "Refresh to read the accounts before starting another check." }));
    }
    if (focused && shown) title.focus();
  }

  function picker(data, available) {
    const step = el("select", { class: "select", id: "live-step" }, data.checks.map(({ name, title }) => option(name, `${name}: ${title}`)));
    const account = el("select", { class: "select", id: "live-second" }, option("", "Automatic"), available.map(({ id, label }) => option(id, label || id)));
    step.value = data.checks.some(({ name }) => name === selected) ? selected : data.checks[0].name;
    account.value = available.some(({ id }) => id === second) ? second : "";
    const hint = el("p", { role: "status" });
    const review = button("Review check", () => {
      const check = step.value;
      const other = check === "code" ? null : available.find((row) => row.id === account.value);
      const title = data.checks.find((item) => item.name === check)?.title;
      if (!title || data !== current || busy) return;
      confirmation = openDialog(`Start ${check}?`, ({ close }) => {
        const cancel = button("Cancel", close);
        const start = button("Start check", () => {
          close();
          send(data, "start", { check, confirm: true, second: other?.id });
        }, "btn-primary");
        return { focus: cancel, actions: [cancel, start], body: [el("p", {}, el("strong", { text: title })),
          check !== "code" ? el("p", { class: "mono", text: `Account 1: default · Account 2: ${other ? other.label || other.id : "automatic"}` }) : null,
          el("p", { class: "callout", text: data.terms }), el("p", { text: guidance(check) }),
          el("p", { text: "You’ll be asked before sending messages. Retries can use more of your allowance. Results are saved on the proxy computer." })] };
      });
    }, "btn-primary");
    function update() {
      selected = step.value;
      second = account.value;
      account.disabled = selected === "code";
      setText(hint, guidance(selected));
    }
    step.addEventListener("change", update);
    account.addEventListener("change", update);
    update();
    return el("div", { class: "live-picker" },
      el("p", { text: "For two logins, add a browser account in Accounts. Keep the default (account 1) first in their group." }),
      el("div", { class: "live-fields" }, field("Check", step).node, field("Account 2", account, "Choose one if you added several.").node),
      hint, review);
  }

  return { entry, panel, show, hide, serverChanged, busy: () => busy || active(current), hasReport: () => Boolean(kept.length || words(current?.report)) };
}
