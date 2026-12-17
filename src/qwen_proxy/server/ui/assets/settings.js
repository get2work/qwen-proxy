// Settings tab: grouped settings, their source, and editing. Secrets are write-only.

import { get, post } from "./api.js";
import { el, setText, setBadge, stateBox, fmtTime, fill } from "./dom.js";

const SOURCE = {
  flag: ["command-line flag", "warn"],
  env: ["environment variable", "warn"],
  ".env": [".env file", "accent"],
  config: ["config file", "accent"],
  default: ["default", "outline"],
};

const TRUE = new Set(["true", "1", "yes", "on"]);

// An absent button keeps its place, so every row's Save lines up in one column.
function slot(button, present) {
  button.classList.toggle("is-absent", !present);
  button.disabled = !present;
  button.setAttribute("aria-hidden", String(!present));
  button.tabIndex = present ? 0 : -1;
}

function slug(key) {
  return String(key).replace(/[^\w-]/g, "_");
}

export function createSettings(panel) {
  const search = el("input", { class: "input input-search", type: "search", placeholder: "Filter settings", "aria-label": "Filter settings", oninput: applyFilter });
  const changedOnly = el("input", { type: "checkbox", onchange: applyFilter });
  const updated = el("span", { class: "muted small" });
  const state = stateBox();
  const pathNote = el("p", { class: "muted small" });
  const groupsNode = el("div");
  const noMatch = el("div", { class: "state", hidden: true, text: "No setting matches the filter" });

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Settings" }), el("span", { class: "spacer" }),
      search, el("label", { class: "check" }, changedOnly, "Changed only"), updated),
    pathNote, state.node, groupsNode, noMatch,
  );

  const rows = new Map();
  let layout = "";
  let hasData = false;

  function controlFor(row) {
    const s = row.setting;
    const id = `set-${slug(s.key)}`;
    const msgId = `${id}-msg`;
    row.message = el("div", { id: msgId, "aria-live": "polite" });
    if (s.kind === "bool") {
      row.input = el("input", { id, type: "checkbox", role: "switch", class: "switch", "aria-describedby": msgId,
        onchange: () => save(row, row.input.checked ? "true" : "false") });
      row.state = el("label", { for: id, class: "small" });
      row.control = el("div", { class: "setting-control" }, el("div", { class: "setting-row" }, row.input, row.state), row.message);
      return;
    }
    const multiline = s.kind === "list" || s.kind === "map";
    row.input = multiline
      ? el("textarea", { id, class: "textarea", rows: "3", spellcheck: "false", "aria-describedby": msgId })
      : el("input", {
        id, class: `input${s.kind === "secret" ? "" : " mono"}`,
        type: s.kind === "secret" ? "password" : "text",
        inputmode: s.kind === "int" ? "numeric" : null,
        autocomplete: s.kind === "secret" ? "new-password" : "off",
        spellcheck: "false",
        "aria-describedby": msgId,
      });
    row.input.setAttribute("aria-label", s.label || s.key);
    row.input.addEventListener("input", () => markDirty(row));
    row.input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (!multiline || event.ctrlKey || event.metaKey) && !row.save.disabled) {
        event.preventDefault();
        save(row, row.input.value);
      }
      if (event.key === "Escape" && isDirty(row)) {
        event.preventDefault();
        row.input.value = row.original;
        markDirty(row);
      }
    });
    row.save = el("button", { class: "btn btn-small", type: "button", text: "Save", disabled: true, onclick: () => save(row, row.input.value) });
    row.unset = el("button", { class: "btn btn-small", type: "button", onclick: () => save(row, null) });
    row.control = el("div", { class: "setting-control" },
      el("div", { class: "setting-row" }, multiline ? null : row.input, row.save, row.unset),
      multiline ? row.input : null,
      row.message);
  }

  function isDirty(row) {
    if (row.setting.kind === "bool") return false;
    return row.setting.kind === "secret" ? row.input.value !== "" : row.input.value !== row.original;
  }

  function syncSave(row) {
    row.save.disabled = row.setting.locked || !isDirty(row) || row.busy;
  }

  // The user typed: a shown validation error no longer describes the field.
  function markDirty(row) {
    syncSave(row);
    row.input.classList.remove("is-invalid");
    row.input.removeAttribute("aria-invalid");
  }

  function makeRow(setting) {
    const row = { setting, original: "", busy: false };
    row.sourceBadge = el("span", { class: "badge" });
    row.restart = el("span", { class: "badge badge-warn", text: "restart needed", title: "Changes apply after qwen-proxy restarts" });
    row.defaultText = el("span", { class: "muted mono trunc" });
    row.overridden = el("span", { class: "inline-note" });
    // Who may reach the server and which programs it starts: the server refuses these from the page.
    row.lockNote = setting.locked
      ? el("span", { class: "inline-note" }, "Read-only here: change this with ", el("span", { class: "mono", text: "qwen-proxy config set" }))
      : null;
    controlFor(row);
    row.node = el("div", { class: "setting" },
      el("div", {},
        el("div", {}, el("span", { class: "setting-label", text: setting.label || setting.key }), " ",
          el("span", { class: "setting-key mono", text: setting.key })),
        setting.help ? el("p", { class: "setting-help", text: setting.help }) : null,
        el("div", { class: "setting-meta" }, row.sourceBadge, row.restart, row.defaultText, row.overridden, row.lockNote)),
      row.control);
    return row;
  }

  function show(row, setting) {
    row.setting = setting;
    const [sourceText, sourceKind] = SOURCE[setting.source] ?? [setting.source ?? "unknown", "unknown"];
    setBadge(row.sourceBadge, `from ${sourceText}`, sourceKind);
    row.sourceBadge.title = setting.source === "flag" || setting.source === "env"
      ? "Set outside the config file; that value wins over one saved here"
      : "";
    row.restart.hidden = !setting.restart;
    const def = setting.kind === "secret" ? null : setting.default;
    setText(row.defaultText, def !== null && def !== undefined && def !== "" ? `default ${def}` : "");
    row.defaultText.title = def ?? "";
    setText(row.overridden, setting.overridden ? "a value saved here does not apply while this is set" : "");

    // A saved value that waits for a restart: the server still reports the running one, so keep showing the saved one.
    if (row.pending !== undefined && (setting.value ?? null) === row.pending) delete row.pending;
    const current = row.pending !== undefined ? row.pending ?? setting.default : setting.value;

    row.input.disabled = Boolean(setting.locked) || row.busy;
    if (setting.kind === "bool") {
      row.input.checked = TRUE.has(String(current ?? setting.default ?? "").toLowerCase());
      setText(row.state, row.input.checked ? "On" : "Off");
      return;
    }
    if (setting.kind === "secret") {
      row.original = "";
      row.input.placeholder = setting.value ? "set (hidden); type to replace" : "not set";
      setText(row.unset, "Clear");
      slot(row.unset, Boolean(setting.value));
    } else {
      const value = current ?? "";
      const editing = document.activeElement === row.input || isDirty(row);
      row.original = value;
      if (!editing) row.input.value = value;
      row.input.placeholder = setting.default ? `default ${setting.default}` : "";
      setText(row.unset, "Use default");
      slot(row.unset, setting.source === "config" || setting.source === ".env");
    }
    if (setting.locked) {
      slot(row.save, false);
      slot(row.unset, false);
    }
    syncSave(row);
  }

  async function save(row, value) {
    const s = row.setting;
    row.busy = true;
    row.input.disabled = true;
    if (row.save) row.save.disabled = true;
    if (row.unset) row.unset.disabled = true;
    row.message.className = "inline-note";
    setText(row.message, "Saving");
    try {
      const result = await post("/settings", { key: s.key, value });
      row.input.classList.remove("is-invalid");
      row.input.removeAttribute("aria-invalid");
      if (s.kind === "secret") row.input.value = "";
      // restart: live after a restart. applied false without restart: a flag, env var or .env value wins (the note says which).
      const live = result.applied !== false;
      row.message.className = live && !result.restart ? "inline-ok" : "inline-note";
      const outcome = result.restart ? "Restart qwen-proxy to apply it." : live ? "Applied." : null;
      const note = result.note ? `${String(result.note).charAt(0).toUpperCase()}${String(result.note).slice(1)}` : null;
      setText(row.message, [value === null ? "Unset." : "Saved.", note ?? outcome].filter(Boolean).join(" "));
      if (s.kind !== "bool" && s.kind !== "secret") row.original = row.input.value;
      if (result.restart && s.kind !== "secret") row.pending = value;
      else delete row.pending;
      await load(true);
    } catch (error) {
      row.message.className = "inline-error";
      setText(row.message, error.message);
      if (s.kind === "bool") {
        row.input.checked = !row.input.checked;
      } else {
        row.input.classList.add("is-invalid");
        row.input.setAttribute("aria-invalid", "true");
      }
    } finally {
      row.busy = false;
      row.input.disabled = false;
      if (row.unset) row.unset.disabled = row.unset.classList.contains("is-absent");
      if (s.kind === "bool") setText(row.state, row.input.checked ? "On" : "Off");
      else syncSave(row);
      if (row.message.className === "inline-error" && s.kind !== "bool") row.input.focus();
    }
  }

  function applyFilter() {
    const text = search.value.trim().toLowerCase();
    let any = false;
    for (const group of groupsNode.children) {
      let groupAny = false;
      for (const node of group.querySelectorAll(".setting")) {
        const row = rows.get(node.dataset.key);
        const s = row.setting;
        const visible = (!changedOnly.checked || s.source !== "default")
          && (!text || [s.key, s.label, s.help].some((v) => v && String(v).toLowerCase().includes(text)));
        node.hidden = !visible;
        groupAny ||= visible;
      }
      group.hidden = !groupAny;
      any ||= groupAny;
    }
    noMatch.hidden = any || !rows.size;
  }

  function render(data) {
    const groups = Array.isArray(data.groups) ? data.groups : [];
    fill(pathNote, data.path ? el("span", {}, "Saved to ", el("span", { class: "mono", text: data.path })) : "");
    const shape = JSON.stringify(groups.map((g) => [g.name, (g.settings ?? []).map((s) => `${s.key}:${s.kind}`)]));
    if (shape !== layout) {
      layout = shape;
      rows.clear();
      fill(groupsNode, ...groups.map((group) => el("section", { class: "group", "aria-label": group.name },
        el("h3", { class: "group-title", text: group.name }),
        (group.settings ?? []).map((setting) => {
          const row = makeRow(setting);
          row.node.dataset.key = setting.key;
          rows.set(setting.key, row);
          return row.node;
        }))));
    }
    for (const group of groups) for (const setting of group.settings ?? []) show(rows.get(setting.key), setting);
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
  }

  return { show: () => load(), hide() {} };
}
