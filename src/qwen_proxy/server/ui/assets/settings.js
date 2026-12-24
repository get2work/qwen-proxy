// Settings tab: one card per group, one control per setting chosen by its `input`, saved per row.
// Secrets are write-only: the field starts empty and only what is typed into it is ever sent.

import { get, post } from "./api.js";
import { ASSISTANCE, lockedSetup } from "./assistance.js";
import { ROTATE, ROTATE_ON, eventChoices } from "./rotation.js";
import { el, setText, setBadge, stateBox, fmtTime, fill, copyText } from "./dom.js";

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
  if (value === null || value === undefined || value === "") return "none";
  if (input === "select") return choiceOf(s, value)?.label ?? String(value);
  if (input === "number" && s.unit) return `${value} ${s.unit}`;
  return String(value);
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
 * Qwen Code group and to re-read it after one of its settings is saved.
 */
export function createSettings(panel, { code = null } = {}) {
  const search = el("input", {
    class: "input input-search", type: "search", placeholder: "Filter by name, KEY or help", "aria-label": "Filter settings", "data-shortcut": "/",
    oninput: applyFilter,
  });
  const changedOnly = el("input", { type: "checkbox", onchange: applyFilter });
  const assistanceLink = el("button", { class: "btn-link", type: "button", text: ASSISTANCE, hidden: true,
    onclick: () => goToGroup(ASSISTANCE) });
  const count = el("span", { class: "muted small", "aria-live": "polite" });
  const updated = el("span", { class: "muted small" });
  const state = stateBox();
  const pathNote = el("p", { class: "muted small settings-path" });
  const groupsNode = el("div");
  const noMatch = el("div", { class: "state", hidden: true },
    el("div", { class: "state-title", text: "No setting matches the filter" }),
    el("button", { class: "btn", type: "button", text: "Clear the filter", onclick: clearFilter }));

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Settings" }), el("span", { class: "spacer" }), updated),
    el("div", { class: "toolbar settings-tools" }, search,
      el("label", { class: "check" }, changedOnly, "Changed from default"), assistanceLink, count),
    pathNote, state.node, groupsNode, noMatch,
  );

  const rows = new Map();
  const groupLinks = [];
  let layout = "";
  let hasData = false;
  let wanted = "";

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
        s.choices.map((c) => el("option", { value: String(c.value), text: c.label ?? String(c.value) })));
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
    const setup = lockedSetup(s.key);
    if (setup) return [row.lockedValue, setup];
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
    row.note = el("p", { class: "inline-note setting-note", hidden: true });
    row.defaultText = el("span", { class: "setting-default" });
    row.reset = el("button", { class: "btn-link setting-reset", type: "button", text: "Reset to default", hidden: true,
      onclick: () => save(row, null) });

    let control;
    let title;
    if (setting.locked) {
      control = lockedControl(row);
      title = el("span", { class: "setting-label", text: setting.label || setting.key });
    } else {
      control = [field(row), row.hint];
      title = el("label", { class: "setting-label", id: `${id}-label`, for: id, text: setting.label || setting.key });
    }
    const separatorNote = row.input === "list" && !setting.locked ? el("div", { class: "setting-hint", text: separator(setting)[1] }) : null;
    row.defaultLine = el("div", { class: "setting-default-line" },
      row.secretState ? [row.secretState, el("span", { text: "the stored value is never shown" })] : row.defaultText, row.reset);

    row.node = el("div", { class: "setting" },
      el("div", { class: "setting-info" },
        el("div", { class: "setting-title" }, title, el("span", { class: "setting-key mono", text: setting.key })),
        setting.help ? el("p", { class: "setting-help", id: `${id}-help`, text: setting.help }) : null,
        el("div", { class: "setting-meta" }, row.sourceBadge, row.restart,
          setting.locked ? el("span", { class: "badge badge-outline", text: "locked" }) : null),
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
  }

  // The user changed the field: a shown error no longer describes it.
  function markDirty(row) {
    syncSave(row);
    row.field.classList.remove("is-invalid");
    row.field.removeAttribute("aria-invalid");
    if (row.message.className === "setting-msg inline-error") {
      row.message.className = "setting-msg";
      setText(row.message, "");
    }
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

  function changed(s) {
    if (inputOf(s) === "secret") return Boolean(s.value);
    return s.source !== "default" && !same(s, s.value, s.default);
  }

  function show(row, s) {
    row.setting = s;
    const override = s.overridden ? OVERRIDE[s.source] ?? OVERRIDE.env : null;
    if (override) setBadge(row.sourceBadge, override[0], "warn");
    else if (s.source === "config") setBadge(row.sourceBadge, "in the config file", "accent");
    row.sourceBadge.hidden = !override && s.source !== "config";
    row.sourceBadge.title = override ? `${s.key} comes from ${s.source === "flag" ? "a flag" : s.source === "env" ? "the environment" : "a .env file"}` : "";
    row.restart.hidden = !s.restart;
    row.note.hidden = !override;
    setText(row.note, override ? override[1] : "");

    // A saved value that waits for a restart: the server still reports the running one, so keep showing the saved one.
    if (row.pending !== undefined && same(s, s.value, row.pending ?? s.default)) delete row.pending;
    const current = row.pending !== undefined ? row.pending ?? s.default : s.value;
    const differs = row.input === "secret" ? Boolean(s.value) : !same(s, current, s.default) && (s.source !== "default" || row.pending !== undefined);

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
      setBadge(row.secretState, s.value ? "set" : "not set", s.value ? "ok" : "outline");
      row.field.placeholder = s.overridden ? "" : s.value ? "Type a new value to replace it" : "Type a value";
      row.clear.hidden = !s.value || Boolean(s.overridden);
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
    save(row, row.input === "secret" || row.input === "select" ? row.field.value : row.field.value.trim());
  }

  async function save(row, value) {
    const s = row.setting;
    row.busy = true;
    row.field.disabled = true;
    if (row.save) row.save.disabled = true;
    if (row.clear) row.clear.disabled = true;
    row.reset.disabled = true;
    row.message.className = "setting-msg inline-note";
    setText(row.message, "Saving");
    try {
      const result = await post("/settings", { key: s.key, value });
      row.field.classList.remove("is-invalid");
      row.field.removeAttribute("aria-invalid");
      if (row.input === "secret") row.field.value = "";
      // restart: live after a restart. applied false without restart: a flag, env var or .env value wins (the note says which).
      const live = result.applied !== false;
      row.message.className = `setting-msg ${live && !result.restart ? "inline-ok" : "inline-note"}`;
      const outcome = result.restart ? "Restart qwen-proxy to apply it." : live ? "Applied." : null;
      const note = result.note ? `${String(result.note).charAt(0).toUpperCase()}${String(result.note).slice(1)}.`.replace(/\.\.$/, ".") : null;
      const what = value === null ? (row.input === "secret" ? "Cleared." : "Back to the default.") : "Saved.";
      setText(row.message, [what, note ?? outcome].filter(Boolean).join(" "));
      if (row.input !== "toggle" && row.input !== "secret") row.original = row.field.value;
      if (result.restart && row.input !== "secret") row.pending = value;
      else delete row.pending;
      if (s.key.startsWith("QWEN_CODE_")) code?.refresh();
      await load(true);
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
      if (row.message.className === "setting-msg inline-error" && row.input !== "toggle") row.field.focus();
    }
  }

  // ---- filter ----

  function clearFilter() {
    search.value = "";
    changedOnly.checked = false;
    applyFilter();
    search.focus();
  }

  function applyFilter() {
    const text = search.value.trim().toLowerCase();
    const has = (...values) => values.some((v) => v && String(v).toLowerCase().includes(text));
    let shown = 0;
    for (const group of groupsNode.children) {
      const groupHit = text && has(group.dataset.name);
      let groupAny = false;
      for (const node of group.querySelectorAll(".setting")) {
        const s = rows.get(node.dataset.key).setting;
        const choices = (s.choices ?? []).flatMap((c) => [c.label, c.value]);
        const visible = (!changedOnly.checked || changed(s)) && (!text || groupHit || has(s.key, s.label, s.help, ...choices));
        node.hidden = !visible;
        groupAny ||= visible;
        shown += visible;
      }
      group.hidden = !groupAny;
    }
    const filtering = Boolean(text) || changedOnly.checked;
    setText(count, !rows.size ? "" : filtering ? `${shown} of ${rows.size} shown` : `${rows.size} settings`);
    noMatch.hidden = shown > 0 || !rows.size;
  }

  // ---- loading ----

  function render(data) {
    const groups = Array.isArray(data.groups) ? data.groups : [];
    assistanceLink.hidden = !groups.some((group) => group.name === ASSISTANCE && group.settings?.length);
    fill(pathNote, data.path ? el("span", {}, "Saved to ", el("span", { class: "mono", text: data.path })) : "");
    const shape = JSON.stringify(groups.map((g) => [g.name, g.description ?? null,
      (g.settings ?? []).map((s) => [s.key, inputOf(s), Boolean(s.locked), s.choices ?? null, s.unit ?? null, s.min ?? null, s.max ?? null, s.step ?? null])]));
    if (shape !== layout) {
      layout = shape;
      rows.clear();
      groupLinks.length = 0;
      fill(groupsNode, ...groups.map((group, index) => {
        const title = el("h3", { class: "group-title", id: `set-group-${index}`, tabindex: "-1", text: group.name });
        if (group.name === "Qwen Code" && code) {
          const link = el("button", { class: "btn-link group-link", type: "button", text: "Log in and see its status",
            onclick: () => code.reveal() });
          groupLinks.push(link);
          title.append(link);
        }
        if (group.settings?.some((s) => s.key === ROTATE)) title.append(el("a", { class: "group-link", href: "#accounts", text: "See your accounts and groups" }));
        return el("section", { class: "group", "aria-labelledby": title.id, "data-name": group.name },
          title,
          group.description ? el("p", { class: "group-desc", text: group.description }) : null,
          (group.settings ?? []).map((setting) => {
            const row = makeRow(setting);
            row.node.dataset.key = setting.key;
            rows.set(setting.key, row);
            return row.node;
          }));
      }));
    }
    for (const group of groups) for (const setting of group.settings ?? []) show(rows.get(setting.key), setting);
    for (const link of groupLinks) link.hidden = !code.available();
    if (!groups.length) state.empty("No settings reported");
    else state.hide();
    applyFilter();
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
    if (hasData && wanted) {
      goToGroup(wanted);
      wanted = "";
    }
  }

  function goToGroup(name) {
    const group = [...groupsNode.children].find((node) => node.dataset.name === name) ?? rows.get(name)?.node.closest(".group");
    if (!group) return;
    if (group.hidden || (name === ASSISTANCE && (search.value || changedOnly.checked))) clearFilter();
    group.scrollIntoView({ block: "start" });
    group.querySelector(".group-title").focus({ preventScroll: true });
  }

  /** Shows the group named `name`, or the one with the setting of that key: switches to the Settings tab (its show() loads the page), then scrolls to it. */
  function reveal(name) {
    wanted = name;
    if (location.hash === "#settings") load(true);
    else location.hash = "settings";
  }

  return { show: () => load(), hide() {}, reveal };
}
