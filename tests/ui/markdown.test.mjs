// markdown.js on crafted model output: links, injection attempts, hostile fences, emphasis, nesting and cost.
import { test } from "node:test";
import assert from "node:assert/strict";
import { html, elements, depth } from "./dom_stub.mjs";
import { load, timed } from "./assets.mjs";

const { render, settled } = await load("markdown.js");

const tags = (node) => elements(node).map((e) => e.localName);
const links = (node) => elements(node).filter((e) => e.localName === "a");
const text = (node) => node.textContent;

// What a reply may never produce, however it is written.
const BAD_TAGS = new Set(["script", "img", "iframe", "object", "embed", "style", "link", "form", "svg", "math", "base", "meta"]);
function assertInert(fragment) {
  for (const node of elements(fragment)) {
    // The copy button's icon is the page's own SVG.
    if (node.closest("button")) continue;
    assert.ok(!BAD_TAGS.has(node.localName), `no <${node.localName}>: ${html(fragment).slice(0, 200)}`);
    for (const [name] of node.attributes) {
      assert.ok(!/^on/i.test(name) && !["style", "srcdoc", "src", "formaction"].includes(name), `attribute ${name} on <${node.localName}>`);
    }
    if (node.localName === "a") {
      assert.match(node.getAttribute("href"), /^(https?:\/\/|mailto:)/i);
      assert.deepEqual([...node.attributes.keys()].sort(), ["href", "rel", "target"]);
      assert.equal(node.getAttribute("rel"), "noopener noreferrer");
    }
  }
}

// ---- finding 1: bare URLs recursed forever ----

test("a bare URL becomes one link, trailing punctuation left out", () => {
  const out = render("See https://example.com/docs for more.");
  assert.deepEqual(links(out).map((a) => [a.getAttribute("href"), a.textContent]), [["https://example.com/docs", "https://example.com/docs"]]);
  assert.equal(text(out), "See https://example.com/docs for more.");
});

// [source, href, the tag the link sits in or null]: markers and punctuation around a bare URL stay out of its href.
const URL_EDGES = [
  ["**https://example.com/a**", "https://example.com/a", "strong"],
  ["*https://example.com/a*", "https://example.com/a", "em"],
  ["_https://example.com/a_", "https://example.com/a", "em"],
  ["~~https://example.com/a~~", "https://example.com/a", "s"],
  ["**https://example.com/a**.", "https://example.com/a", "strong"],
  ["See https://example.com/a.", "https://example.com/a", null],
  ["See https://example.com/a, then", "https://example.com/a", null],
  ["见 https://example.com/a。", "https://example.com/a", null],
  ["链接 https://example.com/a，然后打开", "https://example.com/a", null],
  ["(see https://example.com/a)", "https://example.com/a", null],
  ["[see https://example.com/a]", "https://example.com/a", null],
  ["「https://example.com/a」", "https://example.com/a", null],
  ["（https://example.com/a）", "https://example.com/a", null],
  ["\"https://example.com/a\"", "https://example.com/a", null],
  ["'https://example.com/a'", "https://example.com/a", null],
  ["“https://example.com/a”", "https://example.com/a", null],
  ["https://en.wikipedia.org/wiki/Foo_(bar)", "https://en.wikipedia.org/wiki/Foo_(bar)", null],
  ["https://example.com/q?a=(1)&b=[2].", "https://example.com/q?a=(1)&b=[2]", null],
];

for (const [source, href, wrapper] of URL_EDGES) {
  test(`a bare URL's edges: ${source}`, () => {
    const out = render(source);
    const [a, ...more] = links(out);
    assert.equal(more.length, 0);
    assert.equal(a?.getAttribute("href"), href);
    assert.equal(a.textContent, href);
    assert.equal(a.parentNode.localName, wrapper ?? "p");
    // Only the markers are gone from the text: the punctuation around the URL is still shown.
    assert.equal(text(out), wrapper ? source.replace(/^[*_~]+|[*_~]+(?=\.?$)/g, "") : source);
  });
}

test("a URL that is only punctuation after the // is not a link", () => {
  for (const source of ["http://. x", "https://** x", "https://)", "see http://。"]) {
    assert.equal(links(render(source)).length, 0, source);
    assert.equal(text(render(source)), source, source);
  }
});

