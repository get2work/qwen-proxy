// Accounts tab: the Qwen accounts with their state and limits, the groups that let them stand in for each other, and the
// recent moves. Adding, signing in and removing need a terminal (they open Chrome): the page gives the exact command.

import { get, put, patch, del, seg } from "./api.js";
import { el, setText, stateBox, badge, none, toggle, copyButton, poller, fmtTime, fmtFull, fill } from "./dom.js";
import { openDialog, field } from "./dialog.js";
import { icon } from "./icons.js";
import { clockText, untilText, liveText, pauseLive, resumeLive } from "./limits.js";
import { DEFAULT, ROTATE, eventText, learn, nameOf, noteText } from "./rotation.js";

const POLL_MS = 15000;
const MOVE_KEPT_MS = 600000; // a request that ended this long ago and is not in the log will not turn up there
// accounts._LABEL, for accounts and groups.
const LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,38}[A-Za-z0-9._-])?$/;
const LABEL_RULE = "1 to 40 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit.";
const TERMS = "Using several accounts may be against Qwen's terms, and Qwen could restrict or close any of them, the default one included. "
  + "qwen-proxy cannot tell you whether it is allowed for you.";

const KINDS = ["browser", "code"];
const ORDER_TITLE = { browser: "Web chats, in order of use", code: "Qwen Code, in order of use" };
// Limits that stop the whole account; the others leave it usable.
const WHOLE = new Set(["chat", "captcha", "block", "code_quota", "code_rate"]);
const LIMIT = {
  __proto__: null, chat: "Chat limit reached", upload: "Daily upload limit reached", block: "Blocked by Qwen",
  code_quota: "Weekly Qwen Code limit used up", code_rate: "Qwen Code rate limit reached",
  captcha: "A captcha waits for you in its Chrome", reserve: "Qwen Code reserve reached (code/ models still work)",
};
const CAPTCHA = {
  __proto__: null, never: "On a captcha a turn does not move, it waits for you.",
  wait: "On a captcha a turn waits up to 3 minutes for you, then moves.", now: "On a captcha a turn moves at once.",
};

const listOf = (value) => (Array.isArray(value) ? value.filter((item) => item !== null && item !== undefined) : []);
const rowsOf = (value) => listOf(value).filter((item) => typeof item === "object");
// Most people never use Qwen Code: without a login the default account for it is not a problem to solve.
const unusedCode = (account) => Boolean(account.default) && account.logged_in === false;
const limitsOf = (account) => (unusedCode(account) ? [] : rowsOf(account.limits));
const groupBody = (group) => ({ browser: listOf(group.browser), code: listOf(group.code), projects: listOf(group.projects), other_projects: Boolean(group.other_projects) });
const quoted = (name) => (/\s/.test(name) ? `"${name}"` : name);

/** [words, badge kind] for an account, the state that stops it first. */
export function accountState(account) {
  if (account.enabled === false) return ["off", "outline"];
  if (account.running === false) return ["Chrome not running", "outline"];
  const signedIn = "logged_in" in account ? account.logged_in : account.signed_in;
  if (unusedCode(account)) return ["not logged in", "outline"];
  if (signedIn === false) return ["needs sign-in", "warn"];
  if (signedIn !== true && account.login_problem) return ["sign-in not confirmed", "warn"];
  const limits = limitsOf(account);
  const whole = limits.filter((limit) => WHOLE.has(limit.kind));
  if (whole.length) {
    if (whole.every((limit) => limit.kind === "captcha")) return ["captcha waiting", "warn"];
    const ends = whole.map((limit) => Date.parse(limit.until));
    return [ends.some(Number.isNaN) ? "limited" : `limited until ${clockText(Math.max(...ends))}`, "bad"];
  }
  if (limits.length) return ["partly limited", "warn"];
  return signedIn === true ? ["ready", "ok"] : ["not checked yet", "outline"];
}

/** "qwen4-max limit reached, back at 20:00 (3h 10m)". */
export function limitText(limit, now = Date.now()) {
  const what = limit.kind === "model" ? `${limit.model ?? "A model's"} limit reached` : LIMIT[limit.kind] ?? `Limit: ${limit.kind ?? "unknown"}`;
  const until = untilText(limit.until, now);
  if (until === null) return limit.kind === "captcha" ? what : `${what}, back time unknown`;
  return until === "now" ? `${what}, over about now` : `${what}, back at ${clockText(limit.until, now)} (${until})`;
}

