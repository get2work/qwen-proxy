// Parts shared by the setup of the phone alerts, WireGuard and the local model on the Settings tab.

import { el, fill, setText } from "./dom.js";
import { toClipboard } from "./logs.js";

export const button = (text, onclick, className = "btn") => el("button", { class: className, type: "button", text, onclick });

export const outside = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer" }, text, el("span", { class: "visually-hidden", text: " (new tab)" }));

/** `text` to be copied; it can also be selected by hand. */
export function copyLine(text, what) {
  const note = el("span", { class: "inline-note", role: "status" });
  return el("div", { class: "setup-copy" }, el("code", { class: "mono", text }),
    el("button", { class: "btn btn-small", type: "button", text: "Copy", "aria-label": `Copy ${what}`,
      onclick: async () => setText(note, await toClipboard(text) ? "Copied." : "Could not copy. Select it and copy it.") }), note);
}

/** The line that says how the last press went. */
export function outcome() {
  const node = el("p", { class: "setup-outcome", role: "status" });
  return {
    node,
    say(text, kind = "note") {
      node.className = `setup-outcome inline-${kind}`;
      setText(node, text);
    },
  };
}

/**
 * Runs one piece of work at a time while `node` takes no input. `work` may return the control that gets the focus; else it goes
 * back to where it was, or to `rest` when that is gone.
 */
export function runner(node, told, rest) {
  let busy = false;
  async function run(doing, work) {
    if (busy) return;
    busy = true;
    const from = document.activeElement;
    let next = null;
    told.say(doing);
    node.inert = true;
    try {
      next = await work();
    } catch (error) {
      told.say(error.message, "error");
    } finally {
      busy = false;
      node.inert = false;
    }
    if (told.node.textContent === doing) told.say("");
    const gone = !from?.isConnected || from.disabled || from.closest?.("[hidden]") || from.hidden || from.offsetParent === null;
    if (next) next.focus();
    else if (document.activeElement === document.body && node.offsetParent !== null) (gone ? rest : from).focus({ preventScroll: true });
  }
  return { run, busy: () => busy };
}

/** Radio buttons with sentences under each: `show([{ value, label, hints, missing }], value)`; `missing` is what it lacks to work. */
export function choiceList(name, legend, onpick) {
  const list = el("div", { class: "setup-choices" });
  const node = el("fieldset", { class: "setup-fieldset" }, el("legend", { class: "field-label", text: legend }), list);
  let drawn = "";
  let radios = [];
  return {
    node,
    value: () => radios.find((radio) => radio.checked)?.value ?? null,
    show(choices, value) {
      const key = JSON.stringify(choices);
      if (key !== drawn) {
        drawn = key;
        const held = radios.indexOf(document.activeElement);
        radios = [];
        fill(list, choices.map((choice, index) => {
          const id = `${name}-${choice.value}`;
          const hints = [[choice.hints].flat(), choice.missing].flat().filter(Boolean)
            .map((hint, n) => el("span", { class: `setting-hint${hint === choice.missing ? " is-missing" : ""}`, id: `${id}-hint${n}`, text: hint }));
          const radio = el("input", { type: "radio", name, id, "aria-labelledby": `${id}-label`, "aria-describedby": hints.map((hint) => hint.id).join(" ") || null,
            onchange() {
              for (const other of radios) other.checked = other === radio;
              onpick(choice.value);
            } });
          radio.value = choice.value;
          radios[index] = radio;
          return el("label", { class: "setup-choice", for: id }, radio, el("span", {}, el("span", { class: "setup-choice-name", id: `${id}-label`, text: choice.label }), hints));
        }));
        radios[held]?.focus({ preventScroll: true });
      }
      for (const radio of radios) radio.checked = radio.value === value;
    },
  };
}
