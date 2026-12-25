// Projects tab: the projects requests may use (add, remove, their model ids to copy), routing, and the projects seen.

import { get, post, del, seg } from "./api.js";
import { el, setText, stateBox, trunc, none, badge, toggle, fmtTime, fmtFull, plural, fill, copyButton as copyIcon } from "./dom.js";
import { openDialog, field } from "./dialog.js";
import { stacked } from "./history.js";

const BAD_NAME = /[=;,@/\\?#%]|\.\./;

// How a request may name its project: [field of GET /projects, setting, name, what it does]. Both apply at once.
const SWITCHES = [
  ["header", "QWEN_PROJECT_HEADER", "By model id", "A program may name the project itself, with a model id like qwen4-max@my-app or the X-Qwen-Project header."],
  ["from_prompt", "QWEN_PROJECT_FROM_PROMPT", "By the agent's folder", "Some coding agents write their folder into the prompt; the chat then goes to the project of that folder."],
];

// projects.project_dir_key: the same folder however it is written.
const folderKey = (path) => path.trim().replaceAll("\\", "/").replace(/\/+$/, "").toLowerCase();
/** Why a saved value is not the one in use: the server names the source that wins. */
const because = (result) => String(result.note ?? "another source of this setting wins").replace(/^note: /, "");

const copyButton = (text) => copyIcon(text, `Copy ${text}`);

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
  let busy = false;
  const switchNote = el("div", { class: "setting-msg", role: "status" });

  function project(p) {
    if (!p) return none();
    return el("span", {}, p.name ?? "unnamed", p.id ? el("span", { class: "mono muted", text: ` ${p.id}` }) : null);
  }

  function modelIds(name) {
    const ids = (Array.isArray(data.models) ? data.models : []).filter((id) => String(id).endsWith(`@${name}`));
    if (!ids.length) return none(data.header ? "none" : "off, see Routing");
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
    return el("div", { class: "table-wrap" }, stacked(el("table", { class: "table-stack is-projects", "aria-label": "Projects" },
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
        el("td", {}, el("div", { class: "row-actions" },
          entry.default ? null : el("button", { class: "btn btn-small", type: "button", text: "Make default", "aria-label": `Make ${entry.name} the default project`,
            "data-key": `default:${entry.name}`, onclick: () => makeDefault(entry.name) }),
          el("button", { class: "btn btn-small", type: "button", text: "Folder", "aria-label": `Add a folder to ${entry.name}`, "aria-haspopup": "dialog",
            "data-key": `folder:${entry.name}`, onclick: () => openFolder(entry) }),
          el("button", { class: "btn btn-small btn-danger", type: "button", text: "Remove", "aria-label": `Remove ${entry.name}`,
            onclick: () => openRemove(entry) })))))))));
  }

  function switchesSection() {
    const folders = Object.keys(data.map ?? {}).length;
    return el("div", { class: "route-switches" }, SWITCHES.map(([field, key, name, hint]) => el("div", { class: "route-switch" },
      toggle(name, Boolean(data[field]), (event) => setSwitch(key, name, event.target.checked), { id: `route-${field}`, "data-key": key, "aria-describedby": `route-${field}-hint` }),
      el("div", {}, el("label", { for: `route-${field}`, text: name }),
        el("div", { class: "setting-hint", id: `route-${field}-hint` }, hint,
          field === "from_prompt" && !data[field] && folders ? ` ${plural(folders, "folder")} below ${folders === 1 ? "waits" : "wait"} for this switch.` : null)))), switchNote);
  }

  // ---- changes on the page itself ----

  /** One write at a time. The page is built anew afterwards, so the control that was used gets the focus back by its key. */
  async function change(key, note, run) {
    if (busy) return;
    busy = true;
    const say = (kind, text) => {
      note.className = note === switchNote ? `setting-msg ${kind}` : `${kind} toolbar-gap`;
      setText(note, text);
    };
    for (const control of content.querySelectorAll("button, input")) control.disabled = true;
    say("inline-note", "Saving");
    try {
      say(...await run());
    } catch (error) {
      render(); // a switch goes back to what the server uses
      say("inline-error", `Not saved: ${error.message}`);
    } finally {
      busy = false;
    }
    const controls = [...content.querySelectorAll("[data-key]")];
    (controls.find((node) => node.dataset.key === key) ?? controls.find((node) => node.dataset.key === key.replace(/^default:/, "folder:")))?.focus({ preventScroll: true });
  }

  const setSwitch = (key, name, on) => change(key, switchNote, async () => {
    const result = await post("/settings", { key, value: on ? "true" : "false" });
    show(await get("/projects"));
    if (result.applied === false) return ["inline-note", `Saved, but not in use: ${because(result)}.`];
    return ["inline-ok", `${name}: ${on ? "on" : "off"} from the next request on.`];
  });

  const makeDefault = (name) => change(`default:${name}`, message, async () => {
    const result = await post("/projects", { name, make_default: true });
    show(result);
    if (!result.entries?.some((entry) => entry.name === name && entry.default)) return ["inline-note", `Saved, but not in use: ${because(result)}.`];
    return ["inline-ok", `${name} is the default now. Chats that name no project go there.`];
  });

  function render() {
    const allowed = Array.isArray(data.allowed) ? data.allowed : [];
    const map = Object.entries(data.map ?? {});
    const known = Array.isArray(data.known) ? data.known : [];

    const idle = !data.header && !data.from_prompt && (data.entries ?? []).some((entry) => !entry.default);
    const routing = el("dl", { class: "kv" },
      el("dt", { text: "Default project" }), el("dd", {}, data.default ? project(data.default) : none("none: chats go to no project"),
        data.default ? [" ", el("a", { class: "btn-link", href: `#settings/${data.default.name ? "QWEN_PROJECT" : "QWEN_PROJECT_ID"}`, text: "Clear it in Settings" })] : null),
      el("dt", { text: "Allowed projects" }), el("dd", {}, allowed.length
        ? el("span", { class: "chips" }, allowed.map((name) => badge(name, "outline")))
        : none("any project")),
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
      el("div", { class: "section" }, el("h3", { text: "Routing: how a request gets its project" }),
        idle ? el("p", { class: "callout", text: `Both switches are off, so every chat goes to ${data.default ? "the default project" : "no project"}.` }) : null,
        switchesSection(), routing),
      el("div", { class: "section" }, el("h3", { text: "Folder map" }), mapSection),
      el("div", { class: "section" }, el("h3", { text: "Projects seen" }), knownSection),
    );
  }

  function show(next) {
    message.className = "inline-note toolbar-gap";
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

  function openFolder(entry) {
    openDialog(`Folder for ${entry.name}`, (dlg) => {
      const own = entry.directories ?? [];
      const folder = el("input", { class: "input mono", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "/Users/me/code/my-app" });
      const f = field("Folder", folder, "The whole path, as it is on the computer the agent works on. Chats of agents in this folder go to the project.");
      const moves = el("p", { class: "inline-note", "aria-live": "polite" });
      const also = data.from_prompt ? null : el("input", { type: "checkbox", checked: true });
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
      const save = el("button", { class: "btn btn-primary", type: "button", text: "Add folder", onclick: submit });
      folder.addEventListener("input", () => {
        const other = Object.entries(data.map ?? {}).find(([dir, name]) => folderKey(dir) === folderKey(folder.value) && name !== entry.name);
        setText(moves, other ? `This folder goes to ${other[1]} now; adding it here moves it.` : "");
      });
      folder.addEventListener("keydown", (event) => {
        if (event.key === "Enter") submit();
      });

      async function submit() {
        if (save.disabled) return;
        const directory = folder.value.trim();
        if (!directory) return f.set("Enter the folder's path.");
        f.set("");
        save.disabled = cancel.disabled = true;
        dlg.setBusy(true);
        let result = null;
        try {
          result = await post("/projects", { name: entry.name, directory });
          const used = (result.entries ?? []).some((e) => e.name === entry.name && (e.directories ?? []).some((dir) => folderKey(dir) === folderKey(directory)));
          let said = used ? `Chats of agents in ${directory} go to ${entry.name}.` : `Saved, but not in use: ${because(result)}.`;
          if (also?.checked) {
            const on = await post("/settings", { key: SWITCHES[1][1], value: "true" });
            if (on.applied === false) said = `Added ${directory}, but the switch "${SWITCHES[1][2]}" stays off: ${because(on)}.`;
            result = await get("/projects");
          } else if (also && used) said = `Added ${directory}. It counts once "${SWITCHES[1][2]}" is on.`;
          dlg.setBusy(false);
          dlg.close();
          show(result);
          setText(message, said);
        } catch (error) {
          if (result) show(result); // the folder is saved, the switch is not
          f.set(result ? `The folder is added, but the switch "${SWITCHES[1][2]}" is not on: ${error.message}` : error.fields?.directory ?? error.fields?.name ?? error.message);
          save.disabled = cancel.disabled = false;
          dlg.setBusy(false);
        }
      }
      return {
        body: el("div", {},
          own.length ? [el("p", { class: "muted", text: "Folders of this project now:" }), el("ul", { class: "dialog-list" }, own.map((dir) => el("li", { class: "mono history-model", text: dir })))] : null,
          f.node, moves,
          also ? el("div", { class: "field" }, el("label", { class: "check" }, also, `Also switch on "${SWITCHES[1][2]}"`),
            el("div", { class: "inline-note", text: "It is off now, and without it a folder does nothing. It holds for all folders and projects." })) : null,
          own.length ? el("a", { class: "btn-link small", href: "#settings/QWEN_PROJECT_MAP", text: "Take a folder away in Settings", onclick: () => dlg.close() }) : null),
        actions: [cancel, save],
        focus: folder,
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
