// Chat attachments: the limits, reading picked, dropped and pasted files into data: URLs without holding up the page,
// and the chips that show them before and after sending. They live in the chat's memory only, never in storage.
// The CSP lets images come only from 'self' and data:, so thumbnails are small data: URLs drawn on a canvas; blob:
// object URLs would be refused.

import { el, setText, fmtBytes, plural } from "./dom.js";
import { icon } from "./icons.js";
import { openDialog } from "./dialog.js";

/** What the page checks before it reads a file, as the server's attachments.py does (MAX_FILE_BYTES,
    MAX_FILES_PER_MESSAGE for file parts, MAX_IMAGES, MAX_FILENAME_CHARS). The server checks again: a sixth file part
    is a 400, and of more than MAX_IMAGES images in one Qwen message it attaches the newest and names the others. */
export const MAX_FILE_BYTES = 20 * 1024 * 1024;
export const MAX_DOCUMENTS = 5;
export const MAX_IMAGES = 5;
const MAX_NAME_CHARS = 255;
export const LIMITS_TEXT = `${fmtBytes(MAX_FILE_BYTES)} each, up to ${MAX_DOCUMENTS} files and ${MAX_IMAGES} images per message`;
const ACCEPTED = "PDF, Word, Excel, PowerPoint, text or images";

const THUMB_PX = 160;
// Raster images go as image_url parts (Qwen reads them as pictures); everything else, SVG included, as a file part.
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"]);
const TEXT_TYPES = new Set(["application/json", "application/xml", "application/javascript", "application/x-javascript",
  "application/typescript", "application/x-sh", "application/sql", "application/yaml", "application/x-yaml",
  "application/toml", "application/x-ndjson", "image/svg+xml"]);
// For files the system gives no type (Windows has none for .md, .ts, .toml and many more). Keyed by a file's own
// extension, so nothing inherited: "x.constructor" has no type.
const BY_EXTENSION = {
  __proto__: null,
  txt: "text/plain", md: "text/markdown", markdown: "text/markdown", csv: "text/csv", tsv: "text/tab-separated-values",
  json: "application/json", jsonl: "application/x-ndjson", xml: "application/xml", html: "text/html", htm: "text/html",
  css: "text/css", js: "text/javascript", mjs: "text/javascript", cjs: "text/javascript", svg: "image/svg+xml",
  yaml: "application/yaml", yml: "application/yaml", toml: "application/toml", sh: "application/x-sh", sql: "application/sql",
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp", bmp: "image/bmp",
  pdf: "application/pdf",
};
const TEXT_EXTENSIONS = new Set(["txt", "md", "markdown", "rst", "csv", "tsv", "log", "json", "jsonl", "xml", "html",
  "htm", "css", "scss", "less", "js", "mjs", "cjs", "jsx", "ts", "tsx", "py", "pyi", "rb", "go", "rs", "java", "kt", "kts",
  "c", "h", "cc", "cpp", "hpp", "cs", "php", "swift", "scala", "dart", "lua", "r", "pl", "sh", "bash", "zsh", "ps1",
  "psm1", "bat", "cmd", "sql", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "properties", "gradle", "vue",
  "svelte", "graphql", "proto", "tex", "diff", "patch", "svg", "em", "dockerfile", "makefile", "gitignore"]);
// Types Qwen takes as documents (the server's DOCUMENT_TYPES), and ones it never takes.
const DOCUMENT_EXTENSIONS = new Set(["pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx"]);
const BINARY_EXTENSIONS = new Set(["zip", "7z", "rar", "gz", "tgz", "bz2", "xz", "tar", "exe", "dll", "so", "dylib",
  "msi", "bin", "iso", "dmg", "apk", "jar", "class", "o", "obj", "pyc", "mp3", "wav", "flac", "ogg", "m4a", "aac", "mp4",
  "mov", "avi", "mkv", "webm", "wmv", "psd", "ttf", "otf", "woff", "woff2", "sqlite", "db"]);

function extension(name) {
  const lower = String(name).toLowerCase();
  const dot = lower.lastIndexOf(".");
  return dot >= 0 ? lower.slice(dot + 1) : lower; // "Makefile" and "Dockerfile" have none
}

