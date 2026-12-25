// Chats tab: the chats qwen-proxy created; select, prune (typed confirmation) or forget. chats_clean.js deletes all old ones.

import { get, post, query } from "./api.js";
import { el, setText, stateBox, trunc, none, badge, fmtAge, fmtTime, fmtFull, fmtInt, plural, fill } from "./dom.js";
import { openDialog } from "./dialog.js";
import { createCleanup, BATCH_TIMEOUT_MS } from "./chats_clean.js";

const PRUNE_LIMIT = 200;

export function createChats(panel) {
  const days = el("input", { class: "input input-narrow", type: "number", min: "0", step: "1", inputmode: "numeric", placeholder: "any", "aria-label": "Older than this many days", onchange: () => load() });
  const project = el("select", { class: "select", "aria-label": "Project", onchange: () => { load(); cleanup.count(); } }, el("option", { value: "", text: "All projects" }));
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: show });
  const cleanup = createCleanup({ project: () => project.value, onChange: () => load(), onBusy: () => updateSelection() });
  const selectShown = el("button", { class: "btn", type: "button", text: "Select all shown", onclick: () => selectAll(true) });
  const selectionText = el("span", { class: "muted small", "aria-live": "polite" });
  const pruneButton = el("button", { class: "btn btn-danger", type: "button", text: "Delete at Qwen", disabled: true, onclick: openPrune });
  const forgetButton = el("button", { class: "btn", type: "button", text: "Forget", disabled: true, onclick: openForget });
  const clearButton = el("button", { class: "btn", type: "button", text: "Clear selection", disabled: true, onclick: () => selectAll(false) });
  const message = el("div", { class: "inline-note", role: "status" });
  const state = stateBox();
  const headCheck = el("input", { type: "checkbox", "aria-label": "Select all shown chats", onchange: () => selectAll(headCheck.checked) });
  const tbody = el("tbody");
  const wrap = el("div", { class: "table-wrap", hidden: true }, el("table", { "aria-label": "Chats created by qwen-proxy" },
    el("thead", {}, el("tr", {},
      el("th", { class: "cell-check", scope: "col" }, headCheck),
      el("th", { scope: "col", text: "Title" }),
      el("th", { scope: "col", text: "Project", class: "hide-tiny" }),
      el("th", { scope: "col", text: "Model", class: "hide-narrow" }),
      el("th", { scope: "col", text: "Created", class: "hide-medium" }),
      el("th", { scope: "col", text: "Last used" }),
      el("th", { scope: "col", text: "Age", class: "num" }),
      el("th", { scope: "col", text: "Chat id", class: "hide-medium" }))),
    tbody));
  const foot = el("div", { class: "table-foot" });

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Chats" }), el("span", { class: "spacer" }),
      el("div", { class: "toolbar" },
        el("label", { class: "check" }, "Older than", days, "days"),
        project, refresh)),
    el("p", { class: "lead", text: "Only chats qwen-proxy created for the current login are listed. Deleting removes them from your Qwen account; forgetting only drops them from the proxy's record." }),
    cleanup.node,
    el("div", { class: "toolbar toolbar-gap" }, selectShown, pruneButton, forgetButton, clearButton, selectionText),
    message, state.node, wrap, foot,
  );

  let chats = [];
  const selected = new Set();
  const rowById = new Map();
  const projectsSeen = new Set();
  let hasData = false;
  let loading = false;
  let again = false;

  function updateSelection() {
    for (const id of [...selected]) if (!rowById.has(id)) selected.delete(id);
    const prunable = chats.filter((chat) => selected.has(chat.id) && chat.prunable).length;
    setText(selectionText, selected.size
      ? `${plural(selected.size, "chat")} selected${prunable !== selected.size ? `, ${fmtInt(prunable)} can be deleted` : ""}`
      : "Nothing selected");
    pruneButton.disabled = prunable === 0 || cleanup.busy();
    forgetButton.disabled = selected.size === 0 || cleanup.busy();
    clearButton.disabled = selected.size === 0;
    selectShown.disabled = !chats.length;
    headCheck.checked = chats.length > 0 && selected.size === chats.length;
    headCheck.indeterminate = selected.size > 0 && selected.size < chats.length;
    for (const [id, { tr, box }] of rowById) {
      box.checked = selected.has(id);
      tr.classList.toggle("is-selected", box.checked);
    }
  }

  function selectAll(on) {
    if (on) for (const chat of chats) selected.add(chat.id);
    else selected.clear();
    updateSelection();
  }

  function row(chat) {
    const title = chat.title || "Untitled chat";
    const box = el("input", {
      type: "checkbox", "aria-label": `Select ${title}`,
      onchange: () => {
        if (box.checked) selected.add(chat.id);
        else selected.delete(chat.id);
        updateSelection();
      },
    });
    const tr = el("tr", {},
      el("td", { class: "cell-check" }, box),
      el("td", { class: "cell-title" }, el("span", { class: "trunc", title: `${title}\n${chat.id}`, text: title }),
        chat.prunable ? null : el("span", { class: "cell-sub", title: "qwen-proxy will not delete this chat right now", text: "kept: in use" })),
      el("td", { class: "cell-max hide-tiny" }, chat.project ? trunc(chat.project) : none()),
      el("td", { class: "cell-max hide-narrow" }, chat.model ? trunc(chat.model, "mono") : none()),
      el("td", { class: "nowrap hide-medium", title: fmtFull(chat.created), text: fmtTime(chat.created) }),
      el("td", { class: "nowrap", title: fmtFull(chat.last_used), text: fmtTime(chat.last_used) }),
      el("td", { class: "num nowrap", text: fmtAge(chat.age_s) }),
      el("td", { class: "cell-max hide-medium" }, trunc(chat.id, "mono")));
    rowById.set(chat.id, { tr, box });
    return tr;
  }

  function render(data) {
    chats = Array.isArray(data.chats) ? data.chats : [];
    rowById.clear();
    fill(tbody, ...chats.map(row));
    for (const chat of chats) if (chat.project) projectsSeen.add(chat.project);
    const current = project.value;
    const names = [...projectsSeen].sort();
    if (project.options.length - 1 !== names.length) {
      fill(project, el("option", { value: "", text: "All projects" }), ...names.map((name) => el("option", { value: name, text: name })));
      project.value = current;
    }
    const filtered = days.value !== "" || project.value !== "";
    if (!chats.length) {
      wrap.hidden = true;
      if (filtered) state.empty("No chat matches", "Try fewer days or all projects.");
      else state.empty("No chats yet", "qwen-proxy has not created any chats for this login, or they were all pruned.");
    } else {
      state.hide();
      wrap.hidden = false;
    }
    fill(foot, 
      el("span", { text: `${plural(chats.length, "chat")} shown of ${fmtInt(data.total ?? chats.length)} in the record` }),
      data.path ? el("span", {}, "Record: ", el("span", { class: "mono", title: data.path, text: data.path })) : null,
    );
    updateSelection();
  }

  async function load() {
    if (loading) {
      again = true; // what is being read may be older than what was just deleted
      return;
    }
    loading = true;
    refresh.disabled = true;
    if (!hasData) state.loading("Loading chats");
    const n = days.value === "" ? null : Math.max(0, Math.floor(Number(days.value)));
    try {
      const data = await get(`/chats${query({ older_than: n === null || Number.isNaN(n) ? null : `${n}d`, project: project.value })}`);
      hasData = true;
      render(data);
    } catch (error) {
      if (hasData) setText(message, `Could not refresh: ${error.message}`);
      else state.error(error.message, load);
    } finally {
      loading = false;
      refresh.disabled = false;
    }
    if (again) {
      again = false;
      await load();
    }
  }

  function show() {
    load();
    cleanup.count();
  }

  function titles(list) {
    const shown = list.slice(0, 8).map((chat) => el("li", {}, chat.title || "Untitled chat", el("span", { class: "muted mono", text: ` ${chat.id}` })));
    if (list.length > 8) shown.push(el("li", { class: "muted", text: `and ${fmtInt(list.length - 8)} more` }));
    return el("ul", { class: "dialog-list" }, shown);
  }

  function openPrune() {
    const chosen = chats.filter((chat) => selected.has(chat.id));
    const skipped = chosen.filter((chat) => !chat.prunable).length;
    const targets = chosen.filter((chat) => chat.prunable).slice(0, PRUNE_LIMIT);
    const n = targets.length;
    const phrase = `DELETE ${n}`;
    openDialog(`Delete ${plural(n, "chat")} at Qwen`, (dlg) => {
      const input = el("input", { class: "input mono", id: "prune-confirm", autocomplete: "off", spellcheck: "false", "aria-describedby": "prune-error" });
      const error = el("div", { class: "inline-error", id: "prune-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: `Delete ${plural(n, "chat")}`, disabled: true });
      const body = el("div", {},
        el("p", { text: `This deletes ${plural(n, "chat")} from your Qwen account. It cannot be undone.` }),
        skipped ? el("p", { class: "muted", text: `${plural(skipped, "selected chat")} ${skipped === 1 ? "is" : "are"} skipped: qwen-proxy will not delete ${skipped === 1 ? "it" : "them"} right now.` }) : null,
        chosen.length - skipped > PRUNE_LIMIT ? el("p", { class: "muted", text: `At most ${PRUNE_LIMIT} chats are deleted at a time; run it again for the rest.` }) : null,
        titles(targets),
        el("div", { class: "field" }, el("label", { for: "prune-confirm" }, "Type ", el("strong", { class: "mono", text: phrase }), " to confirm"), input, error));

      const ready = () => input.value.trim() === phrase;
      input.addEventListener("input", () => {
        confirm.disabled = !ready();
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && ready()) run();
      });
      confirm.addEventListener("click", run);

      async function run() {
        confirm.disabled = cancel.disabled = input.disabled = true;
        dlg.setBusy(true);
        dlg.dialog.focus();
        setText(error, "");
        setText(confirm, "Deleting");
        try {
          const result = await post("/chats/prune", { ids: targets.map((chat) => chat.id), confirm: phrase }, { timeout: BATCH_TIMEOUT_MS });
          for (const chat of targets) selected.delete(chat.id);
          const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
          fill(body, 
            el("p", { text: `Deleted ${fmtInt(result.deleted ?? 0)}, already gone ${fmtInt(result.gone ?? 0)}, failed ${fmtInt(result.failed ?? 0)}.` }),
            Array.isArray(result.errors) && result.errors.length ? el("ul", { class: "dialog-list inline-error" }, result.errors.map((text) => el("li", { text }))) : null);
          cancel.replaceWith(close);
          confirm.remove();
          close.focus();
          setText(message, `Deleted ${plural(result.deleted ?? 0, "chat")}${result.failed ? `, ${fmtInt(result.failed)} failed` : ""}.`);
          show();
        } catch (failure) {
          setText(error, failure.message);
          setText(confirm, `Delete ${plural(n, "chat")}`);
          cancel.disabled = input.disabled = false;
          confirm.disabled = !ready();
          input.focus();
        } finally {
          dlg.setBusy(false);
        }
      }
      return { body, actions: [cancel, confirm], focus: input };
    });
  }

  function openForget() {
    const chosen = chats.filter((chat) => selected.has(chat.id));
    openDialog(`Forget ${plural(chosen.length, "chat")}`, (dlg) => {
      const error = el("div", { class: "inline-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-primary", type: "button", text: "Forget" });
      const body = el("div", {},
        el("p", { text: "They stay in your Qwen account. qwen-proxy drops them from its record, so it will not reuse or prune them." }),
        titles(chosen), error);
      confirm.addEventListener("click", async () => {
        confirm.disabled = cancel.disabled = true;
        dlg.setBusy(true);
        dlg.dialog.focus();
        try {
          const result = await post("/chats/forget", { ids: chosen.map((chat) => chat.id) });
          for (const chat of chosen) selected.delete(chat.id);
          setText(message, `Forgot ${plural(result.forgotten ?? 0, "chat")}.`);
          dlg.setBusy(false);
          dlg.close();
          show();
        } catch (failure) {
          setText(error, failure.message);
          confirm.disabled = cancel.disabled = false;
          dlg.setBusy(false);
        }
      });
      return { body, actions: [cancel, confirm], focus: cancel };
    });
  }

  return { show, hide() {}, cleaning: cleanup.busy };
}
