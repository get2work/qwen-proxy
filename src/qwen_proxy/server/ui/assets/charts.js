// Small SVG charts drawn from numbers only. Updated in place, so a poll does not rebuild or move them.

const NS = "http://www.w3.org/2000/svg";

function node(tag, attrs = {}) {
  const n = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) n.setAttribute(key, String(value));
  return n;
}

/**
 * A sparkline over a series (oldest first). `update(values, label)` redraws it; values that are not numbers are
 * skipped. The line and area use currentColor, so the CSS colours it.
 */
export function sparkline({ width = 160, height = 36, className = "" } = {}) {
  const svg = node("svg", { class: `spark ${className}`.trim(), viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: "none", role: "img" });
  const area = node("path", { class: "spark-area" });
  const line = node("path", { class: "spark-line", "vector-effect": "non-scaling-stroke" });
  const title = node("title");
  svg.append(title, area, line);

  function update(values, label = "") {
    const points = values.map(Number).filter(Number.isFinite);
    svg.setAttribute("aria-label", label || "no data");
    title.textContent = label;
    if (points.length < 2) {
      line.setAttribute("d", "");
      area.setAttribute("d", "");
      return;
    }
    const max = Math.max(...points) || 1;
    const pad = 2;
    const top = height * 0.12; // headroom, so the tallest point does not touch the edge
    const step = (width - pad * 2) / (points.length - 1);
    const xy = points.map((v, i) => [pad + i * step, height - (v / max) * (height - top)]);
    const d = xy.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join(" ");
    line.setAttribute("d", d);
    area.setAttribute("d", `${d} L${xy[xy.length - 1][0].toFixed(1)} ${height} L${xy[0][0].toFixed(1)} ${height} Z`);
  }

  return { node: svg, update };
}

/** A ring gauge 0-100 with the value in its centre; `update(pct, tone)` where tone is ok|warn|bad|null. */
export function ring({ size = 112, stroke = 10, label = "" } = {}) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const svg = node("svg", { class: "ring", viewBox: `0 0 ${size} ${size}`, width: size, height: size, "aria-hidden": "true" });
  const track = node("circle", { class: "ring-track", cx: size / 2, cy: size / 2, r, "stroke-width": stroke, fill: "none" });
  const bar = node("circle", { class: "ring-bar", cx: size / 2, cy: size / 2, r, "stroke-width": stroke, fill: "none",
    "stroke-dasharray": c.toFixed(2), "stroke-dashoffset": c.toFixed(2), transform: `rotate(-90 ${size / 2} ${size / 2})`, "stroke-linecap": "round" });
  svg.append(track, bar);
  svg.dataset.label = label;
  return {
    node: svg,
    update(pct, tone = null) {
      const value = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
      bar.setAttribute("stroke-dashoffset", (c * (1 - value / 100)).toFixed(2));
      svg.setAttribute("class", `ring${tone ? ` is-${tone}` : ""}${Number.isFinite(pct) ? "" : " is-empty"}`);
    },
  };
}

let hatchSeq = 0;

/** A bar from 0 to 100 for a value known only as a range: solid up to `low`, hatched from there to `high`. */
export function rangeBar(low, high, label) {
  const [from, to] = [low, high].map((n) => Math.max(0, Math.min(100, Number(n) || 0)));
  const svg = node("svg", { class: "range-bar", width: "100%", height: 12, role: "img", "aria-label": label });
  const hatch = node("pattern", { id: `range-hatch-${++hatchSeq}`, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  hatch.append(node("rect", { class: "range-soft", width: 6, height: 6 }), node("rect", { class: "range-stripe", width: 2, height: 6 }));
  svg.append(hatch, node("rect", { class: "range-track", width: "100%", height: 12 }),
    node("rect", { class: "range-low", width: `${from}%`, height: 12 }),
    node("rect", { x: `${from}%`, width: `${to - from}%`, height: 12, fill: `url(#${hatch.getAttribute("id")})` }));
  return svg;
}
