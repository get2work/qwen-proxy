// MCP server dialogs: add / edit (one form), delete with the typed name, and import from Claude Code.

import { post, put, del, seg } from "./api.js";
import { el, setText, trunc, badge, stateBox, plural, fill } from "./dom.js";
import { openDialog, field } from "./dialog.js";

const MASK = "***";
const STATUS = { new: "ok", duplicate: "outline", conflict: "warn", shadowed: "outline", self: "accent" };

function quote(arg) {
  return arg === "" || /[\s"]/.test(arg) ? `"${arg.replace(/"/g, '\\"')}"` : arg;
}

function lines(text) {
  return text.split("\n").map((line) => line.trim()).filter(Boolean);
}

function pairsText(map, sep) {
  return Object.entries(map ?? {}).map(([key, value]) => `${key}${sep}${value}`).join("\n");
}

/** KEY=VALUE (or "Name: value") lines to a map; the first bad line number, if any. */
function parsePairs(text, sep) {
  const map = {};
  let bad = 0;
  lines(text).forEach((line, i) => {
    const at = line.indexOf(sep);
    const key = at > 0 ? line.slice(0, at).trim() : "";
    if (!key) bad ||= i + 1;
    else map[key] = line.slice(at + sep.length).trim();
  });
  return { map, bad };
}

/** For an edit: the keys the user removed become null; "***" and "" keep the stored value (the contract's rule). */
function pairsChange(before, after) {
  const out = { ...after };
  for (const key of Object.keys(before ?? {})) if (!(key in after)) out[key] = null;
  return out;
}

/** Add (server null) or edit a server. onSaved(serverObject) after a successful save. */
export function openServerForm(server, onSaved) {
  const editing = Boolean(server);
  const start = {
    name: server?.name ?? "",
    transport: server?.transport ?? "stdio",
    command: server?.command ?? "",
    args: (server?.args ?? []).join("\n"),
    env: pairsText(server?.env, "="),
    url: server?.url ?? "",
    headers: pairsText(server?.headers, ": "),
    timeout: server?.timeout === null || server?.timeout === undefined ? "" : String(server.timeout),
    disabled: Boolean(server?.disabled),
  };

  openDialog(editing ? `Edit ${server.name}` : "Add an MCP server", (dlg) => {
    const c = {
      name: el("input", { class: "input mono", autocomplete: "off", spellcheck: "false", value: start.name }),
      transport: el("select", { class: "select", id: "mcp-transport" }, ["stdio", "http", "sse"].map((t) =>
        el("option", { value: t, text: t === "stdio" ? "stdio (a program on this machine)" : t === "http" ? "http (streamable HTTP)" : "sse (server-sent events)" }))),
      command: el("input", { class: "input mono", autocomplete: "off", spellcheck: "false", value: start.command, placeholder: "npx" }),
      args: el("textarea", { class: "textarea", rows: "3", spellcheck: "false", value: start.args, placeholder: "-y\n@modelcontextprotocol/server-filesystem\nD:\\code" }),
      env: el("textarea", { class: "textarea", rows: "2", spellcheck: "false", value: start.env, placeholder: "API_KEY=..." }),
      url: el("input", { class: "input mono", autocomplete: "off", spellcheck: "false", value: start.url, placeholder: "http://127.0.0.1:47000/mcp" }),
      headers: el("textarea", { class: "textarea", rows: "2", spellcheck: "false", value: start.headers, placeholder: "Authorization: Bearer ..." }),
      timeout: el("input", { class: "input input-narrow", type: "number", min: "1", step: "1", inputmode: "numeric", value: start.timeout, placeholder: "default" }),
      disabled: el("input", { type: "checkbox", checked: start.disabled }),
    };
    c.transport.value = start.transport;
    const masked = editing ? " Values shown as *** are kept as they are; delete a line to remove that key." : "";
    const f = {
      name: field("Name", c.name, "Letters, digits, dot, dash and underscore."),
      command: field("Command", c.command),
      args: field("Arguments, one per line", c.args, editing ? "A value shown as *** stands for the stored secret and keeps it, also on another line; type a new value to replace it." : null),
      env: field("Environment, KEY=VALUE per line", c.env, masked.trim() || null),
      url: field("URL", c.url, editing ? "Parts shown as *** keep the stored values." : null),
      headers: field("Headers, Name: value per line", c.headers, masked.trim() || null),
      timeout: field("Timeout (seconds)", c.timeout),
    };
    const commandLine = el("pre", { class: "rules mono" });
    const stdio = el("div", {}, f.command.node, f.args.node, f.env.node,
      el("div", { class: "field" }, el("span", { text: "Command line that will run" }), commandLine,
        el("div", { class: "callout", role: "note", text: "qwen-proxy will start this program on your machine when Qwen's tools are used." })));
    const remote = el("div", {}, f.url.node, f.headers.node);
    const formError = el("div", { class: "inline-error", role: "alert" });
    const save = el("button", { class: "btn btn-primary", type: "button", text: editing ? "Save" : "Add server" });
    const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });

    function update() {
      const isStdio = c.transport.value === "stdio";
      stdio.hidden = !isStdio;
      remote.hidden = isStdio;
      const argv = [c.command.value.trim(), ...lines(c.args.value)].filter(Boolean);
      setText(commandLine, argv.length ? argv.map(quote).join(" ") : "(no command yet)");
    }
    for (const control of [c.transport, c.command, c.args]) control.addEventListener("input", update);
    c.transport.addEventListener("change", update);
    update();

    function body() {
      const isStdio = c.transport.value === "stdio";
      const errors = {};
      const name = c.name.value.trim();
      if (!name) errors.name = "A name is needed.";
      if (isStdio && !c.command.value.trim()) errors.command = "A command is needed for a stdio server.";
      if (!isStdio && !c.url.value.trim()) errors.url = "A URL is needed for an http or sse server.";
      const env = parsePairs(c.env.value, "=");
      if (isStdio && env.bad) errors.env = `Line ${env.bad} needs KEY=VALUE.`;
      const headers = parsePairs(c.headers.value, ":");
      if (!isStdio && headers.bad) errors.headers = `Line ${headers.bad} needs Name: value.`;
      const timeout = c.timeout.value.trim() === "" ? null : Number(c.timeout.value);
      if (timeout !== null && !(timeout > 0)) errors.timeout = "A positive number of seconds, or empty for the default.";
      const full = { name, transport: c.transport.value, timeout, disabled: c.disabled.checked };
      if (isStdio) Object.assign(full, { command: c.command.value.trim(), args: lines(c.args.value), env: env.map });
      else Object.assign(full, { url: c.url.value.trim(), headers: headers.map });
      if (!editing) return { errors, data: full };
      // Edit: only what changed, so masked values (args, url) are never written back over the real ones.
      const data = {};
      if (name !== start.name) data.name = name;
      if (full.transport !== start.transport) data.transport = full.transport;
      if (c.timeout.value.trim() !== start.timeout) data.timeout = timeout;
      if (full.disabled !== start.disabled) data.disabled = full.disabled;
      if (isStdio) {
        if (full.command !== start.command) data.command = full.command;
        if (c.args.value.trim() !== start.args.trim()) data.args = full.args;
        if (c.env.value.trim() !== start.env.trim()) data.env = pairsChange(server.env, env.map);
      } else {
        if (full.url !== start.url) data.url = full.url;
        if (c.headers.value.trim() !== start.headers.trim()) data.headers = pairsChange(server.headers, headers.map);
      }
      return { errors, data };
    }

    async function submit() {
      for (const item of Object.values(f)) item.set("");
      setText(formError, "");
      const { errors, data } = body();
      for (const [key, message] of Object.entries(errors)) f[key]?.set(message);
      if (Object.keys(errors).length) {
        c[Object.keys(errors)[0]]?.focus();
        return;
      }
      if (editing && !Object.keys(data).length) {
        dlg.close();
        return;
      }
      save.disabled = cancel.disabled = true;
      dlg.setBusy(true);
      setText(save, "Saving");
      try {
        const result = editing ? await put(`/mcp/${seg(server.name)}`, data) : await post("/mcp", data);
        dlg.setBusy(false);
        dlg.close();
        onSaved(result);
      } catch (error) {
        if (error.code === "mcp_exists") f.name.set(error.message);
        let placed = error.code === "mcp_exists";
        for (const [key, message] of Object.entries(error.fields ?? {})) {
          if (f[key]) {
            f[key].set(message);
            placed = true;
          }
        }
        if (!placed || error.fields) setText(formError, error.message);
        save.disabled = cancel.disabled = false;
        setText(save, editing ? "Save" : "Add server");
        dlg.setBusy(false);
      }
    }
    save.addEventListener("click", submit);
    for (const control of [c.name, c.command, c.url, c.timeout]) {
      control.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          submit();
        }
      });
    }

    return {
      body: el("div", {},
        f.name.node,
        el("div", { class: "field" }, el("label", { text: "Transport", for: "mcp-transport" }), c.transport),
        stdio, remote, f.timeout.node,
        el("div", { class: "field" }, el("label", { class: "check" }, c.disabled, "Added switched off")),
        formError),
      actions: [cancel, save],
      focus: c.name,
    };
  }, { wide: true });
}

