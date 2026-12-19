// chat.js driven the way a person drives it (the composer, Send, Stop, the file picker) against a fake
// /v1/chat/completions, under the DOM stand-in: what each turn sends, the attachment limits, and that no reply,
// error or renderer failure leaves the tab busy.
import { test, beforeEach, afterEach, mock } from "node:test";
import assert from "node:assert/strict";
import { Event, FakeFile, failOn, clearFailures, elements } from "./dom_stub.mjs";
import { load } from "./assets.mjs";

const { createChat } = await load("chat.js");

const MODELS = { data: [{ id: "qwen3-max" }, { id: "qwen3-coder-plus" }] };
let replies;
let calls;
let panel;
let chat;
let limits;
let reportCaptcha;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** An SSE body the test feeds: send(text) one frame at a time, end(), fail(error); Stop errors it as fetch does. */
function stream(signal) {
  let controller;
  const body = new ReadableStream({
    start(c) {
      controller = c;
    },
    cancel() {
      body.cancelled = true;
    },
  });
  const encoder = new TextEncoder();
  signal?.addEventListener("abort", () => {
    try {
      controller.error(new DOMException("The user aborted a request.", "AbortError"));
    } catch {
      // already closed
    }
  });
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream", "X-Qwen-Model": "qwen3-max" } }),
    body,
    send: (data) => controller.enqueue(encoder.encode(`data: ${typeof data === "string" ? data : JSON.stringify(data)}\n\n`)),
    raw: (text) => controller.enqueue(encoder.encode(text)),
    end: () => controller.close(),
    fail: (error) => controller.error(error),
  };
}

const delta = (content) => ({ choices: [{ delta: { content } }] });

/** A reply that streams `text` as one delta, then [DONE]. */
function answer(text) {
  return (opts) => {
    const s = stream(opts.signal);
    s.send(delta(text));
    s.send({ choices: [], usage: { prompt_tokens: 3, completion_tokens: 4 } });
    s.send("[DONE]");
    s.end();
    return s.response;
  };
}

function json(status, body, headers = {}) {
  return () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

beforeEach(async () => {
  replies = [];
  calls = [];
  limits = 0;
  clearFailures();
  globalThis.fetch = async (url, opts = {}) => {
    calls.push({ url: String(url), opts });
    if (String(url) === "/v1/models") return new Response(JSON.stringify(MODELS), { status: 200, headers: { "Content-Type": "application/json" } });
    const next = replies.shift();
    if (!next) throw new Error(`unexpected request ${url}`);
    return next(opts);
  };
  panel = document.createElement("section");
  document.body.append(panel);
  chat = createChat(panel, { onLimit: () => limits++, onCaptcha: (listener) => { reportCaptcha = listener; } });
  chat.show();
  await until(() => !panel.querySelector("#chat-model").disabled);
});

afterEach(() => {
  clearFailures();
  panel.remove();
});

async function until(check, ms = 3000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) return false;
    await sleep(5);
  }
  return true;
}

const sendButton = () => panel.querySelectorAll(".send-btn").find((b) => !b.classList.contains("is-stop"));
const stopButton = () => panel.querySelector(".send-btn.is-stop");
const posted = () => calls.filter((c) => c.url === "/v1/chat/completions").map((c) => JSON.parse(c.opts.body));
const lastReply = () => panel.querySelectorAll(".msg-assistant").at(-1);

function send(text) {
  panel.querySelector("#chat-input").value = text;
  sendButton().click();
}

/** Waits for the turn to end, then checks the tab is back to usable: Send shown, Stop hidden, the picker enabled. */
async function settles() {
  assert.ok(await until(() => !chat.busy()), "the turn ends");
  assert.equal(sendButton().hidden, false, "Send is shown");
  assert.equal(stopButton().hidden, true, "Stop is hidden");
  assert.equal(panel.querySelector("#chat-model").disabled, false, "the model picker works");
}

/** A normal turn after whatever came before: proof the tab is still usable. */
async function normalTurn() {
  const before = posted().length;
  replies.push(answer("All **fine**."));
  send("still there?");
  await settles();
  assert.equal(posted().length, before + 1, "the next message was sent");
  assert.equal(lastReply().querySelector(".msg-md strong")?.textContent, "fine");
}

// ---- finding 2: a reply the renderer chokes on wedged the tab ----

