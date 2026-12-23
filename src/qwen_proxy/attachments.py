"""File parts of chat messages: OpenAI ``{"type": "file", "file": {"filename", "file_data"}}`` and the Responses
spelling ``{"type": "input_file", "filename", "file_data"}`` (spec §3.5 File attachments).

``file_data`` is a base64 ``data:`` URL. The web route uploads each file to Qwen (``client._attach_parts``), within
Qwen's per-message caps (:func:`fit`); Qwen Code gets a text file inline (:func:`inline_text`) and refuses any other
(``code/router.py``). :func:`check_messages` decodes every part once per request; the routes after it take the
decoded file from there (:func:`file_part`).

Public API: FILE_PARTS, MAX_FILE_BYTES, MAX_FILES_PER_MESSAGE, MAX_DOCUMENTS, MAX_IMAGES, MAX_FILENAME_CHARS,
DOCUMENT_TYPES, IMAGE_TYPES, IMAGE_PARTS, TEXT_EXTENSIONS, FilePart, clean_name, file_part, forget, check_count,
check_encodable, check_messages,
inline_text, left_out, missing, inline_text_files, fit, part_names, image_label, without_data.
"""

from __future__ import annotations

import binascii
import contextvars
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from .contracts import Message, UploadSource
from .errors import InvalidRequest

FILE_PARTS = ("file", "input_file")
# chat.qwen.ai's GET /api/v2/configs/ data.features.limits (2026-12-17, _scratch/project_files/out/limits.json):
# doc_max_size / image_max_size 20 (MB), doc_max_count 5, image_max_count 5. The page applies the counts per message
# and per file class ("In a single-turn conversation, up to {{number}} documents can be uploaded", FE 0.3.65 main.js
# ig()); text files go up as text/plain, so they count as documents.
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 5
MAX_DOCUMENTS = 5
MAX_IMAGES = 5
MAX_FILENAME_CHARS = 255

DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}
TEXT_EXTENSIONS = frozenset(
    ".txt .md .markdown .csv .tsv .json .jsonl .xml .html .htm .yaml .yml .toml .ini .cfg .conf .log .rst .tex "
    ".py .js .mjs .ts .tsx .jsx .java .kt .c .h .cpp .hpp .cc .cs .go .rs .rb .php .swift .sh .bat .ps1 .sql .css "
    ".scss .vue .lua .r .m .pl .dart".split()
)
# Text goes up as text/plain: the one text type seen to work live (a project file, 2026-12-17).
TEXT_TYPE = "text/plain"
_TEXT_MIMES = ("application/json", "application/xml", "application/javascript", "application/x-yaml",
               "application/yaml", "application/toml", "application/sql", "application/x-sh")
# Controls, format characters (bidi overrides, zero-width), line/paragraph separators, lone surrogates.
_INVISIBLE = frozenset(("Cc", "Cf", "Zl", "Zp", "Cs"))
# C0 controls that no text file holds: all but tab, newline, form feed and carriage return.
_CONTROLS = re.compile("[\x00-\x08\x0b\x0e-\x1f]")
_SURROGATES = re.compile("[\ud800-\udfff]")
IMAGE_PARTS = ("image_url", "input_image")
_FOLDERS = re.compile(r"[/\\]")
_BACKTICKS = re.compile(r"`+")
ACCEPTED = "PDF, Word, Excel, PowerPoint, text or image (PNG, JPEG, GIF, WebP) files"

Kind = Literal["document", "text", "image"]


@dataclass(frozen=True, eq=False)
class FilePart:
    """One decoded file part. ``content_type`` is what Qwen is told, not necessarily what the client declared."""

    filename: str
    data: bytes = field(repr=False)
    content_type: str
    kind: Kind

    def describe(self) -> str:
        """For logs: name, type and size, never the content."""
        return f"{self.filename} ({self.content_type}, {len(self.data)} bytes)"

    @property
    def type_name(self) -> str:
        """The type for an error message: text that does not decode cleanly says so."""
        if self.kind == "document" and self.content_type == TEXT_TYPE:
            return "text/plain, not UTF-8 or UTF-16 text without control characters"
        return self.content_type

    def source(self) -> UploadSource:
        return UploadSource(data=self.data, filename=self.filename, content_type=self.content_type)

    def text(self) -> str:
        return _decoded(self.data) or ""


