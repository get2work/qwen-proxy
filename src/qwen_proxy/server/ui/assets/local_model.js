// The local model on the Settings tab: off, a server of his own, or one that qwen-proxy installs and runs. One form and one save;
// while it starts the page asks every two seconds how far it is, and not at all afterwards.

import { get, post } from "./api.js";
import { el, fill, fmtBytes, fmtTime, poller, setBadge, setText } from "./dom.js";
import { postAsking } from "./asking.js";
import { field } from "./dialog.js";
import { icon } from "./icons.js";
import { button, choiceList, outcome, runner } from "./setup_parts.js";

const LOOK_MS = 2000;
// One question may take as long as the time limit of the local model, which is 30 s at most.
const TEST_MS = 45000;
const STATES = { __proto__: null, off: ["Off", "outline"], starting: ["Starting", "accent"], ready: ["Ready", "ok"], busy: ["Busy", "accent"], unavailable: ["Not working", "bad"] };
const STEPS = [["environment", "A Python environment of its own"], ["packages", "Packages from PyPI"], ["model", "The model from Hugging Face"]];
const MODELS = [["auto", "Automatic: Qwen3.5 4B, the faster one"], ["4b", "Qwen3.5 4B"], ["9b", "Qwen3.5 9B, which needs more memory"]];
const REVIEWS = {
  __proto__: null,
  off: ["No", "No reply text goes to the local model for review."],
  suspicious: ["Only replies that look wrong", "The local model gets an excerpt of each suspicious reply. It can contain private text. Review delays that reply."],
  all: ["All web replies", "The local model gets an excerpt of every reply from the web chat, which can hold private text. Each reply is held back until review finishes, then delivered in one piece."],
};
// The fields of the form for each choice; only these are sent.
const FIELDS = { __proto__: null, off: [], external: ["url", "model_id", "review"], managed: ["model", "auto_update", "review"] };

const options = (list) => list.map(([value, text]) => el("option", { value, text }));