test("autolinks and a link whose text is its URL are linked once", () => {
  for (const source of ["<https://example.com>", "[https://example.com](https://example.com)", "https://example.com"]) {
    const out = render(source);
    assert.deepEqual(links(out).map((a) => a.getAttribute("href")), ["https://example.com"], source);
    assert.equal(links(out)[0].textContent, "https://example.com", source);
    assert.equal(links(out)[0].childElementCount, 0, source);
  }
});

test("a link's text keeps its inline markup but no link inside it", () => {
  const out = render("[**bold** and `code` https://inner.example](https://a.example/x)");
  const [a] = links(out);
  assert.equal(links(out).length, 1);
  assert.equal(a.getAttribute("href"), "https://a.example/x");
  assert.deepEqual(tags(a), ["a", "strong", "code"]);
  assert.equal(a.textContent, "bold and code https://inner.example");
});

test("mailto links work and other links keep their text and target as text", () => {
  assert.equal(links(render("[mail](mailto:a@example.com)"))[0].getAttribute("href"), "mailto:a@example.com");
  const out = render("[docs](ftp://example.com/x)");
  assert.equal(links(out).length, 0);
  assert.equal(text(out), "docs (ftp://example.com/x)");
});

// ---- injection attempts (the reviewer's list) ----

const ATTACKS = {
  "img onerror": "<img src=x onerror=alert(1)>",
  script: "<script>window.__pwn=1</script>",
  "js link": "[x](javascript:alert(1))",
  "js link case": "[x](JaVaScRiPt:alert(1))",
  "data link": "[x](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)",
  vbscript: "[x](vbscript:msgbox(1))",
  "attr break": "[x](https://a.example/\"onmouseover=\"alert(1))",
  "autolink js": "<javascript:alert(1)>",
  "autolink attr": "<https://a.example/\"onclick=\"alert(1)>",
  "nested link": "[[x](javascript:alert(1))](https://a.example)",
  "https then js": "[x](https://a.example/#javascript:alert(1))",
  "fence lang html": "```<img/src=x/onerror=alert(1)>\ncode\n```",
  table: "| <img src=x onerror=alert(1)> | b |\n|---|---|\n| [x](javascript:1) | <b>y</b> |",
  "heading html": "# <svg onload=alert(1)>",
  "quote html": "> <iframe src=javascript:alert(1)>",
  "list html": "- <a href=javascript:alert(1)>x</a>\n- [y](javascript:alert(2))",
  "code span html": "`<script>alert(1)</script>`",
};

for (const [name, source] of Object.entries(ATTACKS)) {
  test(`injection attempt stays text: ${name}`, () => {
    const out = render(source);
    assertInert(out);
  });
}

test("unsafe link targets are shown as text, never as href", () => {
  for (const scheme of ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:msgbox(1)"]) {
    const out = render(`[x](${scheme})`);
    assert.equal(links(out).length, 0, scheme);
    assert.ok(text(out).includes(scheme.slice(0, 10)), scheme);
  }
});

test("an attribute break in a URL stays inside the href value", () => {
  const [a] = links(render("[x](https://a.example/\"onmouseover=\"alert(1))"));
  assert.equal(a.getAttribute("href"), "https://a.example/\"onmouseover=\"alert(1");
  assert.deepEqual([...a.attributes.keys()].sort(), ["href", "rel", "target"]);
});

test("table cells hold text and safe links only", () => {
  const out = render("| <img src=x onerror=alert(1)> | b |\n|---|:---:|\n| [x](javascript:1) | [ok](https://ok.example) |");
  assert.deepEqual(elements(out).filter((e) => e.localName === "th").map((e) => e.textContent), ["<img src=x onerror=alert(1)>", "b"]);
  const cells = elements(out).filter((e) => e.localName === "td");
  assert.equal(cells[0].textContent, "x (javascript:1)");
  assert.equal(cells[1].classList.contains("md-center"), true);
  assert.deepEqual(links(out).map((a) => a.getAttribute("href")), ["https://ok.example"]);
});

// ---- finding 3: fences tagged with inherited property names ----