/** Why Qwen's answer to who is signed in there is missing, or null. The default account's chats go on without it. */
export function problemText(account) {
  if (account.enabled === false || !account.login_problem) return null;
  if (account.default) return `${account.login_problem}. Its chats go on; an added account with the same login goes unnoticed until this works.`;
  return `${account.login_problem}.${account.signed_in === false ? "" : " Its sign-in may be fine: the next request asks again."}`;
}

/** What is known about whose Qwen login a Qwen Code account has, in one sentence. */
export function loginText(account) {
  const open = account.logged_in && account.verified === false;
  if (!account.linked_browser) return `Not linked to a browser account${open ? "; Qwen has not confirmed yet whose login it is" : ""}`;
  const twin = nameOf(account.linked_browser);
  return account.verified ? `Same Qwen login as ${twin}` : `Added as the same Qwen login as ${twin}${open ? ", which Qwen has not confirmed yet" : ""}`;
}

function command(text, label = "Copy the command") {
  return el("div", { class: "mlx-command" }, el("code", { class: "mono", text }), copyButton(text, label));
}

/** The commands for a new account, for the label typed in; the browser one first, since most need nothing else. */
function addSteps() {
  const name = el("input", { class: "input", autocomplete: "off", spellcheck: "false", value: "work", "data-key": "new-name" });
  const f = field("Name of the new account", name, LABEL_RULE);
  const steps = el("div", { class: "account-steps" });
  let shown = "";
  function update() {
    const label = name.value.trim();
    const ok = LABEL.test(label) && label.toLowerCase() !== DEFAULT;
    f.set(ok ? "" : label.toLowerCase() === DEFAULT ? "default is the name of the account you already have." : `A name has ${LABEL_RULE}`);
    if (!ok || label === shown) return;
    shown = label;
    const code = quoted(`${label.slice(0, 35)}-code`);
    fill(steps,
      el("p", { text: "Opens a new Chrome window. Sign in there to the other Qwen account:" }),
      command(`qwen-proxy accounts add browser ${quoted(label)}`),
      el("p", { text: "Only if you also want Qwen Code on that account:" }),
      command(`qwen-proxy accounts add code ${code} --link ${quoted(label)}`),
      command(`qwen-proxy accounts login ${code}`));
  }
  name.addEventListener("input", update);
  update();
  return { node: el("div", { class: "account-add" }, f.node, steps), focus: name };
}

