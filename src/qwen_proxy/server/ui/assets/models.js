// Models tab: model ids with their limits, and the backup-model rules.

import { get } from "./api.js";
import { el, setText, setTitle, stateBox, none, badge, fmtTokens, fmtInt, fmtTime, fmtFull, fill, copyButton } from "./dom.js";
import { limitFor, limitName, backText, liveText } from "./limits.js";

export function createModels(panel, { usage = null } = {}) {
  const search = el("input", { class: "input input-search", type: "search", placeholder: "Filter models", "aria-label": "Filter models", "data-shortcut": "/", oninput: applyFilter });
  const updated = el("span", { class: "muted small" });
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: () => load() });
  const state = stateBox();
  const fallback = el("div", { class: "section", hidden: true });
  const tbody = el("tbody");
  const modelsSection = el("div", { class: "section", hidden: true },
    el("h3", { text: "Models" }),
    el("div", { class: "table-wrap" }, el("table", { "aria-label": "Models" },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", text: "Model id" }),
        el("th", { scope: "col", text: "Project", class: "hide-tiny" }),
        el("th", { scope: "col", text: "Context", class: "num" }),
        el("th", { scope: "col", text: "Max output", class: "num" }),
        el("th", { scope: "col", text: "Source", class: "hide-tiny" }),
        el("th", { scope: "col", text: "Capabilities", class: "hide-narrow" }))),
      tbody)));
  const noMatch = el("div", { class: "state", hidden: true, text: "No model matches the filter" });

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Models" }), el("span", { class: "spacer" }), search, updated, refresh),
    state.node, fallback, modelsSection, noMatch,
  );

  let models = [];
  let hasData = false;
  // [id, the row, its limit badge, the entry it shows]
  let marks = [];

  /** Marks the rows of a model Qwen refuses now (usage.models), every id that maps to it. */
  function syncLimits() {
    const limits = usage?.limits() ?? [];
    for (const mark of marks) {
      const entry = limitFor(mark.id, limits);
      if (JSON.stringify(entry) === JSON.stringify(mark.entry)) continue;
      mark.entry = entry;
      mark.badge.hidden = !entry;
      fill(mark.badge, entry ? liveText((now) => `limit reached · ${backText(entry, now)}`) : null);
      setTitle(mark.badge, entry ? `${entry.message || `${limitName(entry)} limit reached`}${entry.recovers_at ? ` (resets ${fmtFull(entry.recovers_at)})` : ""}` : null);
      mark.tr.dataset.search = `${mark.search}${entry ? " limit limited" : ""}`;
    }
  }
  usage?.onChange(syncLimits);

  function applyFilter() {
    const text = search.value.trim().toLowerCase();
    let shown = 0;
    for (const tr of tbody.children) {
      const visible = !text || tr.dataset.search.includes(text);
      tr.hidden = !visible;
      shown += visible;
    }
    noMatch.hidden = shown > 0 || !models.length;
  }

  function renderFallback(rules) {
    if (!rules) {
      fallback.hidden = true;
      return;
    }
    const on = Array.isArray(rules.on) ? rules.on : [];
    fallback.hidden = false;
    fill(fallback, 
      el("h3", { text: "Backup models" }),
      el("dl", { class: "kv" },
        el("dt", { text: "State" }), el("dd", {},
          rules.valid ? badge("valid", "ok") : badge("invalid", "bad"),
          rules.error ? el("div", { class: "inline-error", text: rules.error }) : null),
        el("dt", { text: "Switches on" }), el("dd", {}, on.length
          ? el("span", { class: "chips" }, on.map((reason) => badge(reason, "outline")))
          : none("nothing: backups are off")),
        el("dt", { text: "Rules" }), el("dd", {}, rules.rules
          ? el("pre", { class: "rules mono", text: rules.rules })
          : none("no backup models configured"))),
    );
  }

  function render(data) {
    // Base models first, then each project's model@project ids together.
    models = (Array.isArray(data.models) ? data.models : []).slice()
      .sort((a, b) => (a.project ? 1 : 0) - (b.project ? 1 : 0) || String(a.project ?? "").localeCompare(String(b.project ?? "")));
    renderFallback(data.fallback);
    marks = [];
    fill(tbody, ...models.map((model) => {
      const caps = Array.isArray(model.capabilities) ? model.capabilities : [];
      const limit = el("span", { class: "badge badge-warn limit-badge", hidden: true });
      const tr = el("tr", {},
        el("td", { class: "cell-wide" }, el("div", { class: "cell-copy" }, el("span", { class: "trunc mono", title: model.id, text: model.id }), copyButton(model.id, `Copy ${model.id}`)), limit),
        el("td", { class: "hide-tiny" }, model.project ? badge(model.project, "accent") : none("base")),
        el("td", { class: "num nowrap", title: model.context ? `${fmtInt(model.context)} tokens` : null }, model.context ? fmtTokens(model.context) : none("unknown")),
        el("td", { class: "num nowrap", title: model.max_output ? `${fmtInt(model.max_output)} tokens` : null }, model.max_output ? fmtTokens(model.max_output) : none("unknown")),
        el("td", { class: "hide-tiny" }, model.source ?? ""),
        el("td", { class: "hide-narrow" }, caps.length ? el("span", { class: "chips" }, caps.map((cap) => badge(cap, "outline"))) : none()));
      tr.dataset.search = [model.id, model.source, model.project, ...caps].join(" ").toLowerCase();
      marks.push({ id: String(model.id ?? ""), tr, badge: limit, entry: null, search: tr.dataset.search });
      return tr;
    }));
    syncLimits();
    modelsSection.hidden = !models.length;
    if (!models.length) state.empty("No models reported", "The live model list could not be read and there is no built-in list.");
    else state.hide();
    applyFilter();
  }

  async function load() {
    refresh.disabled = true;
    if (!hasData) state.loading("Loading models");
    try {
      const data = await get("/models");
      hasData = true;
      render(data);
      setText(updated, `Updated ${fmtTime(new Date())}`);
    } catch (error) {
      if (hasData) setText(updated, `Not updated: ${error.message}`);
      else state.error(error.message, load);
    } finally {
      refresh.disabled = false;
    }
  }

  return { show: load, hide() {} };
}