/** Delete with the server's name typed as confirmation. */
export function openServerDelete(server, onDone) {
  openDialog(`Delete ${server.name}`, (dlg) => {
    const input = el("input", { class: "input mono", id: "mcp-delete-confirm", autocomplete: "off", spellcheck: "false" });
    const error = el("div", { class: "inline-error", role: "alert" });
    const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
    const confirm = el("button", { class: "btn btn-danger btn-primary", type: "button", text: "Delete server", disabled: true });
    const ready = () => input.value.trim() === server.name;
    input.addEventListener("input", () => { confirm.disabled = !ready(); });
    input.addEventListener("keydown", (event) => { if (event.key === "Enter" && ready()) run(); });
    confirm.addEventListener("click", run);

    async function run() {
      confirm.disabled = cancel.disabled = input.disabled = true;
      dlg.setBusy(true);
      dlg.dialog.focus();
      try {
        await del(`/mcp/${seg(server.name)}`, { confirm: server.name });
        dlg.setBusy(false);
        dlg.close();
        onDone();
      } catch (failure) {
        setText(error, failure.message);
        cancel.disabled = input.disabled = false;
        confirm.disabled = !ready();
        dlg.setBusy(false);
        input.focus();
      }
    }

    return {
      body: el("div", {},
        el("p", { text: "This removes the server from qwen-proxy's MCP config. The program or service itself is not touched." }),
        el("div", { class: "field" }, el("label", { for: "mcp-delete-confirm" }, "Type ", el("strong", { class: "mono", text: server.name }), " to confirm"), input, error)),
      actions: [cancel, confirm],
      focus: input,
    };
  });
}

