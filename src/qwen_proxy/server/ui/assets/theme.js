// The theme picker: rt_ui's theme cards (ui_theme_cards, each preset drawn in its own colours) and its accent row
// (ui_menu_accent_rows: a colour and "Reset accent"). theme-boot.js applies and stores the choice.

import { el, setText } from "./dom.js";
import { openDialog } from "./dialog.js";

const theme = window.qpTheme;

// The preset's own accent, read from its block in themes.css through a detached preview element.
function presetAccent(name) {
  const probe = el("div", { "data-preview": name, hidden: true });
  document.body.append(probe);
  const value = getComputedStyle(probe).getPropertyValue("--accent").trim();
  probe.remove();
  return value;
}

function card(name, onPick) {
  return el("button", {
    class: "theme-card", type: "button", "data-preview": name, "aria-pressed": String(name === theme.theme),
    tabindex: name === theme.theme ? "0" : "-1", onclick: () => onPick(name),
  },
  el("span", { class: "tc-side", "aria-hidden": "true" }),
  el("span", { class: "tc-body" },
    el("span", { class: "tc-name", text: name }),
    el("span", { class: "tc-row", "aria-hidden": "true" }, el("span", { class: "tc-check" }), el("span", { class: "tc-stub" })),
    el("span", { class: "tc-foot", "aria-hidden": "true" },
      el("span", { class: "tc-track" }, el("span", { class: "tc-fill" }), el("span", { class: "tc-knob" })),
      el("span", { class: "tc-sw tc-sw-1" }), el("span", { class: "tc-sw tc-sw-2" }))));
}

export function initTheme() {
  const button = document.getElementById("theme-button");
  const nameNode = document.getElementById("theme-name");
  if (!theme || !button) return;

  const label = () => setText(nameNode, theme.accent ? `${theme.theme}, own accent` : theme.theme);
  label();

  button.addEventListener("click", () => openDialog("Theme", (dlg) => {
    const cards = el("div", { class: "theme-cards", role: "group", "aria-label": "Theme presets" });
    const color = el("input", { type: "color", class: "color-input", id: "theme-accent", value: theme.accent ?? presetAccent(theme.theme) });
    const reset = el("button", { class: "btn btn-small", type: "button", text: "Reset accent", hidden: !theme.accent });

    function refresh() {
      for (const node of cards.children) {
        const on = node.dataset.preview === theme.theme;
        node.setAttribute("aria-pressed", String(on));
      }
      color.value = theme.accent ?? presetAccent(theme.theme);
      reset.hidden = !theme.accent;
      label();
    }

    function pick(name) {
      theme.setTheme(name);
      refresh();
    }

    for (const name of theme.names) cards.append(card(name, pick));

    // As rt_ui's card grid: the arrows move the focus between cards only; Enter, Space or a click applies one.
    cards.addEventListener("keydown", (event) => {
      const items = [...cards.children];
      const index = items.indexOf(document.activeElement);
      if (index < 0) return;
      const cols = Math.max(1, Math.round(cards.clientWidth / items[0].offsetWidth));
      const moves = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: cols, ArrowUp: -cols };
      let next = null;
      if (event.key in moves) next = Math.min(items.length - 1, Math.max(0, index + moves[event.key]));
      if (event.key === "Home") next = 0;
      if (event.key === "End") next = items.length - 1;
      if (next === null) return;
      event.preventDefault();
      items.forEach((item, i) => { item.tabIndex = i === next ? 0 : -1; });
      items[next].focus();
    });

    color.addEventListener("input", () => {
      theme.setAccent(color.value, false);
      reset.hidden = false;
    });
    color.addEventListener("change", () => {
      theme.setAccent(color.value);
      refresh();
    });
    reset.addEventListener("click", () => {
      theme.setAccent(null);
      refresh();
      color.focus();
    });

    const close = el("button", { class: "btn", type: "button", text: "Close", onclick: () => dlg.close() });
    const focus = [...cards.children].find((node) => node.dataset.preview === theme.theme);
    return {
      body: [
        el("div", { class: "subhead", text: "Presets" }),
        cards,
        el("div", { class: "subhead", text: "Accent" }),
        el("div", { class: "toolbar" }, el("label", { for: "theme-accent", text: "Accent colour" }), color, reset),
        el("p", { class: "inline-note", text: "Picking a preset resets the accent to the preset's own, as in rt_ui. The choice is kept in this browser." }),
      ],
      actions: [close],
      focus,
    };
  }, { wide: true }));
}
