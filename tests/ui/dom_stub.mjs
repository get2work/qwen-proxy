// A small DOM stand-in for running the dashboard's modules under Node's test runner: enough of Node, Element,
// Text, DocumentFragment, events, simple selectors, FileReader and storage for markdown.js, highlight.js,
// attachments.js and chat.js. Import it before any dashboard module (it installs the globals they read).

const VOID = new Set(["input", "img", "br", "hr", "meta", "link"]);
const failing = new Set();

/** Makes document.createElement(tag) throw until cleared: how a test makes the renderer fail on purpose. */
export function failOn(tag) {
  failing.add(tag);
}

export function clearFailures() {
  failing.clear();
}

export class Event {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.defaultPrevented = false;
    this.target = null;
    Object.assign(this, init);
  }

  preventDefault() {
    this.defaultPrevented = true;
  }

  stopPropagation() {
    this.stopped = true;
  }
}

class NodeBase {
  constructor(nodeType) {
    this.nodeType = nodeType;
    this.parentNode = null;
    this.childNodes = [];
    this.listeners = new Map();
  }

  get firstChild() {
    return this.childNodes[0] ?? null;
  }

  get lastChild() {
    return this.childNodes.at(-1) ?? null;
  }

  get nextSibling() {
    const siblings = this.parentNode?.childNodes;
    return siblings ? siblings[siblings.indexOf(this) + 1] ?? null : null;
  }

  get previousSibling() {
    const siblings = this.parentNode?.childNodes;
    return siblings ? siblings[siblings.indexOf(this) - 1] ?? null : null;
  }

  get parentElement() {
    return this.parentNode instanceof ElementNode ? this.parentNode : null;
  }

  get isConnected() {
    let node = this;
    while (node.parentNode) node = node.parentNode;
    return node === document;
  }

  get textContent() {
    return this.childNodes.map((child) => child.textContent).join("");
  }

  set textContent(value) {
    this.replaceChildren();
    if (value !== "" && value !== null && value !== undefined) this.appendChild(new TextNode(String(value)));
  }

  insertBefore(node, ref) {
    if (node instanceof FragmentNode) {
      for (const child of [...node.childNodes]) this.insertBefore(child, ref);
      return node;
    }
    if (node === ref) return node;
    node.parentNode?.removeChild(node);
    const at = ref ? this.childNodes.indexOf(ref) : -1;
    if (at < 0) this.childNodes.push(node);
    else this.childNodes.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }

  appendChild(node) {
    return this.insertBefore(node, null);
  }

  removeChild(node) {
    const at = this.childNodes.indexOf(node);
    if (at >= 0) this.childNodes.splice(at, 1);
    node.parentNode = null;
    return node;
  }

  replaceChild(node, old) {
    this.insertBefore(node, old);
    return this.removeChild(old);
  }

