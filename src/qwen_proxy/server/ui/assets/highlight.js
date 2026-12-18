// Syntax colours for code blocks in chat replies. A small tokenizer per language family turns the code into spans
// whose text is set as text nodes, so nothing the model wrote is ever parsed as markup. Unknown languages, and code
// too long to be worth it, stay plain. Every rule either consumes what it tried or fails at once, so the cost stays
// linear in the code (a rule that scans ahead and then fails at every position would make it quadratic).

import { el } from "./dom.js";

const MAX_CHARS = 60000;

const words = (text) => new Set(text.split(" "));

const C_LIKE = words("if else for while do switch case default break continue return goto try catch finally throw throws "
  + "new delete class struct enum union interface extends implements public private protected static const final "
  + "virtual override abstract void var let function async await yield import export from as package namespace using "
  + "typedef typename template auto int long short char float double bool boolean byte unsigned signed sizeof typeof "
  + "instanceof in of this super self fn impl trait pub mut match mod use crate where loop move ref dyn go defer chan "
  + "select func map type range fallthrough val fun object when is lateinit");
const LITERALS = words("true false null undefined None True False nil NaN Infinity");
const PYTHON = words("and as assert async await break class continue def del elif else except finally for from global "
  + "if import in is lambda nonlocal not or pass raise return try while with yield match case print");
const SHELL = words("if then else elif fi for while until do done case esac in function return local export readonly "
  + "set unset shift exit echo cd source alias declare eval exec trap");
const SQL = words("select from where and or not insert into values update set delete create table drop alter add "
  + "primary key foreign references index join left right inner outer full on group by order having limit offset "
  + "distinct union all as is null like between exists case when then else end count sum avg min max");

const NUMBER = String.raw`\b(?:0[xX][\da-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?[a-zA-Z]*)\b`;
const DQ = String.raw`"(?:[^"\\\n]|\\.)*"?`;
const SQ = String.raw`'(?:[^'\\\n]|\\.)*'?`;
const BT = String.raw`\x60(?:[^\x60\\]|\\[\s\S])*\x60?`;
// The end of the code: `$` would be the end of a line under the m flag the ^ anchors need.
const END = String.raw`(?![\s\S])`;

// Each family: an ordered list of [kind, pattern]; "word" tokens are sorted by the keyword set afterwards.
// "plain" tokens are never coloured: they only consume a word so the rules before them are not retried inside it.
const FAMILIES = {
  __proto__: null,
  c: { rules: [["com", String.raw`\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|${END})`], ["str", `${BT}|${DQ}|${SQ}`], ["num", NUMBER], ["word", String.raw`[A-Za-z_$][\w$]*`]], keywords: C_LIKE },
  python: { rules: [["com", "#[^\\n]*"], ["str", String.raw`[rbfuRBFU]{0,2}(?:"""[\s\S]*?(?:"""|${END})|'''[\s\S]*?(?:'''|${END}))|${DQ}|${SQ}`], ["deco", String.raw`@[\w.]+`], ["num", NUMBER], ["word", String.raw`[A-Za-z_]\w*`]], keywords: PYTHON },
  shell: { rules: [["com", String.raw`(?:^|(?<=\s))#[^\n]*`], ["str", `${DQ}|${SQ}`], ["var", String.raw`\$\{[^}\n]*\}?|\$[\w@#?*!-]+`], ["num", NUMBER], ["word", String.raw`[A-Za-z_][\w-]*`]], keywords: SHELL },
  sql: { rules: [["com", String.raw`--[^\n]*|\/\*[\s\S]*?(?:\*\/|${END})`], ["str", SQ], ["num", NUMBER], ["word", String.raw`[A-Za-z_]\w*`]], keywords: SQL, fold: true },
  json: { rules: [["prop", String.raw`"(?:[^"\\\n]|\\.)*"(?=\s*:)`], ["str", DQ], ["num", String.raw`-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?`], ["word", String.raw`[A-Za-z_]\w*`]], keywords: new Set() },
  css: { rules: [["com", String.raw`\/\*[\s\S]*?(?:\*\/|${END})`], ["str", `${DQ}|${SQ}`], ["kw", String.raw`@[\w-]+`], ["prop", String.raw`-{0,2}[A-Za-z_][\w-]*(?=\s*:[^:{]*[;}\n])`], ["num", String.raw`#[\da-fA-F]{3,8}\b|-?\d*\.?\d+(?:%|[a-z]+)?`], ["word", String.raw`[A-Za-z_][\w-]*`], ["plain", String.raw`[\w-]+`]], keywords: new Set() },
  markup: { rules: [["com", String.raw`<!--[\s\S]*?(?:-->|${END})`], ["tag", String.raw`<\/?[\w:-]+|\/?>`], ["attr", String.raw`[\w:-]+(?==)`], ["str", `${DQ}|${SQ}`], ["plain", String.raw`[\w:-]+`]], keywords: new Set() },
  yaml: { rules: [["com", String.raw`(?:^|(?<=\s))#[^\n]*`], ["prop", String.raw`^[ \t]*(?:-[ \t]+)*[\w.-]+(?=[ \t]*:)`], ["str", `${DQ}|${SQ}`], ["num", NUMBER], ["word", String.raw`[A-Za-z_]\w*`], ["plain", String.raw`[\w.-]+`]], keywords: new Set() },
  diff: { lines: true },
};

