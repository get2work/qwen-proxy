// Local assistance status comes from the existing heartbeat. Locked settings change only from the terminal.
import { el, setBadge, setText, copyButton, fmtDuration, fmtInt, plural } from "./dom.js";
import { icon } from "./icons.js";

export const ASSISTANCE = "Local assistance";
const STATES = {
  __proto__: null, off: ["Off"], starting: ["Starting", "accent"], ready: ["Ready", "ok"],
  busy: ["Busy", "accent"], unavailable: ["Unavailable", "warn"],
};
const REVIEW = { __proto__: null, off: "Off", suspicious: "Suspicious replies", all: "All web replies (buffered)" };
const VERDICT = { __proto__: null, clean: "clean", tool_leak: "tool leak", simulated_result: "simulated result", incomplete: "incomplete" };
const REVIEW_NOTE = "Review sends a limited excerpt of the assistant's reply to the local model. Choosing “all” buffers web replies before delivery and delays streaming.";

function command(key, value) {
  const text = `qwen-proxy config set QWEN_PROXY_MLX_${key} ${value}`;
  return el("div", { class: "mlx-command" }, el("code", { class: "mono", text }), copyButton(text, `Copy ${key.toLowerCase().replaceAll("_", " ")} command: ${value}`));
}

const URL_EXAMPLE = "http://127.0.0.1:8080/v1";
const MODEL_EXAMPLE = "local-model";

function modeSetup({ inSettings = false } = {}) {
  return el("div", { class: "mlx-setup" },
    el("p", {}, "Choose a mode in a terminal, then ", el("strong", { text: "restart qwen-proxy" }), "."),
    el("p", {}, el("strong", { text: "External" }), " uses a running local server: llama.cpp on Windows, MLX-VLM or another OpenAI-compatible server."),
    command("MODE", "external"),
    inSettings ? el("p", { text: "For llama.cpp, also set the loopback URL and model ID below." })
      : el("details", { class: "mlx-details" }, el("summary", { text: "Set the server URL and model ID" }),
        el("p", { text: "For llama.cpp and other OpenAI-compatible servers, use the loopback URL and replace local-model with your server's model ID. Without a URL, the proxy uses MLX-VLM at 127.0.0.1:8080 by default (QWEN_PROXY_MLX_PORT)." }),
        command("URL", URL_EXAMPLE), command("MODEL_ID", MODEL_EXAMPLE)),
    el("p", {}, el("strong", { text: "Managed" }), " is for Apple Silicon only. It installs MLX-VLM privately and downloads the model automatically."),
    command("MODE", "managed"),
    inSettings ? [el("p", { text: "Disable local assistance" }), command("MODE", "off")] : null);
}

export function lockedSetup(key) {
  if (key === "QWEN_PROXY_MLX_MODE") return modeSetup({ inSettings: true });
  if (key === "QWEN_PROXY_MLX_URL" || key === "QWEN_PROXY_MLX_MODEL_ID" || key === "QWEN_PROXY_MLX_PORT") {
    const example = key.endsWith("_URL") ? URL_EXAMPLE : key.endsWith("_ID") ? MODEL_EXAMPLE : "8080";
    return el("div", { class: "mlx-setup" },
      el("p", { text: "Adjust this example in a terminal, then restart qwen-proxy." }), command(key.slice("QWEN_PROXY_MLX_".length), example));
  }
  if (key === "QWEN_PROXY_MLX_AUTO_UPDATE") return el("div", { class: "mlx-setup" },
    el("p", { text: "Opt in to weekly updates for managed MLX (1) or turn them off (0). Restart qwen-proxy to apply." }),
    command("AUTO_UPDATE", "1"), command("AUTO_UPDATE", "0"));
  if (key !== "QWEN_PROXY_MLX_REVIEW") return null;
  return el("div", { class: "mlx-setup" },
    el("p", { text: `Off by default. ${REVIEW_NOTE}` }),
    el("p", { text: "Choose “suspicious” to review only unusual replies when tools are enabled. Run one command, then restart qwen-proxy." }),
    ["suspicious", "all", "off"].map((value) => command("REVIEW", value)));
}

