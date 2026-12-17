# Code map: src/qwen_proxy/server

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured (QWEN_PROJECT, model@project, prompt-derived), _resolve_project goes through the Chrome transport (browser._check_block raises QwenBlocked during a hard block; a captcha or a logged-out tab's relogin waits up to ~3 min), so a hook placed after it (as _scratch/code_backend/HOOKS.md had it) answers 503 qwen_blocked and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable, which router._carry_project bounds. Proven by _scratch/code_wiring/mutants.py hook_after_web_login (kills test_a_project_turn_reaches_qwen_code_during_a_hard_block with 503 and the logged-out test with a timeout)."
evidence: "`return await CODE.serve(body, transport=backend.transport, project=project)`"
hash: "span2:a976a672db49f66e"
quote: "quote:616a2214b95ea761"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "All /ui routes live in install_dashboard (called by create_app after the guard is added, so UiHeaders is the outermost middleware). Router dependencies: enabled (QWEN_PROXY_UI, per request) and not_cross_site (a GET/HEAD under /ui/api with Sec-Fetch-Site other than same-origin/none is 403). Every non-GET route uses `writes` = token (hmac.compare_digest vs a per-app secrets.token_urlsafe) + same_origin (Sec-Fetch-Site must be same-origin). No GET may start a process/call Qwen/change state: tools listing is POST /ui/api/mcp/{name}/tools, Claude import listing is POST /ui/api/mcp/import/claude/list. Settings writes refuse keys in LOCKED (403 setting_locked), go through settings_store, then mutate get_settings() in place unless the key is in _RESTART or a flag/env/.env source wins."
evidence: "`writes = [Depends(token), Depends(same_origin)]`"
hash: "span2:6fa1164f85e6dc88"
quote: "quote:f08fff2fa4dfbe11"
written: "2026-12-17"
commit: "acef810"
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