function mimeOf(name, type) {
  if (type) return type;
  const ext = extension(name);
  return BY_EXTENSION[ext] ?? (TEXT_EXTENSIONS.has(ext) ? "text/plain" : "application/octet-stream");
}

/** Text the Qwen Code route can put inline: text/*, a few text-like application types, known source extensions. */
export function isText(att) {
  return att.mime.startsWith("text/") || TEXT_TYPES.has(att.mime) || TEXT_EXTENSIONS.has(extension(att.name));
}

function typeLabel(att) {
  if (att.kind === "image") return att.mime.slice(6).toUpperCase();
  const ext = extension(att.name);
  return ext && ext !== att.name.toLowerCase() && ext.length <= 8 ? ext.toUpperCase() : "file";
}

function refuse(att, error) {
  att.state = "error";
  att.error = error;
}

let seq = 0;

/** A new attachment for `file`; refused at once (`state: "error"`) when it cannot be sent, else waiting to be read. */
export function attachment(file, { folder = false, name = null } = {}) {
  const att = {
    id: ++seq, file, name: name ?? file.name ?? "file", size: file.size, mime: "", kind: "file",
    state: "reading", loaded: 0, error: null, url: null, thumb: null, reader: null,
  };
  att.mime = mimeOf(att.name, file.type);
  att.kind = IMAGE_TYPES.has(att.mime) ? "image" : "file";
  if (folder) refuse(att, "a folder: attach the files in it instead");
  else if (!file.size) refuse(att, "empty file");
  else if (file.size > MAX_FILE_BYTES) refuse(att, `${fmtBytes(file.size)}: over the ${fmtBytes(MAX_FILE_BYTES)} limit per file`);
  else if (att.name.length > MAX_NAME_CHARS || /[\x00-\x1f\x7f]/.test(att.name)) refuse(att, `the name must be at most ${MAX_NAME_CHARS} characters, with no control characters`);
  else if (!supported(att)) refuse(att, `Qwen does not take this type: send ${ACCEPTED}`);
  return att;
}

// What surely cannot go: archives, programs, audio and video. An unknown type is left to the server, which takes
// any file whose bytes are text.
function supported(att) {
  if (att.kind === "image" || isText(att) || DOCUMENT_EXTENSIONS.has(extension(att.name))) return true;
  return !BINARY_EXTENSIONS.has(extension(att.name)) && !/^(audio|video)\//.test(att.mime);
}

/** The files of a drop or a paste, with folders marked (a dropped folder looks like an empty file otherwise). */
export function filesFrom(data) {
  const items = [...(data?.items ?? [])].filter((item) => item.kind === "file");
  if (items.length) {
    return items.map((item) => ({ file: item.getAsFile(), folder: Boolean(item.webkitGetAsEntry?.()?.isDirectory) }))
      .filter((entry) => entry.file);
  }
  return [...(data?.files ?? [])].map((file) => ({ file, folder: false }));
}

function thumbnail(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, THUMB_PX / Math.max(img.naturalWidth, img.naturalHeight, 1));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      resolve({ url: canvas.toDataURL("image/png"), width: img.naturalWidth, height: img.naturalHeight });
    };
    img.onerror = () => reject(new Error("not an image"));
    img.src = url;
  });
}

/** Reads `att` into a data: URL (FileReader does the work off the main thread); `onChange` after every step. */
export function read(att, onChange) {
  return new Promise((resolve) => {
    const reader = new FileReader();
    att.reader = reader;
    const done = () => {
      att.reader = null;
      onChange();
      resolve();
    };
    reader.onprogress = (event) => {
      att.loaded = event.loaded;
      onChange();
    };
    reader.onerror = () => {
      refuse(att, `could not be read (${reader.error?.name ?? "error"})`);
      done();
    };
    reader.onabort = () => resolve();
    reader.onload = async () => {
      // An untyped file reads as application/octet-stream: give the data: URL the type guessed from its name.
      att.url = String(reader.result).replace(/^data:[^;,]*/, `data:${att.mime}`);
      if (att.kind === "image") {
        try {
          att.thumb = await thumbnail(att.url);
        } catch {
          att.url = null;
          refuse(att, "not an image this browser can open, so Qwen could not either");
          done();
          return;
        }
      }
      if (att.state === "reading") {
        att.state = "ready";
        att.loaded = att.size;
      }
      done();
    };
    try {
      reader.readAsDataURL(att.file);
    } catch (error) {
      // Never left "reading": Send would wait for it forever.
      refuse(att, `could not be read (${error.name ?? "error"})`);
      done();
    }
  });
}