  #nodes(items) {
    return items.map((item) => (item instanceof NodeBase ? item : new TextNode(String(item))));
  }

  append(...items) {
    for (const node of this.#nodes(items)) this.appendChild(node);
  }

  prepend(...items) {
    const first = this.firstChild;
    for (const node of this.#nodes(items)) this.insertBefore(node, first);
  }

  replaceChildren(...items) {
    for (const child of [...this.childNodes]) this.removeChild(child);
    this.append(...items);
  }

  remove() {
    this.parentNode?.removeChild(this);
  }

  replaceWith(...items) {
    const parent = this.parentNode;
    if (!parent) return;
    for (const node of this.#nodes(items)) parent.insertBefore(node, this);
    this.remove();
  }

  after(...items) {
    const parent = this.parentNode;
    const next = this.nextSibling;
    for (const node of this.#nodes(items)) parent.insertBefore(node, next);
  }

  contains(node) {
    for (let at = node; at; at = at.parentNode) if (at === this) return true;
    return false;
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  removeEventListener(type, fn) {
    const list = this.listeners.get(type) ?? [];
    const at = list.indexOf(fn);
    if (at >= 0) list.splice(at, 1);
  }

  dispatchEvent(event) {
    event.target ??= this;
    for (let node = this; node; node = event.bubbles ? node.parentNode : null) {
      for (const fn of [...(node.listeners.get(event.type) ?? [])]) fn.call(node, event);
      if (event.stopped) break;
    }
    return !event.defaultPrevented;
  }
}

class TextNode extends NodeBase {
  constructor(data) {
    super(3);
    this.data = data;
  }

  get textContent() {
    return this.data;
  }

  set textContent(value) {
    this.data = String(value);
  }

  appendData(text) {
    this.data += text;
  }
}

class FragmentNode extends NodeBase {
  constructor() {
    super(11);
  }
}

class ClassList {
  constructor(node) {
    this.node = node;
  }

  #list() {
    return (this.node.getAttribute("class") ?? "").split(/\s+/).filter(Boolean);
  }

  contains(name) {
    return this.#list().includes(name);
  }

  add(...names) {
    this.node.setAttribute("class", [...new Set([...this.#list(), ...names])].join(" "));
  }

  remove(...names) {
    this.node.setAttribute("class", this.#list().filter((name) => !names.includes(name)).join(" "));
  }

  toggle(name, force) {
    const on = force === undefined ? !this.contains(name) : Boolean(force);
    if (on) this.add(name);
    else this.remove(name);
    return on;
  }

  [Symbol.iterator]() {
    return this.#list()[Symbol.iterator]();
  }
}

// Compound selectors (tag, .class, #id, [attr], [attr=value]) joined by spaces (descendants) and commas.
function compile(selector) {
  return selector.split(",").map((part) => part.trim().split(/\s+/).map((compound) => {
    const tests = [];
    const pattern = /([a-zA-Z][\w-]*)|\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:=['"]?([^'"\]]*)['"]?)?\]/gy;
    let match;
    while (pattern.lastIndex < compound.length && (match = pattern.exec(compound))) {
      const [, tag, cls, id, attr, value] = match;
      if (tag) tests.push((n) => n.localName === tag.toLowerCase());
      else if (cls) tests.push((n) => n.classList.contains(cls));
      else if (id) tests.push((n) => n.getAttribute("id") === id);
      else tests.push((n) => (value === undefined ? n.hasAttribute(attr) : n.getAttribute(attr) === value));
    }
    if (pattern.lastIndex !== compound.length) throw new Error(`dom_stub: unsupported selector ${selector}`);
    return (node) => tests.every((test) => test(node));
  }));
}

function matchesChain(node, chain, root) {
  if (!chain.at(-1)(node)) return false;
  let at = chain.length - 2;
  for (let up = node.parentNode; at >= 0 && up && up !== root; up = up.parentNode) {
    if (up instanceof ElementNode && chain[at](up)) at--;
  }
  return at < 0;
}

const REFLECTED = { id: "id", className: "class", title: "title", type: "type", href: "href", src: "src", alt: "alt" };

class ElementNode extends NodeBase {
  constructor(tag, namespaceURI = null) {
    super(1);
    this.localName = namespaceURI ? tag : tag.toLowerCase();
    this.tagName = namespaceURI ? tag : tag.toUpperCase();
    this.namespaceURI = namespaceURI;
    this.attributes = new Map();
    this.classList = new ClassList(this);
    this.dataset = {};
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = "";
    this.open = false;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.files = [];
    for (const [prop, attr] of Object.entries(REFLECTED)) {
      Object.defineProperty(this, prop, {
        get: () => this.getAttribute(attr) ?? "",
        set: (value) => this.setAttribute(attr, String(value)),
      });
    }
  }

  setAttribute(name, value) {
    this.attributes.set(String(name).toLowerCase(), String(value));
    if (name.startsWith("data-")) this.dataset[name.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = String(value);
  }

  getAttribute(name) {
    return this.attributes.get(String(name).toLowerCase()) ?? null;
  }

  hasAttribute(name) {
    return this.attributes.has(String(name).toLowerCase());
  }

  removeAttribute(name) {
    this.attributes.delete(String(name).toLowerCase());
  }

  get tabIndex() {
    return Number(this.getAttribute("tabindex") ?? -1);
  }

  set tabIndex(value) {
    this.setAttribute("tabindex", String(value));
  }

  get children() {
    return this.childNodes.filter((child) => child instanceof ElementNode);
  }

  // Of a <select>.
  get options() {
    return this.querySelectorAll("option");
  }

  get childElementCount() {
    return this.children.length;
  }

  get firstElementChild() {
    return this.children[0] ?? null;
  }

  get innerText() {
    return this.textContent;
  }

  *descendants() {
    for (const child of this.childNodes) {
      if (child instanceof ElementNode) {
        yield child;
        yield* child.descendants();
      }
    }
  }

  querySelectorAll(selector) {
    const chains = compile(selector);
    return [...this.descendants()].filter((node) => chains.some((chain) => matchesChain(node, chain, this)));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  closest(selector) {
    const chains = compile(selector);
    for (let node = this; node instanceof ElementNode; node = node.parentNode) {
      if (chains.some((chain) => matchesChain(node, chain, null))) return node;
    }
    return null;
  }

  focus() {
    document.activeElement = this;
  }

  blur() {
    if (document.activeElement === this) document.activeElement = document.body;
  }

  click() {
    if (!this.disabled) this.dispatchEvent(new Event("click", { bubbles: true }));
  }

  select() {}

  scrollIntoView() {}

  getBoundingClientRect() {
    return { top: 0, left: 0, width: 0, height: 0, right: 0, bottom: 0 };
  }

  showModal() {
    this.open = true;
    this.setAttribute("open", ""); // for dialog[open]
  }

  // <canvas>, for image thumbnails.
  getContext() {
    return { drawImage() {} };
  }

  toDataURL() {
    return "data:image/png;base64,dGh1bWI=";
  }

  close() {
    this.open = false;
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  }
}

class DocumentNode extends NodeBase {
  constructor() {
    super(9);
    this.documentElement = new ElementNode("html");
    this.body = new ElementNode("body");
    this.appendChild(this.documentElement);
    this.documentElement.appendChild(this.body);
    this.activeElement = this.body;
    this.hidden = false;
  }

  createElement(tag) {
    if (failing.has(String(tag).toLowerCase())) throw new Error(`dom_stub: createElement(${tag}) made to fail`);
    return new ElementNode(tag);
  }

  createElementNS(namespaceURI, tag) {
    return new ElementNode(tag, namespaceURI);
  }

  createTextNode(text) {
    return new TextNode(String(text));
  }

  createDocumentFragment() {
    return new FragmentNode();
  }

  querySelector(selector) {
    return this.documentElement.querySelector(selector);
  }

  querySelectorAll(selector) {
    return this.documentElement.querySelectorAll(selector);
  }

  getElementById(id) {
    return this.querySelector(`#${id}`);
  }
}

/** A file the page could be given: name, size, type and the text it reads as. */
export class FakeFile {
  constructor(name, text, type = "", size = null) {
    this.name = name;
    this.text = text;
    this.type = type;
    this.size = size ?? Buffer.byteLength(text);
  }
}

// An <img> that always loads, 640 x 480.
class FakeImage {
  set src(url) {
    this.url = url;
    this.naturalWidth = 640;
    this.naturalHeight = 480;
    setTimeout(() => this.onload?.(), 0);
  }

  get src() {
    return this.url;
  }
}

class FakeFileReader {
  readAsDataURL(file) {
    setTimeout(() => {
      if (this.aborted) return;
      this.result = `data:${file.type || "application/octet-stream"};base64,${Buffer.from(file.text).toString("base64")}`;
      this.onprogress?.({ loaded: file.size });
      this.onload?.();
    }, 0);
  }

  abort() {
    this.aborted = true;
    this.onabort?.();
  }
}

/** Escaped markup of a node, attributes in the order set: enough to see what a renderer built. */
export function html(node) {
  if (node instanceof TextNode) return node.data.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  if (!(node instanceof ElementNode)) return node.childNodes.map(html).join("");
  const attrs = [...node.attributes].map(([name, value]) => ` ${name}="${value.replace(/&/g, "&amp;").replace(/"/g, "&quot;")}"`).join("");
  const inner = node.childNodes.map(html).join("");
  return VOID.has(node.localName) ? `<${node.localName}${attrs}>` : `<${node.localName}${attrs}>${inner}</${node.localName}>`;
}

/** Every element under `node`, the node itself included when it is one. */
export function elements(node) {
  const out = node instanceof ElementNode ? [node] : [];
  for (const child of node.childNodes) out.push(...elements(child));
  return out;
}

export function depth(node) {
  let most = 0;
  const stack = [[node, 0]];
  while (stack.length) {
    const [at, level] = stack.pop();
    most = Math.max(most, level);
    for (const child of at.childNodes) stack.push([child, level + 1]);
  }
  return most;
}

const document = new DocumentNode();
const storage = new Map();
Object.assign(globalThis, {
  document,
  Node: NodeBase,
  Element: ElementNode,
  Text: TextNode,
  DocumentFragment: FragmentNode,
  FileReader: FakeFileReader,
  Image: FakeImage,
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  getSelection: () => "",
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  localStorage: {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  },
});