export function createAccounts(panel, { openSettings = null } = {}) {
  const updated = el("span", { class: "muted small num" });
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: () => load({ asked: true }) });
  const add = el("button", { class: "btn", type: "button", text: "Add account", hidden: true, "data-key": "add", "aria-haspopup": "dialog", onclick: openAdd });
  const message = el("div", { class: "inline-note toolbar-gap", role: "status" });
  const notice = el("div", { class: "callout", role: "status", hidden: true });
  const state = stateBox();
  const content = el("div", { hidden: true });
  panel.append(
    el("div", { class: "panel-head" },
      el("div", { class: "panel-title" }, el("h2", { text: "Accounts" }),
        el("p", { class: "panel-sub", text: "Your Qwen accounts, and which of them stand in for each other." })),
      el("span", { class: "spacer" }), updated, el("div", { class: "toolbar" }, add, refresh)),
    message, notice, state.node, content);

  let data = null;
  let drawn = "";
  let saving = 0; // changes under way
  let answered = 0; // changes that were answered, also with a refusal
  let reads = 0;
  let shownRead = 0; // the latest read that is drawn
  let problem = null; // { key, text }: a refused change, shown where it was made
  const projects = new Map(); // request id -> its project, for the moves

  // ---- pieces ----

  const all = (kind) => rowsOf(data[kind]).filter((account) => account.id);
  const groups = () => rowsOf(data.groups).filter((group) => group.name);
  const alone = () => !groups().length && !KINDS.some((kind) => all(kind).some((account) => !account.default));
  const accountOf = (kind, id) => all(kind).find((account) => account.id === id);
  // Whether a group has a second account that is on, as rotation.moving_groups says it.
  const canMove = () => groups().some((group) => KINDS.some((kind) => listOf(group[kind]).filter((id) => accountOf(kind, id)?.enabled).length > 1));
  const errorFor = (key) => (problem?.key === key ? el("div", { class: "inline-error", role: "alert", text: problem.text }) : null);

  function todo(kind, account) {
    const [words] = accountState(account);
    if (words === "needs sign-in") {
      return [el("p", { text: "Sign in from a terminal:" }),
        command(account.default ? "qwen-proxy warmup" : `qwen-proxy accounts login ${account.id}`)];
    }
    if (words === "not logged in") return [el("p", { text: "Only needed to use Qwen Code through qwen-proxy:" }), command("qwen-proxy code login")];
    if (words === "Chrome not running") {
      return [el("p", { text: "To open it from a terminal:" }),
        command(account.default ? "qwen-proxy warmup" : `qwen-proxy accounts login ${account.id}`)];
    }
    return null;
  }

  function accountCard(kind, account) {
    const key = `${kind}:${account.id}`;
    const name = account.label ?? account.id;
    const isDefault = Boolean(account.default);
    const enabled = isDefault ? null : toggle(`Use ${name}`, account.enabled !== false, () => switchAccount(kind, account, enabled.checked), { "data-key": `${key}:on`, disabled: saving > 0 });
    const facts = [
      account.group ? `Group ${account.group}` : groups().length ? "In no group" : null,
      isDefault && !alone() ? "Your first login, always on" : null,
      kind === "code" && !isDefault ? loginText(account) : null,
      typeof account.weekly_left_pct === "number" ? `Weekly Agent limit: ${Math.round(account.weekly_left_pct)}% left, as Qwen reports it` : null,
    ];
    const limits = limitsOf(account);
    const steps = todo(kind, account);
    const doubt = problemText(account);
    const error = errorFor(key);
    return el("article", { class: `server${account.enabled === false ? " is-disabled" : ""}`, tabindex: "-1", "aria-label": `Account ${name}` },
      el("div", { class: "server-head" },
        el("div", { class: "server-title" }, el("h4", { class: "server-name", text: name }), badge(...accountState(account))),
        isDefault ? null : el("div", { class: "server-side" },
          el("label", { class: "check" }, enabled, el("span", { class: "small", text: account.enabled === false ? "Off" : "On" })),
          accountState(account)[0] === "not checked yet" ? el("button", { class: "btn btn-small", type: "button", text: "Sign in", "aria-label": `Sign in to ${name}`, "data-key": `${key}:login`, onclick: () => openLogin(account) }) : null,
          el("button", { class: "btn btn-small", type: "button", text: "Rename", "aria-label": `Rename ${name}`, "data-key": `${key}:rename`, onclick: () => openRename(kind, account) }),
          el("button", { class: "btn btn-small", type: "button", text: "Remove", "aria-label": `Remove ${name}`, "data-key": `${key}:remove`, onclick: () => openRemove(kind, account) })),
        el("div", { class: "server-meta" }, facts.map((fact) => fact && el("span", { text: fact })),
          isDefault ? null : el("span", { class: "mono", text: account.id }))),
      limits.length || doubt || steps || error ? el("div", { class: "server-body account-body" },
        doubt && el("p", { text: doubt[0].toUpperCase() + doubt.slice(1) }),
        limits.length ? el("ul", { class: "account-limits" }, limits.map((limit) => el("li", {},
          liveText((now) => limitText(limit, now))))) : null,
        steps, error) : null);
  }

  function accountColumn(kind, title, list) {
    return el("section", { "aria-label": title }, el("h3", { class: "account-heading", text: title }),
      list.length ? el("div", { class: "servers" }, list.map((account) => accountCard(kind, account))) : el("p", { class: "muted small", text: "None reported." }));
  }

  function orderList(group, kind) {
    const ids = listOf(group[kind]);
    if (!ids.length) return el("div", {}, el("h5", { class: "subhead", text: ORDER_TITLE[kind] }), none("no account"));
    return el("div", {}, el("h5", { class: "subhead", text: ORDER_TITLE[kind] }), el("ol", { class: "order-list" }, ids.map((id, index) => {
      const account = accountOf(kind, id);
      const name = nameOf(id);
      const button = (step, word, iconName, off) => el("button", { class: "icon-btn icon-btn-sm", type: "button", disabled: off || saving > 0, "data-key": `${group.name}:${kind}:${id}:${word}`,
        "aria-label": `Move ${name} ${word}`, title: `Move ${word}`, onclick: () => reorder(group, kind, index, step) }, icon(iconName, { size: 16 }));
      return el("li", {}, el("span", { class: "order-n num", "aria-hidden": "true", text: index + 1 }), el("span", { class: "order-name", text: name }),
        account ? badge(...accountState(account)) : badge("removed", "outline"),
        ids.length > 1 ? el("span", { class: "order-move" }, button(-1, "up", "up", index === 0), button(1, "down", "down", index === ids.length - 1)) : null);
    })));
  }

  function groupCard(group) {
    const key = `group:${group.name}`;
    const names = listOf(group.projects);
    return el("article", { class: "server", tabindex: "-1", "aria-label": `Group ${group.name}` },
      el("div", { class: "server-head" },
        el("div", { class: "server-title" }, el("h4", { class: "server-name", text: group.name })),
        el("div", { class: "server-side" },
          el("button", { class: "btn btn-small", type: "button", text: "Edit", "aria-label": `Edit group ${group.name}`, "data-key": `${key}:edit`, onclick: () => openGroup(group) }),
          el("button", { class: "btn btn-small btn-danger", type: "button", text: "Delete", "aria-label": `Delete group ${group.name}`, "data-key": `${key}:delete`, onclick: () => openDelete(group) }))),
      el("div", { class: "server-body" },
        errorFor(key),
        el("div", { class: "group-orders" }, KINDS.map((kind) => orderList(group, kind))),
        el("h5", { class: "subhead", text: "Projects" }),
        names.length || group.other_projects
          ? el("div", { class: "chips" }, names.map((name) => badge(name, "outline")),
            group.other_projects ? badge("every project in no other group", "accent") : null)
          : none("No project uses this group yet.")));
  }

  function rotationLine() {
    const rules = data.rotation;
    if (!rules || typeof rules !== "object") return null;
    const events = listOf(rules.events).map(eventText);
    const words = !rules.on ? "A turn that meets a limit fails there, even when another account of its group is free."
      : !canMove() ? "No group has a second account that is on, so no turn moves."
      : [`A turn goes to the next account of its group at: ${events.join(", ") || "nothing yet"}.`, CAPTCHA[rules.captcha],
        rules.order === "least_used" ? "New conversations start on the least used account." : null,
        rules.return ? "A conversation goes back to the group's first account once that works again." : null,
        "Using several accounts to get past limits may break Qwen's terms."].filter(Boolean).join(" ");
    return el("div", { class: "rotation-line card" },
      el("div", { class: "rotation-head" }, el("strong", { text: "Moving at a limit" }), rules.on ? badge("on", "ok") : badge("off", "outline")),
      el("p", { text: words }),
      openSettings ? el("button", { class: "btn-link", type: "button", text: rules.on ? "Change it or switch it off in Settings" : "Change it in Settings", "data-key": "settings", onclick: () => openSettings(ROTATE) }) : null);
  }

  function solo() {
    return el("section", { class: "card section", "aria-labelledby": "second-account" },
      el("h3", { id: "second-account", text: "One account is all you need" }),
      el("p", { class: "lead", text: "Everything runs on it, and nothing here needs setting up. With a second Qwen account you can keep projects apart, or let one account take over when the other meets a limit." }),
      el("p", { class: "callout", role: "note", text: TERMS }),
      el("h4", { class: "account-heading", text: "Add a second account from a terminal" }),
      steps.node,
      el("p", { class: "muted small account-after", text: "It then shows up here, and you can put both accounts in a group." }));
  }
  const steps = addSteps(); // once: a poll must not clear what is typed

  function moveItem(entry) {
    const what = entry.project ?? projects.get(entry.request_id) ?? entry.model ?? "A turn";
    return el("li", {},
      el("time", { class: "num muted", datetime: entry.time ?? "", title: fmtFull(entry.time), text: clockText(entry.time) || "time unknown" }),
      el("span", {}, el("strong", { text: what }), ` moved from ${nameOf(entry.from)} to ${nameOf(entry.to)}: ${eventText(entry.reason ?? entry.event)}`,
        entry.note ? el("span", { class: "cell-sub", text: noteText(entry.note) }) : null));
  }

  function sections() {
    if (data.error && !data.configured) {
      // Not about the file: this caller may not see the added accounts.
      return [el("div", { class: "callout", role: "note", text: `${String(data.error).charAt(0).toUpperCase()}${String(data.error).slice(1)}` }), columns()];
    }
    if (data.error) {
      return [el("div", { class: "state state-error", role: "alert" },
        el("div", { class: "state-title" }, icon("alert", { size: 16 }), " accounts.json cannot be used"),
        el("div", { class: "state-text", text: data.error }),
        el("div", { class: "state-text", text: "Fix the file, or delete it and restart qwen-proxy to go on without added accounts. Nothing can be changed here until then." })),
      columns()];
    }
    const moves = rowsOf(data.moves);
    add.hidden = alone();
    const recent = moves.length || !alone() ? el("section", { class: "section", "aria-labelledby": "account-moves" },
      el("h3", { id: "account-moves", text: "Recent moves" }),
      moves.length ? el("ul", { class: "move-list card" }, moves.map(moveItem)) : el("p", { class: "muted small", text: "None since qwen-proxy started." })) : null;
    if (alone()) return [columns(), solo(), recent];
    return [rotationLine(), columns(),
      el("section", { class: "section", "aria-labelledby": "account-groups" },
        el("div", { class: "section-head" }, el("h3", { id: "account-groups", text: "Groups" }), el("span", { class: "spacer" }),
          el("button", { class: "btn btn-small btn-primary", type: "button", text: "New group", "data-key": "new-group", onclick: () => openGroup(null) })),
        el("p", { class: "lead small", text: "What a project sends goes only to the accounts of its group, the first one first." }),
        groups().length ? el("div", { class: "servers" }, groups().map(groupCard))
          : el("div", { class: "state" }, el("div", { class: "state-title", text: "No groups yet" }),
            el("div", { class: "state-text", text: "Until you make one, an added account answers only requests that name it (X-Qwen-Account), and nothing moves to it." }))),
      recent];
  }

  function columns() {
    const code = alone() ? all("code").filter((account) => !unusedCode(account)) : all("code");
    return el("div", { class: `account-columns${code.length ? "" : " is-single"}` },
      accountColumn("browser", "Browser accounts", all("browser")),
      code.length ? accountColumn("code", "Qwen Code accounts", code) : null);
  }

  // ---- drawing ----

  function render() {
    learn(data);
    const shape = JSON.stringify([data, problem, saving > 0, rowsOf(data.moves).map((entry) => projects.get(entry.request_id) ?? null)]);
    if (shape === drawn) return;
    drawn = shape;
    // The rows are rebuilt: the control that had the focus gets it back.
    const key = content.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    add.hidden = Boolean(data.error);
    fill(content, sections());
    if (key) focusOn(key);
  }

  function focusOn(key) {
    const node = [...content.querySelectorAll("[data-key]")].find((item) => item.dataset.key === key);
    if (!node) return;
    if (!node.disabled) return node.focus();
    // At the end of the order one of the two buttons is off: the other one keeps the place. While a change is saved
    // every control is: then their card does.
    const other = [...node.parentElement.querySelectorAll("button")].find((button) => !button.disabled);
    (other ?? node.closest("article")).focus({ preventScroll: true });
  }

  function show(next) {
    data = next;
    render();
    state.hide();
    content.hidden = false;
    setText(updated, `Updated ${fmtTime(new Date())}`);
  }

  /** Reads which projects the moves were about; the page does not wait for it. */
  async function findProjects(moves) {
    const wanted = moves.filter((entry) => !entry.project && entry.request_id && !projects.has(entry.request_id));
    if (!wanted.length) return;
    try {
      const rows = new Map(listOf((await get("/requests?limit=200")).requests).map((req) => [req.id, req.project ?? null]));
      for (const entry of wanted) {
        if (rows.has(entry.request_id)) projects.set(entry.request_id, rows.get(entry.request_id));
        else if (!(Date.now() - Date.parse(entry.time) < MOVE_KEPT_MS)) projects.set(entry.request_id, null);
      }
      if (!saving && !document.querySelector("dialog[open]")) render();
    } catch {
      // the model is named instead
    }
  }

  /** `asked`: with the Refresh button, which also takes an old refusal away. */
  async function load({ asked = false } = {}) {
    const read = ++reads;
    const began = answered;
    // Only the newest state is drawn: neither one from before a change nor one a later read has overtaken.
    const old = () => began !== answered || read < shownRead;
    refresh.disabled = true;
    if (!data) state.loading("Loading the accounts");
    try {
      const next = await get("/accounts");
      // A change that is on its way, or a dialog over these rows, brings its own answer.
      if (old() || saving || document.querySelector("dialog[open]")) return;
      shownRead = read;
      if (asked) problem = null;
      show(next);
      findProjects(rowsOf(next.moves));
    } catch (error) {
      if (old()) return;
      if (data) setText(updated, `Not updated: ${error.message}`);
      else if (error.status === 404) {
        state.empty("Accounts are not available yet", "The running qwen-proxy is older than this page. Restart it to finish the update.");
      } else state.error(error.message, () => load());
    } finally {
      refresh.disabled = false;
    }
  }

  // ---- changes ----

  /** Sends one change. Its answer is the newest state only when no other change was answered in the meantime. */
  async function send(work) {
    const began = answered;
    saving++;
    try {
      const result = await work();
      return { result, newest: began === answered };
    } finally {
      saving--;
      answered++;
    }
  }

  async function changed({ result, newest }, text) {
    problem = null;
    notice.hidden = !result.notice;
    setText(notice, result.notice ?? "");
    if (newest) show(result);
    else await load();
    setText(message, text);
  }

  /** A change made on a card itself: `work` gives the new body; a refusal is shown on the card `key`. */
  async function direct(key, focusKey, work, text) {
    if (saving) return;
    problem = null;
    setText(message, "Saving");
    const sent = send(work);
    render();
    try {
      await changed(await sent, text);
    } catch (error) {
      problem = { key, text: `Not saved: ${error.message}` };
      setText(message, "");
      render();
    }
    focusOn(focusKey);
  }

  /** The group as the server has it now. A PUT replaces the whole group, so one changed elsewhere is not overwritten. */
  async function unchanged(group) {
    const fresh = await get("/accounts");
    const now = rowsOf(fresh.groups).find((item) => item.name === group.name);
    if (!now || JSON.stringify(groupBody(now)) !== JSON.stringify(groupBody(group))) {
      throw new Error("the group was changed somewhere else in the meantime. Use Refresh and try again.");
    }
    return groupBody(now);
  }

  function switchAccount(kind, account, enabled) {
    direct(`${kind}:${account.id}`, `${kind}:${account.id}:on`, () => patch(`/accounts/${seg(account.id)}`, { enabled }),
      enabled ? `${nameOf(account.id)} is on.` : `${nameOf(account.id)} is off: it refuses requests${account.group ? ", and its group uses the next account" : ""}.`);
  }

  function reorder(group, kind, index, step) {
    const id = group[kind][index];
    direct(`group:${group.name}`, `${group.name}:${kind}:${id}:${step < 0 ? "up" : "down"}`, async () => {
      const body = await unchanged(group);
      body[kind].splice(index + step, 0, ...body[kind].splice(index, 1));
      return put(`/accounts/groups/${seg(group.name)}`, body);
    }, `${nameOf(id)} is now number ${index + step + 1} of ${group[kind].length} in ${group.name}.`);
  }

  /** The buttons of a dialog that saves: `work` gives the new body, `refused(error)` shows why not and returns the node
   *  that then gets the focus. */
  function saver(dlg, label, { work, refused, text, danger = false }) {
    const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
    const save = el("button", { class: `btn btn-primary${danger ? " btn-danger" : ""}`, type: "button", text: label, onclick: submit });
    async function submit() {
      if (save.disabled) return;
      const request = work();
      if (!request) return;
      save.disabled = cancel.disabled = true;
      dlg.setBusy(true);
      dlg.dialog.focus(); // the button that had it is off now
      try {
        const sent = await send(request);
        dlg.setBusy(false);
        dlg.close();
        await changed(sent, text());
        if (document.activeElement === document.body) focusOn("new-group"); // the button that opened it is gone
      } catch (error) {
        save.disabled = cancel.disabled = false;
        dlg.setBusy(false);
        refused(error).focus();
      }
    }
    return { cancel, save, submit };
  }

  /** Why a dialog's change was refused; `say` returns the line, which can take the focus. */
  function alertLine() {
    const node = el("div", { class: "inline-error", role: "alert", tabindex: "-1" });
    return { node, say(text) {
      setText(node, text);
      return node;
    } };
  }

  function onEnter(input, submit) {
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      submit();
    });
  }

  // ---- dialogs ----

  function openAdd() {
    openDialog("Add an account", (dlg) => {
      const form = addSteps();
      return {
        body: [el("p", { class: "callout", role: "note", text: TERMS }), form.node,
          el("p", { class: "muted small", text: "It shows up here once the command has added it. Then put it in a group." })],
        actions: [el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() })],
        focus: form.focus,
      };
    });
  }

  function openLogin(account) {
    const name = account.label ?? account.id;
    openDialog(`Sign in to ${name}`, (dlg) => {
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      return {
        body: el("div", { class: "account-steps" },
          el("p", { text: "Whether it is signed in shows here after its first request. This opens its Chrome, where you can look or sign in:" }),
          command(`qwen-proxy accounts login ${account.id}`)),
        actions: [close],
        focus: close,
      };
    });
  }

  function openRemove(kind, account) {
    const name = account.label ?? account.id;
    openDialog(`Remove ${name}`, (dlg) => {
      const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
      const base = `qwen-proxy accounts remove ${account.id}`;
      return {
        body: el("div", { class: "account-steps" },
          el("p", { text: "Removing is done from a terminal. It forgets the account and takes it out of its group; its chats stay at Qwen." }),
          command(base),
          el("p", { text: kind === "code" ? "To also sign out of Qwen Code and delete the login file:" : "To also delete its Chrome profile, which is signed in to Qwen:" }),
          command(`${base} ${kind === "code" ? "--delete-credentials" : "--delete-profile"}`)),
        actions: [close],
        focus: close,
      };
    });
  }

  function openRename(kind, account) {
    const old = account.label ?? "";
    openDialog(`Rename ${old || account.id}`, (dlg) => {
      const input = el("input", { class: "input", autocomplete: "off", spellcheck: "false", value: old });
      const f = field("Name", input, `${LABEL_RULE} Clients that name the account by its old name must be changed too; its id stays.`);
      const refuse = (text) => {
        f.set(text);
        return input;
      };
      const { cancel, save, submit } = saver(dlg, "Rename", {
        work() {
          const label = input.value.trim();
          if (!LABEL.test(label)) return void refuse(`A name has ${LABEL_RULE}`).focus();
          if (label === old) return dlg.close();
          if (KINDS.some((of) => all(of).some((other) => other.id !== account.id && String(other.label).toLowerCase() === label.toLowerCase()))) return void refuse("Another account already has this name.").focus();
          return () => patch(`/accounts/${seg(account.id)}`, { label });
        },
        refused: (error) => refuse(error.fields?.label ?? error.message),
        text: () => `Renamed ${old} to ${input.value.trim()}.`,
      });
      onEnter(input, submit);
      return { body: f.node, actions: [cancel, save], focus: input };
    });
  }

  function openDelete(group) {
    const rest = groups().find((item) => item.other_projects && item.name !== group.name);
    openDialog(`Delete group ${group.name}`, (dlg) => {
      const error = alertLine();
      const { cancel, save } = saver(dlg, "Delete group", {
        danger: true,
        work: () => () => del(`/accounts/groups/${seg(group.name)}`),
        refused: (failure) => error.say(failure.message),
        text: () => `Deleted group ${group.name}.`,
      });
      return {
        body: el("div", {},
          el("p", { text: "Its accounts and all chats stay." }),
          !listOf(group.projects).length && !group.other_projects ? null : el("p", { text: `Its projects then use ${rest ? `group ${rest.name}` : "the default account"}, which from their next turn gets their whole history.` }),
          error.node),
        actions: [cancel, save],
        focus: cancel,
      };
    });
  }

  /** The other group an account is in, itself or through the account with the same login; those two may not be split. */
  function heldBy(kind, account, group) {
    const twin = kind === "code" ? (item) => item.id === (account.default ? DEFAULT : account.linked_browser)
      : (item) => (item.default ? DEFAULT : item.linked_browser) === account.id;
    const other = kind === "code" ? "browser" : "code";
    const twins = all(other).filter(twin).map((item) => item.id);
    return groups().find((item) => item.name !== group?.name
      && (listOf(item[kind]).includes(account.id) || listOf(item[other]).some((id) => twins.includes(id))))?.name ?? null;
  }

  function openGroup(group) {
    openDialog(group ? `Edit group ${group.name}` : "New group", (dlg) => {
      const name = el("input", { class: "input", autocomplete: "off", spellcheck: "false" });
      const fName = field("Name", name, LABEL_RULE);
      const boxes = [];
      const choices = KINDS.filter((kind) => all(kind).length).map((kind) => el("div", { class: "field", role: "group", "aria-label": kind === "code" ? "Qwen Code accounts" : "Browser accounts" },
        el("span", { class: "field-label", text: kind === "code" ? "Qwen Code accounts" : "Browser accounts" }),
        all(kind).map((account) => {
          const held = heldBy(kind, account, group);
          const box = el("input", { type: "checkbox", checked: listOf(group?.[kind]).includes(account.id), disabled: Boolean(held) });
          boxes.push([kind, account.id, box]);
          return el("label", { class: "check account-check" }, box, nameOf(account.id), held ? el("span", { class: "muted small", text: `in group ${held}` }) : null);
        })));
      const list = el("textarea", { class: "textarea", rows: "3", spellcheck: "false", value: listOf(group?.projects).join("\n") });
      const fProjects = field("Projects, one per line", list, "What these projects send goes only to the accounts of this group.");
      const known = el("div", { class: "chips known-projects", role: "group", "aria-label": "Add a project you have used" });
      const taker = groups().find((item) => item.other_projects && item.name !== group?.name);
      const other = el("input", { type: "checkbox", checked: Boolean(group?.other_projects), disabled: Boolean(taker) });
      const formError = alertLine();
      const typed = () => [...new Set(list.value.split(/[\n,;]/).map((line) => line.trim()).filter(Boolean))];

      get("/projects").then((found) => {
        const taken = new Set(groups().filter((item) => item.name !== group?.name).flatMap((item) => listOf(item.projects)).map((item) => item.toLowerCase()));
        const free = [...new Set([...listOf(found.entries), ...listOf(found.known)].map((item) => item.name).filter(Boolean))].filter((item) => !taken.has(item.toLowerCase()));
        const draw = () => fill(known, free.filter((item) => !typed().includes(item)).slice(0, 12).map((item) => el("button", { class: "btn btn-small", type: "button", "aria-label": `Add ${item}`,
          onclick: () => {
            list.value = [...typed(), item].join("\n");
            draw();
            list.focus();
          } }, icon("plus", { size: 13 }), item)));
        list.addEventListener("input", draw);
        draw();
      }).catch(() => {}); // the names can still be typed

      const { cancel, save, submit } = saver(dlg, group ? "Save" : "Create group", {
        work() {
          fName.set("");
          formError.say("");
          const label = group?.name ?? name.value.trim();
          if (!group && (!LABEL.test(label) || label.toLowerCase() === DEFAULT)) {
            fName.set(label.toLowerCase() === DEFAULT ? "default is taken: it names the account you started with." : `A name has ${LABEL_RULE}`);
            name.focus();
            return null;
          }
          return async () => {
            const body = group ? await unchanged(group) : await vacant(label);
            for (const kind of KINDS) {
              const chosen = boxes.filter(([of, , box]) => of === kind && box.checked).map(([, id]) => id);
              // Ids the page does not list keep their place; new ones go last.
              const listed = new Set(boxes.filter(([of]) => of === kind).map(([, id]) => id));
              body[kind] = [...body[kind].filter((id) => chosen.includes(id) || !listed.has(id)), ...chosen.filter((id) => !body[kind].includes(id))];
            }
            return put(`/accounts/groups/${seg(label)}`, { ...body, projects: typed(), other_projects: other.checked });
          };
        },
        refused: (error) => formError.say(error.fields?.name ?? error.message),
        text: () => `${group ? "Saved" : "Created"} group ${group?.name ?? name.value.trim()}.`,
      });
      onEnter(name, submit);
      return {
        body: el("div", {}, group ? null : fName.node, choices, fProjects.node, known,
          el("div", { class: "field" }, el("label", { class: "check account-check" }, other, "Also every project that is in no group, and requests without a project"),
            taker ? el("span", { class: "inline-note", text: `Group ${taker.name} already takes them.` }) : null),
          formError.node),
        actions: [cancel, save],
        focus: group ? boxes.find(([, , box]) => !box.disabled)?.[2] ?? list : name,
      };
    });
  }

  /** An empty group to fill; a PUT on a name that exists would replace that group. */
  async function vacant(label) {
    const fresh = await get("/accounts");
    if (rowsOf(fresh.groups).some((item) => String(item.name).toLowerCase() === label.toLowerCase())) throw new Error(`there is already a group ${label}.`);
    return groupBody({});
  }

  const polling = poller(load, POLL_MS);
  return {
    show() {
      resumeLive(panel);
      polling.start();
    },
    hide() {
      polling.stop();
      pauseLive(panel);
    },
  };
}