def _decoded(data: bytes) -> str | None:
    """``data`` as text when it decodes cleanly (UTF-8, or UTF-16 with a byte order mark) to text without C0 control
    characters other than tab, newline, form feed and carriage return; else None."""
    try:
        text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeDecodeError:
        return None
    return None if _CONTROLS.search(text) else text


def _extension(filename: str) -> str:
    return "." + filename.rsplit(".", 1)[-1].lower() if "." in filename.strip(".") else ""


def clean_name(name: str) -> str:
    """``name``'s last path component (``/`` or ``\\``) without control, format (bidi, zero-width) and line or
    paragraph separator characters, other spaces made plain, the ends trimmed; "" when no name is left."""
    base = _FOLDERS.split(name)[-1]
    kept = "".join(" " if unicodedata.category(c) == "Zs" else c for c in base
                   if unicodedata.category(c) not in _INVISIBLE).strip()
    return kept if kept.strip(".") else ""


def _kind(filename: str, declared: str, data: bytes) -> tuple[Kind, str] | None:
    """(kind, content type for Qwen): by the extension first (browsers declare many files as octet-stream), then the
    declared type, then the bytes. Only bytes that decode cleanly are ``text``; a file named or declared as text that
    does not is a text/plain document (Qwen's parser may know its encoding), unless it holds NUL bytes."""
    extension = _extension(filename)
    if extension in IMAGE_TYPES:
        return "image", IMAGE_TYPES[extension]
    if extension in DOCUMENT_TYPES:
        return "document", DOCUMENT_TYPES[extension]
    named_text = extension in TEXT_EXTENSIONS
    if not named_text and declared in IMAGE_TYPES.values():
        return "image", declared
    if not named_text and declared in DOCUMENT_TYPES.values():
        return "document", declared
    if _decoded(data) is not None:
        return "text", TEXT_TYPE
    if named_text or declared.startswith("text/") or declared in _TEXT_MIMES:
        return None if b"\x00" in data else ("document", TEXT_TYPE)
    return None


# Filled by check_messages, once per request: id(part) -> (part, its FilePart). The part is kept so the id stays its.
_DECODED: contextvars.ContextVar[dict[int, tuple[Any, FilePart]] | None] = contextvars.ContextVar(
    "qwen_proxy_files", default=None)


def file_part(part: Any, where: str = "a file part") -> FilePart | None:
    """The file of a ``file``/``input_file`` content part; None for any other part. InvalidRequest (naming ``where``
    and the filename, never the content) when it cannot be sent. Decoded once per request: a part
    :func:`check_messages` decoded comes from there until :func:`forget`."""
    if not isinstance(part, dict) or part.get("type") not in FILE_PARTS:
        return None
    memo = _DECODED.get()
    found = memo.get(id(part)) if memo is not None else None
    if found is not None and found[0] is part:
        return found[1]
    item = _decode(part, where)
    if memo is not None:
        memo[id(part)] = (part, item)
    return item


def forget(part: Any) -> None:
    """Let a decoded part's bytes go (it is uploaded, or written into the prompt)."""
    memo = _DECODED.get()
    if memo is not None and memo.get(id(part), (None,))[0] is part:
        del memo[id(part)]


def _unencodable(value: Any, path: str = "") -> str | None:
    """Where in ``value`` a string (or a key) holds a lone surrogate, which no UTF-8 encoder takes: the reuse key, the
    upload and the answer would fail on it. None when none does. A string that is all ASCII (a base64 ``data:`` URL)
    is known clean without a scan. The path is built from clean keys only, so it can go into an error message."""
    if isinstance(value, str):
        return (path or "the part") if not value.isascii() and _SURROGATES.search(value) else None
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _unencodable(key) is not None:
                return f"a key in {path or 'the part'}"
            found = _unencodable(item, f"{path}.{key}" if path else str(key))
            if found is not None:
                return found
    if isinstance(value, list):
        for n, item in enumerate(value):
            found = _unencodable(item, f"{path}[{n}]")
            if found is not None:
                return found
    return None


def check_encodable(part: Any, where: str) -> None:
    """InvalidRequest naming ``where`` and the field when a string of ``part`` cannot be encoded (a lone surrogate)."""
    found = _unencodable(part)
    if found is not None:
        raise InvalidRequest(f"{where}: {found} holds a lone surrogate (half of a UTF-16 pair), which cannot be "
                             "encoded; send it as valid Unicode")


