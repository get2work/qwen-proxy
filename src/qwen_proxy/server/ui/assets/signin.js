// The sign-in of an account in words and steps. The server keeps its state (`signin` in GET /accounts), so it is the same
// after a reload, on the card and in the dialog, and on every device.

import { el, copyButton } from "./dom.js";
import { icon } from "./icons.js";
import { clockText, untilText, liveText } from "./limits.js";
import { APPROVE_PREFIX } from "./code.js";

/** Whether the Chrome opens on the computer that shows this page. */
export const atServer = () => /^(localhost|127\.0\.0\.1|\[?::1\]?)$/.test(location.hostname ?? "localhost");
export const where = () => (atServer() ? "" : " on the computer where qwen-proxy runs");

export const isWaiting = (account) => ["opening", "waiting"].includes(account.signin?.state);

/** The default Qwen Code login has a flow of its own (GET /code `login`): the same thing as a `signin`. */
export function fromCodeLogin(login) {
  const blank = { reason: null, message: null, url: null, code: null, until: null };
  if (login?.state === "pending") {
    const until = Number(login.expires_at) > 0 ? new Date(login.expires_at * 1000).toISOString() : null;
    return { ...blank, state: "waiting", url: login.authorization_url, code: login.user_code, until, opened: ["chrome", "browser"].includes(login.opened) };
  }
  if (login?.state === "expired") return { ...blank, state: "failed", reason: "timeout" };
  return login?.state === "failed" ? { ...blank, state: "failed", message: login.error } : null;
}

// reason -> [what happened, what to do next], for a browser account and for a Qwen Code account.
const FAILED = {
  __proto__: null,
  timeout: [() => ["The time ran out before the sign-in was done.", "Press Try again when you have a few minutes."],
    () => ["The code ran out before it was approved.", "Try again gives you a new one."]],
  cancelled: [() => ["You stopped the sign-in.", "The account stays here and is not used until you sign in."],
    () => ["You stopped the login.", "The account stays here and is not used until you log in."]],
  closed: [() => ["The Chrome window was closed before the sign-in was done.", "Try again opens it once more. Leave it open, also afterwards: qwen-proxy works through it."],
    () => ["The Chrome window was closed before you approved.", "Try again opens the approval page once more."]],
  wrong_login: [(name) => [`Another Qwen account is signed in there than ${name} had before.`, `In that Chrome window sign out of Qwen, sign in with the login of ${name}, then press Try again. For a new login, add another account instead.`],
    (name) => ["The approval came from the wrong Qwen login.", `Approve it in a window where the login of ${name} is signed in: press Try again.`]],
  same_login: [() => ["That Qwen login is already used by another account here.", "Every account needs a Qwen login of its own. In that Chrome window sign out of Qwen, sign in with your other login, then press Try again."],
    () => ["That Qwen login is already used by another Qwen Code account here.", "Every account needs a Qwen login of its own. Try again and approve with the other one."]],
  no_answer: [() => ["Qwen did not say who is signed in there.", "Your sign-in may be fine. Leave that window open, wait a minute, then press Try again."],
    () => ["Qwen did not say whose login this is.", "It may be fine. Wait a minute, then press Try again."]],
  no_chrome: [() => [`Chrome could not be started${where()}.`, "Check that Google Chrome is installed there and opens, then press Try again."],
    () => [`The approval page could not be opened${where()}.`, "Open the Chrome of its browser account first, then press Try again."]],
  refused: [() => ["Qwen refused the sign-in.", "Look at that Chrome window: it says why. Then press Try again."],
    () => ["Qwen refused the login.", "Press Try again and choose to allow it on Qwen's page."]],
};
// Where the server knows more than the second sentence: which account has that login, what is in the way.
const KNOWN_BETTER = new Set(["wrong_login", "same_login", "no_answer", "no_chrome", "refused"]);

/** What went wrong, and what to do next. */
export function failureText(kind, account) {
  const { reason, message } = account.signin;
  const words = FAILED[reason]?.[kind === "code" ? 1 : 0](account.label ?? account.id);
  if (!words) return [message || "The sign-in did not work.", "Press Try again."];
  if (!message || !KNOWN_BETTER.has(reason)) return words;
  return [words[0], /\bagain\b/i.test(message) ? message : `${message} Press Try again once that is put right.`];
}

