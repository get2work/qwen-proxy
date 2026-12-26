// Settings tab: sub-tabs that hold one card per group, one control per setting chosen by its `input`, saved per row.
// Secrets are write-only: the field starts empty and only what is typed into it is ever sent.

import { get } from "./api.js";
import { createAlerts } from "./alerts.js";
import { postAsking } from "./asking.js";
import { createLocalModel } from "./local_model.js";
import { arrange, ALERTS, EXPERTS, LOCAL_MODEL, TUNNEL } from "./settings_cards.js";
import { createTunnel } from "./tunnel.js";
import { ROTATE, ROTATE_ON, eventChoices } from "./rotation.js";
import { el, setText, setTitle, setBadge, stateBox, fmtTime, fill, copyText } from "./dom.js";

// The server's groups (dashboard._GROUPS) and the extra cards the page makes from them, in display order. `id` is the address: "#settings/<id>".
export const SETTINGS_TABS = [
  { id: "accounts", name: "Accounts & login", groups: ["Login", "Accounts", "Qwen Code"] },
  { id: "captchas", name: "Captchas & pacing", groups: ["Captchas", "Pacing"] },
  { id: "phone", name: "Phone & WireGuard", groups: [], extra: [ALERTS, TUNNEL] },
  { id: "chats", name: "Chats & projects", groups: ["Chats", "Projects"] },
  { id: "models", name: "Models & answers", groups: ["Models", "Refusals", "Local assistance"] },
  { id: "system", name: "System", groups: ["Browser", "Server", "MCP", "Updates and usage"], extra: [EXPERTS] },
];
// For the groups of a newer server; not there while it is empty.
const OTHER = { id: "other", name: "Other", groups: [] };
const ALL_TABS = [...SETTINGS_TABS, OTHER];
const FOUND_MS = 2500;

const cardNames = (tab) => tab.groups.concat(tab.extra ?? []);
const tabOf = (group) => SETTINGS_TABS.find((tab) => cardNames(tab).includes(group)) ?? OTHER;
// The server's note on a saved value that waits, which the page says as its bar does.
const AT_NEXT_START = "takes effect the next time qwen-proxy starts";
const isKey = (name) => /^QWEN_\w+$/i.test(name);

// Sources that win over the config file the dashboard writes: [badge, note].
const OVERRIDE = {
  flag: ["from a flag", "Set by a command-line flag, which wins over the config file. The dashboard cannot change it."],
  env: ["from the environment", "Set by an environment variable, which wins over the config file. The dashboard cannot change it."],
  ".env": ["from .env", "Set in a .env file, which wins over the config file. The dashboard cannot change it."],
};

const TRUE = new Set(["true", "1", "yes", "on"]);
const INPUTS = new Set(["toggle", "select", "number", "text", "secret", "list"]);
// settings.parse_value: a list splits on commas, a map's DIR=NAME pairs on semicolons. Pattern lists (regexes, which
// may hold commas) are kind "str" split on ';;'; the server names no separator, so their placeholder tells.
const SEPARATOR = {
  map: [";", "Separate the DIR=NAME pairs with a semicolon (;)."],
  ";;": [";;", "Separate the patterns with two semicolons (;;)."],
};
const COMMA = [",", "Separate the items with a comma (,)."];

const on = (value) => TRUE.has(String(value ?? "").toLowerCase());

/** A sentence of the server with its `commands` set as code. */
const withCode = (text) => String(text).split("`").map((part, index) => (index % 2 ? el("code", { class: "mono", text: part }) : part));

function slug(key) {
  return String(key).replace(/[^\w-]/g, "_");
}

// An older server sends no `input`: today's controls by kind (a switch, a secret field, else a text box).
function inputOf(s) {
  if (s.input === "select" && !(Array.isArray(s.choices) && s.choices.length)) return "text";
  if (INPUTS.has(s.input)) return s.input;
  return s.kind === "bool" ? "toggle" : s.kind === "secret" ? "secret" : "text";
}

function separator(s) {
  if (SEPARATOR[s.separator]) return SEPARATOR[s.separator];
  if (s.kind !== "map" && String(s.placeholder ?? "").includes(";;")) return SEPARATOR[";;"];
  return SEPARATOR[s.kind] ?? COMMA;
}

function choiceOf(s, value) {
  return (s.choices ?? []).find((c) => String(c.value) === String(value ?? "")) ?? null;
}

function display(s, value) {
  const input = inputOf(s);
  if (input === "toggle") return on(value) ? "on" : "off";
  const choice = input === "select" ? choiceOf(s, value) : null;
  if (choice) return choice.label ?? String(value);
  if (value === null || value === undefined || value === "") return "none";
  if (input === "number" && s.unit) return `${value} ${s.unit}`;
  return String(value);
}

