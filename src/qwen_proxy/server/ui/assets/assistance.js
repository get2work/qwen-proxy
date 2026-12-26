// Local assistance on the Overview, from the existing heartbeat. It is set up on the Settings tab (local_model.js).
import { el, setBadge, setText, fmtDuration, fmtInt, plural } from "./dom.js";
import { icon } from "./icons.js";
import { LOCAL_MODEL } from "./settings_cards.js";

const STATES = {
  __proto__: null, off: ["Off"], starting: ["Starting", "accent"], ready: ["Ready", "ok"],
  busy: ["Busy", "accent"], unavailable: ["Unavailable", "warn"],
};
const REVIEW = { __proto__: null, off: "Off", suspicious: "Suspicious replies", all: "All web replies (buffered)" };
const VERDICT = { __proto__: null, clean: "clean", tool_leak: "tool leak", simulated_result: "simulated result", incomplete: "incomplete" };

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
    onclick: () => openSettings(LOCAL_MODEL) });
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
  const setup = el("button", { class: "btn btn-small", type: "button", text: "Set up a local model", onclick: () => openSettings(LOCAL_MODEL) });
  const node = el("section", { class: "assistance", "aria-labelledby": "assistance-title" },
    el("div", { class: "access-head" }, icon("monitor"), el("h3", { id: "assistance-title", text: LOCAL_MODEL }), state, settings),
    calls, note, model, runtime, metrics, error, review, setup);

  function update(mlx, toolCalls) {
    calls.hidden = !Number.isFinite(toolCalls);
    setText(returned, calls.hidden ? "" : fmtInt(toolCalls));

    const status = STATES[mlx?.state];
    const off = mlx?.state === "off";
    const active = status && !off;
    setBadge(state, ...(status ?? ["Not reported"]));
    settings.hidden = !status || !openSettings;
    setup.hidden = !off || !openSettings;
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
