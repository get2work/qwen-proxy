// A small Markdown renderer that builds DOM nodes only: every piece of the model's text goes in as a text node.
// Covers what chat replies use: headings, paragraphs, fenced code (with a copy button), lists (nested by indent),
// quotes, tables, rules, and inline code, bold, italic, strike-through and links (http, https and mailto only).
// Code blocks in a known language are coloured by highlight.js, also as text nodes.
//
// The cost is linear in the text, whatever a reply holds. Inline markup is read in one pass: code spans, links,
// autolinks and bare URLs as they come, emphasis matched on a delimiter stack as CommonMark does, and nothing is read
// twice (a link's text is never parsed for links again). Quotes and lists nest at most MAX_DEPTH deep and inline
// elements at most MAX_INLINE_DEPTH; deeper markup reads as text.

import { el, copyButton } from "./dom.js";
import { highlight } from "./highlight.js";

const SAFE_URL = /^(https?:\/\/|mailto:)/i;
const MAX_DEPTH = 16;
const MAX_INLINE_DEPTH = 16;
const MAX_COLUMNS = 64;

// ---- inline ----

// Where inline markup can start. Brackets, backticks and emphasis are found here; everything between is plain text.
const SPECIAL = /[`[<*_~]|(?<![A-Za-z0-9])https?:\/\//g;
const LINK_TAIL = /\(([^)\s]{1,2048})(?:\s{1,32}"[^"\n]{0,512}")?\)/y;
const AUTOLINK = /<(https?:\/\/[^>\s]{1,2048})>/y;
// A bare URL runs to a space, an angle bracket or CJK sentence punctuation; urlEnd then drops what trails it.
const BARE_URL = /https?:\/\/[^\s<>\u3001\u3002\uff01\uff0c\uff1a\uff1b\uff1f]{1,2048}/y;
// Emphasis markers and sentence punctuation after a URL belong to the text around it.
const TRAILING = /[.,;:!?*_~]/;
// Closing brackets and quotes with their openers: one ends a URL unless the URL holds its opener.
const OPENERS = {
  __proto__: null, ")": "(", "]": "[", "}": "{", '"': '"', "'": "'", "\u201d": "\u201c", "\u2019": "\u2018",
  "\u300d": "\u300c", "\u300f": "\u300e", "\u3011": "\u3010", "\u300b": "\u300a", "\uff09": "\uff08",
};
const BRACKETS = new Set([...Object.keys(OPENERS), ...Object.values(OPENERS)]);
const SPACE = /\s/;
const PUNCT = /[\p{P}\p{S}]/u;
const TAGS = { __proto__: null, "*": "em", _: "em", "~": "s" };

function runLength(text, at) {
  let end = at;
  while (text[end] === text[at]) end++;
  return end - at;
}

/** Whether a run of `*`, `_` or `~` at [at, end) may open and close emphasis (CommonMark's flanking rules). */
function flanking(text, at, end) {
  const before = at > 0 ? text[at - 1] : " ";
  const after = end < text.length ? text[end] : " ";
  const left = !SPACE.test(after) && (!PUNCT.test(after) || SPACE.test(before) || PUNCT.test(before));
  const right = !SPACE.test(before) && (!PUNCT.test(before) || SPACE.test(after) || PUNCT.test(after));
  if (text[at] !== "_") return { open: left, close: right };
  return { open: left && (!right || PUNCT.test(before)), close: right && (!left || PUNCT.test(after)) };
}

/** Where the bare URL in text[start, end) really ends, once trailing punctuation and unpaired closers are dropped. */
function urlEnd(text, start, end) {
  const count = new Map();
  for (let i = start; i < end; i++) {
    const ch = text[i];
    if (BRACKETS.has(ch)) count.set(ch, (count.get(ch) ?? 0) + 1);
  }
  while (end > start) {
    const ch = text[end - 1];
    const opener = OPENERS[ch];
    const unpaired = opener === ch ? count.get(ch) % 2 === 1 : opener !== undefined && (count.get(opener) ?? 0) < count.get(ch);
    if (!unpaired && !TRAILING.test(ch)) break;
    if (opener !== undefined) count.set(ch, count.get(ch) - 1);
    end--;
  }
  return end;
}

/**
 * `text` as a flat list of tokens: {text}, {code}, {link: href} ... {end: true}, and delimiter runs {delim, closes,
 * opens, left} whose matched pairs nest properly (the stack discipline guarantees it).
 */
function tokenize(text) {
  const out = [];
  const stack = [];
  // Per scope (the whole text, or one link's text): how many openers of each character the stack holds above `bottom`.
  let scope = { bottom: 0, counts: { "*": 0, _: 0, "~": 0 } };
  const scopes = [];
  let plain = 0;
  let linkClose = -1;
  let linkAfter = -1;
  let nextBracket = -1;
  let nextBreak = -1;
  const tails = new Map();
  const noCloser = new Map();
  let pair = 0;

  const flush = (to) => {
    if (to > plain) out.push({ text: text.slice(plain, to) });
  };

  // The next code span closer of exactly `size` backticks from `from`, or -1. A failed search is remembered: there is
  // none further on either, so each size is searched to the end at most once.
  const codeCloser = (from, size) => {
    if ((noCloser.get(size) ?? Infinity) <= from) return -1;
    for (let at = text.indexOf("`", from); at >= 0; at = text.indexOf("`", at)) {
      const run = runLength(text, at);
      if (run === size) return at;
      at += run;
    }
    noCloser.set(size, from);
    return -1;
  };

  const linkTail = (close) => {
    if (!tails.has(close)) {
      LINK_TAIL.lastIndex = close + 1;
      const match = LINK_TAIL.exec(text);
      tails.set(close, match ? { href: match[1], end: LINK_TAIL.lastIndex } : null);
    }
    return tails.get(close);
  };

  const closeScope = () => {
    // Openers left inside a link's text stay text: they cannot match anything outside it.
    stack.length = scope.bottom;
    scope = scopes.pop();
  };

  let at = 0;
  while (at < text.length) {
    const limit = linkClose >= 0 ? linkClose : text.length;
    SPECIAL.lastIndex = at;
    const found = SPECIAL.exec(text);
    const p = found && found.index < limit ? found.index : -1;
    if (p < 0) {
      if (linkClose < 0) break;
      flush(linkClose);
      closeScope();
      out.push({ end: true });
      at = plain = linkAfter;
      linkClose = linkAfter = -1;
      continue;
    }
    const ch = text[p];
    if (ch === "`") {
      const size = runLength(text, p);
      const close = codeCloser(p + size, size);
      if (close < 0 || close + size > limit) {
        at = p + size;
        continue;
      }
      flush(p);
      let code = text.slice(p + size, close).replace(/\n/g, " ");
      if (code.length > 2 && code.startsWith(" ") && code.endsWith(" ") && code.trim()) code = code.slice(1, -1);
      out.push({ code });
      at = plain = close + size;
    } else if (ch === "[") {
      if (linkClose >= 0) {
        at = p + 1;
        continue;
      }
      if (nextBracket <= p) nextBracket = text.indexOf("]", p + 1);
      if (nextBreak <= p) nextBreak = text.indexOf("\n", p + 1);
      if (nextBracket < 0) nextBracket = text.length;
      if (nextBreak < 0) nextBreak = text.length;
      const close = nextBracket;
      const tail = close < text.length && close < nextBreak && close > p + 1 ? linkTail(close) : null;
      if (!tail) {
        at = p + 1;
        continue;
      }
      flush(p);
      const label = text.slice(p + 1, close);
      if (!SAFE_URL.test(tail.href)) {
        out.push({ text: label === tail.href ? label : `${label} (${tail.href})` });
        at = plain = tail.end;
        continue;
      }
      out.push({ link: tail.href });
      scopes.push(scope);
      scope = { bottom: stack.length, counts: { "*": 0, _: 0, "~": 0 } };
      linkClose = close;
      linkAfter = tail.end;
      at = plain = p + 1;
    } else if (ch === "<" || ch === "h") {
      const pattern = ch === "<" ? AUTOLINK : BARE_URL;
      pattern.lastIndex = p;
      const match = linkClose < 0 ? pattern.exec(text) : null;
      const end = !match ? -1 : match[1] ? pattern.lastIndex : urlEnd(text, p, pattern.lastIndex);
      // A bare URL needs something after the "//" that is not punctuation.
      if (end < 0 || (!match[1] && end <= p + found[0].length)) {
        at = p + found[0].length;
        continue;
      }
      flush(p);
      const href = match[1] ?? text.slice(p, end);
      out.push({ link: href }, { text: href }, { end: true });
      at = plain = end;
    } else {
      const size = runLength(text, p);
      const end = p + size;
      const { open, close } = flanking(text, p, end);
      if ((ch === "~" && size !== 2) || (!open && !close)) {
        at = end;
        continue;
      }
      flush(p);
      const run = { delim: ch, left: size, closes: [], opens: [] };
      out.push(run);
      while (close && run.left > 0 && scope.counts[ch] > 0) {
        let o = stack.length - 1;
        while (stack[o].delim !== ch) o--;
        const opener = stack[o];
        const use = ch === "~" ? 2 : opener.left >= 2 && run.left >= 2 ? 2 : 1;
        const tag = use === 2 && ch !== "~" ? "strong" : TAGS[ch];
        pair++;
        opener.opens.push({ tag, pair, text: ch.repeat(use) });
        run.closes.push({ tag, pair, text: ch.repeat(use) });
        opener.left -= use;
        run.left -= use;
        // Runs between the two can no longer match: a pair must not cross another.
        for (let k = stack.length - 1; k > o; k--) scope.counts[stack[k].delim]--;
        stack.length = o + 1;
        if (!opener.left) {
          stack.pop();
          scope.counts[ch]--;
        }
      }
      if (open && run.left > 0) {
        stack.push(run);
        scope.counts[ch]++;
      }
      at = plain = end;
    }
  }
  flush(text.length);
  return out;
}