export function createLocalModel({ changed, managed: allowManaged }) {
  let data = null;
  let reads = 0;
  let reading = false;
  let absent = false;
  let shown = false;
  let choice = null; // chosen here, not saved
  const drafts = new Map(); // field -> what was typed or chosen here

  const state = el("span", { class: "badge" });
  const says = el("span", { tabindex: "-1", role: "status" });
  const model = el("span", { class: "mono muted small" });
  const steps = el("ol", { class: "signin-steps setup-progress", "aria-label": "How far it is" });
  const far = el("p", { class: "muted small num" });
  const told = outcome();
  const above = (then) => () => {
    if (busy()) return;
    actions.after(told.node);
    then();
  };
  const again = button("Try again", above(() => save({ mode: data.settings.mode }, "Starting", data.settings.mode === "external" ? tryIt : null)), "btn btn-primary");
  const test = button("Test", above(() => run("Asking the local model", tryIt)));
  const stop = button("Stop", above(() => save({ mode: "off" }, "Stopping")));
  const actions = el("div", { class: "setup-actions" }, again, test, stop);

  const modes = choiceList("mlx-mode", "Local model", (value) => {
    choice = value;
    drawForm();
  });
  const notHere = el("p", { class: "setup-note" });
  const inputs = {
    url: el("input", { class: "input mono", id: "mlx-url", type: "text", inputmode: "url", autocomplete: "off", spellcheck: "false", placeholder: "http://127.0.0.1:8080/v1" }),
    model_id: el("input", { class: "input mono", id: "mlx-model-id", type: "text", autocomplete: "off", spellcheck: "false", placeholder: "local-model" }),
    model: el("select", { class: "select", id: "mlx-model" }, options(MODELS)),
    auto_update: el("input", { type: "checkbox", id: "mlx-auto-update" }),
    review: el("select", { class: "select", id: "mlx-review" }, options(Object.entries(REVIEWS).map(([value, [text]]) => [value, text]))),
  };
  const lines = {
    url: field("Address of your server", inputs.url, "Leave blank to use the local port set below (8080 by default)."),
    model_id: field("Model ID", inputs.model_id, "The name your server has for the model."),
    model: field("Model", inputs.model),
    review: field("Review Qwen’s replies?", inputs.review),
  };
  const updateError = el("div", { class: "inline-error" });
  lines.auto_update = {
    node: el("div", { class: "field" }, el("label", { class: "check", for: "mlx-auto-update" }, inputs.auto_update, "Install package updates automatically, at most once a week"), updateError),
    set: (message) => setText(updateError, message ?? ""),
  };
  const reviewHint = el("div", { class: "inline-note", "aria-live": "polite" });
  lines.review.node.append(reviewHint);
  const elsewhere = el("p", { class: "setup-note" });
  const offNote = el("p", { class: "setup-note" });
  const saveButton = el("button", { class: "btn btn-primary", type: "submit" });
  const form = el("form", { class: "setup-form", onsubmit(event) {
    event.preventDefault();
    submit();
  } }, modes.node, notHere, offNote, Object.values(lines).map((line) => line.node), elsewhere, el("div", { class: "setup-actions" }, saveButton));
  for (const [name, input] of Object.entries(inputs)) {
    input.addEventListener(input.localName === "input" && input.type === "text" ? "input" : "change", () => {
      drafts.set(name, valueOf(name));
      lines[name].set(null);
      drawForm();
    });
  }

  const body = el("div", { class: "setup-body" }, el("p", { class: "setup-state" }, state, says, model), steps, actions, told.node, form);
  const node = el("div", { class: "setup", hidden: true }, body);
  const { run, busy } = runner(body, told, says);

  // ---- what is in the form ----

  const valueOf = (name) => (name === "auto_update" ? inputs[name].checked : inputs[name].localName === "select" ? inputs[name].value : inputs[name].value.trim());
  const mode = () => choice ?? data.settings.mode;
  const saved = (name) => data.settings[name] ?? "";

  /** What differs from the saved settings, of the fields that belong to the choice. */
  function changes() {
    const body = mode() === data.settings.mode ? {} : { mode: mode() };
    for (const name of FIELDS[mode()] ?? []) if (drafts.has(name) && drafts.get(name) !== saved(name)) body[name] = drafts.get(name);
    return body;
  }

  // ---- drawing ----

  function drawForm() {
    const { settings, managed } = data;
    const overridden = data.overridden ?? {};
    const canManage = managed?.possible;
    modes.node.disabled = "mode" in overridden;
    modes.show([
      { value: "off", label: "Off", hints: "Don’t start or contact a local model." },
      { value: "external", label: "A server of my own", hints: "Use llama.cpp, MLX-VLM, LM Studio or another OpenAI-compatible server already running on this computer." },
      canManage ? { value: "managed", label: "Managed on this Mac", hints: managed.installed ? "qwen-proxy runs it. Its packages are here already." : "qwen-proxy installs it and runs it. You are asked before anything is downloaded." } : null,
    ].filter(Boolean), mode());
    setText(notHere, canManage ? "" : managed?.message ?? "");
    for (const name of Object.keys(lines)) {
      lines[name].node.hidden = !FIELDS[mode()]?.includes(name) || (mode() === "managed" && !canManage);
      const value = drafts.has(name) ? drafts.get(name) : saved(name);
      if (name === "auto_update") inputs[name].checked = Boolean(value);
      else if (valueOf(name) !== value) inputs[name].value = value;
      inputs[name].disabled = name in overridden;
    }
    const review = drafts.get("review") ?? saved("review");
    setText(reviewHint, REVIEWS[review]?.[1] ?? "");
    setText(offNote, mode() !== "off" ? "" : [settings.mode === "off" ? null : "What was downloaded stays on the disk and is used the next time.",
      settings.review in REVIEWS && settings.review !== "off" ? `When it is on again, it looks at replies too: ${REVIEWS[settings.review][0].toLowerCase()}.` : null].filter(Boolean).join(" "));
    const out = ["mode", ...(FIELDS[mode()] ?? [])].filter((name) => name in overridden);
    setText(elsewhere, out.map((name) => `The ${name.replaceAll("_", " ")} is set ${/^(in|on) /.test(overridden[name]) ? overridden[name] : `in ${overridden[name]}`}, which wins over this page.`).join(" "));
    const fresh = mode() !== settings.mode;
    setText(saveButton, mode() === "off" ? "Turn off" : mode() === "external" ? "Save and test" : fresh ? (managed?.installed ? "Start it" : "Install and start") : "Save");
    saveButton.disabled = !Object.keys(changes()).length || (fresh && "mode" in overridden);
    saveButton.hidden = (mode() === "off" && !fresh) || (mode() === "managed" && !canManage);
  }

  function drawSteps() {
    const { progress } = data;
    steps.hidden = !progress;
    if (!progress) return;
    setText(far, `${progress.downloaded === null || progress.downloaded === undefined ? "" : `${fmtBytes(progress.downloaded)} so far. `}Since ${fmtTime(progress.since)}.`);
    if (steps.dataset.step === progress.step && steps.children.length) return;
    steps.dataset.step = progress.step;
    const at = STEPS.findIndex(([name]) => name === progress.step);
    fill(steps, STEPS.map(([, title], index) => el("li", { class: index < at ? "is-done" : index === at ? "is-now" : "is-next", "aria-current": index === at ? "step" : null },
      el("span", { class: "signin-mark num", "aria-hidden": "true" }, index < at ? icon("check", { size: 14 }) : index === at ? el("span", { class: "spinner" }) : index + 1),
      el("div", {}, index < at ? el("span", { class: "visually-hidden", text: "Done: " }) : null, el("strong", { text: title }),
        index === at ? far : null))));
  }

  function draw() {
    const open = data.changeable;
    setBadge(state, ...(STATES[data.state] ?? [data.state, "unknown"]));
    setText(says, [data.error ?? data.says, open ? null : data.message].filter(Boolean).join(" "));
    setText(model, data.running?.model ? [data.running.model, data.running.version].filter(Boolean).join(" · ") : "");
    drawSteps();
    again.hidden = !open || data.state !== "unavailable" || "mode" in (data.overridden ?? {})
      || (data.settings.mode === "managed" && !data.managed?.possible);
    test.hidden = !open || data.state !== "ready";
    stop.hidden = !open || data.state === "off";
    setText(stop, data.state === "starting" ? "Stop" : "Turn off");
    stop.disabled = "mode" in (data.overridden ?? {});
    actions.hidden = again.hidden && test.hidden && stop.hidden;
    form.hidden = !open;
    if (open) drawForm();
  }

  // ---- reading ----

  function take(fresh) {
    reads++;
    data = fresh;
    allowManaged(Boolean(data.managed?.possible));
    node.hidden = false;
    draw();
    if (data.state === "starting" && shown && !document.hidden) looking.start();
    else looking.stop();
  }

  async function load() {
    if (absent || busy()) return;
    const own = ++reads;
    reading = true;
    try {
      const fresh = await get("/local-model");
      if (own === reads) take(fresh);
    } catch (error) {
      if (own !== reads) return;
      absent = error.status === 404; // an older server
      if (absent) {
        node.hidden = true;
        looking.stop();
      } else if (!data) {
        node.hidden = false;
        form.hidden = actions.hidden = steps.hidden = true;
        setText(says, `Could not read the local model: ${error.message}`);
      }
    } finally {
      reading = false;
    }
  }
  // start() ticks immediately, often from inside the read that first reported an installation.
  const looking = poller(() => { if (!reading) return load(); }, LOOK_MS);

  // ---- saving ----

  const save = (body, doing, then = null) => run(doing, async () => {
    for (const line of Object.values(lines)) line.set(null);
    try {
      const fresh = await postAsking("/local-model", body, { title: body.mode === "managed" ? "Set up the local model?" : "Change the local model?", yes: "Yes, go on" });
      if (!fresh) return;
      for (const name of Object.keys(body)) drafts.delete(name);
      choice = null;
      take(fresh);
      changed();
    } catch (error) {
      const bad = Object.entries(error.fields ?? {}).filter(([name]) => name in lines);
      for (const [name, message] of bad) lines[name].set(message);
      told.say(bad.length ? "Not saved." : `Not saved: ${error.message}`, "error");
      return bad.length ? inputs[bad[0][0]] : null;
    }
    if (data.state === "starting") return says; // how far it is stands above the form
    if (then) return then();
    if (!body.mode) told.say("Saved. It is used at once.", "ok");
  });

  async function tryIt() {
    told.say("Asking the local model");
    try {
      const { ok, message } = await post("/local-model/test", {}, { timeout: TEST_MS });
      told.say(message, ok ? "ok" : "error");
    } finally {
      const own = ++reads;
      await get("/local-model").then((fresh) => { if (own === reads) take(fresh); }, () => {});
      if (told.node.previousSibling === actions && told.node.textContent === says.textContent) told.say("");
    }
  }

  function submit() {
    if (saveButton.disabled || saveButton.hidden) return;
    const body = changes();
    if (busy()) return;
    saveButton.parentNode.after(told.node); // the form is long: what came of it stands beside the button
    // For a server of his own a test is the only way to know that something answers there.
    save(body, "Saving", mode() === "external" ? tryIt : null);
  }

  return {
    node, load,
    show(refreshing) {
      if (shown) return;
      shown = true;
      if (!refreshing) load();
    },
    hide() {
      shown = false;
      looking.stop();
    },
    /** The heartbeat says when it was changed somewhere else, or when it is ready. */
    learn(status) {
      const now = status.health?.mlx?.state;
      if (shown && data && now && now !== data.state && !looking.active) load();
    },
    // A mode switch hides the other fields but keeps their drafts until reload.
    unsaved: () => (data?.settings && (mode() !== data.settings.mode || [...drafts].some(([name, value]) => value !== saved(name))) ? ["the local model"] : []),
  };
}
