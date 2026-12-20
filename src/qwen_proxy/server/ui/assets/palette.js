// The command palette (Ctrl+K): jump to a tab or run an action by typing. Modules add actions with register().

import { el } from "./dom.js";
import { icon } from "./icons.js";

const actions = [];
let activeDialog = null;

/** `{ id, label, group, keywords?, iconName?, run }`; a later action with the same id replaces the earlier one. */
export function register(action) {
  const at = actions.findIndex((a) => a.id === action.id);
  if (at >= 0) actions.splice(at, 1, action);
  else actions.push(action);
}

function score(action, words) {
  const hay = `${action.label} ${action.group} ${action.keywords ?? ""}`.toLowerCase();
  let total = 0;
  for (const word of words) {
    const at = hay.indexOf(word);
    if (at < 0) return -1;
    total += at === 0 ? 3 : hay[at - 1] === " " ? 2 : 1;
  }
  return total;
}

export function openPalette() {
  if (activeDialog?.open || location.hash === "#verify") return;
  const opener = document.activeElement;
  const input = el("input", { class: "palette-input", type: "text", placeholder: "Go to a tab or run an action", autocomplete: "off",
    spellcheck: "false", role: "combobox", "aria-expanded": "true", "aria-controls": "palette-list", "aria-autocomplete": "list",
    "aria-label": "Command" });
  const list = el("ul", { class: "palette-list", id: "palette-list", role: "listbox", "aria-label": "Results" });
  const empty = el("div", { class: "palette-empty", hidden: true, text: "Nothing matches" });
  const dialog = el("dialog", { class: "palette", "aria-label": "Command palette" },
    el("div", { class: "palette-head" }, icon("search", { size: 18 }), input, el("kbd", { text: "Esc" })),
    list, empty,
    el("div", { class: "palette-foot" },
      el("span", {}, el("kbd", { text: "↑" }), el("kbd", { text: "↓" }), " move"),
      el("span", {}, el("kbd", { text: "Enter" }), " run"),
      el("span", {}, el("kbd", { text: "/" }), " filters the open tab")));
  let shown = [];
  let active = 0;

  function render() {
    const words = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    shown = actions.map((a, i) => [a, words.length ? score(a, words) : 0, i])
      .filter(([, s]) => s >= 0)
      .sort((x, y) => y[1] - x[1] || x[2] - y[2])
      .map(([a]) => a);
    active = Math.min(active, Math.max(0, shown.length - 1));
    let group = null;
    const items = [];
    shown.forEach((action, index) => {
      if (action.group !== group && !words.length) {
        group = action.group;
        items.push(el("li", { class: "palette-group", role: "presentation", text: group }));
      }
      items.push(el("li", {
        class: "palette-item", role: "option", id: `palette-opt-${index}`, "aria-selected": String(index === active),
        onclick: () => run(index), onmousemove: () => move(index),
      }, icon(action.iconName ?? "chevron", { size: 16 }), el("span", { class: "palette-label", text: action.label }),
      words.length ? el("span", { class: "palette-hint", text: action.group }) : null));
    });
    list.replaceChildren(...items);
    empty.hidden = shown.length > 0;
    sync();
  }

  function sync() {
    for (const node of list.querySelectorAll(".palette-item")) {
      const on = node.id === `palette-opt-${active}`;
      node.setAttribute("aria-selected", String(on));
      if (on) node.scrollIntoView({ block: "nearest" });
    }
    if (shown.length) input.setAttribute("aria-activedescendant", `palette-opt-${active}`);
    else input.removeAttribute("aria-activedescendant");
  }

  function move(index) {
    if (index === active) return;
    active = index;
    sync();
  }

  function run(index) {
    const action = shown[index];
    if (!action || !dialog.open || location.hash === "#verify") return;
    dialog.close();
    action.run();
  }

  input.addEventListener("input", () => {
    active = 0;
    render();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (shown.length) move((active + (event.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      run(active);
    }
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (activeDialog === dialog) activeDialog = null;
    if (opener?.isConnected && document.activeElement === document.body) opener.focus();
  });
  activeDialog = dialog;
  document.body.append(dialog);
  render();
  dialog.showModal();
  input.focus();
}

export function initPalette() {
  const button = document.getElementById("palette-button");
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  button.append(icon("search", { size: 16 }), el("span", { class: "palette-button-text", text: "Jump to" }),
    el("kbd", { text: mac ? "⌘K" : "Ctrl K" }));
  button.setAttribute("aria-label", "Open the command palette");
  button.addEventListener("click", openPalette);
  document.addEventListener("keydown", (event) => {
    if (document.body.dataset.tab === "verify") return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (activeDialog?.open) activeDialog.close();
      else if (!document.querySelector("dialog[open]")) openPalette();
    }
  });
}
