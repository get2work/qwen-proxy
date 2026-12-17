// Modal dialogs on the native <dialog>: showModal() makes the page inert and Esc cancels.

import { el, setText } from "./dom.js";

const FOCUSABLE = "button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [href], [tabindex]:not([tabindex='-1'])";

/**
 * Opens a dialog. `build(api)` returns the body nodes and the action buttons:
 * `{ body: [...], actions: [...], focus: node }`. `api.close()` closes it.
 */
export function openDialog(title, build, { wide = false } = {}) {
  const opener = document.activeElement;
  const heading = el("h2", { id: `dlg-${Date.now()}`, text: title });
  // tabindex -1: focus can rest on the dialog itself while its controls are disabled during a request.
  const dialog = el("dialog", { "aria-labelledby": heading.id, tabindex: "-1", class: wide ? "dialog-wide" : null });
  let busy = false;

  const api = {
    dialog,
    close() {
      if (dialog.open) dialog.close();
    },
    setBusy(value) {
      busy = value;
    },
  };

  const { body = [], actions = [], focus = null } = build(api);
  dialog.append(
    el("div", { class: "dialog-body" }, heading, body),
    el("div", { class: "dialog-actions" }, actions),
  );

  // A modal dialog already keeps focus out of the page; this keeps Tab cycling inside it too.
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const items = [...dialog.querySelectorAll(FOCUSABLE)].filter((node) => !node.hidden && node.offsetParent !== null);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus();
  });

  document.body.append(dialog);
  dialog.showModal();
  (focus ?? dialog.querySelector(FOCUSABLE))?.focus();
  return api;
}

let fieldSeq = 0;

/** A labelled form field with an optional hint and an error line wired to the control by aria-describedby. */
export function field(label, control, hint = null) {
  if (!control.id) control.id = `field-${++fieldSeq}`;
  const error = el("div", { class: "inline-error", id: `${control.id}-err` });
  const hintNode = hint ? el("div", { class: "inline-note", id: `${control.id}-hint`, text: hint }) : null;
  control.setAttribute("aria-describedby", [hintNode?.id, error.id].filter(Boolean).join(" "));
  const node = el("div", { class: "field" }, el("label", { for: control.id, text: label }), control, hintNode, error);
  return {
    node,
    set(message) {
      setText(error, message ?? "");
      control.classList.toggle("is-invalid", Boolean(message));
      if (message) control.setAttribute("aria-invalid", "true");
      else control.removeAttribute("aria-invalid");
    },
  };
}
