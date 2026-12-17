# Code map: src/qwen_proxy

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/concurrency.py"
symbol: "pace"
ordinal: 1
kind: "trap"
text: "Send pacing (QWEN_PROXY_MIN_INTERVAL default 1.0 s, QWEN_PROXY_MAX_PER_MINUTE) is called by QwenClient.create_chat before EVERY send. The test suite turns it off with conftest's autouse no_turn_pacing (TURNS._fixed_interval = 0.0); without it the suite takes ~190 s instead of ~50 s and concurrency/stream-header tests fail. Pacing tests use their own TurnLimiter with a fake clock (tests/test_concurrency_pacing.py). The per-loop asyncio.Lock is what keeps FIFO order: the while-recheck alone lets a late arrival jump ahead."
evidence: "`async with self._lock():`"
hash: "span2:5ed2bedd3fa7c501"
quote: "quote:508676f348019649"
written: "2026-12-17"
commit: "acef810"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "JSON calls count when the object starts a statement (_starts_statement: line start, after [ , >, or after a ```lang fence opener at line start), OR when it is a {\"tool_calls\":[...]} wrapper followed only by whitespace/``` to end of line (_LINE_END) - the 2026-12-17 leak was a wrapper after prose on the same line. A call-shaped object that fails that goes into `rejected` with a reason; split_tool_calls -> _warn_leftovers logs ONE warning per reply for any declared-tool call sign not inside a removed span (removed = all markup minus rejected spans, so deduped duplicates are stripped too). Tests: tests/test_fix_tool_leak.py, tests/test_d_parse.py."
evidence: "`if _starts_statement(text, pos) or (_is_wrapper(value) and _LINE_END.match(text, end)):`"
hash: "span2:0eefd484fb1ff472"
quote: "quote:2d36f14a2475ef62"
written: "2026-12-17"
commit: "bbc1eca"
by: "coder"
---