test("a reply with bare URLs is linked and the tab stays usable", async () => {
  replies.push(answer("Here:\n\nSee https://example.com/docs and <https://example.org> or [https://x.example](https://x.example)."));
  send("links please");
  await settles();
  assert.deepEqual(lastReply().querySelectorAll(".msg-md a").map((a) => a.getAttribute("href")),
    ["https://example.com/docs", "https://example.org", "https://x.example"]);
  await normalTurn();
});

test("when the renderer throws, the reply shows as plain text with a note and the tab stays usable", async () => {
  failOn("a");
  const text = "Read [the docs](https://example.com) now.";
  replies.push(answer(text));
  send("hi");
  await settles();
  const reply = lastReply();
  assert.equal(reply.querySelector(".msg-md .msg-text")?.textContent, text);
  assert.match(reply.querySelector(".msg-plain")?.textContent ?? "", /Could not format this reply/);
  assert.equal(reply.querySelector(".msg-error"), null, "not shown as a failed reply");
  clearFailures();
  await normalTurn();
  assert.equal(posted().at(-1).messages[1].content, text, "the reply still counts as said");
});

// ---- finding 3: hostile fence tags ----

for (const lang of ["constructor", "__proto__"]) {
  test(`a fence tagged ${lang} renders as code and the tab stays usable`, async () => {
    replies.push(answer(`Here:\n\n\`\`\`${lang}\nx\n\`\`\``));
    send("code");
    await settles();
    assert.equal(lastReply().querySelector(".msg-md pre code")?.textContent, "x");
    await normalTurn();
  });
}

// ---- errors and Stop ----

test("a 429 with Retry-After shows the limit, refreshes the usage and the next turn works", async () => {
  replies.push(json(429, { error: { message: "Qwen's chat limit is used up until 10:00", code: "quota_exhausted" } }, { "Retry-After": "2" }));
  send("one more");
  await settles();
  const card = lastReply().querySelector(".msg-error");
  assert.equal(card.querySelector("strong").textContent, "Qwen's chat limit is used up");
  assert.match(card.textContent, /Retry-After 2 s/);
  assert.equal(limits, 1);
  await normalTurn();
  assert.deepEqual(posted().at(-1).messages.map((m) => m.role), ["user", "user"], "the failed reply is not sent back");
});

/**
 * Fake setTimeout/setInterval and performance.now, moved together by tick(ms). `live` holds the timeouts set and
 * neither fired nor cleared. Wait with idle(), which does not go through the faked timers.
 */
function fakeClock(t) {
  const real = { setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout };
  let now = 1_000_000;
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const set = globalThis.setTimeout;
  const clear = globalThis.clearTimeout;
  const live = new Set();
  globalThis.setTimeout = (fn, ms, ...args) => {
    const id = set(() => {
      live.delete(id);
      fn(...args);
    }, ms);
    live.add(id);
    return id;
  };
  globalThis.clearTimeout = (id) => {
    live.delete(id);
    clear(id);
  };
  performance.now = () => now;
  t.after(() => {
    mock.timers.reset();
    Object.assign(globalThis, real);
    delete performance.now;
  });
  return {
    live,
    tick(ms) {
      now += ms;
      mock.timers.tick(ms);
    },
  };
}

async function idle(check) {
  for (let n = 0; n < 2000 && !check(); n++) await new Promise((resolve) => setImmediate(resolve));
  return check();
}

const countdownText = (reply) => reply.querySelector(".msg-error-actions .num").textContent;
const retryButton = (reply) => reply.querySelector(".msg-error-actions button");

async function limited(clock, seconds) {
  replies.push(json(429, { error: { message: "Qwen is rate limiting", code: "rate_limit_exceeded" } }, { "Retry-After": String(seconds) }));
  send("one more");
  assert.ok(await idle(() => !chat.busy() && lastReply()?.querySelector(".msg-error")), "the turn ends with an error card");
  return lastReply();
}

