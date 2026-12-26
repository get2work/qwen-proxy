// Chats tab: the chats qwen-proxy created; select, retitle, prune (typed confirmation) or forget. chats_clean.js deletes all old ones.

import { get, post, query } from "./api.js";
import { el, setText, stateBox, trunc, none, fmtAge, fmtTime, fmtFull, fmtInt, plural, fill } from "./dom.js";
import { openDialog } from "./dialog.js";
import { createCleanup, sentence, trouble, BATCH, BATCH_TIMEOUT_MS } from "./chats_clean.js";
import { createRetitle } from "./chats_retitle.js";
import { ALL, accountsOf, deletable, helpLink, nameOf, ownerOf, rowNote, stayNotes } from "./chat_owners.js";

export function createChats(panel) {
  const days = el("input", { class: "input input-narrow", type: "number", min: "0", step: "1", inputmode: "numeric", placeholder: "any", "aria-label": "Older than this many days", onchange: () => load() });
  const project = el("select", { class: "select", "aria-label": "Project", onchange: () => { load(); cleanup.count(); } }, el("option", { value: "", text: "All projects" }));
  const account = el("select", { class: "select", "aria-label": "Account", hidden: true, onchange: () => { load(); cleanup.count(); } }, el("option", { value: ALL, text: "All accounts" }));
  account.value = ALL;
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: show });
  const retitle = createRetitle({ onChange: show, onBusy() {
    cleanup.sync();
    updateSelection();
  } });
  const cleanup = createCleanup({ project: () => project.value, account: () => account.value || ALL, onChange: () => load(), onBusy: () => updateSelection(), retitling: retitle.busy });
  const preview = el("button", { class: "btn", type: "button", text: "Preview titles", disabled: true, onclick: () => retitle.ask(accounts, chats.filter((chat) => selected.has(chat.id))) });
  const selectShown = el("button", { class: "btn", type: "button", text: "Select all shown", onclick: () => selectAll(true) });
  const selectionText = el("span", { class: "muted small", "aria-live": "polite" });
  const pruneButton = el("button", { class: "btn btn-danger", type: "button", text: "Delete at Qwen", disabled: true, onclick: () => checkSelection(openPrune) });
  const forgetButton = el("button", { class: "btn", type: "button", text: "Forget locally", disabled: true, onclick: () => checkSelection(openForget) });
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
  const stays = el("div", { class: "callout", role: "status", hidden: true });

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Chats" }), el("span", { class: "spacer" }),
      el("div", { class: "toolbar" },
        el("label", { class: "check" }, "Older than", days, "days"),
        project, account, refresh)),
    el("p", { class: "lead", text: "Only chats that qwen-proxy created are listed. Preview new titles before renaming them at Qwen. Deleting removes chats from your Qwen account; forgetting only drops them from the proxy's record." }),
    stays,
    cleanup.node,
    el("div", { class: "toolbar toolbar-gap" }, selectShown, preview, pruneButton, forgetButton, clearButton, selectionText),
    retitle.node, message, state.node, wrap, foot,
  );

  let chats = [];
  let accounts = accountsOf(null);
  const selected = new Set();
  const rowById = new Map();
  const projectsSeen = new Set();
  let hasData = false;
  let loading = false;
  let again = false;

  function updateSelection() {
    for (const id of [...selected]) if (!rowById.has(id)) selected.delete(id);
    const chosen = chats.filter((chat) => selected.has(chat.id));
    const prunable = deletable(accounts, chosen).reduce((sum, [, own]) => sum + own.length, 0);
    setText(selectionText, selected.size
      ? `${plural(selected.size, "chat")} selected${prunable !== selected.size ? `, ${fmtInt(prunable)} can be deleted` : ""}`
      : "Nothing selected");
    const wait = loading || cleanup.busy() || cleanup.asking() || retitle.busy();
    preview.disabled = pruneButton.disabled = wait || prunable === 0;
    forgetButton.disabled = wait || !chosen.some((chat) => chat.reason !== "running");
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
    const owner = accounts.find((one) => one.id === ownerOf(chat)) ?? { id: ownerOf(chat) };
    const reason = rowNote(chat, owner);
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
        accounts.length > 1 ? el("span", { class: "cell-sub" }, el("span", { class: "visually-hidden", text: "Account: " }), nameOf(owner)) : null,
        reason ? el("span", { class: "cell-sub", text: reason }) : null),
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
    accounts = accountsOf(data);
    showAccounts(data);
    rowById.clear();
    fill(tbody, ...chats.map(row));
    for (const chat of chats) if (chat.project) projectsSeen.add(chat.project);
    const current = project.value;
    const names = [...projectsSeen].sort();
    if (project.options.length - 1 !== names.length) {
      fill(project, el("option", { value: "", text: "All projects" }), ...names.map((name) => el("option", { value: name, text: name })));
      project.value = current;
    }
    const filtered = days.value !== "" || project.value !== "" || account.value !== ALL;
    if (!chats.length) {
      wrap.hidden = true;
      if (filtered) state.empty("No chat matches", `Try fewer days${accounts.length > 1 ? ", all accounts" : ""} or all projects.`);
      else state.empty("No chats yet", "qwen-proxy has not created any chats, or they were all deleted.");
    } else {
      state.hide();
      wrap.hidden = false;
    }
    fill(foot, 
      el("span", { text: `${plural(chats.length, "chat")} shown of ${fmtInt(data.total ?? chats.length)} in the record` }),
      data.path ? el("span", {}, "Record: ", el("span", { class: "mono", title: data.path, text: data.path })) : null,
    );
  }

  /** The choice of the account, and why the chats of some cannot be deleted now. */
  function showAccounts(data) {
    const chosen = account.value;
    account.hidden = accounts.length < 2;
    fill(account, el("option", { value: ALL, text: "All accounts" }), accounts.map((one) => el("option", { value: one.id, text: `${nameOf(one)} (${fmtInt(one.chats ?? 0)})` })));
    account.value = accounts.some((one) => one.id === chosen) ? chosen : ALL;
    if (account.value !== chosen) { // that account is gone, and this list was of it
      again = true;
      cleanup.count();
    }
    const notes = stayNotes(accounts, chats);
    if (data.accounts_error) notes.unshift(el("li", { text: `Only the chats of the default account are shown: ${data.accounts_error}` }));
    const said = notes.map((node) => node.textContent).join();
    stays.hidden = !notes.length;
    if (said !== stays.dataset.said) fill(stays, "Chats that cannot be deleted at Qwen now:", el("ul", {}, notes));
    stays.dataset.said = said;
  }

  async function load() {
    if (loading) {
      again = true; // what is being read may be older than what was just deleted
      return;
    }
    loading = true;
    let fresh = false;
    refresh.disabled = preview.disabled = pruneButton.disabled = forgetButton.disabled = true;
    if (!hasData) state.loading("Loading chats");
    const n = days.value === "" ? null : Math.max(0, Math.floor(Number(days.value)));
    try {
      const data = await get(`/chats${query({ older_than: n === null || Number.isNaN(n) ? null : `${n}d`, project: project.value, account: account.value || ALL })}`);
      hasData = true;
      render(data);
      fresh = true;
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
      return false;
    }
    updateSelection();
    return fresh;
  }

  async function checkSelection(open) {
    const before = new Set(selected);
    if (!await load() || cleanup.busy() || cleanup.asking()) return;
    const chosen = chats.filter((chat) => before.has(chat.id) && selected.has(chat.id));
    if (chosen.length) open(chosen);
    else setText(message, "Those chats are no longer listed.");
  }

  function show() {
    load();
    cleanup.count();
  }

  function titles(list) {
    const names = new Map(accounts.map((owner) => [owner.id, nameOf(owner)]));
    const line = (chat) => el("li", {}, chat.title || "Untitled chat", accounts.length > 1 ? ` (${names.get(ownerOf(chat))})` : null,
      el("span", { class: "muted mono", text: ` ${chat.id}` }));
    return [el("ul", { class: "dialog-list" }, list.slice(0, 8).map(line)), list.length > 8 ? el("details", { class: "fold" },
      el("summary", { text: `Show the other ${fmtInt(list.length - 8)}` }), el("ul", { class: "dialog-list" }, list.slice(8).map(line))) : null];
  }

  function openPrune(chosen) {
    const several = accounts.length > 1;
    let room = BATCH;
    const every = deletable(accounts, chosen);
    const groups = every.map(([owner, own]) => {
      const part = own.slice(0, room);
      room -= part.length;
      return [owner, part];
    }).filter(([, part]) => part.length);
    const targets = groups.flatMap(([, part]) => part);
    const possible = every.reduce((sum, [, own]) => sum + own.length, 0);
    const n = targets.length;
    if (!n) {
      setText(message, "None of those chats can be deleted now.");
      cleanup.count();
      return;
    }
    const phrase = `DELETE ${n}`;
    openDialog(`Delete ${plural(n, "chat")} at Qwen`, (dlg) => {
      const input = el("input", { class: "input mono", id: "prune-confirm", autocomplete: "off", spellcheck: "false", "aria-describedby": "prune-error" });
      const error = el("div", { class: "inline-error", id: "prune-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: `Delete ${plural(n, "chat")}`, disabled: true });
      const stay = stayNotes(accounts, chosen, () => dlg.close());
      const body = el("div", { class: "chat-choice" },
        el("p", { text: `This deletes ${plural(n, "chat")} from your Qwen account${groups.length > 1 ? "s" : several ? ` ${nameOf(groups[0][0])}` : ""}. It cannot be undone. A chat that is answering right now stays.` }),
        groups.length > 1 ? el("ul", { class: "dialog-list" }, groups.map(([owner, part]) => el("li", {}, el("strong", { text: nameOf(owner) }), `: ${plural(part.length, "chat")}`))) : null,
        stay.length ? el("div", { class: "callout clean-stay" }, "Not included:", el("ul", {}, stay)) : null,
        possible > n ? el("p", { class: "muted", text: `At most ${BATCH} chats are deleted at a time; run it again for the rest.` }) : null,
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
        if (input.disabled || !ready()) return;
        confirm.disabled = cancel.disabled = input.disabled = true;
        dlg.setBusy(true);
        dlg.dialog.focus();
        setText(error, "");
        setText(confirm, "Deleting");
        try {
          const results = [];
          for (const [owner, part] of groups) {
            // Older servers check for running chats only when they get an age.
            const sent = { ids: part.map((chat) => chat.id), confirm: `DELETE ${part.length}`, ...(owner.legacy ? { older_than: "0d" } : { account: owner.id }) };
            try {
              results.push([owner, part, await post("/chats/prune", sent, { timeout: BATCH_TIMEOUT_MS })]);
            } catch (failure) {
              if (groups.length === 1) throw failure;
              results.push([owner, part, null, failure]);
              if (failure.network) break; // the server is gone: the rest is not sent
            }
          }
          done(results);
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

      /** `results`: [account, its chats, the answer, or null and the error] of each account that was asked. */
      function done(results) {
        const sum = (key) => results.reduce((total, [, , result]) => total + (result?.[key] ?? 0), 0);
        for (const chat of targets) selected.delete(chat.id);
        const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
        function words([owner, part, result, failure]) {
          if (failure) return `${sentence(failure.message)}${failure.network ? " Whether its chats went is not known." : ""}`;
          const { deleted = 0, gone = 0, failed = 0, kept = 0 } = result;
          const left = part.length - deleted - gone - failed - kept;
          const stopped = result.stopped || result.errors?.some((text) => text.startsWith("stopped: "));
          return [`Deleted ${fmtInt(deleted)}, already gone ${fmtInt(gone)}, failed ${fmtInt(failed)}.`,
            kept ? `${plural(kept, "chat")} ${kept === 1 ? "was" : "were"} in use and ${kept === 1 ? "stays" : "stay"}.` : null,
            stopped ? `Stopped: ${sentence(trouble(result, owner))}` : null,
            stopped && left > 0 ? `${plural(left, "chat")} untouched.` : null].filter(Boolean).join(" ");
        }
        const help = (result) => (result?.stopped && helpLink(result.stopped.reason) ? [" ", helpLink(result.stopped.reason, () => dlg.close())] : null);
        const failed = results.flatMap(([owner, , result]) => (result?.errors ?? []).filter((text) => !text.startsWith("stopped: "))
          .map((text) => `${several ? `${nameOf(owner)}: ` : ""}${text}`));
        const asked = results.map(([owner]) => owner.id);
        fill(body,
          !several ? el("p", {}, words(results[0]), help(results[0][2]))
            : el("ul", { class: "dialog-list" }, results.map((row) => el("li", {}, el("strong", { text: nameOf(row[0]) }), `: ${words(row)}`, help(row[2]))),
              groups.filter(([owner]) => !asked.includes(owner.id)).map(([owner]) => el("li", {}, el("strong", { text: nameOf(owner) }), ": not asked, as qwen-proxy did not answer."))),
          failed.length ? el("ul", { class: "dialog-list inline-error" }, failed.map((text) => el("li", { text }))) : null);
        cancel.replaceWith(close);
        confirm.remove();
        close.focus();
        setText(message, `Deleted ${plural(sum("deleted"), "chat")}${sum("failed") ? `, ${fmtInt(sum("failed"))} failed` : ""}${sum("kept") ? `, ${fmtInt(sum("kept"))} in use and kept` : ""}.`);
        show();
      }
      // Focusing the field scrolls the warning and account counts out of view on a phone.
      dlg.dialog.setAttribute("autofocus", "");
      return { body, actions: [cancel, confirm], focus: dlg.dialog };
    });
  }

  function openForget(selection) {
    const available = selection.filter((chat) => chat.reason !== "running");
    const inUse = selection.length - available.length;
    const chosen = available.slice(0, BATCH);
    if (!chosen.length) {
      setText(message, "Chats in use stay in the record.");
      return;
    }
    openDialog(`Forget ${plural(chosen.length, "chat")} locally`, (dlg) => {
      const error = el("div", { class: "inline-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-primary", type: "button", text: "Forget locally" });
      const body = el("div", { class: "chat-choice" },
        el("p", { text: "qwen-proxy removes these chats from its local record only. Nothing is deleted at Qwen." }),
        inUse ? el("p", { class: "muted", text: `Not included: ${plural(inUse, "chat")} in use.` }) : null,
        available.length > BATCH ? el("p", { class: "muted", text: `At most ${BATCH} chats are forgotten at a time; run it again for the rest.` }) : null,
        titles(chosen), error);
      confirm.addEventListener("click", async () => {
        confirm.disabled = cancel.disabled = true;
        dlg.setBusy(true);
        dlg.dialog.focus();
        try {
          const result = await post("/chats/forget", { ids: chosen.map((chat) => chat.id) });
          for (const chat of chosen) selected.delete(chat.id);
          setText(message, `Forgot ${plural(result.forgotten ?? 0, "chat")} locally.${result.kept ? ` Kept ${plural(result.kept, "chat")} in use.` : ""}`);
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

  return { show, hide() {}, cleaning: cleanup.busy, retitling: retitle.busy };
}