/** Lists Claude Code's MCP servers; the new ones can be imported. */
export function openImport(onDone) {
  openDialog("Import MCP servers from Claude Code", (dlg) => {
    const state = stateBox();
    const list = el("div");
    const summary = el("div", { role: "status", class: "inline-note" });
    const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: () => dlg.close() });
    const confirm = el("button", { class: "btn btn-primary", type: "button", text: "Import", disabled: true });
    const chosen = new Set();
    state.loading("Reading Claude Code's settings");

    function count() {
      confirm.disabled = chosen.size === 0;
      setText(confirm, chosen.size ? `Import ${plural(chosen.size, "server")}` : "Import");
    }

    post("/mcp/import/claude/list").then((data) => {
      const candidates = Array.isArray(data.candidates) ? data.candidates : [];
      if (!candidates.length) {
        state.empty("Nothing to import", "No MCP servers were found in Claude Code's settings.");
        return;
      }
      state.hide();
      fill(list, el("div", { class: "table-wrap" }, el("table", { "aria-label": "Claude Code MCP servers" },
        el("thead", {}, el("tr", {},
          el("th", { class: "cell-check", scope: "col" }, el("span", { class: "visually-hidden", text: "Import" })),
          el("th", { scope: "col", text: "Server" }),
          el("th", { scope: "col", text: "Status" }),
          el("th", { scope: "col", text: "From", class: "hide-narrow" }))),
        el("tbody", {}, candidates.map((cand) => {
          const box = el("input", {
            type: "checkbox", "aria-label": `Import ${cand.name}`, disabled: cand.status !== "new",
            onchange: () => {
              if (box.checked) chosen.add(cand.key);
              else chosen.delete(cand.key);
              box.closest("tr").classList.toggle("is-selected", box.checked);
              count();
            },
          });
          return el("tr", {},
            el("td", { class: "cell-check" }, box),
            el("td", { class: "cell-wide" }, el("span", { class: "mono", text: cand.name }), " ", badge(cand.transport ?? "", "outline"),
              trunc(cand.target ?? "", "mono muted"), cand.note ? el("span", { class: "cell-sub", text: cand.note }) : null),
            el("td", {}, badge(cand.status, STATUS[cand.status] ?? "unknown")),
            el("td", { class: "cell-max hide-narrow" }, trunc(cand.source ?? "", "mono")));
        })))));
    }).catch((error) => state.error(error.message));

    confirm.addEventListener("click", async () => {
      confirm.disabled = cancel.disabled = true;
      dlg.setBusy(true);
      try {
        const result = await post("/mcp/import/claude", { keys: [...chosen] });
        const imported = Array.isArray(result.imported) ? result.imported : [];
        const skipped = Array.isArray(result.skipped) ? result.skipped : [];
        fill(list, 
          el("p", { text: imported.length ? `Imported ${imported.join(", ")}.` : "Nothing was imported." }),
          skipped.length ? el("ul", { class: "dialog-list" }, skipped.map((s) => el("li", { text: `${s.name}: ${s.reason}` }))) : null);
        const close = el("button", { class: "btn btn-primary", type: "button", text: "Close", onclick: () => dlg.close() });
        cancel.replaceWith(close);
        confirm.remove();
        close.focus();
        onDone();
      } catch (error) {
        setText(summary, error.message);
        cancel.disabled = false;
        count();
      } finally {
        dlg.setBusy(false);
      }
    });

    return {
      body: el("div", {},
        el("p", { class: "lead", text: "Only servers that are new to qwen-proxy can be imported. Each runs on your machine when Qwen's tools are used." }),
        state.node, list, summary),
      actions: [cancel, confirm],
      focus: cancel,
    };
  }, { wide: true });
}