/** A value in the words of its row: On or Off, a choice's label, and the default for none. */
export function shownValue(s, value) {
  const now = value ?? s.default;
  return inputOf(s) === "toggle" ? (on(now) ? "On" : "Off") : display(s, now);
}

function same(s, a, b) {
  const input = inputOf(s);
  if (input === "toggle") return on(a) === on(b);
  const x = String(a ?? "");
  const y = String(b ?? "");
  if (input === "number" && x !== "" && y !== "") return Number(x) === Number(y);
  if (input === "list") {
    const items = (text) => text.split(separator(s)[0]).map((t) => t.trim()).filter(Boolean).join("\n");
    return items(x) === items(y);
  }
  return x === y;
}

// Only what the server could not see: a number field reads "" for text that is not a number. Ranges and whole
// numbers are the server's check (settings.check_value), which also allows values off the step, e.g. 1.05 s.
function numberProblem(field) {
  const text = field.value.trim();
  if (field.validity?.badInput || (text !== "" && !Number.isFinite(Number(text)))) return "enter a number.";
  if (text === "") return "enter a number, or use Reset to default.";
  return null;
}

// "QWEN_CODE_RESERVE: must be from 0 to 100%" reads as "must be from 0 to 100%" under the row it belongs to.
function serverMessage(s, error) {
  const message = String(error.fields?.value ?? error.message ?? "");
  return message.startsWith(`${s.key}: `) ? message.slice(s.key.length + 2) : message;
}

/**
 * `code` (optional): the Status tab's Qwen Code card, `{ available(), reveal(), refresh() }`, for the link in the
 * Qwen Code group and to re-read it after one of its settings is saved. `restart` (optional): restart.js, for the rows
 * that wait for a restart.
 */
