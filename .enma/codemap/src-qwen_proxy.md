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