/** One sentence for a screen reader when the state changes. */
export function stateText(kind, account) {
  const name = account.label ?? account.id;
  switch (account.signin?.state) {
    case "opening": return `Chrome is opening for ${name}.`;
    case "waiting": return kind === "code" ? `Waiting until you approve Qwen Code for ${name}.` : `Chrome is open. Waiting until you are signed in to ${name}.`;
    case "confirmed": return kind === "code" ? `${name} is logged in to Qwen Code.` : `${name} is signed in.`;
    case "failed": return `${name}: ${failureText(kind, account)[0]}`;
    default: return "";
  }
}

function step(state, number, title, ...more) {
  const marks = { done: icon("check", { size: 14 }), now: el("span", { class: "spinner" }) };
  return el("li", { class: `is-${state}`, "aria-current": state === "now" ? "step" : null },
    el("span", { class: "signin-mark num", "aria-hidden": "true" }, marks[state] ?? number),
    el("div", {}, state === "done" ? el("span", { class: "visually-hidden", text: "Done: " }) : null, el("strong", { text: title }), more));
}

const until = (signin) => (signin.until && untilText(signin.until) !== null
  ? el("p", { class: "muted small" }, "It waits until ", clockText(signin.until), " (", liveText((now) => {
    const left = untilText(signin.until, now);
    return left === "now" ? "time is up" : `${left} left`;
  }), "). You can close this page meanwhile.") : null);

const remote = () => (atServer() ? null : el("p", { class: "small" }, "You are on another device. Go to that computer for this, or use it from here with ",
  el("a", { href: "https://app.jumpdesktop.com/", target: "_blank", rel: "noopener noreferrer" }, "Jump Desktop", el("span", { class: "visually-hidden", text: " (new tab)" })), "."));

function browserSteps(account) {
  const opening = account.signin.state === "opening";
  const name = account.label ?? account.id;
  return [
    step(opening ? "now" : "done", 1, opening ? `A Chrome window opens${where()}` : `Chrome is open${where()}`),
    step(opening ? "next" : "now", 2, "Sign in to Qwen in that window",
      el("p", { text: account.default ? "With the Qwen login you started with." : `With the Qwen login for ${name}, not one that another account here uses.` }),
      account.signin.message ? el("p", { text: account.signin.message }) : null, opening ? null : remote()),
    step("next", 3, "Qwen confirms it", el("p", { text: "This page notices by itself." }), opening ? null : until(account.signin)),
  ];
}

function codeSteps(account, twin) {
  const { state, url, code, message } = account.signin;
  const opening = state === "opening";
  const ours = typeof url === "string" && url.startsWith(APPROVE_PREFIX);
  const place = twin ? `the Chrome window of ${twin}` : "a window where that Qwen login is signed in";
  return [
    step(opening ? "now" : "done", 1, opening ? "Asking Qwen for a code" : "Qwen gave a code"),
    step(opening ? "next" : "now", 2, twin ? `Approve it in ${place}${where()}` : "Approve it on Qwen's page",
      code ? el("div", { class: "code-line" }, el("span", { class: "muted", text: "Code" }), el("span", { class: "code-user mono", text: code })) : null,
      opening ? null : el("p", { text: `${account.signin.opened ? `That page just opened in a window of its own${where()}. It` : "Qwen's page"} must show the same code.` }),
      message && !message.includes(twin) ? el("p", { text: message }) : null,
      // A plain link would open where another login may be signed in, and approve with that one.
      ours && twin ? el("p", { class: "signin-address" }, `No such page there? Copy its address into ${place}.`, copyButton(url, "Copy the address of the approval page")) : null,
      ours && !twin ? el("a", { class: "btn btn-small", href: url, target: "_blank", rel: "noopener noreferrer" }, "Open the approval page", icon("external", { size: 14 }), el("span", { class: "visually-hidden", text: " (new tab)" })) : null,
      opening || !twin ? null : remote()),
    step("next", 3, "Qwen confirms it", el("p", { text: "This page notices by itself." }), opening ? null : until(account.signin)),
  ];
}

/** The steps of a sign-in under way; `twin`: the label of the browser account a Qwen Code account goes with. */
export function signinSteps(kind, account, twin = null) {
  return el("ol", { class: "signin-steps" }, kind === "code" ? codeSteps(account, twin) : browserSteps(account));
}
