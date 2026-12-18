// Appearance: the light/dark switch in the rail, and the dialog with the mode and the accent. theme-boot.js
// applies and stores the choice; this only draws the controls.

import { el, setText } from "./dom.js";
import { openDialog } from "./dialog.js";
import { icon } from "./icons.js";

const theme = window.qpTheme;
const MODE_TEXT = { system: "Match the system", light: "Light", dark: "Dark" };
const MODE_ICON = { system: "monitor", light: "sun", dark: "moon" };

/** A radio group drawn as buttons: arrows move and select, as native radios do. */
function segmented(label, items, current, onPick, className = "segmented") {
  const group = el("div", { class: className, role: "radiogroup", "aria-label": label });
  const buttons = items.map(({ value, text, iconName, swatch }) => {
    const button = el("button", { class: "seg-btn", type: "button", role: "radio", "data-value": value, onclick: () => pick(value) },
      swatch ? el("span", { class: "swatch-dot", "data-accent-preview": value, "aria-hidden": "true" }) : null,
      iconName ? icon(iconName, { size: 16 }) : null,
      el("span", { class: swatch ? "visually-hidden" : null, text }));
    if (swatch) button.title = text;
    return button;
  });
  group.append(...buttons);
  function sync(value) {
    for (const button of buttons) {
      const on = button.dataset.value === value;
      button.setAttribute("aria-checked", String(on));
      button.tabIndex = on ? 0 : -1;
    }
  }
  function pick(value) {
    onPick(value);
    sync(value);
  }
  group.addEventListener("keydown", (event) => {
    const index = buttons.indexOf(document.activeElement);
    if (index < 0) return;
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const next = buttons[(index + step + buttons.length) % buttons.length];
    next.focus();
    pick(next.dataset.value);
  });
  sync(current);
  return { node: group, sync };
}

export function openAppearance() {
  openDialog("Appearance", (dlg) => {
    const mode = segmented("Mode", theme.modes.map((value) => ({ value, text: MODE_TEXT[value], iconName: MODE_ICON[value] })),
      theme.mode, (value) => theme.setMode(value));
    const accents = segmented("Accent", theme.accents.map((value) => ({ value, text: value, swatch: true })),
      theme.custom ? "" : theme.accent, (value) => {
        theme.setAccent(value);
        sync();
      }, "swatches");
    const color = el("input", { type: "color", class: "color-input", id: "theme-custom", value: theme.custom ?? "#ef6b5e" });
    const reset = el("button", { class: "btn btn-sm", type: "button", text: "Use the named accent", hidden: !theme.custom });
    const accentName = el("span", { class: "muted" });
    function sync() {
      accents.sync(theme.custom ? "" : theme.accent);
      reset.hidden = !theme.custom;
      setText(accentName, theme.custom ? `Own colour ${theme.custom}, adjusted to read in both modes` : theme.accent);
    }
    color.addEventListener("input", () => theme.setCustom(color.value, false));
    color.addEventListener("change", () => {
      theme.setCustom(color.value);
      sync();
    });
    reset.addEventListener("click", () => {
      theme.setCustom(null);
      sync();
      color.focus();
    });
    sync();
    const close = el("button", { class: "btn btn-primary", type: "button", text: "Done", onclick: () => dlg.close() });
    return {
      body: [
        el("div", { class: "field" }, el("span", { class: "field-label", text: "Mode" }), mode.node),
        el("div", { class: "field" }, el("span", { class: "field-label" }, "Accent ", accentName), accents.node),
        el("div", { class: "field" }, el("label", { class: "field-label", for: "theme-custom", text: "Own accent colour" }),
          el("div", { class: "toolbar" }, color, reset)),
        el("p", { class: "inline-note", text: "Kept in this browser. Ctrl+K, then \"theme\", switches the mode from anywhere." }),
      ],
      actions: [close],
      focus: mode.node.querySelector('[aria-checked="true"]'),
    };
  });
}

/** The rail's buttons: one flips light and dark, one opens the dialog. */
export function initTheme() {
  const modeButton = document.getElementById("mode-button");
  const themeButton = document.getElementById("theme-button");
  if (!theme || !modeButton) return;
  themeButton.append(icon("palette"), el("span", { class: "theme-word", text: "Appearance" }));
  themeButton.title = "Mode and accent colour";
  themeButton.setAttribute("aria-label", "Appearance");
  themeButton.addEventListener("click", openAppearance);

  function label() {
    const next = theme.resolved === "dark" ? "light" : "dark";
    modeButton.replaceChildren(icon(theme.resolved === "dark" ? "moon" : "sun"));
    modeButton.setAttribute("aria-label", `Switch to ${next} mode`);
    modeButton.title = `Switch to ${next} mode${theme.mode === "system" ? " (now following the system)" : ""}`;
  }
  modeButton.addEventListener("click", () => toggleMode());
  theme.onChange(label);
  label();
}

export function toggleMode() {
  theme.setMode(theme.resolved === "dark" ? "light" : "dark");
}
