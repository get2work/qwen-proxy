// Chat tab: talk to the proxy's own models through POST /v1/chat/completions, as an agent would. The conversation
// (attachments and the optional API key included) lives in this page's memory only, so a reload starts over; only
// the chosen model is remembered in localStorage. Replies stream as SSE; the reasoning shows collapsed above the
// answer; Markdown is built as DOM (markdown.js). Nothing a reply holds may leave the tab stuck: a reply the renderer
// cannot format shows as plain text, and every path that set the tab busy sets it back, whatever threw.

import { el, fill, setText, copyButton, fmtInt, fmtDuration, fmtSpan, fmtBytes, plural } from "./dom.js";
import { icon } from "./icons.js";
import { render as markdown, settled } from "./markdown.js";
import { MAX_DOCUMENTS, MAX_IMAGES, LIMITS_TEXT, attachment, filesFrom, read, cancel, part, chip, sentList, isText } from "./attachments.js";
import { MODEL_LIMIT, WEB_CHECK, WEB_VERIFY, baseOf, limitFor, limitName, untilText, backText, clockText, liveText } from "./limits.js";

const MODEL_KEY = "qwen-proxy.chat.model";
const PREFERRED = ["qwen3-max", "qwen3-coder-plus"];
const QUIET_MS = 4000;
// A streaming reply is redrawn at most every RENDER_MS, and less often when a redraw takes long (4x its cost, up to
// MAX_RENDER_MS), so a big reply cannot keep the page busy.
const RENDER_MS = 60;
const MAX_RENDER_MS = 1000;
const NOT_FORMATTED = "Could not format this reply, so it is shown as plain text.";
const SUGGESTIONS = [
  "Explain what a reverse proxy does, in three sentences.",
  "Write a Python function that retries an HTTP call with exponential backoff.",
  "What can you tell me about yourself and your context window?",
];
// Titles for the error replies the proxy sends (errors.py codes); anything else shows the proxy's own message.
const ERROR_TITLES = {
  __proto__: null,
  quota_exhausted: "Qwen's chat limit is used up",
  upload_quota_exhausted: "Qwen's file-upload limit is used up",
  rate_limit_exceeded: "Qwen is rate limiting",
  captcha_required: "Qwen wants a captcha solved",
  qwen_blocked: "Proxy web session cooldown",
  model_not_found: "That model is not available",
  invalid_api_key: "Qwen refused the login",
  upstream_timeout: "Qwen did not answer in time",
  upstream_error: "Qwen's reply broke off",
};

function readModel() {
  try {
    return localStorage.getItem(MODEL_KEY);
  } catch {
    return null;
  }
}

function saveModel(id) {
  try {
    localStorage.setItem(MODEL_KEY, id);
  } catch {
    // storage refused: the choice lasts for this page
  }
}

/** Runs `fn`; a throw is logged and goes no further, so one broken piece cannot leave the chat stuck. */
function safely(what, fn) {
  try {
    return fn();
  } catch (error) {
    console.error(`chat: ${what} failed`, error);
    return undefined;
  }
}

/** "code/x" is the Qwen Code route; "x@p" a project; anything else the web chat. */
function routeOf(id) {
  if (id.startsWith("code/")) return "code";
  if (id.includes("@")) return "project";
  return "web";
}

const hasFiles = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");

// A screenshot pasted from the clipboard is always "image.png": give it a name that tells pastes apart.
function pastedName(file) {
  if (file.name && file.name !== "image.png") return file.name;
  const stamp = new Date().toTimeString().slice(0, 8).replaceAll(":", "");
  return `pasted-${stamp}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}`;
}