/** Inline markup in `text` to an array of nodes. */
export function inline(text) {
  const root = [];
  const frames = [];
  let parent = null;
  let pending = "";
  const put = (node) => {
    if (parent) parent.append(node);
    else root.push(node);
  };
  const flushText = () => {
    if (pending) put(document.createTextNode(pending));
    pending = "";
  };
  const open = (node, closing) => {
    // Past the depth limit the markup stays text: the frame keeps the characters its close will put back.
    if (frames.length >= MAX_INLINE_DEPTH) {
      frames.push({ node: null, closing, parent });
      return false;
    }
    flushText();
    put(node);
    frames.push({ node, closing, parent });
    parent = node;
    return true;
  };
  const close = () => {
    const frame = frames.pop();
    if (!frame) return;
    if (!frame.node) {
      pending += frame.closing;
      return;
    }
    flushText();
    parent = frame.parent;
  };

  for (const token of tokenize(String(text ?? ""))) {
    if (token.text !== undefined) pending += token.text;
    else if (token.code !== undefined) {
      if (frames.length >= MAX_INLINE_DEPTH) pending += token.code;
      else {
        flushText();
        put(el("code", { class: "md-code", text: token.code }));
      }
    } else if (token.link !== undefined) {
      open(el("a", { href: token.link, target: "_blank", rel: "noopener noreferrer" }), "");
    } else if (token.end) close();
    else {
      for (let k = 0; k < token.closes.length; k++) close();
      pending += token.delim.repeat(token.left);
      for (let k = token.opens.length - 1; k >= 0; k--) {
        const { tag, text: chars } = token.opens[k];
        if (!open(el(tag), chars)) pending += chars;
      }
    }
  }
  while (frames.length) close();
  flushText();
  return root;
}