export function createSettings(panel, { code = null, restart = null } = {}) {
  const search = el("input", {
    class: "input input-search", type: "search", placeholder: "Search all settings", "aria-label": "Search all settings", "data-shortcut": "/",
    oninput: applyFilter,
  });
  // What sets up a card's subject, above its rows.
  const around = { changed: () => load(true), goTo, managed: allowManaged };
  let possible = false;
  let visible = false;
  function allowManaged(value) {
    possible = value;
    const mode = rows.get("QWEN_PROXY_MLX_MODE")?.field;
    const option = mode?.options && [...mode.options].find((item) => item.value === "managed");
    if (option) option.disabled = !possible;
  }
  const guides = { [ALERTS]: createAlerts(around), [TUNNEL]: createTunnel(), [LOCAL_MODEL]: createLocalModel(around) };
  const changedOnly = el("input", { type: "checkbox", onchange: applyFilter });
  const changedCount = el("span", { class: "seg-count num" });
  const strip = el("div", { class: "segmented settings-tabs", role: "tablist", "aria-label": "Settings by topic", hidden: true });
  const unsaved = el("p", { class: "callout settings-unsaved", "aria-live": "polite", hidden: true });
  const count = el("span", { class: "muted small", "aria-live": "polite" });
  const updated = el("span", { class: "muted small" });
  const state = stateBox();
  const pathNote = el("p", { class: "muted small settings-path" });
  const groupsNode = el("div");
  const noMatchTitle = el("div", { class: "state-title" });
  const noMatchText = el("div", { class: "state-text" });
  const noMatch = el("div", { class: "state", hidden: true }, noMatchTitle, noMatchText,
    el("button", { class: "btn", type: "button", text: "Show all settings", onclick: clearFilter }));

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Settings" }), el("span", { class: "spacer" }), updated),
    el("div", { class: "toolbar settings-tools" }, search,
      el("label", { class: "check" }, changedOnly, el("span", {}, "Changed only ", changedCount)), count),
    strip, unsaved, state.node, groupsNode, noMatch, pathNote,
  );

  const rows = new Map();
  const groupLinks = [];
  let tabs = []; // those that have settings, as { id, name, button, count, dot, jump, panel, cards }
  let active = SETTINGS_TABS[0].id;
  let filtering = false;
  let layout = "";
  let hasData = false;
  let wanted = ""; // a group's name or a setting's key to scroll to once the settings are there
  let found = null;
  let foundTimer = null;

  // ---- building a row ----

  function field(row) {
    const s = row.setting;
    const { id } = row;
    const described = [s.help ? `${id}-help` : null, `${id}-hint`, `${id}-msg`].filter(Boolean).join(" ");
    row.hint = el("div", { class: "setting-hint", id: `${id}-hint` });
    row.save = el("button", { class: "btn btn-small", type: "button", text: "Save", disabled: true, onclick: () => submit(row) });

    if (row.input === "toggle") {
      // Named by the setting's label only: the switch role already says on or off.
      row.field = el("input", { id, type: "checkbox", role: "switch", class: "switch", "aria-labelledby": `${id}-label`,
        "aria-describedby": described, onchange: () => save(row, row.field.checked ? "true" : "false") });
      row.state = el("label", { for: id, class: "setting-switch-state" });
      return el("div", { class: "setting-row" }, row.field, row.state);
    }

    if (row.input === "select") {
      row.field = el("select", { id, class: "select", "aria-describedby": described },
        s.choices.map((c) => el("option", { value: String(c.value), text: c.label ?? String(c.value),
          disabled: s.key === "QWEN_PROXY_BROWSER_PATH" && !["", "chrome", "edge", "brave", "chromium"].includes(c.value) })));
      row.field.addEventListener("change", () => {
        showHint(row);
        markDirty(row);
      });
    } else if (row.input === "number") {
      const whole = typeof s.step !== "number" || Number.isInteger(s.step);
      row.field = el("input", {
        id, class: "input input-number mono", type: "number", inputmode: whole ? "numeric" : "decimal",
        min: s.min ?? null, max: s.max ?? null, step: s.step ?? "any", "aria-describedby": described,
      });
    } else {
      const secret = row.input === "secret";
      row.field = el("input", {
        id, class: `input${secret ? "" : " mono"}`, type: secret ? "password" : "text",
        autocomplete: secret ? "new-password" : "off", spellcheck: "false", "aria-describedby": described,
      });
    }
    if (row.input !== "select") row.field.addEventListener("input", () => markDirty(row));
    row.field.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && row.input !== "select" && !row.save.disabled) {
        event.preventDefault();
        submit(row);
      }
      if (event.key === "Escape" && isDirty(row)) {
        event.preventDefault();
        row.field.value = row.input === "secret" ? "" : row.original;
        row.choices?.sync();
        showHint(row);
        markDirty(row);
      }
    });

    if (row.input === "secret") {
      row.clear = el("button", { class: "btn btn-small", type: "button", text: "Clear", onclick: () => save(row, null) });
      row.secretState = el("span", { class: "badge" });
      return el("div", { class: "setting-row" }, row.field, row.save, row.clear);
    }
    const unit = row.input === "number" && s.unit ? el("span", { class: "setting-unit", text: s.unit }) : null;
    const line = el("div", { class: "setting-row" }, row.field, unit, row.save);
    if (s.key !== ROTATE_ON) return line;
    row.choices = eventChoices(row.field, s.label || s.key, () => markDirty(row));
    return [row.choices.node, line];
  }

  function lockedControl(row) {
    const s = row.setting;
    row.lockedValue = el("div", { class: "setting-locked-value mono" });
    if (s.locked_why === "expert") return row.lockedValue;
    if (s.locked_why) return [row.lockedValue, el("p", { class: "inline-note setting-lock-note", text: "Only the computer with qwen-proxy or a device in its WireGuard network can change this." })];
    const command = el("code", { class: "command mono", text: `qwen-proxy config set ${s.key} VALUE` });
    const copyNote = el("span", { class: "inline-note", "aria-live": "polite" });
    return [
      row.lockedValue,
      el("p", { class: "inline-note setting-lock-note" },
        "Locked: who can reach the server and which programs and files it uses change only from a terminal, then a restart."),
      el("div", { class: "command-row" }, command,
        el("button", { class: "btn btn-small", type: "button", text: "Copy", "aria-label": `Copy the command for ${s.key}`,
          onclick: () => copyText(command.textContent, copyNote) }), copyNote),
    ];
  }

  function makeRow(setting) {
    const id = `set-${slug(setting.key)}`;
    const row = { setting, id, input: inputOf(setting), original: "", busy: false };
    row.message = el("div", { id: `${id}-msg`, class: "setting-msg", "aria-live": "polite" });
    row.sourceBadge = el("span", { class: "badge", hidden: true });
    row.restart = el("span", { class: "badge badge-warn", text: "needs restart", title: "A change applies after qwen-proxy restarts", hidden: true });
    row.restartNow = el("button", { class: "btn-link", type: "button", text: "Restart now", hidden: true, onclick: () => restart.ask() });
    row.note = el("p", { class: "inline-note setting-note", hidden: true });
    row.changedMark = el("span", { class: "setting-changed", text: "changed", hidden: true });
    row.defaultText = el("span", { class: "setting-default" });
    row.reset = el("button", { class: "btn-link setting-reset", type: "button", text: "Reset to default", hidden: true,
      onclick: () => save(row, null) });

    let control;
    let title;
    if (setting.locked) {
      control = lockedControl(row);
      title = el("span", { class: "setting-label", tabindex: "-1", text: setting.label || setting.key });
    } else {
      control = [field(row), row.hint];
      title = el("label", { class: "setting-label", id: `${id}-label`, for: id, tabindex: "-1", text: setting.label || setting.key });
    }
    const separatorNote = row.input === "list" && !setting.locked ? el("div", { class: "setting-hint", text: separator(setting)[1] }) : null;
    row.title = title;
    row.defaultLine = el("div", { class: "setting-default-line" }, row.changedMark,
      row.secretState ? [row.secretState, el("span", { text: setting.key === "QWEN_PROXY_NTFY_URL" ? "Use Subscribe a phone to see the topic." : "the stored value is never shown" })] : row.defaultText, row.reset);

    row.node = el("div", { class: "setting" },
      el("div", { class: "setting-info" },
        el("div", { class: "setting-title" }, title, el("span", { class: "setting-key mono", text: setting.key })),
        setting.help ? el("p", { class: "setting-help", id: `${id}-help` }, withCode(setting.help)) : null,
        el("div", { class: "setting-meta" }, row.sourceBadge, row.restart, row.restartNow,
          setting.locked && setting.locked_why !== "expert" ? el("span", { class: "badge badge-outline", text: "locked" }) : null),
        row.note),
      el("div", { class: "setting-control" }, control, separatorNote, row.defaultLine, row.message));
    return row;
  }

  // ---- state of a row ----

  function isDirty(row) {
    if (!row.field || row.input === "toggle") return false;
    return row.input === "secret" ? row.field.value !== "" : row.field.value !== row.original;
  }

  function syncSave(row) {
    if (!row.save) return;
    const s = row.setting;
    row.save.disabled = Boolean(s.locked || s.overridden) || !isDirty(row) || row.busy;
    row.dirty = isDirty(row);
  }

  // The user changed the field: a shown error no longer describes it.
  function markDirty(row) {
    syncSave(row);
    syncTabs();
    row.field.classList.remove("is-invalid");
    row.field.removeAttribute("aria-invalid");
    if (row.message.className === "setting-msg inline-error") {
      row.message.className = "setting-msg";
      setText(row.message, "");
    }
  }

  function syncRestart(row) {
    row.restart.hidden = (!row.setting.restart || row.setting.locked_why === "expert") && !row.waits;
    setText(row.restart, row.waits ? "waits for a restart" : "needs restart");
    row.restartNow.hidden = !row.waits || !restart?.possible();
  }

  function showHint(row) {
    if (row.input === "select") setText(row.hint, choiceOf(row.setting, row.field.value)?.hint ?? "");
  }

  // A value the choices do not list (set by hand in config.env) still shows, as itself.
  function ensureOption(row, value) {
    if (choiceOf(row.setting, value) || value === "") return;
    if (!row.extra) {
      row.extra = el("option");
      row.field.append(row.extra);
    }
    row.extra.value = value;
    setText(row.extra, `${value} (not one of the listed choices)`);
  }

  function show(row, s) {
    row.setting = s;
    const override = s.overridden ? OVERRIDE[s.source] ?? OVERRIDE.env : null;
    if (override) setBadge(row.sourceBadge, override[0], "warn");
    else if (s.source === "config") setBadge(row.sourceBadge, "in the config file", "accent");
    row.sourceBadge.hidden = !override && s.source !== "config";
    row.sourceBadge.title = override ? `${s.key} comes from ${s.source === "flag" ? "a flag" : s.source === "env" ? "the environment" : "a .env file"}` : "";
    row.note.hidden = !override;
    setText(row.note, override ? override[1] : "");

    // A saved value that waits for a restart: the server still reports the running one, so keep showing the saved one.
    // A server that names it (`pending`) also knows it after a reload of the page, and what a terminal has saved.
    if (s.pending !== undefined && row.input !== "secret") {
      if (s.pending !== null && !s.overridden) row.pending = s.pending;
      else delete row.pending;
    } else if (row.pending !== undefined && same(s, s.value, row.pending ?? s.default)) delete row.pending;
    row.waits = row.pending !== undefined || (s.pending ?? null) !== null && !s.overridden;
    syncRestart(row);
    const current = row.pending !== undefined ? row.pending ?? s.default : s.value;
    const differs = row.input === "secret" ? Boolean(s.value) : !same(s, current, s.default) && (s.source !== "default" || row.pending !== undefined);
    // Searched as the page shows it; nothing of a secret, not even that it is set.
    const now = s.kind === "secret" || row.input === "secret" ? "" : current ?? s.default ?? "";
    row.value = now === "" ? "" : display(s, now).toLowerCase();
    row.changed = differs;
    row.changedMark.hidden = !differs;
    row.node.classList.toggle("is-changed", differs);

    if (row.input !== "secret") setText(row.defaultText, `default: ${display(s, s.default)}`);
    row.reset.hidden = Boolean(s.locked || s.overridden) || row.input === "secret" || !differs
      || (s.source !== "config" && row.pending === undefined);

    if (s.locked) {
      setText(row.lockedValue, display(s, current ?? s.default));
      return;
    }

    row.field.disabled = Boolean(s.overridden) || row.busy;
    row.save.hidden = Boolean(s.overridden);
    if (row.input === "toggle") {
      row.field.checked = on(current ?? s.default);
      setText(row.state, row.field.checked ? "On" : "Off");
      return;
    }
    if (row.input === "secret") {
      row.original = "";
      const saved = row.waits ? s.pending : s.value;
      setBadge(row.secretState, saved ? "set" : "not set", saved ? "ok" : "outline");
      row.field.placeholder = s.overridden ? "" : saved ? "Type a new value to replace it" : "Type a value";
      row.clear.hidden = !saved || Boolean(s.overridden);
      row.clear.disabled = row.busy;
      syncSave(row);
      return;
    }

    const value = String(current ?? (row.input === "select" ? s.default ?? "" : ""));
    // Before the first value a select already shows its first option, which is not an edit.
    const wasDirty = row.filled && isDirty(row);
    row.filled = true;
    if (row.input === "select") ensureOption(row, value);
    row.original = value;
    if (!wasDirty) row.field.value = value;
    if (row.input !== "select") row.field.placeholder = s.placeholder ?? "";
    row.choices?.sync();
    showHint(row);
    syncSave(row);
  }

  // ---- saving ----

  function refuse(row, message) {
    row.message.className = "setting-msg inline-error";
    setText(row.message, `Not saved: ${message}`);
    row.field.classList.add("is-invalid");
    row.field.setAttribute("aria-invalid", "true");
    row.field.focus();
  }

  function submit(row) {
    if (!isDirty(row)) return;
    if (row.input === "number") {
      const problem = numberProblem(row.field);
      if (problem) return refuse(row, problem);
    }
    if (row.input === "select" && row.field.value === "" && (row.setting.default ?? "") === "") return save(row, null);
    save(row, row.input === "secret" || row.input === "select" ? row.field.value : row.field.value.trim());
  }

  async function save(row, value) {
    const s = row.setting;
    const focused = row.node.contains(document.activeElement);
    row.busy = true;
    row.field.disabled = true;
    if (row.save) row.save.disabled = true;
    if (row.clear) row.clear.disabled = true;
    row.reset.disabled = true;
    row.message.className = "setting-msg inline-note";
    setText(row.message, "Saving");
    let declined = false;
    try {
      const result = await postAsking("/settings", { key: s.key, value }, { title: `Change ${s.label || s.key}?` });
      if (!result) {
        declined = true;
        setText(row.message, "Not changed.");
        if (row.input === "toggle") row.field.checked = !row.field.checked;
        return;
      }
      row.field.classList.remove("is-invalid");
      row.field.removeAttribute("aria-invalid");
      if (row.input === "secret") row.field.value = "";
      // restart: live after a restart. applied false without restart: a flag, env var or .env value wins (the note says which).
      const live = result.applied !== false;
      row.message.className = `setting-msg ${live && !result.restart ? "inline-ok" : "inline-note"}`;
      const outcome = result.restart ? "It waits for a restart." : live ? "Applied." : null;
      const note = result.note && result.note !== AT_NEXT_START ? `${String(result.note).charAt(0).toUpperCase()}${String(result.note).slice(1)}.`.replace(/\.\.$/, ".") : null;
      const what = value === null ? (row.input === "secret" ? "Cleared." : "Back to the default.") : "Saved.";
      setText(row.message, [what, note ?? outcome].filter(Boolean).join(" "));
      if (row.input !== "toggle" && row.input !== "secret") row.original = row.field.value;
      if (result.restart && row.input !== "secret") row.pending = value;
      else delete row.pending;
      if (s.key.startsWith("QWEN_CODE_")) code?.refresh();
      if (s.key === "QWEN_PROXY_NTFY_URL") guides[ALERTS].forget();
      restart?.read();
      await load(true);
      if (result.restart && !row.waits) setText(row.message, what); // the running server has this value already
    } catch (error) {
      row.message.className = "setting-msg inline-error";
      setText(row.message, `Not saved: ${serverMessage(s, error)}`);
      if (row.input === "toggle") {
        row.field.checked = !row.field.checked;
      } else {
        row.field.classList.add("is-invalid");
        row.field.setAttribute("aria-invalid", "true");
      }
    } finally {
      row.busy = false;
      row.field.disabled = Boolean(row.setting.overridden);
      row.reset.disabled = false;
      if (row.clear) row.clear.disabled = false;
      if (row.input === "toggle") setText(row.state, row.field.checked ? "On" : "Off");
      else syncSave(row);
      row.choices?.sync();
      syncTabs();
      if (declined || (row.message.className === "setting-msg inline-error" && row.input !== "toggle")
          || (focused && document.activeElement === document.body)) row.field.focus({ preventScroll: true });
    }
  }

  // ---- sub-tabs ----

  /** The address of the open sub-tab; the first one is "#settings". */
  function address() {
    return !tabs.length || active === tabs[0].id ? "settings" : `settings/${active}`;
  }

  function openTab(id) {
    active = tabs.length && !tabs.some((tab) => tab.id === id) ? tabs[0].id : id;
    search.value = "";
    changedOnly.checked = false;
    applyFilter();
  }

  function onTabKey(event, tab) {
    const at = tabs.indexOf(tab);
    const moves = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: tabs.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    const next = tabs[(moves[event.key] + tabs.length) % tabs.length];
    openTab(next.id);
    // Not an entry in the browser's history for every key.
    history.replaceState(null, "", `#${address()}`);
    next.button.focus();
  }

  function makeTab({ id, name }, cards) {
    const tab = { id, name, cards };
    tab.count = el("span", { class: "seg-count num" });
    tab.said = el("span", { class: "visually-hidden" });
    tab.dot = el("span", { class: "settings-dot", "aria-hidden": "true", hidden: true });
    tab.button = el("button", { class: "seg-btn", type: "button", role: "tab", id: `settings-tab-${id}`, "aria-controls": `settings-panel-${id}`,
      onclick() {
        openTab(id);
        if (location.hash.slice(1) !== address()) location.hash = address();
      }, onkeydown: (event) => onTabKey(event, tab) }, name, tab.count, tab.said, tab.dot);
    tab.jump = el("div", { class: "settings-jump", role: "group", "aria-label": `Cards in ${name}` },
      cards.map((card) => el("button", { class: "btn-link", type: "button", text: card.name, onclick: () => goTo(card.name) })));
    tab.panel = el("section", { id: `settings-panel-${id}`, role: "tabpanel", "aria-labelledby": tab.button.id }, tab.jump, cards.map((card) => card.node));
    for (const card of cards) card.tab = tab;
    return tab;
  }

  /** What changed (while a filter is on: what it found) and what is not saved, per sub-tab; the callout names the unsaved ones that are not on the screen. */
  function syncTabs() {
    let changes = 0;
    for (const tab of tabs) {
      const own = tab.cards.flatMap((card) => card.rows);
      const changed = own.filter((row) => row.changed).length;
      changes += changed;
      const dirty = own.some((row) => row.dirty);
      const number = filtering ? own.filter((row) => !row.node.hidden).length : changed;
      const said = filtering ? " found" : " changed";
      setText(tab.count, number || "");
      setText(tab.said, `${number ? said : ""}${dirty ? ", not saved yet" : ""}`);
      tab.dot.hidden = !dirty;
      setTitle(tab.button, [number ? `${number}${said}${filtering ? "" : " from the default"}` : null, dirty ? "Something here is not saved yet" : null].filter(Boolean).join(". "));
    }
    setText(changedCount, changes || "");
    strip.classList.toggle("is-filtering", filtering);
    const away = [...rows.values()].filter((row) => row.dirty && (row.node.hidden || row.card.tab.panel.hidden || row.folded && !row.card.fold.open));
    const key = away.map((row) => row.setting.key).join();
    if (unsaved.dataset.key === key) return; // typing must not take the focus off a link
    unsaved.dataset.key = key;
    unsaved.hidden = !away.length;
    fill(unsaved, "Not saved yet: ", away.map((row, index) => [index ? ", " : null,
      el("button", { class: "btn-link", type: "button", text: row.setting.label || row.setting.key, onclick: () => reveal(row.setting.key) }),
      ` in ${row.card.tab.name}`]), ".");
  }

  // ---- search ----

  function clearFilter() {
    openTab(active);
    search.focus();
  }

  function wordsOf(row, group) {
    const s = row.setting;
    return [s.key, s.label, s.help, group, ...(s.choices ?? []).flatMap((c) => [c.label, c.value, c.hint]), row.choices?.node.textContent]
      .filter(Boolean).join("\n").toLowerCase();
  }

  /** The open sub-tab, or with a search or "Changed only" what matches in all of them. */
  function applyFilter(refreshing = false) {
    const words = search.value.toLowerCase().split(/[\s"“”]+/).filter(Boolean);
    const before = filtering;
    filtering = words.length > 0 || changedOnly.checked;
    let shown = 0;
    for (const tab of tabs) {
      let any = false;
      for (const card of tab.cards) {
        for (const row of card.rows) row.node.hidden = !((!changedOnly.checked || row.changed) && words.every((word) => row.words.includes(word) || row.value.includes(word)));
        const hits = card.rows.filter((row) => !row.node.hidden).length;
        card.node.hidden = !hits;
        card.where.hidden = !filtering;
        // With a search the setup shows only where it means the whole card.
        if (card.guide) card.guide.hidden = filtering && hits < card.rows.length;
        if (card.fold) {
          if (filtering && !before) card.wasOpen = card.fold.open;
          card.fold.open = filtering ? card.rows.some((row) => row.folded && !row.node.hidden) : before ? Boolean(card.wasOpen) : card.fold.open;
        }
        any ||= hits > 0;
        shown += hits;
      }
      const open = tab.id === active;
      tab.panel.hidden = filtering ? !any : !open;
      for (const card of tab.cards) {
        if (!card.guide) continue;
        const guide = guides[card.name];
        if (tab.panel.hidden || card.node.hidden || card.guide.hidden) guide.hide();
        else if (visible) guide.show?.(refreshing === true);
      }
      tab.jump.hidden = filtering || tab.cards.length < 2;
      tab.button.setAttribute("aria-selected", String(open && !filtering));
      tab.button.tabIndex = open ? 0 : -1;
    }
    setText(count, !rows.size ? "" : filtering ? `${shown} of ${rows.size} shown` : `${rows.size} settings`);
    noMatch.hidden = shown > 0 || !rows.size;
    setText(noMatchTitle, words.length ? `Nothing found for "${search.value.trim()}"` : "Nothing is changed");
    setText(noMatchText, !words.length ? "Every setting has its default." : changedOnly.checked ? "Only the changed settings were searched." : "All sub-tabs were searched. Try fewer or other words.");
    syncTabs();
  }

  // ---- loading ----

  function makeCard(group, arranged) {
    const card = { name: group.name, rows: [] };
    const id = `set-group-${slug(group.name)}`;
    card.where = el("button", { class: "btn-link group-link", type: "button", text: `in ${tabOf(group.name).name}`, hidden: true, onclick() {
      const hits = card.rows.filter((row) => !row.node.hidden);
      goTo(hits.length === 1 ? hits[0].setting.key : card.name);
      history.replaceState(null, "", `#${address()}`);
    } });
    card.title = el("h3", { class: "group-title", id, tabindex: "-1" }, group.name, card.where);
    if (group.name === "Qwen Code" && code) {
      const link = el("button", { class: "btn-link group-link", type: "button", text: "Log in and see its status",
        onclick: () => code.reveal() });
      groupLinks.push(link);
      card.title.append(link);
    }
    if (group.name === "Captchas" && arranged) card.title.append(el("a", { class: "group-link", href: "#settings/phone", text: "Get an alert on your phone" }));
    if (group.settings.some((s) => s.key === ROTATE)) card.title.append(el("a", { class: "group-link", href: "#accounts", text: "See your accounts and groups" }));
    for (const setting of group.settings) {
      const row = makeRow(setting);
      row.node.dataset.key = setting.key;
      row.card = card;
      row.words = wordsOf(row, group.name);
      row.folded = Boolean(group.fold) && setting.locked_why !== "not_allowed";
      rows.set(setting.key, row);
      card.rows.push(row);
    }
    const [folded, plain] = [true, false].map((which) => card.rows.filter((row) => row.folded === which).map((row) => row.node));
    const alone = group.name === EXPERTS;
    if (folded.length) {
      const line = el("summary", alone ? { id } : {}, withCode(group.fold), ` (${folded.length})`);
      card.fold = el("details", { class: "setting-fold", ontoggle: syncTabs }, line, alone ? card.where : null, folded);
      if (alone) card.title = line;
    }
    card.guide = arranged && guides[group.name] ? el("div", {}, guides[group.name].node) : null;
    card.node = el("section", { class: "group", "aria-labelledby": id, "data-name": group.name },
      alone ? null : card.title,
      group.description ? el("p", { class: "group-desc", text: group.description }) : null,
      card.guide, plain, card.fold);
    return card;
  }

  function build(groups, arranged) {
    const drafts = [...rows.values()].filter((row) => row.dirty).map((row) => [row.setting.key, row.field.value]);
    rows.clear();
    groupLinks.length = 0;
    const place = ({ name }) => cardNames(tabOf(name)).indexOf(name);
    tabs = ALL_TABS.map((tab) => [tab, groups.filter((group) => tabOf(group.name) === tab).sort((a, b) => place(a) - place(b))])
      .filter(([, own]) => own.length).map(([tab, own]) => makeTab(tab, own.map((group) => makeCard(group, arranged))));
    if (!tabs.some((tab) => tab.id === active)) active = tabs[0]?.id ?? active;
    fill(strip, tabs.map((tab) => tab.button));
    fill(groupsNode, tabs.map((tab) => tab.panel));
    strip.hidden = !tabs.length;
    return drafts;
  }

  function render(data) {
    const groups = arrange(data);
    const arranged = Boolean(data.locked_note); // an older server has no routes for the guides
    fill(pathNote, data.path ? el("span", {}, "Saved to ", el("span", { class: "mono", text: data.path })) : "");
    const shape = JSON.stringify(groups.map((g) => [g.name, g.description ?? null, g.fold ?? null,
      g.settings.map((s) => [s.key, inputOf(s), Boolean(s.locked), s.locked_why ?? null, s.choices ?? null, s.unit ?? null, s.min ?? null, s.max ?? null, s.step ?? null])]));
    const drafts = shape === layout ? [] : build(groups, arranged);
    layout = shape;
    for (const group of groups) for (const setting of group.settings) show(rows.get(setting.key), setting);
    // What was typed before a restarted server offered other settings.
    for (const [key, value] of drafts) {
      const row = rows.get(key);
      if (!row?.field || row.input === "toggle") continue;
      row.field.value = value;
      row.choices?.sync();
      showHint(row);
      syncSave(row);
    }
    for (const link of groupLinks) link.hidden = !code.available();
    if (!groups.length) state.empty("No settings reported");
    else state.hide();
    applyFilter(true);
    if (arranged) {
      allowManaged(possible);
      const settings = new Map([...rows].map(([key, row]) => [key, row.setting]));
      for (const guide of Object.values(guides)) guide.load(settings);
    }
  }

  async function load(quiet = false) {
    if (!hasData && !quiet) state.loading("Loading settings");
    try {
      const data = await get("/settings");
      hasData = true;
      render(data);
      setText(updated, `Updated ${fmtTime(new Date())}`);
    } catch (error) {
      if (hasData) setText(updated, `Not updated: ${error.message}`);
      else state.error(error.message, () => load());
    }
    arrive();
  }

  // ---- addresses ----

  function arrive() {
    if (!hasData || !wanted) return;
    const name = wanted;
    wanted = "";
    goTo(name);
  }

  /** Opens the sub-tab with the group of that name or the setting of that key, scrolls to it and marks a setting. */
  function goTo(name) {
    const row = rows.get(name.toUpperCase());
    const card = row?.card ?? tabs.flatMap((tab) => tab.cards).find((own) => own.name === name);
    if (!card) {
      search.value = name; // so the page says that there is none
      applyFilter();
      return;
    }
    openTab(card.tab.id);
    if (row?.folded) card.fold.open = true;
    (row?.node ?? card.node).scrollIntoView({ block: "start" });
    (row?.title ?? card.title).focus({ preventScroll: true });
    clearTimeout(foundTimer);
    found?.classList.remove("is-found");
    found = row?.node ?? null;
    found?.classList.add("is-found");
    if (found) foundTimer = setTimeout(() => found.classList.remove("is-found"), FOUND_MS);
  }

  /** The part of the address after "#settings/": "" for the first sub-tab, a sub-tab's id, or a setting's key. */
  function go(place) {
    if (place && !ALL_TABS.some((tab) => tab.id === place)) wanted = place;
    else {
      openTab(place || (tabs[0] ?? SETTINGS_TABS[0]).id);
      if (strip.getBoundingClientRect().top < 0) panel.scrollIntoView({ block: "start" });
    }
    arrive();
  }

  /** Switches to the Settings tab at a sub-tab (its id), a group (its name) or a setting (its key). */
  function reveal(name) {
    let place = name;
    if (!isKey(name) && !ALL_TABS.some((tab) => tab.id === name)) {
      place = tabOf(name).id;
      wanted = name;
    }
    if (location.hash === `#settings/${place}`) {
      go(place);
      load(true);
    } else location.hash = `settings/${place}`;
  }

  restart?.onChange(() => rows.forEach(syncRestart));

  /** The labels of what is typed and not saved. */
  const unsavedLabels = () => [...[...rows.values()].filter((row) => row.dirty).map((row) => row.setting.label || row.setting.key),
    ...Object.values(guides).flatMap((guide) => guide.unsaved())];
  const tell = (what, ...args) => { for (const guide of Object.values(guides)) guide[what]?.(...args); };

  return {
    show() {
      visible = true;
      return load();
    },
    hide() {
      visible = false;
      tell("hide");
    },
    /** GET /status, from the page's heartbeat. */
    learn: (status) => tell("learn", status),
    reveal, go, address, unsaved: unsavedLabels,
  };
}
