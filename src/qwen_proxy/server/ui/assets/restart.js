// The restart from the page, which the Qwen Proxy app does: the bar that names the saved settings waiting for one, the
// button on the Overview, the wait until the server answers again, and what a failed start put back.

import { get, post, session } from "./api.js";
import { el, fill, setText, fmtTime, fmtFull, poller, dashboardVisible, watchDashboard } from "./dom.js";
import { openDialog } from "./dialog.js";
import { icon } from "./icons.js";
import { register } from "./palette.js";
import { shownValue } from "./settings.js";

const LOOK_MS = 1000;
const LOST_LOOK_MS = 5000;
// A server that hangs is ended after 30 s and then started again with the old settings: two minutes at the most.
const LOST_MS = 120000;
// Longer than the server waits for the app's yes: one that still runs then was not restarted.
const REFUSED_MS = 15000;

const ICON_SAYS = "Look at the Qwen Proxy icon (menu bar on a Mac, notification area on Windows): it says why. Start there tries again.";

/** The server's sentence with its address as a link. */
export function withLink({ url, message }) {
  const at = /^https?:\/\//.test(url ?? "") ? message.indexOf(url) : -1;
  return at < 0 ? [message] : [message.slice(0, at), el("a", { href: url, text: url }), message.slice(at + url.length)];
}

/** `spec`: its row of GET /settings, for the values as that row shows them. */
function putBackLine({ secret, refused, back, why }, spec) {
  if (secret && refused) return `a new value was put back; type it again to use it. ${why}`;
  const shown = (value) => (spec ? shownValue(spec, value) : value || "the default");
  return `${shown(refused)} was refused, it is ${shown(back)} again. ${why}`;
}

/** One sentence for browser accounts and Qwen Code: a Chrome that somebody opened by hand stays, and only that. */
function signInCost(labels) {
  if (!labels?.length) return null;
  const [many, it] = labels.length > 1 ? [`${labels.length} sign-ins are`, "them"] : ["A sign-in is", "it"];
  return `${many} under way (${labels.join(", ")}). A restart cancels ${it} and closes every Chrome that qwen-proxy started. Sign in again afterwards.`;
}

// Stands among the names of what is lost when a tab could not say.
const UNKNOWN = "?";

/** What a reload loses, in sentences; `lead` comes before the names. */
function lossText(names, lead) {
  const known = names.filter((name) => name !== UNKNOWN);
  return [known.length ? `${lead} ${known.join(", ")}.` : null,
    names.includes(UNKNOWN) ? "This page could not check for unsaved input. Anything typed and not saved is lost when it reloads." : null].filter(Boolean);
}

/**
 * `unsaved`: one question per place, each giving the names (or one, or nothing) of what a reload of the page would lose.
 * `cleaning()`, `retitling()`, `checking()`: work this page knows of that GET /control does not list.
 */
