// Projects tab: the projects requests may use (add, remove, their model ids to copy), routing, and the projects seen.

import { get, post, del, seg } from "./api.js";
import { el, setText, stateBox, trunc, none, badge, fmtTime, fmtFull, plural, fill } from "./dom.js";
import { openDialog, field } from "./dialog.js";

const BAD_NAME = /[=;,@/\\?#%]|\.\./;

/** A button that copies text, with "Copied" feedback; falls back to selecting a field when the clipboard is refused. */
function copyButton(text) {
  const button = el("button", { class: "btn btn-small", type: "button", text: "Copy", "aria-label": `Copy ${text}` });
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      setText(button, "Copied");
    } catch {
      const input = el("input", { class: "input mono", value: text, readonly: true, "aria-label": `${text}, select and copy` });
      button.replaceWith(input);
      input.select();
      return;
    }
    setTimeout(() => setText(button, "Copy"), 1500);
  });
  return button;
}

export function createProjects(panel) {
  const updated = el("span", { class: "muted small" });
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: () => load() });
  const add = el("button", { class: "btn btn-primary", type: "button", text: "Add project", onclick: () => openAdd() });
  const message = el("div", { class: "inline-note toolbar-gap", role: "status" });
  const state = stateBox();
  const content = el("div", { hidden: true });

  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "Projects" }), el("span", { class: "spacer" }), updated,
      el("div", { class: "toolbar" }, add, refresh)),
    message, state.node, content,
  );

  let data = null;

  function yesNo(value, yes, no) {
    return value ? badge(yes, "ok") : badge(no, "outline");
  }

  function project(p) {
    if (!p) return none();
    return el("span", {}, p.name ?? "unnamed", p.id ? el("span", { class: "mono muted", text: ` ${p.id}` }) : null);
  }

  function modelIds(name) {
    const ids = (Array.isArray(data.models) ? data.models : []).filter((id) => String(id).endsWith(`@${name}`));
    if (!ids.length) return none("suffix routing is off");
    return el("details", { class: "ids" },
      el("summary", { text: plural(ids.length, "model id") }),
      el("ul", { class: "id-list" }, ids.map((id) => el("li", {}, el("span", { class: "mono trunc", title: id, text: id }), copyButton(id)))));
  }

  function entriesSection() {
    const entries = Array.isArray(data.entries) ? data.entries : [];
    if (!entries.length) {
      return el("div", { class: "state" },
        el("div", { class: "state-title", text: "No projects yet" }),
        el("div", { text: "Add one to let your agents pick it with a model id like qwen3-coder-plus@name or a folder." }));
    }
    return el("div", { class: "table-wrap" }, el("table", { "aria-label": "Projects" },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", text: "Project" }),
        el("th", { scope: "col", text: "Folders", class: "hide-narrow" }),
        el("th", { scope: "col", text: "Qwen id", class: "hide-medium" }),
        el("th", { scope: "col", text: "Last used", class: "hide-tiny" }),
        el("th", { scope: "col", text: "Model ids for clients" }),
        el("th", { scope: "col" }, el("span", { class: "visually-hidden", text: "Actions" })))),
      el("tbody", {}, entries.map((entry) => el("tr", {},
        el("td", { class: "nowrap" }, el("span", { title: entry.name, text: entry.name }), entry.default ? [" ", badge("default", "accent")] : null),
        el("td", { class: "cell-wide hide-narrow" }, (entry.directories ?? []).length
          ? (entry.directories ?? []).map((dir) => trunc(dir, "mono"))
          : none()),
        el("td", { class: "cell-max hide-medium" }, entry.qwen_id ? trunc(entry.qwen_id, "mono") : none("created on first use")),
        el("td", { class: "nowrap hide-tiny", title: fmtFull(entry.last_used) }, entry.last_used ? fmtTime(entry.last_used) : none("never")),
        el("td", {}, modelIds(entry.name)),
        el("td", { class: "nowrap" }, el("button", {
          class: "btn btn-small btn-danger", type: "button", text: "Remove", "aria-label": `Remove ${entry.name}`,
          onclick: () => openRemove(entry),
        })))))));
  }

  function render() {
    const allowed = Array.isArray(data.allowed) ? data.allowed : [];
    const map = Object.entries(data.map ?? {});
    const known = Array.isArray(data.known) ? data.known : [];

    const routing = el("dl", { class: "kv" },
      el("dt", { text: "Default project" }), el("dd", {}, data.default ? project(data.default) : none("none: chats go to no project")),
      el("dt", { text: "Allowed projects" }), el("dd", {}, allowed.length
        ? el("span", { class: "chips" }, allowed.map((name) => badge(name, "outline")))
        : none("any project")),
      el("dt", { text: "Project named in the prompt" }), el("dd", {}, yesNo(data.from_prompt, "honoured", "ignored")),
      el("dt", { text: "Project header" }), el("dd", {}, yesNo(data.header, "honoured", "ignored")),
      el("dt", { text: "Last used" }), el("dd", {}, data.last
        ? el("span", {}, project(data.last), data.last.source ? el("span", { class: "muted", text: ` (from ${data.last.source})` }) : null)
        : none("none yet")),
    );

    const mapSection = map.length
      ? el("div", { class: "table-wrap" }, el("table", { "aria-label": "Folder to project map" },
        el("thead", {}, el("tr", {}, el("th", { scope: "col", text: "Folder" }), el("th", { scope: "col", text: "Project" }))),
        el("tbody", {}, map.map(([dir, name]) => el("tr", {},
          el("td", { class: "cell-wide" }, trunc(dir, "mono")),
          el("td", {}, String(name)))))))
      : el("div", { class: "state", text: "No folders are mapped to projects." });

    const knownSection = known.length
      ? el("div", { class: "table-wrap" }, el("table", { "aria-label": "Projects seen" },
        el("thead", {}, el("tr", {},
          el("th", { scope: "col", text: "Name" }),
          el("th", { scope: "col", text: "Id", class: "hide-narrow" }),
          el("th", { scope: "col", text: "Source" }),
          el("th", { scope: "col", text: "Last used" }))),
        el("tbody", {}, known.map((p) => el("tr", {},
          el("td", {}, p.name ?? none("unnamed")),
          el("td", { class: "cell-max hide-narrow" }, p.id ? trunc(p.id, "mono") : none()),
          el("td", {}, p.source ?? ""),
          el("td", { class: "nowrap", title: fmtFull(p.last_used) }, p.last_used ? fmtTime(p.last_used) : none("never")))))))
      : el("div", { class: "state", text: "No project has been used since the proxy started." });

    fill(content, 
      data.restart ? el("div", { class: "callout", role: "note", text: "Saved. Restart qwen-proxy for the project changes to take effect." }) : null,
      data.warning ? el("div", { class: "callout", role: "note", text: data.warning }) : null,
      el("div", { class: "section" }, el("h3", { text: "Projects" }), entriesSection()),
      el("div", { class: "section" }, el("h3", { text: "Routing" }), routing),
      el("div", { class: "section" }, el("h3", { text: "Folder map" }), mapSection),
      el("div", { class: "section" }, el("h3", { text: "Projects seen" }), knownSection),
    );
  }

  function show(next) {
    data = next;
    render();
    state.hide();
    content.hidden = false;
    setText(updated, `Updated ${fmtTime(new Date())}`);
  }

  async function load() {
    refresh.disabled = true;
    if (!data) state.loading("Loading the project settings");
    try {
      show(await get("/projects"));
    } catch (error) {
      if (data) setText(updated, `Not updated: ${error.message}`);
      else state.error(error.message, load);
    } finally {
      refresh.disabled = false;
    }
  }

  function openAdd() {
    openDialog("Add a project", (dlg) => {
      const name = el("input", { class: "input", autocomplete: "off", spellcheck: "false" });
      const folder = el("input", { class: "input mono", autocomplete: "off", spellcheck: "false", placeholder: "D:\\code\\my-project" });
      const makeDefault = el("input", { type: "checkbox" });
      const fName = field("Name", name, "Up to 150 characters, without = ; , @ / \\ ? # % or two dots in a row. The Qwen project is created the first time it is used.");
      const fFolder = field("Folder (optional)", folder, "Requests from agents working in this folder go to the project.");
      const formError = el("div", { class: "inline-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const save = el("button", { class: "btn btn-primary", type: "button", text: "Add project" });

      async function submit() {
        fName.set("");
        fFolder.set("");
        setText(formError, "");
        const value = name.value.trim();
        if (!value) return fName.set("A name is needed.");
        if (value.length > 150) return fName.set("At most 150 characters.");
        if (BAD_NAME.test(value)) return fName.set("A name cannot contain = ; , @ / \\ ? # % or two dots in a row.");
        save.disabled = cancel.disabled = true;
        dlg.setBusy(true);
        try {
          const result = await post("/projects", { name: value, directory: folder.value.trim() || null, make_default: makeDefault.checked });
          dlg.setBusy(false);
          dlg.close();
          show(result);
          setText(message, `Added ${value}.`);
        } catch (error) {
          const fields = error.fields ?? {};
          if (fields.directory) fFolder.set(fields.directory);
          if (fields.name || !fields.directory) fName.set(fields.name ?? error.message);
          save.disabled = cancel.disabled = false;
          dlg.setBusy(false);
        }
      }
      save.addEventListener("click", submit);
      for (const input of [name, folder]) {
        input.addEventListener("keydown", (event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            submit();
          }
        });
      }
      return {
        body: el("div", {}, fName.node, fFolder.node,
          el("div", { class: "field" }, el("label", { class: "check" }, makeDefault, "Make it the default project")), formError),
        actions: [cancel, save],
        focus: name,
      };
    });
  }

  function openRemove(entry) {
    openDialog(`Remove ${entry.name}`, (dlg) => {
      const error = el("div", { class: "inline-error", role: "alert" });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: "Remove" });
      confirm.addEventListener("click", async () => {
        confirm.disabled = cancel.disabled = true;
        dlg.setBusy(true);
        try {
          const result = await del(`/projects/${seg(entry.name)}`);
          dlg.setBusy(false);
          dlg.close();
          show(result);
          setText(message, `Removed ${entry.name}.`);
        } catch (failure) {
          setText(error, failure.message);
          confirm.disabled = cancel.disabled = false;
          dlg.setBusy(false);
        }
      });
      const parts = ["It is dropped from the allowed projects", (entry.directories ?? []).length ? "and from the folder map" : null,
        entry.default ? "and is no longer the default" : null].filter(Boolean).join(" ");
      return {
        body: el("div", {},
          el("p", { text: `${parts}.` }),
          el("p", { class: "muted", text: "The Qwen project and its chats stay in your Qwen account." }),
          error),
        actions: [cancel, confirm],
        focus: cancel,
      };
    });
  }

  return { show: load, hide() {} };
}