export function createChat(panel, { onCaptcha = null, onBusy = null, onLimit = null, usage = null, showRequests = null } = {}) {
  const messages = [];
  const pending = [];
  const chips = new Map();
  let models = null;
  let modelError = null;
  let busy = false;
  let controller = null;
  let follow = true;
  let captcha = null;
  let apiKey = "";
  let dropped = "";
  let acknowledged = null;
  const countdowns = new Set();

  // ---- header: the model picker, the API key and New chat ----

  const picker = el("select", { class: "select model-select", id: "chat-model", "aria-label": "Model", disabled: true,
    onchange: () => {
      saveModel(picker.value);
      syncRoute();
      syncAttachments();
      syncLimits();
    } });
  const pickerNote = el("span", { class: "inline-note" });
  const reloadModels = el("button", { class: "btn btn-sm", type: "button", text: "Try again", hidden: true, onclick: () => loadModels() });
  const newButton = el("button", { class: "btn btn-sm", type: "button", "aria-label": "New chat", onclick: () => reset() },
    icon("plus", { size: 15 }), el("span", { class: "btn-text", text: "New chat" }));
  const keyText = el("span", { class: "btn-text", text: "API key" });
  const keyButton = el("button", { class: "btn btn-sm key-btn", type: "button", "aria-expanded": "false", "aria-controls": "chat-key-row",
    title: "A Qwen API key for servers without a login of their own", onclick: () => showKey(keyRow.hidden) }, icon("key", { size: 15 }), keyText);
  const keyInput = el("input", { class: "input mono", id: "chat-key", type: "password", autocomplete: "off", spellcheck: "false",
    placeholder: "refresh|access pair or access token", "aria-describedby": "chat-key-note",
    oninput: () => {
      apiKey = keyInput.value.trim();
      syncKey();
    } });
  const keyRow = el("div", { class: "chat-key", id: "chat-key-row", hidden: true },
    el("label", { for: "chat-key", text: "Qwen API key" }), keyInput,
    el("button", { class: "btn btn-sm", type: "button", text: "Clear", onclick: () => {
      keyInput.value = "";
      apiKey = "";
      syncKey();
      keyInput.focus();
    } }),
    el("p", { class: "inline-note", id: "chat-key-note", text: "Only for a server with no Qwen login of its own (browser-less without "
      + "QWEN_API_KEY). Sent to /v1 as Authorization: Bearer; kept in this page's memory and gone on reload." }));
  // Under the picker while the chosen model is one Qwen refuses now; it can still be sent (the limit may be over).
  const limitText = el("span", { class: "chat-limit-text" });
  const limitNote = el("div", { class: "chat-limit", id: "chat-limit", role: "note", hidden: true }, icon("alert", { size: 16 }), limitText,
    el("button", { class: "btn-link", type: "button", text: "Pick another model", onclick: () => picker.focus() }));
  const routeBadge = el("span", { class: "badge" });
  const routeText = el("span");
  const notice = el("div", { class: "chat-notice", role: "note" }, icon("bolt", { size: 16 }), routeText,
    showRequests ? el("button", { class: "btn-link", type: "button", text: "See them in Requests", onclick: showRequests }) : null);

  // ---- the conversation ----

  const log = el("div", { class: "chat-log", role: "log", "aria-label": "Conversation", "aria-live": "off", tabindex: "0" });
  const empty = el("div", { class: "chat-empty" },
    el("div", { class: "chat-empty-mark", "aria-hidden": "true" }, el("span", { class: "brand-mark" })),
    el("h3", { text: "Ask the proxy's models directly" }),
    el("p", { class: "muted", text: "Pick a model above. Replies stream from chat.qwen.ai through qwen-proxy, the same way your agents' turns do. "
      + `Attach images and files with the clip, by dropping them here or by pasting (${LIMITS_TEXT}).` }),
    el("div", { class: "chat-suggestions" }, SUGGESTIONS.map((text) =>
      el("button", { class: "suggestion", type: "button", text, onclick: () => {
        input.value = text;
        grow();
        input.focus();
      } }))));
  const scroller = el("div", { class: "chat-scroll" }, empty, log);
  const announcer = el("div", { class: "visually-hidden", role: "status", "aria-live": "polite" });
  const toBottom = el("button", { class: "fresh-pill chat-bottom", type: "button", hidden: true, onclick: () => {
    follow = true;
    scrollDown();
    toBottom.hidden = true;
  } }, icon("down", { size: 15 }), "Newest");
  const dropZone = el("div", { class: "drop-zone", hidden: true, "aria-hidden": "true" },
    el("div", { class: "drop-card" }, icon("upload", { size: 28 }), el("strong", { text: "Drop to attach" }), el("span", { text: LIMITS_TEXT })));

  // ---- the composer ----

  const input = el("textarea", { class: "chat-input", id: "chat-input", rows: "1", placeholder: "Message the model",
    "aria-label": "Message", "data-shortcut": "/", spellcheck: "true", oninput: () => grow() });
  const fileInput = el("input", { type: "file", multiple: true, hidden: true, tabindex: "-1", "aria-hidden": "true",
    onchange: () => {
      add([...fileInput.files].map((file) => ({ file })));
      fileInput.value = "";
      input.focus();
    } });
  const attachButton = el("button", { class: "icon-btn composer-attach", type: "button", "aria-label": `Attach files (${LIMITS_TEXT})`,
    title: `Attach files: ${LIMITS_TEXT}`, "aria-keyshortcuts": "Control+U", onclick: () => fileInput.click() }, icon("attach", { size: 18 }));
  const sendButton = el("button", { class: "send-btn", type: "button", "aria-label": "Send", title: "Send (Enter)", onclick: () => submit() }, icon("send", { size: 18 }));
  const stopButton = el("button", { class: "send-btn is-stop", type: "button", "aria-label": "Stop the reply", title: "Stop (Esc)", hidden: true, onclick: () => stop() }, icon("stop", { size: 16 }));
  const tray = el("ul", { class: "att-tray", "aria-label": "Attachments", hidden: true });
  const attNote = el("div", { class: "att-note", "aria-live": "polite", hidden: true });
  const box = el("div", { class: "composer-box" }, tray, el("div", { class: "composer-row" }, attachButton, input, sendButton, stopButton));
  const composer = el("div", { class: "composer" }, box, attNote, fileInput,
    el("div", { class: "composer-hint" },
      el("span", {}, el("kbd", { text: "Enter" }), " send ", el("kbd", { text: "Shift" }), "+", el("kbd", { text: "Enter" }), " new line ",
        el("kbd", { text: "Esc" }), " stop ", el("kbd", { text: "Ctrl" }), "+", el("kbd", { text: "U" }), " attach"),
      el("span", { class: "spacer" }),
      el("span", { class: "muted", text: "Kept in this page only: a reload starts over." })));

  panel.append(
    el("div", { class: "chat-head" },
      el("div", { class: "panel-title" }, el("h2", { text: "Chat" })),
      el("div", { class: "chat-model" }, el("label", { class: "visually-hidden", for: "chat-model", text: "Model" }), picker, routeBadge, pickerNote, reloadModels),
      el("span", { class: "spacer" }), keyButton, newButton),
    limitNote,
    keyRow,
    notice,
    el("div", { class: "chat-body" }, scroller, toBottom),
    composer, announcer, dropZone);

  scroller.addEventListener("scroll", () => {
    follow = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 40;
    if (follow) toBottom.hidden = true;
  }, { passive: true });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    } else if (event.key === "Escape" && busy) {
      event.preventDefault();
      stop();
    }
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && busy && event.target !== input) stop();
    if (event.key.toLowerCase() === "u" && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      fileInput.click();
    }
  });

  // Files: dropped anywhere on the tab, or pasted into the message box.
  let dragDepth = 0;
  panel.addEventListener("dragenter", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth++;
    dropZone.hidden = false;
  });
  panel.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });
  panel.addEventListener("dragleave", (event) => {
    if (!hasFiles(event)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) dropZone.hidden = true;
  });
  panel.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth = 0;
    dropZone.hidden = true;
    add(filesFrom(event.dataTransfer));
    input.focus();
  });
  // A file dropped beside the drop area would make the browser open it in place of the dashboard.
  for (const type of ["dragover", "drop"]) {
    document.addEventListener(type, (event) => {
      if (hasFiles(event) && !event.defaultPrevented) event.preventDefault();
    });
  }
  input.addEventListener("paste", (event) => {
    const files = filesFrom(event.clipboardData);
    if (!files.length) return;
    // Copying from an office app puts the text and a picture of it on the clipboard: paste the text as usual then.
    if (![...event.clipboardData.types].includes("text/plain")) event.preventDefault();
    add(files.map(({ file }) => ({ file, name: pastedName(file) })));
  });

  onCaptcha?.((value) => {
    captcha = value;
    for (const message of messages) if (message.waiting) message.paint();
  });

  function grow() {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 240)}px`;
  }

  function scrollDown() {
    scroller.scrollTop = scroller.scrollHeight;
  }

  function keepDown() {
    if (follow) scrollDown();
    else if (busy) toBottom.hidden = false;
  }

  function setBusy(value) {
    busy = value;
    sendButton.hidden = value;
    stopButton.hidden = !value;
    picker.disabled = value || !models?.length;
    safely("telling the page the chat is busy", () => onBusy?.(value));
  }

  // ---- the API key ----

  function showKey(open) {
    keyRow.hidden = !open;
    keyButton.setAttribute("aria-expanded", String(open));
    if (open) keyInput.focus();
  }

  function syncKey() {
    keyButton.classList.toggle("is-set", Boolean(apiKey));
    setText(keyText, apiKey ? "API key set" : "API key");
    // The text is hidden in a narrow window; the name must not be.
    keyButton.setAttribute("aria-label", apiKey ? "API key, set" : "API key");
  }

  const auth = () => (apiKey ? { Authorization: `Bearer ${apiKey}` } : {});

  // ---- attachments ----

  function add(entries) {
    if (!entries.length) return;
    dropped = "";
    acknowledged = null;
    const over = { file: 0, image: 0 };
    const caps = { file: MAX_DOCUMENTS, image: MAX_IMAGES };
    for (const entry of entries) {
      const att = safely("checking a file", () => attachment(entry.file, entry));
      if (!att) continue;
      // Qwen takes 5 files and 5 images a message, as chat.qwen.ai does; refused ones count, they are removed first.
      if (pending.filter((a) => a.kind === att.kind).length >= caps[att.kind]) over[att.kind]++;
      else {
        pending.push(att);
        const view = chip(att, removeAttachment);
        chips.set(att.id, view);
        tray.append(view.node);
        if (att.state === "reading") read(att, () => safely("showing a file's progress", syncAttachments));
      }
    }
    dropped = [
      over.file ? `Only ${MAX_DOCUMENTS} files besides images fit in one message: ${plural(over.file, "file was", "files were")} not added.` : "",
      over.image ? `Only ${MAX_IMAGES} images fit in one message: ${plural(over.image, "image was", "images were")} not added.` : "",
    ].filter(Boolean).join(" ");
    syncAttachments();
  }

  function removeAttachment(att) {
    const at = pending.indexOf(att);
    if (at < 0) return;
    if (att.state === "reading") cancel(att);
    pending.splice(at, 1);
    chips.get(att.id)?.node.remove();
    chips.delete(att.id);
    dropped = "";
    // Focus stays in the tray: on the chip that took this one's place, else the one before, else the message box.
    const next = pending[at] ?? pending[at - 1];
    (next ? chips.get(next.id).remove : input).focus();
    syncAttachments();
  }

  /** Files a code/ model would be refused: the Qwen Code route takes images and text it can inline, nothing else. */
  function refusedByRoute() {
    if (routeOf(picker.value || "") !== "code") return [];
    return pending.filter((att) => att.state !== "error" && att.kind !== "image" && !isText(att));
  }

  function syncAttachments() {
    const refused = new Set(refusedByRoute());
    for (const att of pending) chips.get(att.id)?.update({ warn: refused.has(att) ? "refused by Qwen Code" : null });
    tray.hidden = !pending.length;
    box.classList.toggle("has-attachments", pending.length > 0);
    const reading = pending.filter((att) => att.state === "reading");
    const broken = pending.filter((att) => att.state === "error");
    const parts = [];
    let tone = "info";
    if (dropped) {
      parts.push(dropped);
      tone = "warn";
    }
    if (broken.length) {
      parts.push(`${names(broken)} cannot be sent: remove ${broken.length === 1 ? "it" : "them"} to send the message.`);
      tone = "bad";
    }
    if (refused.size) {
      parts.push(`${picker.value} goes through Qwen Code, which takes images and text files only; the proxy will refuse ${names([...refused])}. `
        + (acknowledged === conflictKey() ? "Press Send again to send it anyway." : "Pick a web model or remove the file."));
      if (tone !== "bad") tone = "warn";
    }
    if (reading.length) {
      const total = reading.reduce((sum, att) => sum + att.size, 0);
      const done = reading.reduce((sum, att) => sum + att.loaded, 0);
      parts.push(`Reading ${plural(reading.length, "file")}: ${fmtBytes(done)} of ${fmtBytes(total)}. Send waits until they are read.`);
    }
    // Send stays focusable while files are read or refused (pressing it says why), but looks and reads unavailable.
    const blocked = reading.length > 0 || broken.length > 0;
    box.classList.toggle("is-blocked", blocked);
    sendButton.setAttribute("aria-disabled", String(blocked));
    sendButton.title = broken.length ? "Remove the files that cannot be sent first" : reading.length ? "Waiting for the files to be read" : "Send (Enter)";
    attNote.hidden = !parts.length;
    attNote.className = `att-note is-${tone}`;
    setText(attNote, parts.join(" "));
    // The tray and the note take room from the conversation: keep its end in view when it was.
    if (follow) scrollDown();
  }

  function names(list) {
    const all = list.map((att) => att.name);
    if (all.length > 3) return `${all.slice(0, 2).join(", ")} and ${all.length - 2} more`;
    return all.length > 1 ? `${all.slice(0, -1).join(", ")} and ${all.at(-1)}` : all[0];
  }

  function conflictKey() {
    const refused = refusedByRoute();
    return refused.length ? `${picker.value}:${refused.map((att) => att.id).join(",")}` : null;
  }

  function clearPending() {
    for (const att of pending) if (att.state === "reading") cancel(att);
    pending.length = 0;
    chips.clear();
    tray.replaceChildren();
    dropped = "";
    acknowledged = null;
    syncAttachments();
  }

  // ---- models ----

  function syncRoute() {
    const id = picker.value;
    const route = id ? routeOf(id) : null;
    routeBadge.hidden = !route;
    if (route === "code") {
      routeBadge.className = "badge badge-accent";
      setText(routeBadge, "Qwen Code");
      setText(routeText, "Messages to code/ models go through api.qwen.ai and count against the weekly Agent limit, the same one your agents' Qwen Code turns use. It takes images and text files.");
    } else {
      routeBadge.className = "badge badge-outline";
      setText(routeBadge, route === "project" ? `project ${id.split("@")[1]}` : "web chat");
      setText(routeText, "Messages here go to Qwen like your agents' turns: they count against the same Qwen chat limit and show up in Requests.");
    }
    notice.classList.toggle("is-code", route === "code");
  }

  async function loadModels() {
    picker.disabled = true;
    reloadModels.hidden = true;
    setText(pickerNote, "Loading models");
    try {
      const response = await fetch("/v1/models", { headers: { Accept: "application/json", ...auth() }, cache: "no-store", credentials: "same-origin", referrerPolicy: "no-referrer" });
      const data = await response.json().catch(() => null);
      if (!response.ok) throw new Error(data?.error?.message ?? `HTTP ${response.status}`);
      models = (Array.isArray(data?.data) ? data.data : []).map((m) => String(m?.id ?? "")).filter(Boolean);
      modelError = null;
    } catch (error) {
      modelError = error.message === "Failed to fetch" ? "qwen-proxy is not responding" : error.message;
    }
    if (modelError) {
      setText(pickerNote, `Could not list the models: ${modelError}`);
      pickerNote.className = "inline-error";
      reloadModels.hidden = false;
      return;
    }
    setText(pickerNote, models.length ? "" : "The proxy lists no models.");
    pickerNote.className = "inline-note";
    safely("listing the models", fillPicker);
    picker.disabled = busy || !models.length;
    safely("showing the route", syncRoute);
    safely("checking the attachments", syncAttachments);
    safely("marking the limited models", syncLimits);
  }

  const limitsNow = () => usage?.limits() ?? [];

  /** Marks the picker's options of models Qwen refuses now, and says so under the picker for the chosen one. */
  function syncLimits() {
    const limits = limitsNow();
    for (const option of picker.querySelectorAll("option")) {
      const entry = limitFor(option.value, limits);
      const when = entry ? clockText(entry.recovers_at) : "";
      setText(option, entry ? `${option.value} · limit reached${when ? `, back ${when}` : ""}` : option.value);
      option.classList.toggle("is-limited", Boolean(entry));
    }
    const entry = picker.value ? limitFor(picker.value, limits) : null;
    limitNote.hidden = !entry;
    picker.classList.toggle("is-limited", Boolean(entry));
    if (entry) picker.setAttribute("aria-describedby", "chat-limit");
    else picker.removeAttribute("aria-describedby");
    if (!entry) return;
    fill(limitText, `${limitName(entry)} limit reached: Qwen refuses ${picker.value} `,
      entry.recovers_at ? [`until ${clockText(entry.recovers_at)} (`, liveText((now) => backText(entry, now)), ")"] : "for now (reset time unknown)",
      ". The other models still work.");
  }
  usage?.onChange(() => safely("marking the limited models", syncLimits));

  function fillPicker() {
    const groups = { web: [], project: new Map(), code: [] };
    for (const id of models) {
      const route = routeOf(id);
      if (route === "project") {
        const name = id.split("@")[1];
        if (!groups.project.has(name)) groups.project.set(name, []);
        groups.project.get(name).push(id);
      } else groups[route].push(id);
    }
    const options = (ids) => ids.map((id) => el("option", { value: id, text: id }));
    fill(picker,
      groups.web.length ? el("optgroup", { label: "Web chat (chat limit)" }, options(groups.web)) : null,
      [...groups.project].map(([name, ids]) => el("optgroup", { label: `Project ${name}` }, options(ids))),
      groups.code.length ? el("optgroup", { label: "Qwen Code (weekly Agent limit)" }, options(groups.code)) : null);
    const saved = readModel();
    picker.value = models.includes(saved) ? saved : PREFERRED.find((id) => models.includes(id)) ?? models[0] ?? "";
  }

  // ---- messages ----

  function userNode(message) {
    return el("article", { class: "msg msg-user", "aria-label": "You" },
      message.attachments.length ? sentList(message.attachments) : null,
      message.text ? el("div", { class: "msg-bubble" }, el("div", { class: "msg-text", text: message.text })) : null,
      el("div", { class: "msg-tools" }, message.text ? copyButton(message.text, "Copy the message") : null));
  }

  function assistantMessage(model) {
    const message = {
      role: "assistant", model, content: "", reasoning: "", answeredBy: null, usage: null, error: null, sending: null,
      stopped: false, waiting: true, quietSince: 0, sent: performance.now(), firstByte: null, firstToken: null, firstAnswer: null, done: null,
      lastPaint: 0, frame: 0, interval: RENDER_MS,
    };
    const status = el("div", { class: "msg-status", role: "status" });
    const reasoningCount = el("span", { class: "num" });
    const reasoningWord = el("span", { class: "reasoning-word" });
    // The reasoning only grows: its text node gets the new part, not the whole text again.
    const reasoningText = document.createTextNode("");
    let reasoningShown = 0;
    const reasoningBody = el("div", { class: "reasoning-body" }, reasoningText);
    const reasoning = el("details", { class: "reasoning", hidden: true },
      el("summary", {}, icon("chevron", { size: 14, className: "reasoning-chevron" }), reasoningWord, reasoningCount),
      reasoningBody);
    const body = el("div", { class: "msg-md" });
    const meta = el("div", { class: "msg-meta num" });
    const tools = el("div", { class: "msg-tools", hidden: true });
    const node = el("article", { class: "msg msg-assistant", "aria-label": `Reply from ${model}` },
      el("div", { class: "msg-avatar", "aria-hidden": "true" }, el("span", { class: "brand-mark is-small" })),
      el("div", { class: "msg-main" },
        el("div", { class: "msg-head" }, el("span", { class: "msg-model mono", text: model })),
        status, reasoning, body, meta, tools));
    message.node = node;

    // While the reply streams, its finished blocks are rendered once (up to `settledAt`) and only the rest (`tail`)
    // again on each paint; the whole reply is rendered once more when it is done.
    const settledEnd = settled();
    let settledAt = 0;
    let tail = [];
    let unformatted = false;
    let broken = false;

    function formatted(text) {
      const fragment = document.createDocumentFragment();
      try {
        fragment.append(markdown(text));
      } catch (error) {
        console.error("chat: could not format a reply", error);
        unformatted = true;
        fragment.replaceChildren(el("div", { class: "msg-text", text }));
      }
      return fragment;
    }

    function drawBody() {
      if (message.done) {
        unformatted = false;
        const content = message.content ? formatted(message.content) : null;
        fill(body, content, unformatted ? el("p", { class: "inline-note msg-plain", text: NOT_FORMATTED }) : null);
        if (message.error) renderError(message, body);
        return;
      }
      for (const node of tail) node.remove();
      const end = settledEnd(message.content);
      if (end > settledAt) {
        body.append(formatted(message.content.slice(settledAt, end)));
        settledAt = end;
      }
      const rest = formatted(message.content.slice(settledAt));
      tail = [...rest.childNodes];
      body.append(rest);
    }

    // Last resort when drawing failed some other way: the text as it is, and the error card.
    function drawPlain() {
      fill(body, el("div", { class: "msg-text", text: message.content }), el("p", { class: "inline-note msg-plain", text: NOT_FORMATTED }));
      if (message.done && message.error) safely("showing the error", () => renderError(message, body));
      if (message.done) safely("showing the reply's figures", () => renderMeta(message, meta, tools));
    }

    message.paint = (force = false) => {
      const now = performance.now();
      if (!force && now - message.lastPaint < message.interval) {
        if (!message.frame) message.frame = setTimeout(() => {
          message.frame = 0;
          message.paint(true);
        }, message.interval);
        return;
      }
      clearTimeout(message.frame);
      message.frame = 0;
      message.lastPaint = now;
      if (!broken) {
        try {
          draw(now);
        } catch (error) {
          console.error("chat: could not show a reply", error);
          broken = true;
        }
      }
      if (broken) safely("showing a reply as text", drawPlain);
      message.interval = Math.min(MAX_RENDER_MS, Math.max(RENDER_MS, (performance.now() - now) * 4));
    };

    function draw(now) {
      // Reasoning: collapsed; its summary says how much and for how long.
      reasoning.hidden = !message.reasoning;
      if (message.reasoning) {
        if (message.reasoning.length > reasoningShown) reasoningText.appendData(message.reasoning.slice(reasoningShown));
        reasoningShown = message.reasoning.length;
        const thinking = message.firstAnswer === null && !message.done;
        reasoning.classList.toggle("is-live", thinking);
        setText(reasoningWord, thinking ? "Thinking" : "Reasoning");
        const span = (message.firstAnswer ?? message.done ?? now) - message.firstToken;
        setText(reasoningCount, ` · ${plural(message.reasoning.length, "character")} · ${fmtDuration(span)}`);
      }
      drawBody();
      body.classList.toggle("is-streaming", !message.done && Boolean(message.content));
      // Waiting: say what the line is doing, and a captcha when the proxy reports one.
      if (message.waiting && !message.error) {
        const waited = (now - message.sent) / 1000;
        let text = message.firstByte === null ? (message.sending ? `Sending ${message.sending}` : "Sending") : "Waiting for Qwen";
        if (captcha?.blocked) text = "The proxy reported a web verification block. See the banner above.";
        else if (captcha?.pending) text = `Qwen wants a captcha solved; this reply continues once it is (${captcha.solver?.solving ? "the proxy is solving it" : "see the banner above"}).`;
        else if (message.quietSince && now - message.quietSince > QUIET_MS) text = `Qwen is quiet; the proxy keeps the line open (${fmtSpan(waited)})`;
        else if (waited >= 2) text = `${text} · ${fmtSpan(waited)}`;
        fill(status, el("span", { class: "typing", "aria-hidden": "true" }, el("i"), el("i"), el("i")), el("span", { text }));
        status.hidden = false;
      } else {
        status.hidden = true;
      }
      if (message.done) renderMeta(message, meta, tools);
    }
    return message;
  }

  /** Models to offer instead of one Qwen refuses: the same route, not limited, base ids first. */
  function alternatives(failed, qwenModel) {
    const limits = limitsNow();
    const out = new Set([baseOf(failed), baseOf(qwenModel)].filter(Boolean));
    const route = routeOf(failed);
    const project = failed.split("@")[1];
    return (models ?? [])
      .filter((id) => routeOf(id) === route && id.split("@")[1] === project && !out.has(baseOf(id)) && !limitFor(id, limits))
      .sort((a, b) => Number(/-(thinking|fast|nothink)(@|$)/.test(a)) - Number(/-(thinking|fast|nothink)(@|$)/.test(b)))
      .slice(0, 2);
  }

  function switchTo(id, failed) {
    picker.value = id;
    saveModel(id);
    syncRoute();
    syncAttachments();
    syncLimits();
    retryFrom(failed);
  }

  /** The card for a model Qwen refuses: which one, when it is back, and other models to send to. */
  function limitCard(message, retry, edit) {
    const { text, model, recoversAt, retryAfter } = message.error;
    const entry = { model: model || baseOf(message.model) || message.model, message: text,
      recovers_at: recoversAt ?? (retryAfter ? new Date(Date.now() - (performance.now() - message.done) + retryAfter * 1000).toISOString() : null) };
    const others = alternatives(message.model, model);
    retry.title = "Send it to the same model again";
    const pick = el("button", { class: "btn-link", type: "button", text: "Choose another model", onclick: () => picker.focus() });
    return el("div", { class: "msg-error is-limit", role: "alert" },
      el("div", { class: "msg-error-head" }, icon("alert", { size: 16 }), el("strong", { text: `${limitName(entry)} limit reached` }),
        el("span", { class: "badge badge-warn num", text: "429" }), el("span", { class: "mono muted small", text: MODEL_LIMIT })),
      el("div", { class: "msg-error-text", text }),
      el("div", { class: "msg-error-when" }, entry.recovers_at
        ? [`Back at ${clockText(entry.recovers_at)} (`, liveText((now) => {
          const until = untilText(entry.recovers_at, now);
          return until === "now" ? "now" : `in ${until}`;
        }), ")."]
        : "Qwen did not say when it resets.", " Other models still work."),
      el("div", { class: "msg-error-actions" },
        others.map((id, index) => el("button", { class: `btn btn-sm${index ? "" : " btn-primary"}`, type: "button", onclick: () => switchTo(id, message) },
          "Send to ", el("span", { class: "mono", text: id }))),
        pick, retry, edit));
  }

  function renderError(message, body) {
    const { status, code, text, retryAfter } = message.error;
    const title = ERROR_TITLES[code] ?? (status ? `The proxy answered ${status}` : "The request failed");
    const wait = el("span", { class: "num" });
    const retry = el("button", { class: "btn btn-sm", type: "button", onclick: () => retryFrom(message) }, icon("refresh", { size: 15 }), "Retry");
    // A refused request (a file the route cannot take, a bad id) is fixed in the message, not by sending it again.
    const edit = el("button", { class: "btn btn-sm", type: "button", title: "Put this message and its attachments back in the box; later turns are removed",
      onclick: () => editFrom(message) }, "Edit and send again");
    if (code === MODEL_LIMIT) {
      body.append(limitCard(message, retry, edit));
      return;
    }
    const key = status === 401 && !apiKey
      ? el("button", { class: "btn-link", type: "button", text: "Set an API key", onclick: () => showKey(true) }) : null;
    const card = el("div", { class: "msg-error", role: "alert" },
      el("div", { class: "msg-error-head" }, icon("alert", { size: 16 }), el("strong", { text: title }),
        status ? el("span", { class: "badge badge-bad num", text: String(status) }) : null,
        code ? el("span", { class: "mono muted small", text: code }) : null),
      el("div", { class: "msg-error-text", text }),
      el("div", { class: "msg-error-actions" }, retry, edit, key, retryAfter ? wait : null));
    body.append(card);
    if (retryAfter) countdown(message.done + retryAfter * 1000, retryAfter, wait, retry, code === "qwen_blocked");
  }

  // Counts down to the time the proxy named, then points at Retry. It stops when its card leaves the page (a repaint,
  // Retry, Edit) and when a new chat starts.
  function countdown(until, seconds, wait, retry, blocked) {
    let timer = 0;
    let counted = false;
    const tick = () => {
      countdowns.delete(timer);
      if (!wait.isConnected) return;
      const ms = until - performance.now();
      const left = Math.max(0, Math.ceil(ms / 1000));
      if (left) {
        setText(wait, `Retry-After ${seconds} s: ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left`);
        counted = true;
        timer = setTimeout(tick, ms - (left - 1) * 1000);
        countdowns.add(timer);
        return;
      }
      setText(wait, blocked ? `Retry-After ${seconds} s has passed. ${WEB_CHECK}` : `Retry-After ${seconds} s has passed: Qwen should take it now`);
      retry.classList.add("btn-primary");
      if (counted) setText(announcer, "The wait is over: the reply can be retried");
    };
    tick();
  }

  function renderMeta(message, meta, tools) {
    const parts = [];
    if (message.answeredBy && message.answeredBy !== message.model) parts.push(el("span", { title: "The model that answered" }, "answered by ", el("span", { class: "mono", text: message.answeredBy })));
    if (message.firstToken !== null) parts.push(el("span", { title: "From sending to the first reasoning or answer text" }, `first token ${fmtDuration(message.firstToken - message.sent)}`));
    parts.push(el("span", { title: "From sending to the end of the reply" }, `total ${fmtDuration(message.done - message.sent)}`));
    if (message.usage) {
      parts.push(el("span", { title: "Tokens as the proxy reported them" }, `${fmtInt(message.usage.prompt_tokens)} in · ${fmtInt(message.usage.completion_tokens)} out`));
      const from = message.firstToken ?? message.sent;
      const seconds = (message.done - from) / 1000;
      if (seconds > 0.2 && message.usage.completion_tokens) parts.push(el("span", { title: "Output tokens per second after the first token" }, `${fmtInt(Math.round(message.usage.completion_tokens / seconds))} tok/s`));
    } else if (!message.error) {
      parts.push(el("span", { class: "muted", text: "tokens not reported" }));
    }
    if (message.stopped) parts.unshift(el("span", { class: "badge badge-warn", text: "stopped" }));
    fill(meta, parts.map((part, index) => [index ? el("span", { class: "meta-sep", "aria-hidden": "true", text: "·" }) : null, part]));
    meta.hidden = false;
    tools.hidden = !message.content;
    if (!tools.childElementCount && message.content) tools.append(copyButton(() => message.content, "Copy the reply as Markdown"));
  }

  function showEmpty() {
    empty.hidden = messages.length > 0;
    log.hidden = messages.length === 0;
  }

  // ---- sending ----

  function history() {
    // What the model sees: the turns so far, without failed replies; a stopped reply counts as what was said. A user
    // turn's content is the very value first sent (attachments included): the proxy reuses its Qwen chat only while
    // the earlier messages come back unchanged.
    return messages
      .filter((m) => m.role === "user" || (m.content && !m.error))
      .map((m) => ({ role: m.role, content: m.content }));
  }

  function submit() {
    const text = input.value.trim();
    if (busy || (!text && !pending.length)) return;
    if (!picker.value) {
      setText(pickerNote, "Pick a model first.");
      picker.focus();
      return;
    }
    if (pending.some((att) => att.state === "reading" || att.state === "error")) {
      syncAttachments();
      attNote.classList.add("is-shaken");
      setTimeout(() => attNote.classList.remove("is-shaken"), 400);
      const broken = pending.find((att) => att.state === "error");
      if (broken) chips.get(broken.id).remove.focus();
      return;
    }
    const conflict = conflictKey();
    if (conflict && acknowledged !== conflict) {
      acknowledged = conflict;
      syncAttachments();
      return;
    }
    const sent = pending.slice();
    for (const att of sent) att.file = null;
    pending.length = 0;
    chips.clear();
    tray.replaceChildren();
    acknowledged = null;
    dropped = "";
    syncAttachments();
    input.value = "";
    grow();
    const content = sent.length ? [...(text ? [{ type: "text", text }] : []), ...sent.map(part)] : text;
    const message = { role: "user", text, content, attachments: sent };
    message.node = userNode(message);
    messages.push(message);
    log.append(message.node);
    showEmpty();
    follow = true;
    start();
  }

  function retryFrom(failed) {
    if (busy) return;
    const at = messages.indexOf(failed);
    if (at >= 0) {
      messages.splice(at, 1);
      failed.node.remove();
    }
    follow = true;
    start();
  }

  function editFrom(failed) {
    if (busy) return;
    const at = messages.indexOf(failed);
    const user = messages[at - 1];
    if (!user || user.role !== "user") return;
    for (const message of messages.splice(at - 1)) message.node.remove();
    clearPending();
    input.value = user.text;
    grow();
    for (const att of user.attachments) {
      pending.push(att);
      const view = chip(att, removeAttachment);
      chips.set(att.id, view);
      tray.append(view.node);
    }
    syncAttachments();
    showEmpty();
    setText(announcer, "The message is back in the box");
    input.focus();
  }

  // Nothing waits on a turn: what still escapes run() is logged here, not left as an unhandled rejection.
  function start() {
    run().catch((error) => console.error("chat: a turn failed", error));
  }

  async function run() {
    const model = picker.value;
    const reply = assistantMessage(model);
    // The tab is busy from here; the finally block below is the one way back, whatever throws in between.
    setBusy(true);
    controller = new AbortController();
    let files = 0;
    let shown = false;
    const ticker = setInterval(() => {
      if (reply.waiting) reply.paint(true);
    }, 1000);
    try {
      const request = history();
      const body = JSON.stringify({ model, messages: request, stream: true });
      files = request.reduce((n, m) => n + (Array.isArray(m.content) ? m.content.filter((p) => p.type !== "text").length : 0), 0);
      // Every turn carries the whole history, so earlier attachments go out again: say how much is on its way.
      if (files) reply.sending = `${plural(files, "attachment")}, ${fmtBytes(body.length)} in all`;
      messages.push(reply);
      log.append(reply.node);
      shown = true;
      reply.paint(true);
      keepDown();
      const response = await fetch("/v1/chat/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...auth() },
        body,
        signal: controller.signal, cache: "no-store", credentials: "same-origin", referrerPolicy: "no-referrer",
      });
      reply.firstByte = performance.now();
      reply.answeredBy = response.headers.get("X-Qwen-Model");
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        const retryAfter = Number(response.headers.get("Retry-After"));
        reply.error = {
          status: response.status, code: data?.error?.code ?? null,
          text: data?.error?.message ?? (typeof data?.detail === "string" ? data.detail : `HTTP ${response.status}`),
          retryAfter: Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null,
          model: typeof data?.error?.model === "string" ? data.error.model : null,
          recoversAt: typeof data?.error?.recovers_at === "string" ? data.error.recovers_at : null,
        };
        // The proxy now knows the chat limit is used up: the usage strip should say so too.
        if (response.status === 429) safely("refreshing the usage", () => onLimit?.());
      } else if ((response.headers.get("Content-Type") ?? "").includes("text/event-stream")) {
        await readStream(response, reply);
      } else {
        // A server that ignored stream: true answers with one JSON object.
        const data = await response.json();
        const msg = data?.choices?.[0]?.message ?? {};
        reply.reasoning = typeof msg.reasoning_content === "string" ? msg.reasoning_content : "";
        reply.content = typeof msg.content === "string" ? msg.content : "";
        reply.usage = data?.usage ?? null;
        reply.answeredBy = data?.qwen_model ?? reply.answeredBy;
        reply.firstToken = performance.now();
      }
    } catch (error) {
      if (error?.name === "AbortError") reply.stopped = true;
      else reply.error = { status: 0, code: null, text: error?.message === "Failed to fetch" ? "qwen-proxy is not responding." : String(error?.message ?? error), retryAfter: null };
    } finally {
      clearInterval(ticker);
      controller = null;
      reply.waiting = false;
      reply.done = performance.now();
      if (reply.stopped && !reply.content && !reply.reasoning) {
        reply.error = { status: 0, code: null, text: reply.firstByte === null && files ? "Stopped while sending." : "Stopped before Qwen answered.", retryAfter: null };
      }
      if (reply.error?.code === "qwen_blocked") {
        reply.error.text = `The proxy paused web sends locally after a verification block. ${WEB_VERIFY} Wait for the cooldown before retrying.`;
      }
      if (!shown) {
        // It failed before it was shown: show it now, so the failure is seen.
        messages.push(reply);
        log.append(reply.node);
      }
      setBusy(false);
      reply.paint(true);
      safely("scrolling", keepDown);
      setText(announcer, reply.error ? `The reply failed: ${reply.error.text}` : reply.stopped ? "Reply stopped." : "Reply finished.");
      if (document.activeElement === document.body || document.activeElement === stopButton) input.focus();
    }
  }

  /** Reads the SSE body: `data:` events (chunks, the usage chunk, an error frame), `:` comments (keep-alives). */
  async function readStream(response, reply) {
    const reader = response.body.getReader();
    try {
      await readEvents(reader, reply);
    } finally {
      // Ends the response whichever way the reading stopped ([DONE], an error, Stop), so the connection is let go.
      reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async function readEvents(reader, reply) {
    const decoder = new TextDecoder();
    let buffer = "";
    reply.quietSince = performance.now();
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.search(/\r?\n\r?\n/)) >= 0) {
        const event = buffer.slice(0, cut);
        buffer = buffer.slice(cut).replace(/^\r?\n\r?\n/, "");
        const data = event.split(/\r?\n/).filter((line) => line.startsWith("data:")).map((line) => line.slice(5).replace(/^ /, "")).join("\n");
        if (!data) continue; // a keep-alive comment: the line is open, Qwen is quiet
        if (data === "[DONE]") return;
        let chunk;
        try {
          chunk = JSON.parse(data);
        } catch {
          continue;
        }
        if (!chunk || typeof chunk !== "object") continue;
        if (chunk.error) {
          const err = typeof chunk.error === "object" ? chunk.error : { message: String(chunk.error) };
          reply.error = { status: null, code: err.code ?? null, text: err.message ?? "the stream ended with an error",
            retryAfter: err.code === "qwen_blocked" && Number.isFinite(err.retry_after) && err.retry_after > 0 ? err.retry_after : null,
            model: typeof err.model === "string" ? err.model : null, recoversAt: typeof err.recovers_at === "string" ? err.recovers_at : null };
          continue;
        }
        if (chunk.usage) reply.usage = chunk.usage;
        if (chunk.qwen_model) reply.answeredBy = chunk.qwen_model;
        const delta = chunk.choices?.[0]?.delta ?? {};
        const now = performance.now();
        if (typeof delta.reasoning_content === "string" && delta.reasoning_content) {
          reply.reasoning += delta.reasoning_content;
          reply.firstToken ??= now;
        }
        if (typeof delta.content === "string" && delta.content) {
          reply.content += delta.content;
          reply.firstToken ??= now;
          reply.firstAnswer ??= now;
        }
        if (Array.isArray(delta.tool_calls)) {
          // The chat sends no tools, so this is rare; show the call rather than drop it.
          for (const call of delta.tool_calls) reply.content += `\n\n\`tool call: ${call?.function?.name ?? "?"}\``;
        }
        if (reply.firstToken !== null) reply.waiting = false;
        reply.quietSince = now;
        reply.paint();
        keepDown();
      }
    }
  }

  function stop() {
    controller?.abort();
  }

  function reset() {
    stop();
    for (const timer of countdowns) clearTimeout(timer);
    countdowns.clear();
    messages.length = 0;
    log.replaceChildren();
    showEmpty();
    setText(announcer, "New chat");
    input.focus();
  }

  showEmpty();
  syncKey();
  let loaded = false;
  return {
    show() {
      if (!loaded || modelError) {
        loaded = true;
        loadModels();
      }
    },
    hide() {},
    reset,
    attach: () => fileInput.click(),
    busy: () => busy,
    /** Whether a reload of the page would lose something. */
    kept: () => messages.length > 0 || pending.length > 0 || input.value !== "" || keyInput.value !== "",
  };
}
