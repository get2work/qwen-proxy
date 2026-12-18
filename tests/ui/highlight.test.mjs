// highlight.js: hostile language tags, comments over several lines, text kept, and cost on inputs built to backtrack.
import { test } from "node:test";
import assert from "node:assert/strict";
import { load, timed } from "./assets.mjs";

const { highlight } = await load("highlight.js");

const joined = (nodes) => nodes.map((node) => node.textContent).join("");
const spans = (nodes) => nodes.filter((node) => node.nodeType === 1).map((node) => [node.getAttribute("class"), node.textContent]);

test("language tags that name inherited properties are unknown languages", () => {
  for (const lang of ["constructor", "__proto__", "toString", "valueOf", "hasOwnProperty", "isPrototypeOf", "__defineGetter__"]) {
    assert.equal(highlight(lang, "x = 1"), null, lang);
  }
});

test("known languages colour, and every character of the code comes back", () => {
  const samples = {
    js: "const a = 'x'; // c\nfunction f() { return 0x1f + null; }\n/* one\ntwo */ let b = `t${a}`;",
    python: "@dec\ndef f(x):\n    \"\"\"doc\n    more\"\"\"\n    return x  # note",
    sh: "echo \"$HOME\" ${PATH} # c\nexport A=1",
    sql: "SELECT a FROM t WHERE b = 'x' -- c",
    json: "{\"a\": [1, 2.5e3, true, null], \"b\": \"s\"}",
    css: "@media x { .a { color: #fff; margin: -1.5em; } } /* c */",
    html: "<!-- c --><a href=\"x\" data-y='z'>text</a>",
    yaml: "- name: x # c\n  value: \"y\"\nkey: 3",
    diff: "--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n same",
  };
  for (const [lang, code] of Object.entries(samples)) {
    const nodes = highlight(lang, code);
    assert.ok(nodes && nodes.some((node) => node.nodeType === 1), lang);
    assert.equal(joined(nodes), code, lang);
  }
});

test("a block comment over several lines is one comment", () => {
  for (const [lang, code, comment] of [["js", "/* one\ntwo */\nlet a = 1;", "/* one\ntwo */"], ["css", "/* a\nb */ x", "/* a\nb */"],
    ["sql", "/* a\nb */ select", "/* a\nb */"], ["html", "<!-- a\nb --> <p>", "<!-- a\nb -->"], ["python", "'''a\nb''' + 1", "'''a\nb'''"]]) {
    const found = spans(highlight(lang, code)).find(([cls]) => cls === "tk-com" || cls === "tk-str");
    assert.deepEqual(found?.[1], comment, lang);
  }
});

test("an unclosed comment or string runs to the end", () => {
  assert.deepEqual(spans(highlight("js", "a /* open\nstill")).at(-1), ["tk-com", "/* open\nstill"]);
  assert.deepEqual(spans(highlight("sh", "echo ${open")).at(-1), ["tk-var", "${open"]);
});

// Each would take quadratic time if a rule scanned ahead and failed at every position (MAX_CHARS is 60 000).
const SLOW = {
  "css dash run": ["css", "-".repeat(59_000)],
  "css hyphenated word": ["css", "a-".repeat(29_000)],
  "yaml dash line": ["yaml", "-".repeat(59_000)],
  "html long word": ["html", "a".repeat(59_000)],
  "html words": ["html", "word ".repeat(11_000)],
  "shell open vars": ["sh", "${".repeat(29_000)],
  "js open strings": ["js", "\"\\".repeat(29_000)],
  "js open comments": ["js", "/*".repeat(29_000)],
  "python open triple quotes": ["python", "'''".repeat(19_000)],
  "json keys": ["json", "\"a\" ".repeat(14_000)],
};

for (const [name, [lang, code]] of Object.entries(SLOW)) {
  test(`linear time: ${name}`, () => {
    let nodes;
    const ms = timed(() => {
      nodes = highlight(lang, code);
    });
    assert.ok(ms < 1000, `${Math.round(ms)} ms`);
    assert.ok(joined(nodes) === code, "the code comes back whole");
  });
}

test("code over the limit stays plain", () => {
  assert.equal(highlight("js", "a".repeat(60_001)), null);
});
