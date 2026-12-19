// MCP tab: configured servers, on/off, and per-tool allow / always-allow switches.

import { get, post, seg } from "./api.js";
import { el, setText, stateBox, trunc, none, badge, toggle, fmtTime, plural, fill } from "./dom.js";
import { openServerForm, openServerDelete, openImport } from "./mcp_form.js";
import { endpoint } from "./connections.js";

const TOOLS_TIMEOUT = 45000;

export function createMcp(panel) {
  const updated = el("span", { class: "muted small" });
  const refresh = el("button", { class: "btn", type: "button", text: "Refresh", onclick: () => load() });
  const add = el("button", { class: "btn btn-primary", type: "button", text: "Add server", onclick: () => openServerForm(null, () => load()) });
  const importButton = el("button", { class: "btn", type: "button", text: "Import from Claude Code", onclick: () => openImport(() => load()) });
  const state = stateBox();
  const warning = el("div", { class: "callout", role: "note", hidden: true });
  const pathNote = el("p", { class: "muted small" });
  const list = el("div", { class: "servers" });

  const incoming = endpoint("Local MCP");
  const hint = el("p", { class: "panel-sub" });
  const offered = el("p", { class: "panel-sub" }, "Tools: ", el("code", { text: "ask_qwen" }), ", ",
    el("code", { text: "list_qwen_models" }), ", ", el("code", { text: "qwen_agent" }));
  function updateEndpoint(url) {
    incoming.update(url);
    offered.hidden = typeof url !== "string" || !url.trim();
    setText(hint, !offered.hidden ? "Use this URL in a Streamable HTTP client on this computer."
      : url === null ? "Local MCP requires a loopback address and the qwen-proxy[mcp] extra." : "No local MCP URL reported by this server.");
  }
  updateEndpoint();
  panel.append(
    el("div", { class: "panel-head" }, el("h2", { text: "MCP" })),
    el("section", { class: "card mcp-incoming", "aria-labelledby": "mcp-incoming-title" },
      el("h3", { id: "mcp-incoming-title", text: "Incoming connections" }), hint,
      el("dl", { class: "endpoints" }, incoming.node), offered),
    el("div", { class: "panel-head" },
      el("div", { class: "panel-title" }, el("h3", { text: "Downstream servers" }),
        el("p", { class: "panel-sub" }, "These supply tools to ", el("code", { text: "qwen_agent" }), ". Only always-allowed tools are offered.")),
      el("span", { class: "spacer" }), updated, el("div", { class: "toolbar" }, add, importButton, refresh)),
    warning, pathNote, state.node, list,
  );

  const cards = new Map();
  let hasData = false;

  function summary(server) {
    const auto = Array.isArray(server.auto_approve) ? server.auto_approve.length : 0;
    const allowed = server.allowed_tools === null || server.allowed_tools === undefined
      ? "all tools allowed"
      : `${plural(server.allowed_tools.length, "tool")} allowed`;
    return `${allowed}, ${auto} always allowed`;
  }

  function card(server) {
    const name = server.name;
    const id = `mcp-${String(name).replace(/[^\w-]/g, "_")}`;
    const c = { server, toolsLoaded: false, loading: false };
    c.title = el("span", { class: "server-name mono", text: name });
    c.badges = el("span", { class: "chips" });
    c.target = el("span", { class: "trunc mono" });
    c.meta = el("span");
    c.timeout = el("span");
    c.error = el("div", { class: "server-body inline-error", role: "alert" });
    c.enabled = toggle(`Enable ${name}`, !server.disabled, () => setDisabled(c, !c.enabled.checked));
    c.enabledLabel = el("span", { class: "small" });
    c.body = el("div", { class: "server-body", id: `${id}-tools`, hidden: true });
    c.toolsButton = el("button", {
      class: "btn btn-small", type: "button", "aria-expanded": "false", "aria-controls": `${id}-tools`,
      text: "Show tools", onclick: () => toggleTools(c),
    });
    const edit = el("button", { class: "btn btn-small", type: "button", text: "Edit", "aria-label": `Edit ${name}`, onclick: () => openServerForm(c.server, () => forget(c)) });
    const remove = el("button", { class: "btn btn-small btn-danger", type: "button", text: "Delete", "aria-label": `Delete ${name}`, onclick: () => openServerDelete(c.server, () => forget(c)) });
    c.node = el("article", { class: "server", "aria-label": `MCP server ${name}` },
      el("div", { class: "group-head server-head" },
        el("div", { class: "server-title" }, c.title, c.badges),
        el("div", { class: "server-side" }, el("label", { class: "check" }, c.enabled, c.enabledLabel), c.toolsButton, edit, remove),
        el("div", { class: "server-meta" }, c.target, c.timeout, c.meta)),
      c.error,
      c.body);
    show(c, server);
    return c;
  }

  function show(c, server) {
    c.server = server;
    fill(c.badges, 
      badge(server.transport ?? "unknown", "outline"),
      server.is_self ? badge("this proxy", "accent", "qwen-proxy's own MCP server") : null);
    setText(c.target, server.target ?? "");
    c.target.title = server.target ?? "";
    setText(c.timeout, server.timeout ? `timeout ${server.timeout} s` : "");
    setText(c.meta, summary(server));
    c.enabled.checked = !server.disabled;
    setText(c.enabledLabel, server.disabled ? "Off" : "On");
    c.node.classList.toggle("is-disabled", Boolean(server.disabled));
  }

  // After an edit or delete the card is rebuilt from the list: its name, transport and tools may all have changed.
  function forget(c) {
    c.node.remove();
    cards.delete(c.server.name);
    load();
  }

  async function change(c, body, options = {}) {
    setText(c.error, "");
    const updatedServer = await post(`/mcp/${seg(c.server.name)}`, body, options);
    if (updatedServer && updatedServer.name) {
      show(c, updatedServer);
      syncTools(c);
    }
  }

  async function setDisabled(c, disabled) {
    c.enabled.disabled = true;
    try {
      await change(c, { disabled });
    } catch (error) {
      c.enabled.checked = !c.server.disabled;
      setText(c.error, `Could not switch ${c.server.name} ${disabled ? "off" : "on"}: ${error.message}`);
    } finally {
      c.enabled.disabled = false;
    }
  }

  function toggleTools(c) {
    const open = c.toolsButton.getAttribute("aria-expanded") !== "true";
    c.toolsButton.setAttribute("aria-expanded", String(open));
    setText(c.toolsButton, open ? "Hide tools" : "Show tools");
    c.body.hidden = !open;
    if (open && !c.toolsLoaded && !c.loading) loadTools(c);
  }

  async function loadTools(c) {
    c.loading = true;
    const started = Date.now();
    const seconds = el("span", { text: "0 s" });
    const bar = el("div", { class: "track", role: "progressbar", "aria-label": `Listing the tools of ${c.server.name}` });
    fill(c.body, el("div", { class: "progress", role: "status" }, bar,
      el("span", {}, `Starting ${c.server.name} to list its tools. This can take up to 20 s: `, seconds)));
    const timer = setInterval(() => setText(seconds, `${Math.round((Date.now() - started) / 1000)} s`), 1000);
    try {
      // A POST: listing starts the server, so it needs the page's token like any change.
      const data = await post(`/mcp/${seg(c.server.name)}/tools`, {}, { timeout: TOOLS_TIMEOUT });
      if (!data.ok) throw new Error(data.error || "the server did not list its tools");
      c.tools = Array.isArray(data.tools) ? data.tools : [];
      c.toolsLoaded = true;
      renderTools(c);
    } catch (error) {
      fill(c.body, el("div", { class: "state state-error", role: "alert" },
        el("div", { class: "state-title", text: `Could not list the tools of ${c.server.name}` }),
        el("div", { text: error.message }),
        el("button", { class: "btn", type: "button", text: "Try again", onclick: () => loadTools(c) })));
    } finally {
      clearInterval(timer);
      c.loading = false;
    }
  }

  function renderTools(c) {
    if (!c.tools.length) {
      c.toolsTable = null;
      fill(c.body, el("div", { class: "state", text: "This server offers no tools." }));
      return;
    }
    c.toolRows = new Map();
    const rows = c.tools.map((tool) => {
      const allowed = toggle(`Allow ${tool.name}`, tool.allowed, () => setTool(c, tool.name, "allowed", allowed));
      const auto = toggle(`Always allow ${tool.name} without asking`, tool.auto, () => setTool(c, tool.name, "auto_approve", auto));
      const error = el("div", { class: "inline-error", role: "alert" });
      c.toolRows.set(tool.name, { allowed, auto, error, tool });
      return el("tr", {},
        el("td", { class: "cell-max" }, trunc(tool.name, "mono"), error),
        el("td", { class: "hide-tiny" }, tool.description ? el("span", { class: "desc", title: tool.description, text: tool.description }) : none("no description")),
        el("td", {}, allowed),
        el("td", {}, auto));
    });
    c.toolsTable = el("table", { "aria-label": `Tools of ${c.server.name}` },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", text: "Tool" }),
        el("th", { scope: "col", text: "Description", class: "hide-tiny" }),
        el("th", { scope: "col", text: "Allowed" }),
        el("th", { scope: "col", text: "Always allow" }))),
      el("tbody", {}, rows));
    fill(c.body, 
      el("p", { class: "muted small", text: "Allowed tools are offered to the model. Always-allowed tools run without asking first." }),
      el("div", { class: "table-wrap" }, c.toolsTable));
    for (const row of c.toolRows.values()) row.auto.disabled = !row.allowed.checked;
  }

  // After a change the returned server lists are the truth: allowed_tools null means every tool is allowed.
  function syncTools(c) {
    const server = c.server;
    for (const [name, row] of c.toolRows ?? []) {
      if (Array.isArray(server.allowed_tools)) row.allowed.checked = server.allowed_tools.includes(name) || server.allowed_tools.includes("*");
      else if (server.allowed_tools === null) row.allowed.checked = true;
      if (Array.isArray(server.auto_approve)) row.auto.checked = server.auto_approve.includes(name) || server.auto_approve.includes("*");
      row.auto.disabled = !row.allowed.checked;
    }
  }

  async function setTool(c, name, field, input) {
    const row = c.toolRows.get(name);
    const value = input.checked;
    input.disabled = true;
    setText(row.error, "");
    row.error.className = "inline-error";
    // With no allowed list yet, blocking one tool makes the server list its tools first.
    const slow = field === "allowed" && !value && (c.server.allowed_tools === null || c.server.allowed_tools === undefined);
    if (slow) {
      row.error.className = "inline-note";
      fill(row.error, el("span", { class: "spinner", "aria-hidden": "true" }), ` Starting ${c.server.name} to list its tools (up to 20 s)`);
    }
    try {
      await change(c, { [field]: { [name]: value } }, slow ? { timeout: TOOLS_TIMEOUT } : {});
      setText(row.error, "");
    } catch (error) {
      input.checked = !value;
      row.error.className = "inline-error";
      setText(row.error, error.message);
    } finally {
      input.disabled = false;
      row.auto.disabled = !row.allowed.checked;
    }
  }

  function render(data) {
    const servers = Array.isArray(data.servers) ? data.servers : [];
    warning.hidden = !data.warning;
    setText(warning, data.warning ?? "");
    fill(pathNote, data.path
      ? el("span", {}, "Config ", el("span", { class: "mono", text: data.path }))
      : "");
    if (!servers.length) {
      list.replaceChildren();
      cards.clear();
      state.empty("No downstream servers configured", "Add one with \"Add server\", or import the ones Claude Code already uses.");
      return;
    }
    state.hide();
    const seen = new Set();
    for (const server of servers) {
      seen.add(server.name);
      const existing = cards.get(server.name);
      if (existing) show(existing, server);
      else cards.set(server.name, card(server));
      list.append(cards.get(server.name).node);
    }
    for (const [name, c] of cards) {
      if (!seen.has(name)) {
        c.node.remove();
        cards.delete(name);
      }
    }
  }

  async function load() {
    refresh.disabled = true;
    if (!hasData) state.loading("Loading MCP servers");
    try {
      const data = await get("/mcp");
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

  return { show: load, hide() {}, updateEndpoint };
}