test("the Retry-After countdown ticks each second to zero, then points at Retry", async (t) => {
  const clock = fakeClock(t);
  const reply = await limited(clock, 3);
  const seen = [countdownText(reply)];
  for (let n = 0; n < 3; n++) {
    clock.tick(1000);
    seen.push(countdownText(reply));
  }
  assert.deepEqual(seen, ["Retry-After 3 s: 0:03 left", "Retry-After 3 s: 0:02 left", "Retry-After 3 s: 0:01 left",
    "Retry-After 3 s has passed: Qwen should take it now"]);
  assert.ok(retryButton(reply).classList.contains("btn-primary"), "Retry is the button to press now");
  assert.equal(clock.live.size, 0, "no timer is left once it reached zero");
});

test("a web verification block does not predict the outcome of an in-flight reply", async () => {
  reportCaptcha({ blocked: { remaining: 15 } });
  replies.push(answer("A reply."));
  send("hello");
  const status = lastReply().querySelector(".msg-status");
  assert.match(status.textContent, /web verification/i);
  assert.doesNotMatch(status.textContent, /will answer with an error/);
  await settles();
  assert.match(lastReply().textContent, /A reply/);
  assert.equal(status.hidden, true);
});

test("a web verification 503 counts down without promising recovery or resending", async (t) => {
  const clock = fakeClock(t);
  replies.push(json(503, { error: { code: "qwen_blocked", message: "Qwen is blocking requests from this browser for now" } }, { "Retry-After": "2" }));
  send("hello");
  assert.ok(await idle(() => !chat.busy() && lastReply()?.querySelector(".msg-error")));
  const reply = lastReply();
  const card = reply.querySelector(".msg-error");
  assert.match(card.querySelector("strong").textContent, /web.*cooldown/i);
  assert.match(card.textContent, /503/);
  assert.match(card.textContent, /proxy's Qwen tab/);
  assert.doesNotMatch(card.textContent, /blocking requests|reload/i);
  assert.match(panel.querySelector(".visually-hidden[role=status]").textContent, /paused web sends locally/);
  assert.match(countdownText(reply), /0:02 left/);
  clock.tick(2000);
  assert.match(countdownText(reply), /next web request can check/i);
  assert.doesNotMatch(card.textContent, /should take|unblocked/i);
  assert.equal(clock.live.size, 0);
  assert.equal(posted().length, 1);
  assert.equal(limits, 0);
});

test("a streamed web block counts down from error.retry_after without resending", async (t) => {
  const clock = fakeClock(t);
  const s = stream();
  replies.push(() => s.response);
  send("hello");
  s.send({ error: { code: "qwen_blocked", retry_after: 62 } });
  s.send("[DONE]");
  s.end();
  assert.ok(await idle(() => !chat.busy() && lastReply()?.querySelector(".msg-error")));
  const reply = lastReply();
  assert.match(reply.textContent, /Retry-After 62 s: 1:02 left/);
  clock.tick(1000);
  assert.match(countdownText(reply), /1:01 left/);
  clock.tick(61000);
  assert.match(countdownText(reply), /next web request can check/i);
  assert.doesNotMatch(reply.textContent, /should take|unblocked/i);
  assert.equal(clock.live.size, 0);
  assert.equal(posted().length, 1);
  assert.equal(limits, 0);
});

test("a long Retry-After shows minutes and seconds", async (t) => {
  const clock = fakeClock(t);
  const reply = await limited(clock, 95);
  assert.equal(countdownText(reply), "Retry-After 95 s: 1:35 left");
  clock.tick(2000);
  assert.equal(countdownText(reply), "Retry-After 95 s: 1:33 left");
  assert.ok(!retryButton(reply).classList.contains("btn-primary"));
});

test("New chat stops the countdown", async (t) => {
  const clock = fakeClock(t);
  const reply = await limited(clock, 30);
  clock.tick(1000);
  assert.equal(countdownText(reply), "Retry-After 30 s: 0:29 left");
  assert.equal(clock.live.size, 1);
  panel.querySelectorAll("button").find((b) => b.getAttribute("aria-label") === "New chat").click();
  assert.equal(clock.live.size, 0, "its timer was cleared");
  clock.tick(5000);
  assert.equal(countdownText(reply), "Retry-After 30 s: 0:29 left");
});

test("the countdown stops when its card leaves the page", async (t) => {
  const clock = fakeClock(t);
  const reply = await limited(clock, 30);
  replies.push(answer("Back."));
  retryButton(reply).click();
  assert.ok(await idle(() => !chat.busy() && !reply.isConnected), "Retry replaced the failed reply");
  clock.tick(1000);
  assert.equal(countdownText(reply), "Retry-After 30 s: 0:30 left", "a card off the page is not updated");
  assert.equal(clock.live.size, 0, "and its timer is not set again");
});

test("an error code that names an inherited property gets the generic title", async () => {
  replies.push(json(500, { error: { message: "boom", code: "constructor" } }));
  send("x");
  await settles();
  assert.equal(lastReply().querySelector(".msg-error strong").textContent, "The proxy answered 500");
});

// ---- the API key ----

test("the API key is sent as a Bearer token, outlives New chat and is never stored or shown", async () => {
  const stored = [];
  const setItem = localStorage.setItem;
  localStorage.setItem = (key, value) => {
    stored.push(`${key}=${value}`);
    setItem(key, value);
  };
  try {
    panel.querySelector(".key-btn").click();
    const field = panel.querySelector("#chat-key");
    assert.equal(field.getAttribute("type"), "password");
    field.value = "  sk-SECRET-123  ";
    field.dispatchEvent(new Event("input"));
    replies.push(answer("One."));
    send("first");
    await settles();
    panel.querySelectorAll("button").find((b) => b.getAttribute("aria-label") === "New chat").click();
    assert.equal(panel.querySelector(".key-btn").getAttribute("aria-label"), "API key, set");
    replies.push(answer("Two."));
    send("second");
    await settles();
    const turns = calls.filter((c) => c.url === "/v1/chat/completions");
    assert.deepEqual(turns.map((c) => c.opts.headers.Authorization), ["Bearer sk-SECRET-123", "Bearer sk-SECRET-123"]);
    assert.deepEqual(posted()[1].messages, [{ role: "user", content: "second" }], "New chat started over");
    // Model picks and the like may be stored; the key never is, and the page shows it nowhere but the password field.
    assert.ok(!stored.some((entry) => entry.includes("SECRET")), stored.join(", "));
    assert.ok(!panel.textContent.includes("SECRET"));
    for (const node of elements(panel)) {
      for (const [name, value] of node.attributes) assert.ok(!value.includes("SECRET"), `${node.localName}[${name}]`);
    }
  } finally {
    localStorage.setItem = setItem;
  }
});

// ---- the render guards and the order of the turn's last steps ----

test("a reply markdown.js cannot format still finishes: the waiting line goes, the figures show", async () => {
  failOn("a");
  replies.push((opts) => {
    const s = stream(opts.signal);
    s.send({ choices: [{ delta: { reasoning_content: "Let me think." } }] });
    s.send(delta("See [the docs](https://example.com)."));
    s.send({ choices: [], usage: { prompt_tokens: 3, completion_tokens: 4 } });
    s.send("[DONE]");
    s.end();
    return s.response;
  });
  send("x");
  await settles();
  const reply = lastReply();
  assert.equal(reply.querySelector(".msg-status").hidden, true, "the waiting line is gone");
  assert.equal(reply.querySelector(".reasoning-word").textContent, "Reasoning");
  assert.match(reply.querySelector(".msg-meta").textContent, /3 in · 4 out/);
  assert.match(reply.querySelector(".msg-plain")?.textContent ?? "", /Could not format this reply/);
  clearFailures();
  await normalTurn();
});

test("when drawing the waiting line throws, the message is still sent and the reply shown as text", async () => {
  failOn("i");
  replies.push(answer("Plain **reply**"));
  send("x");
  await settles();
  assert.equal(posted().length, 1, "the message went out");
  const reply = lastReply();
  assert.equal(reply.querySelector(".msg-error"), null);
  assert.equal(reply.querySelector(".msg-md .msg-text")?.textContent, "Plain **reply**");
  clearFailures();
  await normalTurn();
});

test("a last paint that throws past its own guard still leaves the tab usable", async () => {
  // The guard's own logging fails too, so the throw leaves paint(): the tab must have been set idle before it.
  const log = console.error;
  console.error = (what, ...rest) => {
    if (String(what).includes("could not show a reply")) throw new Error("the log broke");
    log(what, ...rest);
  };
  failOn("strong");
  replies.push(json(500, { error: { message: "boom" } }));
  try {
    send("x");
    await settles();
  } finally {
    console.error = log;
    clearFailures();
  }
  await normalTurn();
});

test("Stop mid-stream keeps what came, releases the stream, and the next turn sends it", async () => {
  let open;
  replies.push((opts) => {
    open = stream(opts.signal);
    open.send(delta("Partial answer"));
    return open.response;
  });
  send("long one");
  assert.ok(await until(() => lastReply()?.querySelector(".msg-md")?.textContent.includes("Partial")));
  assert.equal(stopButton().hidden, false);
  stopButton().click();
  await settles();
  assert.ok(lastReply().querySelector(".badge-warn")?.textContent === "stopped");
  assert.equal(open.body.locked, false, "the reader let the stream go");
  await normalTurn();
  assert.equal(posted().at(-1).messages[1].content, "Partial answer");
});

test("an error frame mid-stream ends as an error card and the tab stays usable", async () => {
  replies.push((opts) => {
    const s = stream(opts.signal);
    s.send(delta("Starting"));
    s.send({ error: { message: "Qwen's stream broke", code: "upstream_error" } });
    s.end();
    return s.response;
  });
  send("x");
  await settles();
  assert.equal(lastReply().querySelector(".msg-error strong").textContent, "Qwen's reply broke off");
  assert.equal(panel.querySelectorAll(".msg-error").length, 1, "one card, not one per paint");
  await normalTurn();
});

test("a network failure mid-stream ends as an error and releases the reader", async () => {
  let open;
  replies.push((opts) => {
    open = stream(opts.signal);
    open.send(delta("Half"));
    setTimeout(() => open.fail(new TypeError("network error")), 30);
    return open.response;
  });
  send("x");
  await settles();
  assert.match(lastReply().querySelector(".msg-error-text").textContent, /network error/);
  assert.equal(open.body.locked, false, "the reader was released");
  await normalTurn();
});

test("frames that are not chunk objects are skipped", async () => {
  replies.push((opts) => {
    const s = stream(opts.signal);
    for (const frame of ["null", "3", "\"text\"", "[1]", JSON.stringify({ choices: [{ delta: { content: { not: "text" } } }] }),
      JSON.stringify({ choices: [{ delta: { tool_calls: [null, { function: { name: "f" } }] } }] })]) s.send(frame);
    s.send(delta("ok"));
    s.send("[DONE]");
    s.end();
    return s.response;
  });
  send("x");
  await settles();
  assert.equal(lastReply().querySelector(".msg-error"), null);
  assert.match(lastReply().querySelector(".msg-md").textContent, /tool call: \?.*tool call: f.*ok/s);
});

// ---- streaming renders the finished part once ----

test("while a reply streams, finished paragraphs are not rebuilt", async () => {
  let open;
  replies.push((opts) => {
    open = stream(opts.signal);
    return open.response;
  });
  send("stream");
  assert.ok(await until(() => Boolean(open)));
  open.send(delta("First paragraph.\n\nSecond"));
  assert.ok(await until(() => lastReply().querySelectorAll(".msg-md p").length === 2));
  const first = lastReply().querySelector(".msg-md p");
  for (const part of [" part", " and more.\n\n", "Third", "."]) {
    open.send(delta(part));
    await sleep(120);
  }
  assert.ok(first.isConnected, "the first paragraph is the same node");
  assert.deepEqual(lastReply().querySelectorAll(".msg-md p").map((p) => p.textContent), ["First paragraph.", "Second part and more.", "Third."]);
  open.send("[DONE]");
  open.end();
  await settles();
  assert.deepEqual(lastReply().querySelectorAll(".msg-md p").map((p) => p.textContent), ["First paragraph.", "Second part and more.", "Third."]);
});

// ---- what is sent ----

test("each turn sends the whole conversation, the user's content as first sent", async () => {
  replies.push(answer("One."));
  send("first");
  await settles();
  replies.push(answer("Two."));
  send("second");
  await settles();
  const [, second] = posted();
  assert.equal(second.model, "qwen3-max");
  assert.equal(second.stream, true);
  assert.deepEqual(second.messages, [{ role: "user", content: "first" }, { role: "assistant", content: "One." }, { role: "user", content: "second" }]);
});

function attach(...files) {
  const picker = panel.querySelector("input[type=file]");
  picker.files = files;
  picker.dispatchEvent(new Event("change"));
}

test("files go as file parts after the text, and a sixth file is not added", async () => {
  attach(...Array.from({ length: 6 }, (_, i) => new FakeFile(`n${i}.md`, `# note ${i}`)));
  assert.ok(await until(() => panel.querySelectorAll(".att-chip").length === 5 && !panel.querySelector(".att-chip.is-reading")));
  assert.match(panel.querySelector(".att-note").textContent, /Only 5 files besides images fit in one message: 1 file was not added/);
  replies.push(answer("Read them."));
  send("summarise");
  await settles();
  const [content] = posted()[0].messages.map((m) => m.content);
  assert.deepEqual(content[0], { type: "text", text: "summarise" });
  assert.equal(content.length, 6);
  assert.deepEqual(content[1], { type: "file", file: { filename: "n0.md", file_data: `data:text/markdown;base64,${Buffer.from("# note 0").toString("base64")}` } });
});

test("images go as image_url parts, at most 5 a message besides the 5 files", async () => {
  const png = (i) => new FakeFile(`shot${i}.png`, `png ${i}`, "image/png");
  attach(...Array.from({ length: 7 }, (_, i) => png(i)), ...Array.from({ length: 5 }, (_, i) => new FakeFile(`f${i}.txt`, `t${i}`, "text/plain")));
  assert.ok(await until(() => panel.querySelectorAll(".att-chip").length === 10 && !panel.querySelector(".att-chip.is-reading")));
  assert.equal(panel.querySelector(".att-note").textContent, "Only 5 images fit in one message: 2 images were not added.");
  assert.deepEqual(panel.querySelectorAll(".att-name").slice(0, 5).map((n) => n.textContent), [0, 1, 2, 3, 4].map((i) => `shot${i}.png`));
  replies.push(answer("Seen."));
  send("look");
  await settles();
  const content = posted()[0].messages[0].content;
  assert.equal(content.filter((p) => p.type === "image_url").length, 5);
  assert.equal(content.filter((p) => p.type === "file").length, 5);
  assert.deepEqual(content[1], { type: "image_url", image_url: { url: `data:image/png;base64,${Buffer.from("png 0").toString("base64")}` } });
  attach(png(7));
  assert.ok(await until(() => panel.querySelectorAll(".att-chip").length === 1), "the cap is per message");
});

test("a file named after an inherited property is still attached", async () => {
  attach(new FakeFile("notes.constructor", "plain words"), new FakeFile("x.__proto__", "more"));
  assert.ok(await until(() => panel.querySelectorAll(".att-chip").length === 2 && !panel.querySelector(".att-chip.is-reading")));
  assert.equal(panel.querySelectorAll(".att-chip.is-error").length, 0);
  replies.push(answer("ok"));
  send("");
  await settles();
  assert.deepEqual(posted()[0].messages[0].content.map((p) => p.file.file_data.split(";")[0]), ["data:application/octet-stream", "data:application/octet-stream"]);
});

test("an oversize or empty file blocks Send until it is removed", async () => {
  attach(new FakeFile("big.pdf", "x", "application/pdf", 21 * 1024 * 1024), new FakeFile("empty.txt", "", "text/plain"));
  assert.ok(await until(() => panel.querySelectorAll(".att-chip.is-error").length === 2));
  assert.match(panel.querySelector(".att-note").textContent, /cannot be sent/);
  assert.equal(sendButton().getAttribute("aria-disabled"), "true");
  send("try");
  await sleep(50);
  assert.equal(posted().length, 0, "nothing was sent");
  for (const button of panel.querySelectorAll(".att-remove")) button.click();
  assert.equal(sendButton().getAttribute("aria-disabled"), "false");
  replies.push(answer("ok"));
  send("try");
  await settles();
  assert.equal(posted().length, 1);
});

test("a failure before anything is shown still ends the turn", async () => {
  replies.push(() => {
    throw new TypeError("Failed to fetch");
  });
  send("x");
  await settles();
  assert.match(lastReply().querySelector(".msg-error-text").textContent, /qwen-proxy is not responding/);
  await normalTurn();
});

test("the chat's own elements stay inert to a hostile reply", async () => {
  replies.push(answer("<img src=x onerror=alert(1)> [x](javascript:alert(1)) <script>x</script>"));
  send("x");
  await settles();
  for (const node of elements(lastReply())) {
    assert.ok(!["img", "script"].includes(node.localName));
    for (const [name] of node.attributes) assert.ok(!/^on/i.test(name), name);
  }
});
