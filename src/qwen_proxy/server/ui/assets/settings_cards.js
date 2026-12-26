// Which card each row of GET /settings is on, where the page has a better place for it than the server's group: what sets up the
// phone, and one line for the settings that nobody changes here.

export const ALERTS = "Phone alerts";
export const TUNNEL = "WireGuard";
export const LOCAL_MODEL = "Local assistance";
export const EXPERTS = "Only for experts";

// `fold`: the rows are under this line, below what sets them up.
const OWN = [
  { name: ALERTS, description: "Get an alert when Qwen needs you to solve a captcha or sign in.",
    keys: ["QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET"], fold: "An ntfy address of your own, and the settings by name" },
  { name: TUNNEL, description: "Open this dashboard on your phone and your other devices, over your own WireGuard network.", keys: ["QWEN_PROXY_WIREGUARD"] },
];
const MORE = {
  __proto__: null,
  [LOCAL_MODEL]: { description: "A model on this computer can help repair malformed tool calls. It sees the structure, not the argument values. Qwen still answers your chats.",
    fold: "All settings of the local model by name, with the port and the time limit" },
};

const isExpert = (s) => s.locked_why === "expert";

const example = (s) => (s.key === "QWEN_PROXY_WIREGUARD" && !s.placeholder ? { ...s, placeholder: "10.77.0.5/24" } : s);

/** A select without a choice for its empty default would show nothing at all. */
function withDefault(s) {
  if (s.input !== "select" || !s.choices?.length || (s.default ?? "") !== "" || s.choices.some((choice) => choice.value === "")) return s;
  return { ...s, choices: [{ value: "", label: "Automatic", hint: "qwen-proxy finds one by itself." }, ...s.choices] };
}

/** The groups as the page shows them; those of an older server (without `locked_note`) as they came. */
export function arrange(data) {
  const groups = (Array.isArray(data.groups) ? data.groups : []).map((group) => ({ ...group, settings: (group.settings ?? []).map(withDefault).map(example) }));
  if (data.locked_note) {
    const all = groups.flatMap((group) => group.settings);
    const own = OWN.map((card) => ({ ...card, settings: all.filter((s) => card.keys.includes(s.key) && !isExpert(s)) }));
    const placed = new Set([...own.flatMap((card) => card.settings), ...all.filter(isExpert)]);
    for (const group of groups) Object.assign(group, MORE[group.name], { settings: group.settings.filter((s) => !placed.has(s)) });
    groups.push(...own, { name: EXPERTS, fold: data.locked_note, settings: all.filter(isExpert) });
  }
  return groups.filter((group) => group.settings.length);
}
