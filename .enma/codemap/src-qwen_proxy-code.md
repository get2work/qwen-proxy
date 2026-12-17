# Code map: src/qwen_proxy/code

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/code/auth.py"
symbol: "access_token"
ordinal: 0
kind: "trap"
text: "The refresh token rotates on every refresh, so a refresh must never use a pair another task or process already spent. access_token/refresh take the per-loop asyncio lock AND an OS lock (msvcrt.locking / fcntl.flock via _try_lock) on code_credentials.json.lock, which is never deleted (no staleness: the OS drops the lock when the holder dies), then re-read with load(fresh=True): load()'s cache is keyed on (path, mtime_ns, size). The new pair is saved (temp + os.replace, retried on PermissionError per _REPLACE_WAITS ~2 s, in a thread) before it is returned. If the replace still fails, the pair goes to self._unsaved: load() returns it ahead of the file (the file's refresh token is dead), access_token() retries the write once (_flush) and close() with backoff. invalid_grant deletes the file (SessionExpired). Tests: tests/test_code_auth.py (refresh-once tests, test_two_processes_and_a_stale_lock_refresh_exactly_once, test_a_rotated_refresh_token_that_cannot_be_saved_is_kept_in_memory); mutants _scratch/code_fixround/mutants.py."
evidence: "`credentials = self.load(fresh=True)  # whoever held the locks before us may have refreshed already`"
hash: "span2:3907013593c12074"
quote: "quote:eda098259466a4ed"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "clear"
ordinal: 0
kind: "how"
text: "clear() never raises OSError: drops _cache/_unsaved, retries the unlink on PermissionError per _REPLACE_WAITS (time.sleep, so every async caller runs it via asyncio.to_thread), then overwrites the file with a record whose \"tokens\" is null (_write(None, ())), else records self._held_file=(path, mtime_ns, size): load() returns None for a file with that exact key and tries the unlink again; a different key (a new login) or a successful _write lifts it. One WARNING \"could not delete ...\". logout() holds _lock()+_file_lock() for load(fresh=True)+clear, then revokes outside them. All async saves (poll, _store_plan for userinfo/login, close's _flush) run in a thread under _lock() (close: _lock only, no file lock); access_token skips its lock-free _flush() while _lock() is held so it cannot race a threaded save. Tests: tests/test_code_auth.py hold_file / test_a_held_file_never_blocks_the_loop[close|userinfo|login|logout|refused] (max tick gap < 0.15 s while retries take 0.3 s)."
evidence: "`written = self._write(None, ())`"
hash: "span2:aa727a38d11f4751"
quote: "quote:4c2af8f0016c7858"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "CodeStream"
ordinal: 0
kind: "how"
text: "Gateway SSE is relayed in WHOLE events (split at the last \\r?\\n\\r?\\n in the buffer): bytes unchanged unless QWEN_PROXY_REASONING=0 strips reasoning_content. _process parses every event: calls observe(event) and records the first {\"error\":...} event in self.error (_event_error: insufficient_quota->402, rate_limit_exceeded->429, else 502). CodeBackend.stream() returns only after prime() read the first whole event and raises self.error if set, so every failure up to then is raised before any byte reaches the client = where router turns it into UseWeb. A later error event is relayed as is (router._relay then calls note_failure); a stream without [DONE] raises CodeUnavailable at the end unless an error event explained it. Non-streamed client turns are also streamed from the gateway and assembled by CodeAnswer (fed through router._observer). Gateway HTTP errors: 402 -> CodeQuotaExhausted(reset_at), 429 -> CodeRateLimited, 401/403 -> CodeAuthError (a 401 refreshes once), 404 -> CodeModelUnknown, other 4xx JSON -> CodeBadRequest, else CodeUnavailable."
evidence: "`        \"\"\"Read until the first whole event. Raises before any byte is out: an empty stream, a broken one, or a`"
hash: "span2:ffd9efdc1188be31"
quote: "quote:8ef48c5b60525af8"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "Qwen Code route (src/qwen_proxy/code/: auth.py login + rotating refresh; backend.py gateway; router.py policy). Hook: app._code_turn -> CODE.serve(body, transport=, project=<lazy lookup>, request=request), BEFORE _login/_resolve_project. serve returns a response, or None when the web route goes on (router chose web, or run() raised UseWeb = failure before the gateway's first event; serve counts state.fallbacks). After the first event nothing falls back: a stream ends with an SSE error frame; a non-streamed turn (gateway still asked for stream + stream_options.include_usage, assembled by CodeAnswer, cancelled via _while_connected when request.receive() says http.disconnect) raises its error to the client. decide() order: code/ prefix; mode off/explicit; auth file; _off_route; QWEN_CODE_MODELS; 402 exhausted_until (UNKNOWN_RESET when reset_at missing/past) / 429 cooldown; fallback needs web_down(); weekly % = fresh_pct(): usage.USAGE.parts['agent'] only if USAGE.part_age('agent') <= PCT_MAX_AGE (1800 s), else unknown -> prefer: web \"usage unknown\", fallback: code with one WARNING per stale period (_unknown_warned). One background USAGE.read when older than USAGE_MAX_AGE. snapshot() has remaining_pct_age_s."
evidence: "`return await self.run(body, route, project_id=project_id, transport=transport, token=token,`"
see_also: "tests/test_code_router.py, tests/test_code_wiring.py; _scratch/code_fixround/mutants.py (20/20)"
hash: "span2:94806eac14ab0591"
quote: "quote:d3f93a7fe89f316c"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---
