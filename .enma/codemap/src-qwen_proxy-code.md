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
symbol: "authorization_url"
ordinal: 0
kind: "trap"
text: "Show the person Device.authorization_url (chat.qwen.ai/authorize?user_code=..&client=cli&entry=qwen_code&paywallScene=cli, built like Qwen Code's getQwenSubscriptionAuthorizationUrl), never the server's verification_uri_complete: live, auth.qwen.ai returned chat.qwen.ai/device?user_code=.., which only redirects to the chat with nothing to approve. tests/code_fakes.py returns the /device form so tests/test_code_auth.py catches a regression."
evidence: "`return f\"{WEB_ORIGIN}/authorize?{query}\"`"
hash: "span2:7bd44323f1fb644b"
quote: "quote:66aae3882e2b48fe"
written: "2026-12-17"
commit: "d970c62"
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
text: "Gateway SSE relayed in WHOLE events (split at the last \\r?\\n\\r?\\n); bytes unchanged unless QWEN_PROXY_REASONING=0 strips reasoning_content. _process parses every event, calls observe(event), records the first {\"error\":...} in self.error (insufficient_quota->402, rate_limit_exceeded->429, else 502). CodeBackend.stream() returns after prime() read the first whole event (raises on an empty stream or a first error event: nothing is out yet). read() returns the next whole events or None at the end (a break raises CodeUnavailable); __aiter__ = first + read() loop, raising 'ended before [DONE]' when neither [DONE] nor an error event came. No hold() any more: router._attempt decides what goes out. Gateway HTTP errors: 402 CodeQuotaExhausted, 429 CodeRateLimited, 401/403 CodeAuthError (401 refreshes once), 404 CodeModelUnknown, other 4xx JSON CodeBadRequest, else CodeUnavailable."
evidence: "`while (ready := await self.read()) is not None:`"
hash: "span2:393bf2ee6a00dd83"
quote: "quote:3eacfa496c57bed7"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "_send"
ordinal: 0
kind: "how"
text: "Prompt-cache markers are added at send time (_send -> cache_markers COPY). A CodeBadRequest whose message _about_markers() accepts (names cache_control/ephemeral, or the content's string/array shape and none of image/video/audio/multimodal/download/url/file/inappropriate/policy/safety) is resent ONCE unmarked; CACHE goes False (one WARNING) only when that resend succeeds. A resend that fails raises its own error and leaves CACHE on. Tests: tests/test_code_cache.py (tiff/download not resent; resend 400/503 keeps markers); mutants _scratch/fix_batch4/mutants.py."
evidence: "`response = await self._post(body, stream=stream)`"
hash: "span2:d9319256e4ea4d93"
quote: "quote:d0c5e926e161655d"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/login_flow.py"
symbol: "LoginFlow"
ordinal: 0
kind: "how"
text: "LOGIN (one per process) runs CodeAuth.login(show) in a task on router.CODE.auth (read at start, so tests that replace router.CODE are honoured); show() stores the Device and opens tab.open_in_chrome, then sets an Event start() waits on (start returns once the code is shown or the task ended). Idempotent: no await between the task check and the task creation. auth.load() not None -> \"ok\" with no request. Ends: ok (auth.login logs the plan line), expired (DeviceExpired), failed (any QwenError incl. PlanRequired, which auth.login already revoked+cleared) with one WARNING carrying LOGIN_HINT; cancel -> idle. snapshot() gives user_code/authorization_url/expires_at only while pending. conftest calls LOGIN.clear(). Tests: tests/test_code_login_flow.py (Gate = FakeTime whose sleep waits for an Event so pending is deterministic); mutants _scratch/code_login_ui/mutants.py."
hash: "span2:d9e7ab4bb4444485"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "Qwen Code route (code/: auth.py login + rotating refresh; backend.py gateway; router.py policy). Hook: app._code_turn -> CODE.serve(body, transport=, project=<lazy lookup>, request=, web=<WebStream for streamed turns>), BEFORE _login/_resolve_project. serve returns a response, or None when the web route goes on (router chose web, or run() raised UseWeb = failure before the gateway's first event, or a non-streamed empty reply; serve counts state.fallbacks). After the first event of a streamed turn the response has begun: errors end it with an SSE error frame; empty replies are retried/moved to the web route INSIDE it (see run's note). decide() order: code/ prefix; mode off/explicit; auth file; _off_route; QWEN_CODE_MODELS; 402 exhausted_until / 429 cooldown; fallback needs web_down(); weekly % = fresh_pct() (USAGE.part_age('agent') <= PCT_MAX_AGE) else unknown -> prefer: web, fallback: code with one WARNING per stale period. One background USAGE.read when older than USAGE_MAX_AGE."
evidence: "`return await self.run(body, route, project_id=project_id, transport=transport, token=token,`"
hash: "span2:3d77c95f2dbc3ef4"
quote: "quote:d3f93a7fe89f316c"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "run"
ordinal: 0
kind: "how"
text: "Streamed: run() opens attempt 1 (backend.stream = POST + first event; a failure here is UseWeb exactly as before, serve() returns None and the web route answers normally), then returns StreamingResponse(_stream(...)) with X-Qwen-Backend: code. _stream/_attempt: events of kind thinking (role, reasoning, comments) go out live; from the first 'end' event (finish_reason, usage, [DONE]) everything is held until an answer/error event (flush) or the end (empty -> outcome['empty']). Silence of app.HEARTBEAT_SECONDS yields app._KEEPALIVE (read at use via _heartbeat). Empty -> _empty(): retry once unless finish_reason length; then 'web' (calls the WebStream app.chat_completions passed, inside the same response: head id/model kept, start chunk skipped when a role went out) or 'keep' (code/ id, or no web callable: the held end goes out). Retry events are rewritten by _Sent.continued (first attempt's id/model, role dropped). The retry's opening shows keep-alives (_beats); its failure -> web (or error frame for code/). Client disconnect: Starlette (uvicorn ASGI spec 2.3) cancels the generator; finally cancels the pending read and closes the relay. Non-streamed: the old loop (_drain under _while_connected), same _empty() rule. Tests: tests/test_code_empty.py; mutants _scratch/fix_batch4/mutants.py (23/23)."
evidence: "`turn = self._stream(relay, watch, route, payload, thinking, strip=not reasoning, web=web)`"
hash: "span2:dc07584f0acda4d3"
quote: "quote:b20ec8af595b3748"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/tab.py"
symbol: "devtools_port"
ordinal: 0
kind: "trap"
text: "Every test runs with conftest's autouse no_real_tabs, which replaces tab.devtools_port with `lambda: None` and webbrowser.open with a recorder returning False, so open_in_chrome normally returns \"none\" in tests and never touches 9222 or a real browser. tests/test_code_tab.py imports the real devtools_port before the fixture patches it and passes a FakeDevTools port explicitly. open_in_chrome uses Target.createTarget {newWindow: true} on the browser websocket from /json/version (never /json/new, which would hide the Qwen tab behind a new tab of its window) and skips a headless Chrome."
evidence: "`return cdp.DEFAULT_PORT if get_settings().browser else None`"
hash: "span2:46a947932b2e7376"
quote: "quote:001166df93ab2226"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---
