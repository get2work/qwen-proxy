"""Remove Qwen's raw <keep> wrappers from visible answer text."""

import re

_OPEN = "<keep>"
_CLOSE = "</keep>"
_MENTION = " \t,.;:!?"
_MAX_GAP = 64  # Beyond this much ambiguous whitespace, prefer a literal close.
_PLAIN = re.compile(r"[^<`~\\\r\n]+")


class KeepFilter:
    """One visible answer. Hold at most a close, _MAX_GAP whitespace and the next opener.

    A line-leading opener attached to text is committed before its close is
    known. A mention like '<keep> and </keep>' or a lone close stays literal.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._depth = 0
        self._indent = 0  # -1 once past leading whitespace
        self._can_indent = True
        self._last = ""
        self._escaped = False
        self._inline = 0
        self._fence = ""
        self._width = 0
        self._closing = False
        self._mark = ""
        self._run = 0

    def _delimiter(self) -> None:
        # The run itself has already streamed; only its length crosses chunks.
        mark, n = self._mark, self._run
        self._run = 0
        if self._fence:
            # Only whitespace may follow, apart from the answer's own close.
            self._closing = 0 <= self._indent < 4 and mark == self._fence and n >= self._width
        elif self._inline:
            if mark == "`" and n == self._inline:
                self._inline = 0
        elif 0 <= self._indent < 4 and n >= 3:
            self._fence, self._width = mark, n
        elif mark == "`":
            self._inline = n
        self._indent = -1
        self._last = mark

    def _marker(self, text: str, i: int) -> str | None:
        """Marker to remove, empty for literal text, None for more input."""
        if self._fence:
            if not self._closing or self._depth != 1:
                return ""
            tag = _CLOSE
        elif self._depth and text.startswith("</", i):
            tag = _CLOSE
        elif self._depth or self._indent >= 0 or self._last == _CLOSE:
            tag = _OPEN
        else:
            return ""

        end = i + len(tag)
        if end > len(text):
            return None if tag.startswith(text[i:]) else ""
        if not text.startswith(tag, i):
            return ""

        # A standalone mention (The <keep> tag) must not start a nested pair.
        in_prose = self._indent < 0 and not self._closing and self._depth == 1
        if tag == _OPEN or (in_prose and self._last in (" ", "\t", "'", '"', "(")):
            if end == len(text):
                return None
            after = text[end]
            if (self._last, after) in (("'", "'"), ('"', '"'), ("(", ")")):
                return ""
            if tag == _OPEN and after in _MENTION:
                return ""
            if tag == _CLOSE and self._last in (" ", "\t") and after in _MENTION:
                if after not in " \t":
                    return ""
                # A spaced close can still join two wrappers: 'First </keep> <keep>Next'.
                pos = end
                while pos < len(text) and text[pos] in " \t":
                    pos += 1
                    if pos - end > _MAX_GAP:
                        return ""
                following = text[pos:pos + len(_OPEN) + 1]
                if _OPEN.startswith(following):
                    return None
                if following[0] not in "\r\n" and (not following.startswith(_OPEN) or following[-1] in _MENTION):
                    return ""
        if tag == _OPEN:
            self._depth += 1
            return tag if self._depth == 1 else ""
        self._depth -= 1
        return tag if not self._depth else ""

    def feed(self, text: str) -> str:
        text, self._pending = self._pending + text, ""
        pieces = []
        start = i = 0
        while i < len(text):
            ch = text[i]
            if self._run and ch != self._mark:
                self._delimiter()
            if ch in "\r\n":
                # Indented code cannot interrupt a paragraph. Count CRLF only once.
                if not (ch == "\n" and self._last == "\r"):
                    self._can_indent = self._indent >= 0 or self._closing
                if self._closing:
                    self._fence = ""
                    self._closing = False
                self._indent = 0
                self._escaped = False
                self._last = ch
            elif ch in " \t" and self._last == _CLOSE:
                pass  # adjacent wrappers may be separated by spaces
            elif ch in " \t" and (self._indent >= 0 or self._closing):
                if not self._closing:
                    self._indent += 4 if ch == "\t" else 1
                self._last = ch
            elif self._indent >= 4 and self._can_indent and not self._inline:
                # Indented code is literal unless the outer close ends the answer.
                if ch == "<" and self._depth == 1 and len(text) - i <= len(_CLOSE) + _MAX_GAP:
                    tail = text[i:]
                    if _CLOSE.startswith(tail) or tail.rstrip(" \t\r\n") == _CLOSE:
                        self._pending = tail
                        break
            elif ch in "`~" and not self._escaped:
                self._mark = ch
                self._run += 1
            else:
                if ch == "<" and not (self._escaped or self._inline):
                    tag = self._marker(text, i)
                    if tag is None:
                        self._pending = text[i:]
                        break
                    if tag:
                        pieces.append(text[start:i])
                        start = i = i + len(tag)
                        self._last = tag
                        self._fence = ""
                        self._closing = False
                        continue
                self._closing = False
                self._indent = -1
                self._escaped = ch == "\\" and not (self._escaped or self._inline or self._fence)
                if not self._escaped and len(text) - i > 16 and (plain := _PLAIN.match(text, i + 1)):
                    i = plain.end() - 1
                self._last = text[i]
            i += 1
        pieces.append(text[start:i])
        return "".join(pieces)

    def finish(self) -> str:
        """Flush a possible marker at the end of the answer."""
        tail, self._pending = self._pending, ""
        # Only a complete outer close is discarded at EOF.
        return tail[len(_CLOSE):] if tail.rstrip(" \t\r\n") == _CLOSE else tail
