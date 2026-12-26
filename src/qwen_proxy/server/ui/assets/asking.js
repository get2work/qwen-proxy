// Changes the server answers with a question first (409 needs_confirmation): what they install, send or move. `confirm` is sent
// in one place, here, and only after that question was shown and answered with yes.

import { post } from "./api.js";
import { el } from "./dom.js";
import { openDialog } from "./dialog.js";

/** Asks in a dialog; true for `yes`, false however else it closes. */
export function ask(title, text, yes) {
  return new Promise((resolve) => {
    openDialog(title, (dlg) => {
      // At the click: a browser may send `close` a good while later, and leave the focus on the button until then.
      const answer = (value) => () => {
        resolve(value);
        dlg.close();
        if (dlg.dialog.contains(document.activeElement)) document.activeElement.blur();
      };
      dlg.dialog.addEventListener("close", () => resolve(false));
      const cancel = el("button", { class: "btn", type: "button", text: "Cancel", onclick: answer(false) });
      const go = el("button", { class: "btn btn-primary", type: "button", text: yes, onclick: answer(true) });
      return { body: [el("p", { class: "setup-question", text })], actions: [cancel, go], focus: cancel };
    });
  });
}

/** `post`, with the server's question in between if it has one. Null: the answer was no, and nothing was changed. */
export async function postAsking(path, body, { title, yes = "Save" }) {
  try {
    return await post(path, body);
  } catch (error) {
    if (error.status !== 409 || error.code !== "needs_confirmation") throw error;
    return await ask(title, error.message, yes) ? post(path, { ...body, confirm: true }) : null;
  }
}