def _decode(part: dict, where: str) -> FilePart:
    check_encodable(part, where)
    if part["type"] == "file":
        spec, field = part.get("file"), "file."
        if not isinstance(spec, dict):
            raise InvalidRequest(f'{where}: a file part needs a "file" object with filename and file_data')
    else:
        spec, field = part, ""
    if spec.get("file_id") is not None and spec.get("file_data") is None:
        raise InvalidRequest(f"{where}: {field}file_id is not supported; send the file itself as {field}file_data "
                             "(a base64 data: URL)")
    raw = spec.get("filename")
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidRequest(f"{where}: {field}filename is required")
    # A long run of folders is cut before the character scan; what is left is checked after cleaning.
    filename = clean_name(_FOLDERS.split(raw)[-1][: 4 * MAX_FILENAME_CHARS + 1])
    if not filename or len(filename) > MAX_FILENAME_CHARS:
        raise InvalidRequest(f"{where}: {field}filename must name a file in at most {MAX_FILENAME_CHARS} characters "
                             "(folders, control and invisible characters are left out)")
    where = f"{where} ({filename})"
    url = spec.get("file_data")
    comma = url.find(",", 0, 1000) if isinstance(url, str) else -1
    header = url[:comma] if comma > 0 else ""
    params = header[5:].split(";") if header[:5].lower() == "data:" else []
    if not params or params[-1].strip().lower() != "base64":
        raise InvalidRequest(f"{where}: {field}file_data must be a base64 data: URL (data:<type>;base64,<data>)")
    # One copy of the URL as bytes and a view of its payload: slicing the str and decoding it copied it twice more.
    encoded = url.encode()
    payload = memoryview(encoded)[encoded.index(b",") + 1:]
    last = bytes(payload[-2:])
    padding = len(last) - len(last.rstrip(b"="))
    if len(payload) * 3 // 4 - padding > MAX_FILE_BYTES:
        raise _too_large(where)
    try:
        data = binascii.a2b_base64(payload, strict_mode=True)
    except (binascii.Error, ValueError):
        raise InvalidRequest(f"{where}: {field}file_data is not valid base64") from None
    finally:
        payload.release()
    del encoded
    if not data:
        raise InvalidRequest(f"{where}: the file is empty")
    if len(data) > MAX_FILE_BYTES:
        raise _too_large(where)
    declared = params[0].strip().lower()
    kind = _kind(filename, declared, data)
    if kind is None:
        if b"\x00" in data and (_extension(filename) in TEXT_EXTENSIONS or declared.startswith("text/")
                                or declared in _TEXT_MIMES):
            raise InvalidRequest(f"{where}: the file is named or declared as text but holds binary data; send "
                                 f"{ACCEPTED}")
        raise InvalidRequest(f"{where}: Qwen does not take {declared or 'this type of'} files; send {ACCEPTED}")
    return FilePart(filename, data, kind[1], kind[0])


def _too_large(where: str) -> InvalidRequest:
    return InvalidRequest(f"{where}: the file is over the {MAX_FILE_BYTES}-byte "
                          f"({MAX_FILE_BYTES // (1024 * 1024)} MB) limit per file")


def check_count(index: int, content: Any) -> None:
    """InvalidRequest when message ``index``'s content has more than :data:`MAX_FILES_PER_MESSAGE` file parts."""
    count = sum(isinstance(part, dict) and part.get("type") in FILE_PARTS
                for part in (content if isinstance(content, list) else []))
    if count > MAX_FILES_PER_MESSAGE:
        raise InvalidRequest(f"messages[{index}]: {count} files in one message; the limit is {MAX_FILES_PER_MESSAGE}")


def check_messages(messages: list[Message]) -> None:
    """InvalidRequest for a message with too many files, or the first file or image part that cannot be sent: before
    any routing, login or upload. Each file part is decoded here, once for the request (:func:`file_part`)."""
    for i, message in enumerate(messages):
        check_count(i, message.get("content") if isinstance(message, dict) else None)
    _DECODED.set({})
    for i, message in enumerate(messages):
        content = message.get("content") if isinstance(message, dict) else None
        for j, part in enumerate(content if isinstance(content, list) else []):
            if isinstance(part, dict) and part.get("type") in IMAGE_PARTS:
                check_encodable(part, f"messages[{i}].content[{j}]")
            file_part(part, f"messages[{i}].content[{j}]")


def inline_text(name: str, text: str) -> str:
    """A text file written into a prompt: ``File NAME:`` and the text in a backtick fence longer than any run of
    backticks in it, so no line of the file (a look-alike header included) can end the fence or start another file.
    A plain line rather than a ``[File: …]`` one: the ``user`` prompt style drops bracketed header lines."""
    fence = "`" * max(3, max((len(run) for run in _BACKTICKS.findall(text)), default=0) + 1)
    end = "" if text.endswith("\n") else "\n"
    return f"File {name}:\n{fence}\n{text}{end}{fence}"


