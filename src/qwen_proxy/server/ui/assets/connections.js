// server.base_url may be public. Only health.mcp_url tells us where the local MCP server listens.
import { el, fill, copyButton } from "./dom.js";
import { icon } from "./icons.js";

export function endpoint(label, tab = null) {
  const value = el("dd");
  const node = el("div", { class: "endpoint" }, el("dt", {}, tab
    ? el("a", { href: `#${tab}` }, label, icon("chevron", { size: 13 }))
    : label), value);
  let previous;
  function update(url) {
    if (previous === url && value.firstChild) return;
    previous = url;
    if (typeof url === "string" && url.trim()) {
      fill(value, el("code", { class: "mono", text: url }), copyButton(url, `Copy ${label} URL`, { small: false }));
    } else {
      fill(value, el("span", { class: "muted", text: url === null ? "Unavailable" : "Not reported" }));
    }
  }
  return { node, update };
}

export function createConnections() {
  const api = endpoint("API base");
  const models = endpoint("Models", "models");
  const mcp = endpoint("Local MCP", "mcp");
  const node = el("section", { class: "connections", "aria-labelledby": "connections-title" },
    el("div", { class: "access-head" }, icon("mcp"), el("h3", { id: "connections-title", text: "Connections" })),
    el("dl", { class: "endpoints" }, api.node, models.node, mcp.node));
  function update(base, local) {
    api.update(base);
    models.update(typeof base === "string" && base.trim() ? `${base.replace(/\/+$/, "")}/models` : undefined);
    mcp.update(local);
  }
  return { node, update };
}