function reviewText(mlx) {
  const label = REVIEW[mlx.review];
  if (!label) return "";
  const verdict = VERDICT[mlx.last_verdict];
  const parts = [`Review: ${label}`];
  if (mlx.review !== "off" || mlx.reviews > 0) {
    if (Number.isFinite(mlx.reviews)) parts.push(plural(mlx.reviews, "review"));
    if (Number.isFinite(mlx.flagged)) parts.push(`${fmtInt(mlx.flagged)} flagged`);
    if (verdict) parts.push(`last: ${verdict}`);
  }
  return parts.join(" · ") + (mlx.flagged > 0 ? ". Flags don’t confirm repairs." : "");
}

export function createAssistance(openSettings) {
  const state = el("span", { role: "status" });
  const settings = el("button", { class: "btn-link", type: "button", text: "Settings", "aria-label": "Local assistance settings",
    onclick: () => openSettings(ASSISTANCE) });
  const returned = el("dd");
  const calls = el("dl", { class: "assistance-calls num" },
    el("dt", { text: "Tool calls returned" }), returned,
    el("dd", { class: "inline-note", text: "Web + Code since startup · Calls, not executions. Normal calls skip local repair." }));
  const model = el("div", { class: "mlx-model mono" });
  const runtime = el("div", { class: "mlx-runtime inline-note" });
  const attempts = el("dd");
  const outcomes = el("dd", { class: "inline-note" });
  const last = el("dd");
  const metrics = el("dl", { class: "mlx-metrics num" },
    el("div", {}, el("dt", { text: "Local repair attempts" }), attempts, outcomes),
    el("div", {}, el("dt", {}, "Last local inference ", el("span", { class: "inline-note", text: "(repair or review)" })), last));
  const error = el("div", { class: "inline-error" });
  const review = el("div", { class: "mlx-review inline-note" });
  const note = el("p", { class: "mlx-note" });
  const reviewHint = el("div", { class: "inline-note", text: `Optional reply review is off by default. ${REVIEW_NOTE}` });
  const setup = el("details", { class: "mlx-details" }, el("summary", { text: "Setup commands" }), modeSetup(), reviewHint);
  const node = el("section", { class: "assistance", "aria-labelledby": "assistance-title" },
    el("div", { class: "access-head" }, icon("monitor"), el("h3", { id: "assistance-title", text: ASSISTANCE }), state, settings),
    calls, note, model, runtime, metrics, error, review, setup);

  function update(mlx, toolCalls) {
    calls.hidden = !Number.isFinite(toolCalls);
    setText(returned, calls.hidden ? "" : fmtInt(toolCalls));

    const status = STATES[mlx?.state];
    const off = mlx?.state === "off";
    const active = status && !off;
    setBadge(state, ...(status ?? ["Not reported"]));
    settings.hidden = !status || !openSettings;
    setup.hidden = !off;
    reviewHint.hidden = !REVIEW[mlx?.review];
    metrics.hidden = !active;
    setText(note, !status ? "Local model status is unavailable on this server." : off
      ? "A local model can repair malformed tool calls using only masked syntax, never raw argument values." : "");
    setText(model, active ? mlx.model || "Model not reported" : "");
    const mode = mlx?.mode === "managed" ? "Managed · MLX-VLM" : mlx?.mode === "external" ? "External · OpenAI compatible" : null;
    setText(runtime, active ? [mode, mlx.version, mlx.mode === "managed" && mlx.auto_update ? "Weekly updates" : null].filter(Boolean).join(" · ") : "");
    setText(attempts, active && Number.isFinite(mlx.attempts) ? mlx.attempts === 0 ? "None yet" : fmtInt(mlx.attempts) : "n/a");
    setText(outcomes, active && mlx.attempts > 0 ? [
      Number.isFinite(mlx.repaired) ? `${fmtInt(mlx.repaired)} repaired` : null,
      Number.isFinite(mlx.rejected) ? `${plural(mlx.rejected, "suggestion")} rejected` : null,
    ].filter(Boolean).join(" · ") : "");
    setText(last, active && Number.isFinite(mlx.last_ms) ? fmtDuration(mlx.last_ms) : "None yet");
    setText(error, status ? mlx.error : "");
    setText(review, status ? reviewText(mlx) : "");
  }
  return { node, update };
}
