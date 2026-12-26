// WireGuard on the Settings tab: whether the phone gets in now and where, above the row that holds the address.

import { el, fill, setBadge, setText } from "./dom.js";
import { copyLine } from "./setup_parts.js";

const KEY = "QWEN_PROXY_WIREGUARD";
const STATES = { __proto__: null, listening: ["On", "ok"], waiting: ["Not connected yet", "warn"], away: ["Not connected", "warn"], port: ["Port in use", "warn"] };

export function createTunnel() {
  let now; // server.wireguard of GET /status
  let row = null;

  const state = el("span", { class: "badge" });
  const says = el("span", { role: "status" });
  const line = el("p", { class: "setup-state" }, state, says);
  const link = el("div");
  const how = el("div", { class: "setup-how" },
    el("p", {}, "Enter this computer’s WireGuard address and the network prefix, for example ", el("code", { class: "mono", text: "10.77.0.5/24" }), "."),
    el("details", { class: "fold" }, el("summary", { text: "Where do I find it?" }),
      el("p", { text: "In the WireGuard app on this computer, open your tunnel and look at Addresses. If it ends in /32, write the size of your whole network instead, often /24, or no other device gets in." }),
      el("p", { text: "qwen-proxy does not set WireGuard up. It has to run on this computer and on the phone already." })));
  const node = el("div", { class: "setup" }, el("div", { class: "setup-body" }, line, link,
    el("p", { class: "callout setup-callout" }, el("strong", { text: "Every device in that network can do everything here:" }),
      " use your Qwen account, change settings, and add MCP servers, which are programs that run on this computer. Use a network whose devices are all yours."), how));

  function draw() {
    line.hidden = now === undefined || (!now && Boolean(row?.locked));
    how.hidden = Boolean(row?.locked);
    const waits = (row?.pending ?? null) !== null && !row.overridden;
    const [name, kind] = now ? STATES[now.state] ?? [now.state, "unknown"] : ["Off", "outline"];
    setBadge(state, name, kind);
    setText(says, now ? now.message ?? "Your phone can open this address with WireGuard on:" : waits ? "The saved address is used after a restart." : "Only this computer gets in.");
    if (link.dataset.url === (now?.url ?? "")) return; // a poll must not take the focus off Copy
    link.dataset.url = now?.url ?? "";
    fill(link, now?.url ? copyLine(now.url, "the address for the phone") : null);
  }
  draw();

  return {
    node,
    load(rows) {
      row = rows.get(KEY) ?? null;
      draw();
    },
    learn(status) {
      now = status.server?.wireguard;
      draw();
    },
    hide() {},
    unsaved: () => [],
  };
}
