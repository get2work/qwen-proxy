# Code map: src/qwen_proxy/server

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured, _resolve_project goes through the Chrome transport (QwenBlocked during a hard block; a captcha or relogin waits minutes), so a hook after it answers 503 and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable (bounded by router._carry_project) and inside web_frames (chat_completions' WebStream for a streamed turn that went empty), never before the decision. Proven by _scratch/code_wiring/mutants.py hook_after_web_login. Since 2026-12-18 it is also called a second time after the web route stalled twice (stalled=True, from after_stall / code_frames; continues=(head, role) makes Qwen Code's stream go on in the web route's response)."
evidence: "`return await CODE.serve(body, transport=backend.transport, project=project, request=request, web=web,`"
hash: "span2:bbd661fa4585d49f"
quote: "quote:f93323a5de181606"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_offer_code_login"
ordinal: 0
kind: "how"
text: "Started from create_app's lifespan as a task (never awaited there), with or without backend_factory. Returns at once when current_mode()==\"off\" or router.CODE.auth.load() is not None (file only). Else waits for browser_done (set by _background after _start_browser, or at once with a backend_factory; at most CODE_LOGIN_BROWSER_WAIT) so the page opens in the Chrome the browser step launched, then LOGIN.start(): one WARNING without the code, and print() of the code (+ link if no browser opened) to stdout only. One attempt per lifespan; shutdown cancels it and calls LOGIN.close(). Tests: tests/test_code_startup_login.py drive the real lifespan with app.router.lifespan_context(app) on the test loop (TestClient would run it on another thread's loop than the aiohttp fakes)."
hash: "span2:b14dffa91a4babd5"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "_pending"
ordinal: 0
kind: "how"
text: "GET /ui/api/settings row `pending`: config.env's value (settings_store.stored_values, read once per GET) parsed+formatted and compared with the running value; a key the file no longer holds but whose running source is \"config\" is pending its default; secrets give \"set\"/\"\". Row `separator` comes from SettingSpec.list_separator (\";;\" set explicitly on TITLE_SKIP/REFUSAL_PATTERNS, \";\" for map kind). Tests: tests/test_dashboard_settings_meta.py."
hash: "span2:914271673552a653"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "All /ui routes live in install_dashboard (called by create_app after the guard is added, so UiHeaders is the outermost middleware). Router dependencies: enabled (QWEN_PROXY_UI, per request) and not_cross_site (a GET/HEAD under /ui/api with Sec-Fetch-Site other than same-origin/none is 403). Every non-GET route uses `writes` = token (hmac.compare_digest vs a per-app secrets.token_urlsafe) + same_origin (Sec-Fetch-Site must be same-origin). No GET may start a process/call Qwen/change state. Settings rows come from _setting_row (input/choices/min/max/step/unit/placeholder all read from settings.SettingSpec) grouped by _GROUPS (name, description, keys). Settings writes refuse keys in LOCKED (403 setting_locked), go through settings_store (whose settings.check_value enforces spec.choices and minimum/maximum), then mutate get_settings() unless the key is in _RESTART or a flag/env/.env source wins. Qwen Code: GET /ui/api/code = _code_body() (code.snapshot() + login_flow.LOGIN.snapshot(), imported at call time so tests can patch LOGIN); POST code/login, code/login/cancel, code/logout (CODE.auth.logout; a failed revoke still answers 200 with error). LOGIN.close() is called from app.py's shutdown, not here."
evidence: "`writes = [Depends(token), Depends(same_origin)]`"
hash: "span2:c2a12edd2a50535d"
quote: "quote:f08fff2fa4dfbe11"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "RequestRecorder"
ordinal: 0
kind: "how"
text: "Dashboard request summaries: RequestRecorder (middleware, /v1/* only) sets a ContextVar summary AND timing.CURRENT = summary.timing; lanes fill it via eventlog.note()/note_switch()/note_error(): app.py (_resolve_project, _turn_events Usage/Done, _Answering), chat_cache._note_chat (new/reused), client._note_chat/_note_switch/_note_queued, server/errors._report (error); QwenClient fills summary.timing directly (qwen_proxy/timing.py). Kept when the final body is sent; keep() then logs timing_line() at INFO for chat requests. timing_health() (/health.timing) takes medians over the latest 50 summaries with a timing, from REQUESTS. Never put prompt/reply text in a note; EmptyReply messages are cut at the first ': '."
hash: "span2:028006d9806b5cd4"
written: "2026-12-17"
commit: "7781ded"
by: "coder"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "stopping"
ordinal: 0
kind: "trap"
text: "uvicorn (0.58) waits for open responses BEFORE running the app's lifespan shutdown, and connection.shutdown() never disconnects a running stream, so the /ui/api/logs/stream SSE must notice Ctrl+C itself: install() finds uvicorn's Server through signal.getsignal(SIGINT).__self__ and the stream polls server.should_exit every dashboard.POLL_SECONDS. Without that, Ctrl+C hangs on 'Waiting for connections to close' while a dashboard is open."
evidence: "`return _stopping or bool(getattr(_server, \"should_exit\", False))`"
hash: "span2:af2b2eafc0b29ef8"
quote: "quote:87492e436e416132"
written: "2026-12-17"
commit: "acef810"
by: "coder"
---