for (const lang of ["constructor", "__proto__", "toString", "valueOf", "hasOwnProperty", "prototype"]) {
  test(`a fence tagged ${lang} renders as plain code`, () => {
    const out = render(`Here:\n\n\`\`\`${lang}\nx = 1\n\`\`\``);
    const code = elements(out).find((e) => e.localName === "code");
    assert.equal(code.textContent, "x = 1");
    assert.equal(code.childElementCount, 0);
  });
}

test("a fence's language is its info string's first word, and junk is no language", () => {
  const out = render("```python title=\"x.py\"\nprint(1)\n```\n\n```<img/src=x>\ncode\n```");
  const codes = elements(out).filter((e) => e.localName === "code");
  assert.equal(codes[0].dataset.lang, "python");
  assert.ok(codes[0].childElementCount > 0, "python is coloured");
  assert.equal(codes[1].dataset.lang, undefined);
  assert.equal(codes[1].textContent, "code");
});

// ---- emphasis ----

test("strong, em, strike and code spans", () => {
  const out = render("**a** *b* ~~c~~ __d__ _e_ `f` ``g ` h``");
  assert.equal(html(out), "<p><strong>a</strong> <em>b</em> <s>c</s> <strong>d</strong> <em>e</em> "
    + "<code class=\"md-code\">f</code> <code class=\"md-code\">g ` h</code></p>");
});

test("nested and overlapping emphasis nests properly", () => {
  assert.equal(html(render("***x***")), "<p><em><strong>x</strong></em></p>");
  assert.equal(html(render("**a *b* c**")), "<p><strong>a <em>b</em> c</strong></p>");
  assert.equal(html(render("*a **b* c**")), "<p><em>a <em><em>b</em> c</em></em></p>");
  const out = render("*a **b* c** _d *e_ f*");
  assert.equal(text(out).replace(/[*_]/g, ""), "a b c d e f");
  for (const node of elements(out)) assert.ok(["p", "em", "strong"].includes(node.localName));
});

test("unclosed and intraword delimiters stay text", () => {
  assert.equal(html(render("**a")), "<p>**a</p>");
  assert.equal(html(render("a ** b")), "<p>a ** b</p>");
  assert.equal(html(render("snake_case_name and 2*3*4")), "<p>snake_case_name and 2<em>3</em>4</p>");
  assert.equal(html(render("x ~~~a~~~ and ~b~")), "<p>x ~~~a~~~ and ~b~</p>");
  assert.equal(html(render("`unclosed and **bold**")), "<p>`unclosed and <strong>bold</strong></p>");
});

test("emphasis does not cross a link's edge", () => {
  const out = render("*a [b* c](https://x.example) d*");
  assert.equal(html(out), "<p><em>a <a href=\"https://x.example\" target=\"_blank\" rel=\"noopener noreferrer\">b* c</a> d</em></p>");
});

// ---- nesting and size ----

test("deep quotes, lists and emphasis are capped, with the text kept", () => {
  const quote = render(">".repeat(6000) + " x");
  assert.ok(elements(quote).filter((e) => e.localName === "blockquote").length <= 16);
  assert.ok(text(quote).endsWith(" x"));
  const list = render(Array.from({ length: 3000 }, (_, i) => `${" ".repeat(i)}- a${i}`).join("\n"));
  assert.ok(elements(list).filter((e) => e.localName === "ul").length <= 17);
  assert.ok(text(list).includes("a2999"));
  const strong = render("**".repeat(3000) + "x" + "**".repeat(3000));
  assert.ok(depth(strong) < 40, `depth ${depth(strong)}`);
  assert.ok(text(strong).includes("x"));
});

test("very long lines render whole", () => {
  // [source, what must show]: lines built to make a backtracking pattern take quadratic time.
  for (const [line, shown] of [["a".repeat(300_000), "a".repeat(300_000)], [`# ${" ".repeat(50_000)}x`, "x"],
    [`\`\`\`${" ".repeat(50_000)}x\ny`, "y"], [`-${" ".repeat(50_000)}x`, "x"], [`| a |\n|${" ".repeat(50_000)}x`, "x"],
    [`> ${"word ".repeat(40_000)}`, "word ".repeat(40_000).trimEnd()], [`#${"#".repeat(50_000)}`, "#".repeat(50_001)]]) {
    let out;
    const ms = timed(() => {
      out = render(line);
    });
    assert.ok(ms < 1000, `${line.slice(0, 12)}...: ${Math.round(ms)} ms`);
    assert.ok(text(out).includes(shown), `${line.slice(0, 12)}... shows its text`);
  }
});

