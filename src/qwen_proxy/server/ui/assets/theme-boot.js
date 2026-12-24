// Applies the saved appearance before the first paint (a classic script in <head>, after the stylesheets).
// Mode: system (follows prefers-color-scheme), light or dark. Accent: one of the named presets in tokens.css, or
// a custom colour, which is moved in lightness until its text and fill reach 4.5:1 in the current mode.
// theme.js builds the picker on window.qpTheme.
(function () {
  "use strict";

  var KEY = "qwen-proxy.theme";
  var MODES = ["system", "light", "dark"];
  // The rt_ui theme presets of the old dashboard, now accent hues (tokens.css).
  var ACCENTS = ["Vermilion", "Basalt", "Slate", "Cinder", "Tundra", "Nebula"];
  // --surface-2 of each mode: the least contrasting background accent text sits on.
  var SURFACE = { dark: [27, 31, 36], light: [241, 243, 245] };
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
  var DEFAULT_ACCENT = "Tundra";
  var state = { mode: "system", accent: DEFAULT_ACCENT, custom: null };
  var listeners = [];

  function parseHex(hex) {
    var m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    var n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function toHex(c) {
    return "#" + c.map(function (x) { return ("0" + Math.round(Math.max(0, Math.min(255, x))).toString(16)).slice(-2); }).join("");
  }

  function luminance(c) {
    var v = c.map(function (x) {
      x /= 255;
      return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
  }

  function contrast(a, b) {
    var x = luminance(a), y = luminance(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  }

  // Towards white (dark mode) or black (light mode) in small steps until the colour reads on `bg`.
  function readable(c, mode, ratio, bg) {
    var target = mode === "dark" ? [255, 255, 255] : [0, 0, 0];
    var out = c.slice();
    for (var i = 0; i < 60 && contrast(out, bg || SURFACE[mode]) < ratio; i++) {
      out = out.map(function (x, k) { return x + (target[k] - x) * 0.08; });
    }
    return out;
  }

  function resolved() {
    if (state.mode === "light" || state.mode === "dark") return state.mode;
    return media && media.matches ? "light" : "dark";
  }

  function save() {
    try {
      localStorage.setItem(KEY, JSON.stringify(state));
    } catch (e) {
      // storage refused (private mode): the choice still applies to this page
    }
  }

  function paint() {
    var mode = resolved();
    root.setAttribute("data-mode", mode);
    root.setAttribute("data-accent", state.accent);
    ["--accent", "--accent-ink", "--on-accent"].forEach(function (p) { root.style.removeProperty(p); });
    var c = parseHex(state.custom);
    if (c) {
      // A fill needs 3:1 against the surface (a control); its label then takes black or white, whichever reads.
      var fill = readable(c, mode, 3);
      var onFill = contrast(fill, [0, 0, 0]) >= contrast(fill, [255, 255, 255]) ? [12, 14, 17] : [255, 255, 255];
      root.style.setProperty("--accent", toHex(fill));
      // Accent text also sits on the accent's own tint (--accent-soft, 9 % light / 14 % dark, over --surface-2).
      var share = mode === "light" ? 0.09 : 0.14;
      var tint = SURFACE[mode].map(function (x, k) { return x + (fill[k] - x) * share; });
      root.style.setProperty("--accent-ink", toHex(readable(c, mode, 4.6, tint)));
      root.style.setProperty("--on-accent", toHex(onFill));
    }
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", mode === "dark" ? "#0d0f12" : "#f4f5f7");
    listeners.forEach(function (fn) { fn(); });
  }

  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || "null");
    if (saved && MODES.indexOf(saved.mode) >= 0) state.mode = saved.mode;
    // The old dashboard stored {theme: preset, accent: hex}; its preset becomes the accent.
    var name = saved && (saved.accent && ACCENTS.indexOf(saved.accent) >= 0 ? saved.accent : saved.theme);
    if (ACCENTS.indexOf(name) >= 0) state.accent = name;
    var custom = saved && (saved.custom || (saved.theme && parseHex(saved.accent) ? saved.accent : null));
    if (parseHex(custom)) state.custom = toHex(parseHex(custom));
  } catch (e) {
    // a broken saved value: the defaults
  }
  paint();
  if (media) {
    var follow = function () { if (state.mode === "system") paint(); };
    if (media.addEventListener) media.addEventListener("change", follow);
    else if (media.addListener) media.addListener(follow);
  }

  // For app.css, until app.js has loaded: "#verify", or "#verify/<account id>".
  if (/^#verify(\/|$)/.test(window.location.hash)) root.setAttribute("data-verify", "");

  window.qpTheme = {
    modes: MODES.slice(),
    accents: ACCENTS.slice(),
    get mode() { return state.mode; },
    get resolved() { return resolved(); },
    get accent() { return state.accent; },
    get custom() { return state.custom; },
    setMode: function (mode) {
      if (MODES.indexOf(mode) < 0) return;
      state.mode = mode;
      paint();
      save();
    },
    // Picking a named accent drops a custom colour, as picking an rt_ui preset did.
    setAccent: function (name) {
      if (ACCENTS.indexOf(name) < 0) return;
      state.accent = name;
      state.custom = null;
      paint();
      save();
    },
    setCustom: function (hex, persist) {
      state.custom = parseHex(hex) ? toHex(parseHex(hex)) : null;
      paint();
      if (persist !== false) save();
    },
    onChange: function (fn) { listeners.push(fn); },
  };
})();