export function createRestart(slot, { openSettings, unsaved, cleaning, retitling = () => false, checking = () => false, onReturn = () => false }) {
  let data = null; // GET /control
  let absent = false; // an older server
  let reads = 0;
  let phase = ""; // "waiting" for the new server, "lost" after two minutes of that, "back" when only the reload is left
  let since = 0;
  let after = null;
  let agreed = [];
  let asking = false;
  let installing = false;
  let question = null;
  let said = "";
  let unreached = false; // `said` is that nothing answered, which the next answer ends
  let dismissed = "";
  let specs = null; // the rows of GET /settings by key, read for what was put back
  let specsFor = "";
  const listeners = new Set();

  const restartButton = (className) => el("button", { class: className, type: "button", text: "Restart now", onclick: ask });

  const barTitle = el("strong");
  const barLabels = el("span");
  const barNote = el("span", { class: "banner-note" });
  const barButton = restartButton("btn btn-primary btn-sm");
  const dismissButton = el("button", { class: "btn btn-sm", type: "button", text: "Dismiss", onclick() {
    dismissed = waitingKey();
    draw();
  } });
  const bar = el("div", { class: "banner banner-plain" }, el("span", { class: "banner-icon" }, icon("refresh", { size: 18 })),
    el("div", { class: "banner-text" }, barTitle, barLabels, barNote), el("div", { class: "banner-actions" }, barButton, dismissButton));

  const progressIcon = el("span", { class: "banner-icon" });
  const progressText = el("div", { class: "banner-text" });
  const reloadButton = el("button", { class: "btn btn-primary btn-sm", type: "button", text: "Reload", onclick: () => location.reload() });
  const progress = el("div", { class: "banner" }, progressIcon, progressText, reloadButton);

  const putTitle = el("strong");
  const putRows = el("ul", { class: "put-back" });
  const putNote = el("span", { class: "banner-note" });
  const putBack = el("div", { class: "banner banner-warn" }, el("span", { class: "banner-icon" }, icon("alert", { size: 18 })),
    el("div", { class: "banner-text" }, putTitle, putRows, putNote),
    el("div", { class: "banner-actions" }, el("button", { class: "btn btn-sm", type: "button", text: "OK", onclick: seen })));

  const overviewButton = restartButton("btn btn-sm");
  const overviewNote = el("p", { class: "inline-note restart-note", "aria-live": "polite" });

  const waitingKey = () => JSON.stringify(data?.waiting ?? []);
  const under = () => phase === "waiting" || phase === "lost";
  const possible = () => !phase && !installing && Boolean(data?.restart.possible);
  // One tab that fails must not take the restart away, nor the answers of the others.
  const answer = (question, otherwise) => {
    try {
      return question();
    } catch (error) {
      console.error("restart: a tab could not say what a restart costs", error);
      return otherwise;
    }
  };
  const lost = () => [...new Set(unsaved.flatMap((question) => answer(question, UNKNOWN) || []))];

  // Two different edits can have the same name, for example both on the local model form.
  document.addEventListener("input", () => { if (under()) agreed = []; });

  // ---- drawing ----

  function drawProgress() {
    const names = phase === "back" ? lost() : [];
    const key = JSON.stringify([phase, after, names]);
    if (progress.dataset.key === key) return; // a poll must not take the focus off the link
    progress.dataset.key = key;
    progress.className = `banner ${phase === "lost" ? "banner-bad" : "banner-plain"}`;
    fill(progressIcon, phase === "waiting" ? el("span", { class: "spinner", "aria-hidden": "true" }) : icon(phase === "lost" ? "alert" : "check", { size: 18 }));
    reloadButton.hidden = phase !== "back";
    const title = (text) => [el("strong", { text }), " "];
    if (phase === "back") {
      fill(progressText, title("qwen-proxy has restarted."), "Reload this page to go on.",
        lossText(names, "Not saved yet, and lost with the reload:").map((text) => ` ${text}`));
    } else if (phase === "waiting") {
      fill(progressText, title("Restarting…"), after?.moves ? withLink(after) : "This usually takes 5 to 15 seconds. The page then reloads by itself.");
    } else if (after?.moves) {
      fill(progressText, title("qwen-proxy is no longer at this address."), withLink(after), after.url ? ` If that does not open: ${ICON_SAYS}` : null);
    } else fill(progressText, title("qwen-proxy did not come back."), ICON_SAYS);
  }

  async function learn(rows) {
    const key = JSON.stringify(rows.map((row) => row.key));
    if (specsFor === key) return;
    specsFor = key;
    try {
      const data = await get("/settings");
      specs = new Map(data.groups.flatMap((group) => group.settings ?? []).map((s) => [s.key, s]));
    } catch {
      return; // the values as they came
    }
    draw();
  }

  function drawPutBack(rows) {
    learn(rows);
    const key = JSON.stringify([rows, Boolean(specs)]);
    if (putBack.dataset.key === key) return;
    putBack.dataset.key = key;
    setText(putTitle, rows.length === 1 ? "qwen-proxy did not start with a new setting, so it was put back."
      : "qwen-proxy did not start with new settings, so they were put back.");
    setText(putNote, "");
    fill(putRows, rows.map((row) => el("li", {}, el("strong", { text: `${row.label}: ` }), putBackLine(row, specs?.get(row.key)), " ",
      el("span", { class: "banner-sub num", title: fmtFull(row.at), text: `(${fmtTime(row.at)})` }), " ",
      el("button", { class: "btn-link", type: "button", text: "Open the setting", "aria-label": `Open the setting ${row.label}`, onclick: () => openSettings(row.key) }))));
  }

  function draw() {
    const can = possible();
    const waiting = data?.waiting ?? [];
    const rows = data?.put_back ?? [];
    const named = !phase && !installing && waiting.length > 0 && (can || dismissed !== waitingKey());
    const note = can ? said : data?.restart.message ?? "";
    setText(barTitle, waiting.length === 1 ? "1 change waits for a restart" : `${waiting.length} changes wait for a restart`);
    setText(barLabels, `: ${waiting.map((row) => row.label).join(", ")}`);
    setText(barNote, note);
    barButton.hidden = !can;
    dismissButton.hidden = can;
    if (phase) drawProgress();
    if (rows.length) drawPutBack(rows);
    const shown = [rows.length && putBack, phase && progress, named && bar].filter(Boolean);
    if (shown.length !== slot.children.length || shown.some((node, index) => node !== slot.children[index])) slot.replaceChildren(...shown);
    overviewButton.hidden = !can || waiting.length > 0;
    setText(overviewNote, named || phase ? "" : note);
    for (const listener of listeners) listener();
  }

  /** Bring what draw() said last into view: the button that asked can be far down in Settings or on the Overview. */
  function show() {
    (overviewNote.textContent ? overviewNote : slot).scrollIntoView({ block: "center" });
  }

  // ---- reading ----

  function take(fresh) {
    if (installing) return;
    if (!fresh.id || !fresh.restart) {
      absent = true;
      data = null;
    } else {
      if (!data) register({ id: "restart", group: "Server", label: "Restart qwen-proxy", iconName: "refresh", keywords: "reboot settings apply", run: fromPalette });
      if (unreached || fresh.id !== data?.id) said = "";
      unreached = false;
      data = fresh;
      if (fresh.restart.under_way && !phase) return wait(); // another tab or device asked for it
    }
    draw();
  }

  /** Part of the page's heartbeat, and once after a setting is saved. */
  async function read() {
    if (absent || installing || under()) return;
    const own = ++reads;
    try {
      const fresh = await get("/control");
      if (own === reads && !under()) take(fresh);
    } catch (error) {
      if (error.status === 404) take({});
    }
  }

  // ---- restarting ----

  function wait() {
    phase = "waiting";
    since = Date.now();
    after = data.after;
    said = "";
    question?.close();
    draw();
    if (dashboardVisible()) looking.start();
  }

  function stopWaiting(text) {
    phase = "";
    said = text;
    looking.stop();
    draw();
    show();
    if (document.activeElement === document.body) (barButton.isConnected ? barButton : overviewButton).focus({ preventScroll: true });
  }

  function lose() {
    if (phase !== "waiting") return;
    phase = "lost";
    draw();
  }

  async function look() {
    let fresh;
    try {
      fresh = await get("/control", { timeout: 5000 });
    } catch (error) {
      if (error.status === 404) fresh = {}; // an older version, or the dashboard is switched off now
      else {
        if (Date.now() - since >= LOST_MS) lose();
        return;
      }
    }
    if (!under()) return;
    if (fresh.id === data.id) {
      if (!fresh.restart.under_way && Date.now() - since >= REFUSED_MS) stopWaiting("qwen-proxy was not restarted.");
      return;
    }
    try {
      await session(true); // the old token died with the old server
    } catch (error) {
      if (error.status === 404) lose(); // there is no page to reload
      return;
    }
    looking.stop();
    // A check can finish again under the same label while the server is going away.
    if (!answer(onReturn, true) && lost().every((name) => agreed.includes(name))) location.reload();
    else {
      phase = "back";
      take(fresh);
    }
  }
  const looking = poller(look, () => (phase === "lost" ? LOST_LOOK_MS : LOOK_MS));
  watchDashboard((visible) => {
    if (!visible) looking.stop();
    else if (under()) looking.start();
  });

  async function send() {
    agreed = lost();
    wait();
    show();
    try {
      const accepted = await post("/control/restart", { id: data.id });
      if (!under()) return;
      after = accepted.after ?? after;
      draw();
    } catch (error) {
      // A connection that broke can still mean a restart.
      if (error.network || !under()) return;
      stopWaiting(error.message);
      await read(); // it may be another start by now, or have no button any more
      if (phase) return;
      said = error.message;
      draw();
    }
  }

  async function ask() {
    if (asking || phase || installing || !data) return;
    asking = true;
    const known = data.id;
    try {
      reads++;
      said = "";
      const fresh = await get("/control");
      take(fresh);
      if (phase) return;
      if (fresh.id !== known) said = "qwen-proxy was restarted since this page last looked.";
      if (!said && possible()) return confirm();
    } catch (error) {
      said = error.message;
      unreached = Boolean(error.network);
    } finally {
      asking = false;
    }
    draw();
    show();
  }

  function interruptions(unknown = true) {
    return [
      answer(cleaning, unknown) ? "Old chats are being deleted. That stops, and the ones not deleted yet stay." : null,
      answer(retitling, unknown) ? "Chats are being renamed. Restarting can interrupt this and lose the results. Check titles at Qwen before trying again." : null,
      answer(checking, unknown) ? "A live check may still be running. Restarting stops it. See Live check on the Overview." : null,
    ].filter(Boolean);
  }

  /** Asks first when it costs something. */
  function confirm() {
    const running = data.running_requests;
    const costs = [
      running > 1 ? `${running} replies are running. They have 2 seconds, then they are cut off.`
        : running ? "1 reply is running. It has 2 seconds, then it is cut off." : null,
      signInCost(data.signing_in),
      ...interruptions(false),
      data.after && (data.after.moves || !data.after.url) ? data.after.message : null,
      ...lossText(lost(), "The page reloads. Not saved yet, and lost then:"),
    ].filter(Boolean);
    if (!costs.length) {
      send();
      return;
    }
    openDialog("Restart qwen-proxy?", (dlg) => {
      question = dlg;
      dlg.dialog.addEventListener("close", () => { question = null; });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const go = el("button", { class: "btn btn-primary", type: "button", text: "Restart now", onclick() {
        dlg.close();
        if (possible()) send();
      } });
      return { body: costs.map((text) => el("p", { class: "restart-cost", text })), actions: [cancel, go], focus: cancel };
    });
  }

  function fromPalette() {
    if (!data?.waiting.length && !phase) location.hash = "status"; // where the button is, and why there may be none
    ask();
  }

  async function seen() {
    try {
      const fresh = await post("/control/put-back/seen");
      reads++;
      if (under()) return;
      take(fresh);
      if (document.activeElement === document.body) document.getElementById("main")?.focus({ preventScroll: true });
    } catch (error) {
      setText(putNote, error.message);
    }
  }

  return {
    read, ask, under, possible, onReturn,
    replacing: () => installing || Boolean(phase),
    busy: () => Boolean(phase || asking || question?.dialog.open),
    installing(value) {
      installing = value;
      reads++;
      draw();
    },
    interruptions,
    losses: () => lossText(lost(), "Lost on reload:").join(" "),
    overview: [el("span", { class: "spacer" }), overviewButton, overviewNote],
    onChange: (listener) => listeners.add(listener),
  };
}
