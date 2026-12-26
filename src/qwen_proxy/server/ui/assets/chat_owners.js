// Whose chats the Qwen chats tab shows and deletes, and why an account or an individual chat must stay.

import { el, plural } from "./dom.js";

export const DEFAULT = "default";
export const ALL = "all";

// Keyed by server/chat_accounts.py: explanation, help on Accounts, short note for individual rows.
const REASONS = {
  __proto__: null,
  closed: ["its Chrome is not open", "Open it on the Accounts page"],
  signed_out: ["it is not signed in", "Sign in on the Accounts page"],
  wrong_login: ["the current login is not the one that created the chat", "Check the sign-in on the Accounts page", "Different login"],
  unchecked: ["Qwen could not confirm the current login", "Check the sign-in on the Accounts page", "Login not confirmed"],
  owner_unknown: ["the original login is unknown, as with older records. You can only forget these chats locally", null, "Owner unknown"],
  running: ["the chat is in use", null, "In use"],
  invalid: ["the chat id is not one of Qwen's", null, "Not a Qwen chat id"],
  unreadable: ["the file with the accounts cannot be read right now", null],
  off: ["it is switched off", "Switch it on on the Accounts page"],
  removed: ["it was removed from qwen-proxy, so its chats can only be forgotten here", null],
  no_login: ["qwen-proxy has no login to delete with: without a browser it needs QWEN_API_KEY", null],
};

/** Older servers have no account field on either route. */
export const accountsOf = (data) => (Array.isArray(data?.accounts) && data.accounts.length ? data.accounts : [{ id: DEFAULT, label: DEFAULT, legacy: true }]);
export const ownerOf = (chat) => chat.account ?? DEFAULT;
export const nameOf = (account) => account.label ?? `removed account ${String(account.id).slice(-4)}`;

export function whyText(reason, message, account) {
  if (reason === "captcha") return `check for a captcha in the Chrome window for ${nameOf(account)}`;
  return REASONS[reason]?.[0] ?? message ?? (reason === "limit" ? "a limit of Qwen is reached" : "it did not work");
}

export function helpLink(reason, onclick = null) {
  const text = REASONS[reason]?.[1];
  return text ? el("a", { class: "btn-link", href: "#accounts", text, onclick }) : null;
}

export function reasonOf(chat, account) {
  return chat.reason || account.reason || (!chat.prunable ? "invalid" : null);
}

export function rowNote(chat, account) {
  const reason = reasonOf(chat, account);
  return reason && reason !== account.reason ? REASONS[reason]?.[2] ?? "Cannot delete now" : null;
}

/** Count each excluded chat once. One account can have both new and older records. */
export function stayNotes(accounts, chats, onclick = null) {
  return accounts.flatMap((account) => {
    const counts = new Map();
    for (const chat of chats) {
      if (ownerOf(chat) !== account.id) continue;
      const reason = reasonOf(chat, account);
      if (reason) counts.set(reason, (counts.get(reason) ?? 0) + 1);
    }
    return [...counts].map(([reason, count]) => el("li", {}, el("strong", { text: nameOf(account) }),
      `: ${whyText(reason, null, account)}. ${plural(count, "chat")} ${count === 1 ? "stays" : "stay"}. `, helpLink(reason, onclick)));
  });
}

/** [account, its chats] in the order of the accounts, only those whose chats can be deleted now. */
export function deletable(accounts, chats) {
  return accounts.map((account) => [account, chats.filter((chat) => ownerOf(chat) === account.id && !reasonOf(chat, account))])
    .filter(([, own]) => own.length);
}
