// What to do while qwen-proxy does not answer, for the banner: the app's icon first, the command folded away. A page
// opened from another device may only have lost the way there.

import { el } from "./dom.js";

export const ICON = "the Qwen Proxy icon (in the menu bar on a Mac; on Windows right-click it, by the clock)";

/** Whether the page was opened on the computer that qwen-proxy runs on. */
export const onThisComputer = () => /^(localhost|127(\.\d+){3}|\[::1\])$/.test(location.hostname ?? "");

export function offlineHelp() {
  const start = `click ${ICON} and choose Start, or Restart if it says that it runs.`;
  return el("div", { class: "offline-help" },
    onThisComputer() ? el("p", { text: `To start it, ${start}` })
      : el("ol", {},
        el("li", {}, el("strong", { text: "Is WireGuard on, on this device?" }), " Without it this page cannot reach the computer."),
        el("li", { text: "Is the computer with qwen-proxy awake and online?" }),
        el("li", { text: `If both are, ${start} From here you can do that through Jump Desktop.` })),
    el("p", { text: "If it won't start, choose Show Window to read the reason under the status. If an update is in progress, leave the app open and wait." }),
    el("details", { class: "fold" }, el("summary", { text: "No icon there?" }),
      el("p", {}, "Open Qwen Proxy from Finder or the Start menu. Without the app, start it in a terminal with ", el("code", { class: "mono", text: "qwen-proxy" }), ".")));
}