// Keyed by the fence's language tag, which the model chose: no inherited keys (```constructor, ```__proto__).
const ALIASES = {
  __proto__: null,
  js: "c", javascript: "c", mjs: "c", cjs: "c", jsx: "c", ts: "c", typescript: "c", tsx: "c", java: "c", kotlin: "c", kt: "c",
  c: "c", h: "c", cpp: "c", "c++": "c", cc: "c", hpp: "c", cs: "c", csharp: "c", go: "c", golang: "c", rust: "c", rs: "c",
  swift: "c", scala: "c", dart: "c", php: "c", em: "c", zig: "c",
  py: "python", python: "python", python3: "python", rb: "python", ruby: "python",
  sh: "shell", bash: "shell", shell: "shell", zsh: "shell", console: "shell", ps1: "shell", powershell: "shell", pwsh: "shell", bat: "shell", cmd: "shell",
  sql: "sql", json: "json", jsonc: "json", json5: "json", css: "css", scss: "css", less: "css",
  html: "markup", xml: "markup", svg: "markup", vue: "markup", yaml: "yaml", yml: "yaml", toml: "yaml", ini: "yaml",
  diff: "diff", patch: "diff",
};

const compiled = new Map();

function family(lang) {
  const name = ALIASES[String(lang ?? "").toLowerCase()];
  if (!name) return null;
  if (!compiled.has(name)) {
    const spec = FAMILIES[name];
    compiled.set(name, spec.lines ? spec : { ...spec, regex: new RegExp(spec.rules.map(([, source]) => `(${source})`).join("|"), "gm") });
  }
  return compiled.get(name);
}

function span(kind, text) {
  return el("span", { class: `tk-${kind}`, text });
}

function diffLines(code) {
  return code.split(/(?<=\n)/).map((line) => {
    if (/^(\+\+\+|---|@@)/.test(line)) return span("meta", line);
    if (line.startsWith("+")) return span("ins", line);
    if (line.startsWith("-")) return span("del", line);
    return document.createTextNode(line);
  });
}

/** `code` as nodes coloured for `lang`, or null when the language is unknown or the code too long. */
export function highlight(lang, code) {
  const spec = family(lang);
  if (!spec || !code || code.length > MAX_CHARS) return null;
  if (spec.lines) return diffLines(code);
  const out = [];
  let plain = "";
  let last = 0;
  const { regex, rules, keywords } = spec;
  regex.lastIndex = 0;
  for (let match = regex.exec(code); match; match = regex.exec(code)) {
    if (!match[0]) {
      regex.lastIndex++;
      continue;
    }
    plain += code.slice(last, match.index);
    last = match.index + match[0].length;
    const kind = rules[match.slice(1).findIndex((group) => group !== undefined)][0];
    let tone = kind === "plain" ? null : kind;
    if (kind === "word") {
      const word = spec.fold ? match[0].toLowerCase() : match[0];
      if (keywords.has(word)) tone = "kw";
      else if (LITERALS.has(match[0])) tone = "lit";
      else if (code[last] === "(") tone = "fn";
      else tone = null;
    }
    if (!tone) {
      plain += match[0];
      continue;
    }
    if (plain) out.push(document.createTextNode(plain));
    plain = "";
    out.push(span(tone, match[0]));
  }
  plain += code.slice(last);
  if (plain) out.push(document.createTextNode(plain));
  return out;
}