// ---- finding 7: cost linear in the reply ----

const SLOW = {
  "open strong x60k": "**a ".repeat(60000),
  "open strike x60k": "~~a ".repeat(60000),
  "underscore x60k": "_a ".repeat(60000),
  "brackets x60k": "[a".repeat(60000),
  "lone brackets x20k": "[".repeat(20000),
  "backtick runs": "``a ".repeat(30000) + "`b",
  "autolink opens": "<https://".repeat(20000),
  "bare url dots": `http://${".".repeat(3000)} `.repeat(60),
  "link tails": "[a](".repeat(30000),
};

for (const [name, source] of Object.entries(SLOW)) {
  test(`linear time: ${name}`, () => {
    let out;
    const ms = timed(() => {
      out = render(source);
    });
    assert.ok(ms < 1000, `${Math.round(ms)} ms`);
    assert.ok(text(out).length > 0);
  });
}

test("the reviewer's open-emphasis inputs keep every character", () => {
  for (const source of ["**a ".repeat(60000), "~~a ".repeat(60000)]) {
    const out = render(source);
    assert.ok(text(out).trimEnd() === source.trimEnd(), "every character is kept");
    assert.deepEqual(new Set(tags(out)), new Set(["p"]));
  }
});

// ---- blocks keep their old shape ----

test("headings, lists, tasks, rules, quotes and tables", () => {
  const out = render("# Title #\n## C#\n\n- [x] done\n- [ ] todo\n\n3. three\n4. four\n\n---\n\n> quoted\n\n| a | b |\n|--:|---|\n| 1 | 2 |");
  assert.deepEqual(elements(out).filter((e) => /^h\d$/.test(e.localName)).map((e) => [e.localName, e.textContent]), [["h3", "Title"], ["h4", "C#"]]);
  const boxes = elements(out).filter((e) => e.localName === "input");
  assert.deepEqual(boxes.map((b) => b.checked), [true, false]);
  assert.equal(elements(out).find((e) => e.localName === "ol").getAttribute("start"), "3");
  assert.ok(tags(out).includes("hr"));
  assert.equal(elements(out).find((e) => e.localName === "blockquote").textContent, "quoted");
  assert.ok(elements(out).find((e) => e.localName === "th").classList.contains("md-right"));
});

test("an open fence (a reply still streaming) renders as code so far", () => {
  const out = render("text\n\n```js\nlet a = 1;");
  const pre = elements(out).find((e) => e.classList.contains("md-pre"));
  assert.ok(pre.classList.contains("is-open"));
  assert.equal(elements(pre).find((e) => e.localName === "code").textContent, "let a = 1;");
});

// ---- streaming: where a growing reply can be cut ----

test("settled() cuts after blank lines outside fences, reading only new lines", () => {
  const cut = settled();
  assert.equal(cut("one"), 0);
  assert.equal(cut("one\n\ntwo"), 5);
  assert.equal(cut("one\n\ntwo\n```\ncode\n\nmore"), 5, "never inside a fence");
  assert.equal(cut("one\n\ntwo\n```\ncode\n\nmore\n```\n\nafter"), "one\n\ntwo\n```\ncode\n\nmore\n```\n\n".length);
  assert.equal(cut("one\n\ntwo\n```\ncode\n\nmore\n```\n\nafter\n  ~~~\nx\n\n"), "one\n\ntwo\n```\ncode\n\nmore\n```\n\n".length,
    "an indented fence counts too");
});

test("settled parts render the same as the whole for paragraphs, code, quotes and tables", () => {
  const reply = "Intro with **bold**.\n\n```python\nx = 1\n\ny = 2\n```\n\n> quote\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nEnd.";
  const cut = settled();
  let at = 0;
  const parts = [];
  for (let n = 1; n <= reply.length; n++) {
    const end = cut(reply.slice(0, n));
    if (end > at) {
      parts.push(reply.slice(at, end));
      at = end;
    }
  }
  parts.push(reply.slice(at));
  assert.equal(parts.map((part) => html(render(part))).join(""), html(render(reply)));
});
