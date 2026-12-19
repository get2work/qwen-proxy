# Code map: src/qwen_proxy/server

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/app.py"
symbol: "_EventPump"
ordinal: 0
kind: "how"
text: "_run only enqueues. _sse preflight and then _sse_body read serially; web_frames also sends its own pump to _sse_body. A getter retained over _WAITING may already hold the first event; consume it before touching a backlog. Only with no getter and qsize > 1 can next yield once then get_nowait. tests/test_buffered_events.py covers the reader counts, timeout race, cancellation and SSE heartbeats."
hash: "span2:f3787f5c8dc17965"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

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
text: "GET /ui/api/settings row `pending`: config.env (settings_store.stored_values once per GET), masked via mask for non-secrets before parsing/formatting, compared with running value. Missing or blank config-sourced key is pending its default. Secrets give \"set\"/\"\". Row `separator` is SettingSpec.list_separator. Tests: tests/test_dashboard_settings_meta.py."
hash: "span2:31bae9093ed42f80"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "create_app installs /ui after RequestGuard so UiHeaders covers refusals. GET/HEAD under /ui/api/ refuse supplied Sec-Fetch-Site other than same-origin or none; /session checks Origin and only accepts same-origin when Sec-Fetch-Site is present. Writes require X-QP-Token and same_origin (trusted WireGuard requires Origin; primary requires same-origin Fetch Metadata). Status advertises tunnel URLs only to trusted peers. /captcha/recheck uses current_backend, not get_backend: the default startup and watcher use client._backend outside the app getter, whereas an injected factory uses only app.state.backend. No client creation for this POST."
hash: "span2:31f815e7a459200a"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "same_origin"
ordinal: 0
kind: "how"
text: "All dashboard writes require token plus same_origin. On trusted WireGuard, trusted() checks a supplied Origin is single and exact and any Sec-Fetch-Site is same-origin for writes. This dependency also requires the Origin to be present; private HTTP may omit Sec-Fetch-Site. Otherwise the original same-origin Fetch Metadata requirement applies. Test: test_wireguard_serve.py through create_app + ASGITransport."
hash: "span2:6a888fde4dd0be0a"
written: "2026-12-19"
commit: "afe2c42"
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

---
file: "src/qwen_proxy/server/guard.py"
symbol: "RequestGuard"
ordinal: 0
kind: "how"
text: "With settings.wireguard set, _tunnel_request reserves non-loopback sockets and the tunnel Host on any socket. Only wireguard.trusted may pass those through to MCP and the app/dashboard; skip general Host/Origin allowlists and CORS even if wildcarded. test_wireguard_guard.py uses ASGITransport: the URL sets scope.server, client sets scope.client and a Host override does not change the socket."
hash: "span2:1ab98ba5d723facb"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---