def left_out(name: str, kind: Kind) -> str:
    """What the prompt says at the place of an attachment Qwen's per-message caps left out (:func:`fit`)."""
    what, cap = ("Image", f"{MAX_IMAGES} images") if kind == "image" else ("File", f"{MAX_DOCUMENTS} documents")
    return f"{what} {name} was attached here; it is not attached again: one message carries at most {cap}."


def missing(name: str, kind: Kind) -> str:
    """What the prompt says at the place of an older attachment that Qwen's daily upload limit kept out."""
    return (f"{'Image' if kind == 'image' else 'File'} {name} was attached here; it is missing: Qwen's daily file-upload "
            "limit is reached, so it could not be sent.")


def inline_text_files(messages: list[Message]) -> list[Message]:
    """``messages`` with each text file part replaced by a text part (:func:`inline_text`): Qwen Code has no file
    upload. Messages without file parts are kept as they are; any other file is an InvalidRequest."""
    out = list(messages)
    for i, message in enumerate(messages):
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list) or not any(
                isinstance(part, dict) and part.get("type") in FILE_PARTS for part in content):
            continue
        parts = []
        for j, part in enumerate(content):
            item = file_part(part, f"messages[{i}].content[{j}]")
            if item is None:
                parts.append(part)
            elif item.kind != "text":
                raise InvalidRequest(f"{item.filename} ({item.type_name}) cannot go to Qwen Code, which reads only "
                                     "text files")
            else:
                parts.append({"type": "text", "text": inline_text(item.filename, item.text())})
        out[i] = {**message, "content": parts}
    return out


def fit(kinds: list[Kind], *, documents: int = MAX_DOCUMENTS, images: int = MAX_IMAGES) -> tuple[set[int], set[int]]:
    """Which attachments of ONE Qwen message (``kinds``, in message order) do not fit its caps: (``inline``, ``left``),
    indexes into ``kinds``. Images over ``images``: the oldest are left out. Documents over ``documents``: text files
    give way first (written into the prompt, nothing lost; the oldest first), then the oldest other documents are
    left out. Nothing is lost while the PDF/Office files and the images each fit."""
    pictures = [i for i, kind in enumerate(kinds) if kind == "image"]
    binary = [i for i, kind in enumerate(kinds) if kind == "document"]
    text = [i for i, kind in enumerate(kinds) if kind == "text"]
    left = set(pictures[: max(0, len(pictures) - images)]) | set(binary[: max(0, len(binary) - documents)])
    inline = set(text[: max(0, len(text) - max(0, documents - len(binary)))])
    return inline, left


def part_names(messages: list[Message]) -> list[str]:
    """The names of the files and images attached to ``messages``, each once, without decoding them: a file part's
    clean name, an http(s) image's last path segment, ``an image (TYPE)`` for a ``data:`` one."""
    names: list[str] = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            name = None
            if part.get("type") in FILE_PARTS:
                spec = part.get("file") if part["type"] == "file" else part
                raw = spec.get("filename") if isinstance(spec, dict) else None
                name = clean_name(raw) if isinstance(raw, str) else None
            elif part.get("type") in IMAGE_PARTS:
                url = part.get("image_url")
                url = url.get("url") if isinstance(url, dict) else url
                if isinstance(url, str) and url.strip():
                    name = image_label(url.strip())
            if name and name not in names:
                names.append(name)
    return names


def image_label(url: str) -> str:
    """How an image URL is named in text: its last path segment, or ``an image (TYPE)`` for a ``data:`` URL."""
    if url[:5].lower() == "data:":
        return f"an image ({url[5:].partition(',')[0].split(';', 1)[0].strip().lower() or 'unknown type'})"
    try:
        return clean_name(urlsplit(url).path) or "an image"
    except ValueError:
        return "an image"


def without_data(value: Any) -> Any:
    """``value`` with every base64 ``data:`` URL cut to its header: what an attachment costs a chat's text, not the
    size of its upload."""
    if isinstance(value, str):
        return value.partition(",")[0] + "," if value[:5].lower() == "data:" and ";base64," in value[:200] else value
    if isinstance(value, list):
        return [without_data(item) for item in value]
    if isinstance(value, dict):
        return {key: without_data(item) for key, item in value.items()}
    return value