// ---- blocks ----

const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const LANG = /^[\w+#.-]{1,32}$/;
const HEADING = /^ {0,3}(#{1,6})[ \t]+/;
const CLOSING_HASHES = /(?:^|[ \t])#+$/;
const QUOTE = /^ {0,3}>\s?(.*)$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const SEPARATOR_CELL = /^:?-{2,}:?$/;

/** A fence line as {marker, lang}, or null. The language is the info string's first word, when it looks like one. */
function fenceOf(line) {
  const match = FENCE.exec(line);
  if (!match) return null;
  const info = match[2].trim();
  if (match[1][0] === "`" && info.includes("`")) return null;
  const word = info.split(/\s/, 1)[0];
  return { marker: match[1], lang: LANG.test(word) ? word : "" };
}

function closerOf(marker) {
  return new RegExp(`^ {0,3}${marker[0]}{${marker.length},}[ \\t]*$`);
}

function headingOf(line) {
  const match = HEADING.exec(line);
  if (!match) return null;
  let text = line.slice(match[0].length).trimEnd();
  const closing = CLOSING_HASHES.exec(text);
  if (closing) text = text.slice(0, closing.index).trimEnd();
  return { level: match[1].length, text };
}

function isRule(line) {
  if (!/^ {0,3}[-*_]/.test(line)) return false;
  const text = line.trim();
  let count = 0;
  for (const ch of text) {
    if (ch === text[0]) count++;
    else if (ch !== " " && ch !== "\t") return false;
  }
  return count >= 3;
}

function cells(line) {
  let text = line.trim();
  if (text.startsWith("|")) text = text.slice(1);
  if (text.endsWith("|") && !text.endsWith("\\|")) text = text.slice(0, -1);
  return text.split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

function isSeparator(line) {
  return line.includes("-") && cells(line).every((cell) => SEPARATOR_CELL.test(cell));
}

function codeBlock(lang, body, open) {
  const code = el("code", {}, highlight(lang, body) ?? body);
  if (lang) code.dataset.lang = lang;
  return el("div", { class: `md-pre${open ? " is-open" : ""}` },
    el("div", { class: "md-pre-head" }, el("span", { class: "md-lang", text: lang || "text" }), copyButton(body, "Copy the code")),
    el("pre", { tabindex: "0" }, code));
}

function list(lines, start, depth) {
  // Items at the first item's indent; deeper lines belong to the item above them.
  const first = ITEM.exec(lines[start]);
  const indent = first[1].length;
  const ordered = /\d/.test(first[2]);
  const node = el(ordered ? "ol" : "ul", { class: "md-list" });
  if (ordered && parseInt(first[2], 10) !== 1) node.setAttribute("start", String(parseInt(first[2], 10)));
  const strip = new RegExp(`^ {0,${indent + 4}}`);
  let i = start;
  while (i < lines.length) {
    const match = ITEM.exec(lines[i]);
    if (!match || match[1].length !== indent || /\d/.test(match[2]) !== ordered) break;
    const body = [match[3]];
    i++;
    while (i < lines.length && lines[i].trim() && !(ITEM.test(lines[i]) && ITEM.exec(lines[i])[1].length <= indent)) {
      body.push(lines[i].replace(strip, ""));
      i++;
    }
    const task = /^\[([ xX])\]\s+/.exec(body[0]);
    const li = el("li");
    if (task) {
      body[0] = body[0].slice(task[0].length);
      li.append(el("input", { type: "checkbox", disabled: true, checked: task[1] !== " ", "aria-label": task[1] !== " " ? "done" : "not done" }), " ");
    }
    const children = blocks(body, depth + 1);
    // A one-paragraph item renders inline, without a <p>.
    if (children.length === 1 && children[0].tagName === "P") li.append(...children[0].childNodes);
    else li.append(...children);
    node.append(li);
    if (i < lines.length && !lines[i].trim() && ITEM.test(lines[i + 1] ?? "") && ITEM.exec(lines[i + 1])[1].length === indent) i++;
  }
  return { node, next: i };
}

function table(head, align, rows) {
  // Columns past MAX_COLUMNS join the last one, so a hostile header cannot make rows × columns cells.
  const fit = (row) => (row.length > MAX_COLUMNS ? [...row.slice(0, MAX_COLUMNS - 1), row.slice(MAX_COLUMNS - 1).join(" | ")] : row);
  const header = fit(head);
  const cell = (tag, text, index) => {
    const node = el(tag, {}, inline(text));
    if (align[index]) node.classList.add(`md-${align[index]}`);
    return node;
  };
  return el("div", { class: "md-table" }, el("table", {},
    el("thead", {}, el("tr", {}, header.map((text, index) => cell("th", text, index)))),
    el("tbody", {}, rows.map((row) => {
      const values = fit(row);
      return el("tr", {}, header.map((_, index) => cell("td", values[index] ?? "", index)));
    }))));
}

/** Lines of Markdown to block nodes. A fence left open (a reply still streaming) renders as code so far. */
export function blocks(lines, depth = 0) {
  const out = [];
  let i = 0;
  let para = [];
  const flush = () => {
    if (para.length) out.push(el("p", {}, inline(para.join("\n"))));
    para = [];
  };
  const nested = depth < MAX_DEPTH;
  while (i < lines.length) {
    const line = lines[i];
    const fence = fenceOf(line);
    if (fence) {
      flush();
      const close = closerOf(fence.marker);
      const body = [];
      i++;
      while (i < lines.length && !close.test(lines[i])) body.push(lines[i++]);
      const open = i >= lines.length;
      out.push(codeBlock(fence.lang, body.join("\n"), open));
      i++;
      continue;
    }
    if (!line.trim()) {
      flush();
      i++;
      continue;
    }
    const heading = headingOf(line);
    if (heading) {
      flush();
      // Reply headings sit under the page's own: h1-h2 become h3, and so on.
      out.push(el(`h${Math.min(6, heading.level + 2)}`, { class: "md-h" }, inline(heading.text)));
      i++;
      continue;
    }
    if (isRule(line)) {
      flush();
      out.push(el("hr"));
      i++;
      continue;
    }
    if (nested && QUOTE.test(line)) {
      flush();
      const body = [];
      while (i < lines.length && QUOTE.test(lines[i])) body.push(QUOTE.exec(lines[i++])[1]);
      out.push(el("blockquote", {}, blocks(body, depth + 1)));
      continue;
    }
    if (nested && ITEM.test(line) && (!para.length || /^\s*([-*+]|1[.)])\s/.test(line))) {
      flush();
      const { node, next } = list(lines, i, depth);
      out.push(node);
      i = next;
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && isSeparator(lines[i + 1])) {
      flush();
      const head = cells(line);
      const align = cells(lines[i + 1]).map((c) => (c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : null));
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      out.push(table(head, align, rows));
      continue;
    }
    para.push(line);
    i++;
  }
  flush();
  return out;
}

/** Markdown text to a fragment. */
export function render(text) {
  const fragment = document.createDocumentFragment();
  fragment.append(...blocks(String(text ?? "").replace(/\r\n?/g, "\n").split("\n")));
  return fragment;
}

// ---- streaming ----

const ANY_FENCE = /^\s*(`{3,}|~{3,})/;

/**
 * For a reply that only grows: a function of the text so far that returns the offset up to which it ends in
 * finished blocks (just after the last blank line outside a code fence). That part renders the same on its own, so a
 * streaming reply renders it once and only the rest again on each update. Each call reads only the new lines.
 * A fence at any indent counts, so a code block is never cut; a list that goes on after a blank line may show as two
 * until the reply is rendered whole at the end.
 */
export function settled() {
  let read = 0;
  let end = 0;
  let fence = null;
  return (text) => {
    for (let nl = text.indexOf("\n", read); nl >= 0; nl = text.indexOf("\n", read)) {
      const line = text.slice(read, nl);
      read = nl + 1;
      if (fence) {
        if (fence.test(line)) fence = null;
        continue;
      }
      const open = ANY_FENCE.exec(line);
      if (open) fence = new RegExp(`^\\s*${open[1][0]}{${open[1].length},}\\s*$`);
      else if (!line.trim()) end = read;
    }
    return end;
  };
}
