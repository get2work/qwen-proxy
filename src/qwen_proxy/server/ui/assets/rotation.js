// Words for the accounts and for why a turn moved between them (rotation.EVENTS), shared by the Accounts and Requests
// tabs, the Usage dialog and Settings.

import { get } from "./api.js";
import { el, append, plural } from "./dom.js";

// event -> [on its own, after "because ACCOUNT"]. "captcha" to "failed" are not in QWEN_PROXY_ROTATE_ON. Keyed by server values.
const EVENTS = {
  __proto__: null,
  chat_limit: ["chat limit", "reached its chat limit"],
  model_limit: ["model limit", "reached its limit for this model"],
  upload_limit: ["upload limit", "reached its daily upload limit"],
  block: ["blocked by Qwen", "was blocked by Qwen"],
  code_quota: ["weekly Qwen Code limit", "reached its weekly Qwen Code limit"],
  code_rate: ["Qwen Code rate limit", "reached Qwen Code's rate limit"],
  captcha: ["captcha", "had a captcha waiting"],
  code_reserve: ["Qwen Code reserve reached", "reached its Qwen Code reserve"],
  reserve: ["Qwen Code reserve reached", "reached its Qwen Code reserve"],
  disabled: ["switched off", "was switched off"],
  signed_out: ["not signed in", "was not signed in"],
  wrong_login: ["other Qwen login", "is signed in with another Qwen login"],
  unverified: ["login not confirmed", "has a login Qwen has not confirmed"],
  not_running: ["Chrome not running", "had no running Chrome"],
  no_model: ["model not available", "does not have the model"],
  too_long: ["conversation too long", "cannot take a conversation this long"],
  return: ["back to the first account", null],
  failed: ["failed before sending", "failed before the message was sent"],
};

const plain = (event) => String(event ?? "").replaceAll("_", " ") || "reason not recorded";

export const eventText = (event) => EVENTS[event]?.[0] ?? plain(event);
function cause(entry) {
  const event = entry.event ?? entry.reason;
  if (event === "return") return `because ${nameOf(entry.to)} works again`;
  return EVENTS[event] ? `because ${nameOf(entry.from)} ${EVENTS[event][1]}` : `because of: ${plain(event)}`;
}

// ---- account names ----

export const DEFAULT = "default";
const names = new Map([[DEFAULT, "default"]]);
const asked = new Set();
const unread = new Set(); // ids whose list could not be read, so nothing says that they were removed
let several = false; // whether the last list held more than the default accounts
let lists = 0; // read so far
let unnamed = null; // what an id without a label is; null: the server never listed the accounts, so the id is shown
let told = new Map(); // the labels in the last status, for a server without GET /accounts
let unlisted = false; // whether this server is one

const known = (id) => names.get(id) ?? (unread.has(id) ? null : unnamed) ?? (unlisted ? told.get(id) : null);

/** The label of an account id, or what is known about one without. */
export const nameOf = (id) => known(String(id)) ?? (id ? String(id) : "unknown account");

const listedIn = (data) => [data?.browser, data?.code].flat().filter((account) => account?.id);

/** Remembers the labels in a GET /accounts body. With an error in it the list is not the whole one. */
export function learn(data) {
  lists++;
  unlisted = false;
  unread.clear();
  if (Array.isArray(data?.browser)) unnamed = data.error ? "another account" : "a removed account";
  const listed = listedIn(data);
  several = listed.some((account) => account.id !== DEFAULT);
  if (unnamed && !data.error) {
    names.clear(); // so an account removed meanwhile is one everywhere
    names.set(DEFAULT, "default");
  }
  for (const account of listed) {
    if (account.label) names.set(String(account.id), String(account.label));
  }
}

/** Remembers the labels in a status (`health.accounts`, absent without added accounts). An unreadable accounts.json tells nothing new. */
export function learnStatus(accounts) {
  if (accounts?.error) return;
  told = new Map(listedIn(accounts).filter(({ label }) => label).map(({ id, label }) => [String(id), String(label)]));
}

/** Reads the labels when `ids` holds one the page does not know, once per id: a removed account has none any more.
 *  True when that brought new ones. Draw first and again then: the names are not worth waiting for. */
export async function learnFor(ids) {
  // Also once when nothing was listed yet: "default" alone does not say whether there are others.
  const missing = ids.map(String).filter((id) => !asked.has(id) && (!names.has(id) || unnamed === null));
  if (!missing.length) return false;
  for (const id of missing) asked.add(id);
  const before = lists;
  try {
    const data = await get("/accounts");
    if (before === lists) learn(data); // else a newer list came in meanwhile
    return true;
  } catch (error) {
    for (const id of missing) {
      unread.add(id); // the ids are shown instead, or the status's labels
      if (error.status !== 404) asked.delete(id); // asked again at the next draw; an older server has no list
    }
    if (error.status === 404) unlisted = true;
    return unlisted && missing.some((id) => told.has(id));
  }
}

