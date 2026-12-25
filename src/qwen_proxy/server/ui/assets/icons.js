// Inline SVG icons (24-unit grid, 1.75 stroke, currentColor), built with createElementNS: no files, no fonts,
// nothing the CSP has to allow. Decorative by default (aria-hidden).

const NS = "http://www.w3.org/2000/svg";

// Each icon is a list of [tag, attributes].
const ICONS = {
  __proto__: null,
  overview: [["rect", { x: 3, y: 3, width: 7, height: 9, rx: 1.5 }], ["rect", { x: 14, y: 3, width: 7, height: 5, rx: 1.5 }],
    ["rect", { x: 14, y: 12, width: 7, height: 9, rx: 1.5 }], ["rect", { x: 3, y: 16, width: 7, height: 5, rx: 1.5 }]],
  chat: [["path", { d: "M20 12.5a7.5 7.5 0 0 1-11 6.6L4 20l1-4.3A7.5 7.5 0 1 1 20 12.5Z" }]],
  requests: [["path", { d: "M3 12h4l3-8 4 16 3-8h4" }]],
  logs: [["path", { d: "M4 6h16M4 10h10M4 14h16M4 18h8" }]],
  accounts: [["circle", { cx: 9, cy: 8, r: 3.5 }], ["path", { d: "M2.5 20a6.5 6.5 0 0 1 13 0M16 4.9a3.5 3.5 0 0 1 0 6.2M18.5 14.6a6.5 6.5 0 0 1 3 5.4" }]],
  projects: [["path", { d: "M3 7.5A1.5 1.5 0 0 1 4.5 6H9l2 2h8.5A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5Z" }]],
  chats: [["path", { d: "M4 5h16v11H9l-5 4Z" }], ["path", { d: "M8 9h8M8 12h5" }]],
  mcp: [["path", { d: "M9 3v5M15 3v5M7 8h10v3a5 5 0 0 1-10 0Z" }], ["path", { d: "M12 16v5" }]],
  models: [["path", { d: "M12 3 20 7.5v9L12 21l-8-4.5v-9Z" }], ["path", { d: "M4 7.5 12 12l8-4.5M12 12v9" }]],
  settings: [["path", { d: "M4 7h9M17 7h3M4 17h3M11 17h9" }], ["circle", { cx: 15, cy: 7, r: 2 }], ["circle", { cx: 9, cy: 17, r: 2 }]],
  sun: [["circle", { cx: 12, cy: 12, r: 4 }], ["path", { d: "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" }]],
  moon: [["path", { d: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5Z" }]],
  monitor: [["rect", { x: 3, y: 4, width: 18, height: 12, rx: 2 }], ["path", { d: "M8 20h8M12 16v4" }]],
  search: [["circle", { cx: 11, cy: 11, r: 6.5 }], ["path", { d: "m16 16 4.5 4.5" }]],
  copy: [["rect", { x: 9, y: 9, width: 11, height: 11, rx: 2 }], ["path", { d: "M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3" }]],
  check: [["path", { d: "m5 12.5 4.5 4.5L19 7.5" }]],
  stop: [["rect", { x: 6.5, y: 6.5, width: 11, height: 11, rx: 2 }]],
  send: [["path", { d: "M12 19V5M6 11l6-6 6 6" }]],
  plus: [["path", { d: "M12 5v14M5 12h14" }]],
  refresh: [["path", { d: "M20 11a8 8 0 0 0-14.5-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16m0 4v-4h-4" }]],
  external: [["path", { d: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" }]],
  chevron: [["path", { d: "m9 6 6 6-6 6" }]],
  close: [["path", { d: "M6 6l12 12M18 6 6 18" }]],
  alert: [["path", { d: "M12 3 2.5 20h19Z" }], ["path", { d: "M12 10v4.5M12 17.5v.01" }]],
  bolt: [["path", { d: "M13 2 4 14h7l-1 8 9-12h-7Z" }]],
  pause: [["path", { d: "M8 5v14M16 5v14" }]],
  play: [["path", { d: "M7 5v14l12-7Z" }]],
  palette: [["path", { d: "M12 3a9 9 0 1 0 0 18c1.5 0 2-1 2-2s-1-1.5-1-2.5S14 15 15 15h2a4 4 0 0 0 4-4c0-4.4-4-8-9-8Z" }],
    ["circle", { cx: 7.5, cy: 11, r: 1 }], ["circle", { cx: 10.5, cy: 7, r: 1 }], ["circle", { cx: 15, cy: 7.5, r: 1 }]],
  command: [["path", { d: "M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3Z" }]],
  wrap: [["path", { d: "M4 6h16M4 12h13a3 3 0 0 1 0 6h-4m0 0 2-2m-2 2 2 2M4 18h5" }]],
  sort: [["path", { d: "m8 9 4-4 4 4M8 15l4 4 4-4" }]],
  up: [["path", { d: "m7 14 5-5 5 5" }]],
  down: [["path", { d: "m7 10 5 5 5-5" }]],
  sparkle: [["path", { d: "M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6" }]],
  trash: [["path", { d: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" }]],
  user: [["circle", { cx: 12, cy: 8, r: 4 }], ["path", { d: "M4 21a8 8 0 0 1 16 0" }]],
  attach: [["path", { d: "m20 11.5-7.8 7.8a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8" }]],
  file: [["path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z" }], ["path", { d: "M14 3v5h5" }]],
  filetext: [["path", { d: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z" }], ["path", { d: "M14 3v5h5M9 13h6M9 17h4" }]],
  image: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ["circle", { cx: 9, cy: 10, r: 1.75 }], ["path", { d: "m21 16-5-5-9 9" }]],
  key: [["circle", { cx: 8, cy: 15, r: 4 }], ["path", { d: "m10.8 12.2 9.2-9.2M16 7l3 3M14 9l2 2" }]],
  download: [["path", { d: "M12 4v11M7 10l5 5 5-5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" }]],
  upload: [["path", { d: "M12 15V4M7 9l5-5 5 5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" }]],
};

/** An icon node; `label` makes it an image with that name instead of decoration. */
export function icon(name, { label = null, size = 18, className = "" } = {}) {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.75");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("class", `icon ${className}`.trim());
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
  }
  for (const [tag, attrs] of ICONS[name] ?? []) {
    const part = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs)) part.setAttribute(key, String(value));
    svg.append(part);
  }
  return svg;
}