/** Stops a read in progress. */
export function cancel(att) {
  if (att.reader) att.reader.abort();
  att.reader = null;
  att.state = "cancelled";
}

/** The OpenAI content part for a read attachment. */
export function part(att) {
  return att.kind === "image"
    ? { type: "image_url", image_url: { url: att.url } }
    : { type: "file", file: { filename: att.name, file_data: att.url } };
}

function preview(att, size) {
  if (att.kind === "image" && att.thumb) return el("img", { src: att.thumb.url, alt: "", draggable: "false" });
  return icon(att.kind === "image" ? "image" : isText(att) ? "filetext" : "file", { size });
}

/** A chip in the composer's tray: thumbnail or type icon, name, then size, progress or the problem, and Remove. */
export function chip(att, onRemove) {
  const thumb = el("span", { class: "att-thumb", "aria-hidden": "true" });
  const meta = el("span", { class: "att-meta num" });
  const bar = el("span", { class: "att-bar", "aria-hidden": "true" }, el("span"));
  const remove = el("button", { class: "icon-btn icon-btn-sm att-remove", type: "button", onclick: () => onRemove(att) },
    icon("close", { size: 14 }));
  const node = el("li", { class: "att-chip" },
    thumb, el("span", { class: "att-text" }, el("span", { class: "att-name", text: att.name, title: att.name }), meta), remove, bar);
  let shown = null;

  function update({ warn = null } = {}) {
    const reading = att.state === "reading";
    node.className = `att-chip${reading ? " is-reading" : ""}${att.state === "error" ? " is-error" : ""}${warn && att.state !== "error" ? " is-warn" : ""}`;
    const look = `${att.state}:${Boolean(att.thumb)}`;
    if (look !== shown) {
      shown = look;
      thumb.replaceChildren(att.state === "error" ? icon("alert", { size: 18 }) : preview(att, 18));
    }
    let text;
    if (att.state === "error") text = att.error;
    else if (reading) text = `reading ${Math.floor((att.loaded / Math.max(att.size, 1)) * 100)}% of ${fmtBytes(att.size)}`;
    else text = `${fmtBytes(att.size)} · ${typeLabel(att)}${warn ? ` · ${warn}` : ""}`;
    setText(meta, text);
    node.title = `${att.name}: ${text}`;
    bar.firstChild.style.width = `${reading ? Math.round((att.loaded / Math.max(att.size, 1)) * 100) : 0}%`;
    const label = reading ? `Stop reading ${att.name}` : `Remove ${att.name}`;
    remove.setAttribute("aria-label", label);
    remove.title = reading ? "Stop reading" : "Remove";
  }

  update();
  return { node, remove, update };
}

/** The attachments of a sent message: image thumbnails that open larger, files with their name and size. */
export function sentList(list) {
  return el("ul", { class: "msg-atts", "aria-label": plural(list.length, "attachment") }, list.map((att) => el("li", {},
    att.kind === "image" && att.thumb
      ? el("button", { class: "att-shot", type: "button", "aria-label": `Open ${att.name} larger`, title: att.name, onclick: () => openImage(att) },
        el("img", { src: att.thumb.url, alt: "", draggable: "false" }))
      : el("span", { class: "att-file", title: att.name }, el("span", { class: "att-thumb", "aria-hidden": "true" }, preview(att, 18)),
        el("span", { class: "att-text" }, el("span", { class: "att-name", text: att.name }),
          el("span", { class: "att-meta num", text: `${fmtBytes(att.size)} · ${typeLabel(att)}` }))))));
}

function openImage(att) {
  openDialog(att.name, (api) => ({
    body: [
      el("div", { class: "lightbox" }, el("img", { src: att.url, alt: att.name })),
      el("p", { class: "muted small num", text: `${att.thumb.width} × ${att.thumb.height} px, ${fmtBytes(att.size)}` }),
    ],
    actions: [el("button", { class: "btn", type: "button", text: "Close", onclick: () => api.close() })],
  }), { wide: true });
}