/** The account a request ran on (`account`, sent once accounts were added), or null when there is only the default one. */
export function requestAccount(req) {
  if (!req.account || (unnamed !== null && !several)) return null;
  // A server without the accounts route still sends the label the account had.
  return known(String(req.account)) ?? req.account_label ?? String(req.account);
}

// ---- a request's moves (eventlog.RequestSummary.moves) ----

// What moving.place says about the turn's project on the account it went to.
const NOTES = {
  __proto__: null,
  "created": "the project was created there with the same instructions",
  "instruction filled in": "the project there had no instructions and got the same ones",
  "another instruction, the first one goes along": "the project there has other instructions, so the conversation brings its own along",
  "no instruction, the first one goes along": "the project there has no instructions, so the conversation brings its own along",
  "an instruction of its own": "the project there has instructions of its own",
  "a backup model answers": "a backup model answered",
};

function noteWords(note) {
  return String(note).split("; ").map((part) => NOTES[part]
    ?? part.replace(/^(\d+) more file\(s\)$/, (_, n) => `the project there has ${plural(Number(n), "more file", "more files")}`));
}

/** A move's note as a sentence; words the page does not know stay as they are. */
export function noteText(note) {
  const text = noteWords(note).join("; ");
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`;
}

function move(entry) {
  const said = [entry.backup ? NOTES["a backup model answers"] : null, ...(entry.project ? noteWords(entry.project) : [])].filter(Boolean);
  return ["from ", el("strong", { text: nameOf(entry.from) }), " to ", el("strong", { text: nameOf(entry.to) }),
    ` ${cause(entry)}${said.length ? ` (${said.join("; ")})` : ""}`];
}

export const movesOf = (req) => (Array.isArray(req?.moves) ? req.moves.filter((entry) => entry && typeof entry === "object") : []);

/** "from work to home because work reached its chat limit"; a list when the turn moved more than once. */
export function movesDetail(moves) {
  if (moves.length === 1) return el("span", {}, move(moves[0]));
  return el("ul", { class: "dialog-list" }, moves.map((entry) => el("li", {}, move(entry))));
}

// ---- Settings: QWEN_PROXY_ROTATE_ON in plain words ----

export const ROTATE = "QWEN_PROXY_ROTATE";
export const ROTATE_ON = "QWEN_PROXY_ROTATE_ON";

const CHOICES = [
  ["chat_limit", "Chat limit", "The account takes no more chats for now."],
  ["model_limit", "Model limit", "The account is out of one model; its other models still work."],
  ["upload_limit", "Upload limit", "The account takes no more files today, and the turn needs one."],
  ["code_quota", "Weekly Qwen Code limit", "The account's weekly allowance for Qwen Code is used up."],
  ["code_rate", "Qwen Code rate limit", "Too many Qwen Code requests in a short time. It usually passes within minutes."],
  ["block", "Block by Qwen", "Qwen refuses the account after a failed check. Moving can cost the next account a block too."],
];
const OFF = "off";

const tokens = (text) => String(text ?? "").toLowerCase().split(",").map((t) => t.trim()).filter((t) => t && t !== OFF);

/**
 * Checkboxes that write the setting's comma list into its text `field`, which stays what is saved. `sync()` reads the
 * field back after the page has set it; `onEdit` runs after a tick changed it. Events the page does not know stay in the list.
 */
export function eventChoices(field, label, onEdit) {
  const boxes = CHOICES.map(([value]) => el("input", { type: "checkbox", value, onchange: write }));

  function write() {
    const others = tokens(field.value).filter((t) => !CHOICES.some(([value]) => value === t));
    field.value = [...boxes.filter((box) => box.checked).map((box) => box.value), ...others].join(",") || OFF;
    onEdit();
  }

  function sync() {
    const chosen = tokens(field.value);
    for (const box of boxes) {
      box.checked = chosen.includes(box.value);
      box.disabled = field.disabled;
    }
  }

  field.addEventListener("input", sync);
  const node = append(el("div", { class: "event-choices", role: "group", "aria-label": label }), CHOICES.map(([, name, hint], index) =>
    el("label", { class: "check event-choice" }, boxes[index], el("span", {}, name, el("span", { class: "setting-hint", text: hint })))));
  return { node, sync };
}
