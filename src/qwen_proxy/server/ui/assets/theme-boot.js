// Applies the saved rt_ui theme before the first paint (a classic script in <head>, after the stylesheets, so the
// computed theme colours are readable). theme.js builds the picker on window.qpTheme. Only the theme is stored here.
(function () {
  "use strict";

  var KEY = "qwen-proxy.theme";
  // rt_ui/ui_style.em UI_THEME_NAMES; preset 0 is the kit's default.
  var NAMES = ["Vermilion", "Basalt", "Slate", "Cinder", "Tundra", "Nebula"];
  // rt_ui/ui_color.em ui_sync_accent: the accent gradient's dark stop keeps the default crimson's saturation and value.
  var GRAD_BASE = [239, 68, 68];
  var GRAD_DARK_S = 0.8486;
  var GRAD_DARK_V = 0.7255;
  var root = document.documentElement;
  var state = { theme: NAMES[0], accent: null };

  function parseHex(hex) {
    var m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    var n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function toHex(c) {
    return "#" + c.map(function (x) { return ("0" + Math.round(x).toString(16)).slice(-2); }).join("");
  }

  function lerp(a, b, t) {
    return a.map(function (x, i) { return Math.floor(x + (b[i] - x) * t + 0.5); });
  }

  function hsv(c) {
    var r = c[0] / 255, g = c[1] / 255, b = c[2] / 255;
    var mx = Math.max(r, g, b), d = mx - Math.min(r, g, b);
    var h = 0;
    if (d > 0) h = (mx === r ? (g - b) / d : mx === g ? 2 + (b - r) / d : 4 + (r - g) / d) / 6;
    return [h < 0 ? h + 1 : h, mx > 0 ? d / mx : 0, mx];
  }

  function fromHsv(h, s, v) {
    var i = Math.floor(h * 6) % 6, f = h * 6 - Math.floor(h * 6);
    var p = v * (1 - s), q = v * (1 - s * f), t = v * (1 - s * (1 - f));
    var rgb = [[v, t, p], [q, v, p], [p, v, t], [p, q, v], [t, p, v], [v, p, q]][i];
    return rgb.map(function (x) { return Math.floor(x * 255 + 0.5); });
  }

  function darkStop(a) {
    var x = hsv(a), base = hsv(GRAD_BASE);
    return fromHsv(x[0], GRAD_DARK_S * Math.min(x[1] / base[1], 1), GRAD_DARK_V * Math.min(x[2] / base[2], 1));
  }

  function save() {
    try {
      localStorage.setItem(KEY, JSON.stringify(state));
    } catch (e) {
      // storage refused (private mode): the theme still applies for this page
    }
  }

  function paint() {
    root.setAttribute("data-theme", state.theme);
    var props = ["--accent", "--accent-hi", "--accent-dark"];
    props.forEach(function (p) { root.style.removeProperty(p); });
    var a = parseHex(state.accent);
    if (!a) return;
    // ui_col_accent_hi: the accent towards the theme's text by 0.45.
    var text = parseHex(getComputedStyle(root).getPropertyValue("--text")) || [232, 236, 244];
    root.style.setProperty("--accent", toHex(a));
    root.style.setProperty("--accent-hi", toHex(lerp(a, text, 0.45)));
    root.style.setProperty("--accent-dark", toHex(darkStop(a)));
  }

  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || "null");
    if (saved && NAMES.indexOf(saved.theme) >= 0) state.theme = saved.theme;
    if (saved && parseHex(saved.accent)) state.accent = toHex(parseHex(saved.accent));
  } catch (e) {
    // a broken saved value: the default theme
  }
  paint();

  window.qpTheme = {
    names: NAMES.slice(),
    get theme() { return state.theme; },
    get accent() { return state.accent; },
    // Picking a preset resets the accent to the preset's own, as rt_ui's ui_theme_apply does.
    setTheme: function (name) {
      if (NAMES.indexOf(name) < 0) return;
      state.theme = name;
      state.accent = null;
      paint();
      save();
    },
    setAccent: function (hex, persist) {
      state.accent = hex && parseHex(hex) ? toHex(parseHex(hex)) : null;
      paint();
      if (persist !== false) save();
    },
  };
})();
