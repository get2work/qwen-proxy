# Code map: src/qwen_proxy/server

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/accounts_api.py"
symbol: "add_routes"
ordinal: 0
kind: "where"
text: "The dashboard's routes for the Accounts page: GET /ui/api/accounts, PUT/DELETE /accounts/groups/{name}, PATCH /accounts/{id} (label, enabled), and GET /ui/api/usage/estimate. Files are read and changed in a thread; every change goes through account_changes.change, so the CLI and the page have the same rules. A caller who may not use the accounts gets the default one only and one sentence, the same whether there are others; a change is a 403. No route adds, signs in or removes an account: that is the CLI's. Tests: test_accounts_api.py."
hash: "span2:1ae8ff3e6ec836ac"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/accounts_api.py"
symbol: "add_routes"
ordinal: 0
kind: "where"
text: "The dashboard's account routes: GET/POST /ui/api/accounts, POST /accounts/{id}/login and /login/cancel, DELETE /accounts/{id} (server/removing.py), PATCH /accounts/{id} (label, enabled, take_over), PUT/DELETE /accounts/groups/{name}, GET /ui/api/usage/estimate. Files are read and changed in a thread through account_changes, so CLI and page share the rules; a sign-in is waited for by signin.SIGNINS, never by a request. Every write needs only_trusted and the page's token; an untrusted GET gets the default account only and one sentence. Tests: test_accounts_api.py, test_accounts_signin.py."
hash: "span2:a80b0bba39f1a551"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/accounts_api.py"
symbol: "add_routes"
ordinal: 0
kind: "where"
text: "Dashboard accounts, login/cancel, removal, groups and usage estimate. account_changes shares CLI rules, signin.SIGNINS waits outside requests. For browser account counts body awaits CHATS.ready() best effort before _accounts_body counts CHATS.current(); an unreadable history need not fail an already saved edit."
hash: "span2:01712291ed9a37ef"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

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
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured, _resolve_project goes through the Chrome transport (QwenBlocked during a hard block; a captcha or relogin waits minutes), so a hook after it answers 503 and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable (bounded by router._carry_project) and inside web_frames, never before the decision. Proven by _scratch/code_wiring/mutants.py hook_after_web_login. Also called a second time after the web route stalled twice (stalled=True, from after_stall / code_frames; continues=(head, role)). The route is chosen.code's: None (a browser account without a Qwen Code account) must never fall back to router.CODE, and backend None means a Code account without a browser account."
evidence: "`return await chosen.code.route.serve(`"
hash: "span2:bec73e94fb380216"
quote: "quote:ba762d48c362cd9d"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured, _resolve_project goes through the Chrome transport (QwenBlocked during a hard block; a captcha or relogin waits minutes), so a hook after it answers 503 and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable (bounded by router._carry_project) and inside web_frames, never before the decision. Proven by _scratch/code_wiring/mutants.py hook_after_web_login. Also called a second time after the web route stalled twice (stalled=True, from after_stall / code_frames; continues=(head, role)). The route is chosen.code's: None must never fall back to router.CODE. For an added Code account CodeRuntime.confirm runs first; unless sees_web, neither project() nor transport may reach the linked browser account."
evidence: "`sees_web = chosen.code.sees_web`"
hash: "span2:617da7d60e352ff9"
quote: "quote:d80e67a77bc4f189"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured, _resolve_project goes through the Chrome transport (QwenBlocked during a hard block; a captcha or relogin waits minutes), so a hook after it answers 503 and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable (bounded by router._carry_project) and inside web_frames, never before the decision. Proven by _scratch/code_wiring/mutants.py hook_after_web_login. Also called a second time after the web route stalled twice (stalled=True, from after_stall / code_frames; continues=(head, role)). The route is chosen.code's: None must never fall back to router.CODE. For an added Code account CodeRuntime.confirm runs first; unless sees_web (same login, checked), neither project() nor transport may reach the web account: in a group that one can be another login."
evidence: "`sees_web = backend is not None and chosen.code_sees_web`"
hash: "span2:7f913064ea5885fb"
quote: "quote:1da12d78d909d9d2"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_code_turn"
ordinal: 0
kind: "trap"
text: "The Qwen Code decision must stay BEFORE _login/_resolve_project in chat_completions: with a project configured, _resolve_project goes through the Chrome transport (QwenBlocked during a hard block; a captcha or relogin waits minutes), so a hook after it answers 503 and QWEN_CODE_MODE=fallback never triggers. The web login/project lookup runs only inside the lazy project() callable and inside the web turn, never before the decision. Proven by _scratch/code_wiring/mutants.py hook_after_web_login. Also called a second time after the web route stalled twice (stalled=True; continues=(head, role)). A CodeMoving (of_group, made by _code_of_group) owns the whole turn; the rest is the path for one account. There the route is chosen.code's: None must never fall back to router.CODE. For an added Code account CodeRuntime.confirm runs first; unless sees_web (same login, checked), neither project() nor transport may reach the web account: in a group that one can be another login. In CodeMoving the project's instruction of the group's first web account goes to every Code account of that group on purpose."
evidence: "`sees_web = backend is not None and chosen.code_sees_web`"
hash: "span2:313c65235a29c45f"
quote: "quote:1da12d78d909d9d2"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_grouped"
ordinal: 0
kind: "how"
text: "The account of a request that names none, called by _choose after X-Qwen-Account and an added account's conversation_id. In order: the caller's own API key -> default account, in no group; a recorded chat of the default login -> default; X-Qwen-Group; the group listing the request's project (projects.project_from_request, no network; compared by NAME, any case); accounts.rest; else default. An endpoint without a project (ref None: models, usage, voices) never reads the groups unless the header is sent. accounts.load_groups raises 503 for a broken file that may have groups. An untrusted caller gets only the default account, if the group has it. Nothing moves between accounts yet. A new endpoint with a project must pass ref and messages to web_backend, else it runs on the default account whatever the group. Tests: test_account_groups.py."
hash: "span2:94cebd65c3169b68"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_grouped"
ordinal: 0
kind: "how"
text: "The account of a request that names none, called by _choose after X-Qwen-Account and an added account's conversation_id. In order: an untrusted caller with X-Qwen-Group -> 403, before anything is looked up; the caller's own API key -> default account, in no group; a recorded chat of the default login -> default; X-Qwen-Group; the group listing the request's project (projects.project_from_request, no network; compared by NAME, any case); accounts.rest; else default. An endpoint without a project (ref None: models, usage, voices) never reads the groups unless the header is sent. accounts.load_groups raises 503 for a broken file that may have groups. An untrusted caller gets only the default account, if the group has it; every refusal about groups it can get is account_runtime.not_for_this_caller(), one text (Chosen.only_default for the Code route), and a broken file is told without its path. Nothing moves between accounts yet. A new endpoint with a project must pass ref and messages to web_backend, else it runs on the default account whatever the group. Tests: test_account_groups.py."
hash: "span2:29866c1aede8db10"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_grouped"
ordinal: 0
kind: "how"
text: "The account of a request that names none, called by _choose after X-Qwen-Account and an added account's conversation_id. In order: an untrusted caller with X-Qwen-Group -> 403, before anything is looked up; the caller's own API key -> default account, in no group; a recorded chat of the default login -> default; X-Qwen-Group; the group listing the request's project (projects.project_from_request, no network; compared by NAME, any case); accounts.rest; else default. An endpoint without a project (ref None: models, usage, voices) never reads the groups unless the header is sent. accounts.load_groups raises 503 for a broken file that may have groups; request code awaits app._chosen, which tries again while the file is only busy. An untrusted caller gets only the default account, if the group has it; every refusal about groups it can get is account_runtime.not_for_this_caller(), one text (Chosen.only_default for the Code route), and a broken file is told without its path. Moves start from here: Chosen.group/known set and not only_default (server/moving.py). A new endpoint with a project must pass ref and messages to web_backend, else it runs on the default account whatever the group. Tests: test_account_groups.py."
hash: "span2:6f40a9ac8ec1aa48"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "_grouped"
ordinal: 0
kind: "how"
text: "The account of a request that names none, called by _choose after X-Qwen-Account and an added account's conversation_id. In order: an untrusted caller with X-Qwen-Group -> 403, before anything is looked up; the caller's own API key -> default account, in no group; a recorded chat of the default login -> default; X-Qwen-Group; the group listing the request's project (projects.project_from_request, no network; compared by NAME, any case); accounts.rest; else default. An endpoint without a project (ref None: models, usage, voices) never reads the groups unless the header is sent. accounts.load_groups raises 503 for a broken file that may have groups; request code awaits app._chosen, which asks again (shared.once_readable) while the file is only busy. An untrusted caller gets only the default account, if the group has it; every refusal about groups it can get is account_runtime.not_for_this_caller(), one text (Chosen.only_default for the Code route), and a broken file is told without its path. Moves start from here: Chosen.group/known set and not only_default (server/moving.py web_rules, server/code_moving.py code_rules). A new endpoint with a project must pass ref and messages to web_backend, else it runs on the default account whatever the group. Tests: test_account_groups.py."
hash: "span2:965ca1130e90921d"
written: "2026-12-24"
commit: "389bc71"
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
file: "src/qwen_proxy/server/app.py"
symbol: "_sse_body"
ordinal: 0
kind: "trap"
text: "Normally the role chunk goes out right after the 0.5 s preflight, before any event. For a turn that may move to another account (late=True, set when _Answering.account is set) it must not: the role counts as part of the reply, so only \": keep-alive\" goes out until the first event. Code that asks \"did a role go out\" must use `start and not waits`, not `start` (the rescue to Qwen Code does)."
evidence: "`waits = start and late and first is _WAITING`"
hash: "span2:51d09c3ee36b7d2d"
quote: "quote:7d395323ae8e72cd"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "shutdown"
ordinal: 0
kind: "how"
text: "Order at a stop: uvicorn waits for open replies (under the tray cli.STOP_REPLIES_SECONDS, else without end), lifespan writes chats.json and sends.db (write_records) BEFORE mcp.run and everything else ends, then shutdown() closes all parts at the same time for SHUTDOWN_SECONDS and writes the records again. The sum must stay well under tray_process._STOP_TIMEOUT (15 s) and CodeAuth.close under SHUTDOWN_SECONDS: test_shutdown.py test_the_whole_shutdown_fits_in_the_trays_patience. A new part to close goes into the `closing` table, not before it."
hash: "span2:da9e618ff8a1a5cd"
written: "2026-12-23"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "shutdown"
ordinal: 0
kind: "how"
text: "Order at a stop: uvicorn waits for open replies (under the tray cli.STOP_REPLIES_SECONDS, else without end); lifespan writes chats.json and sends.db (write_records, RECORDS_SECONDS at most, whatever the disk does) before mcp.run and everything else ends; shutdown() closes all parts at the same time for SHUTDOWN_SECONDS, writes the records again (LAST_RECORDS_SECONDS), and ending.process_ends(END_SECONDS) ends a process that cli._serve armed and that still waits for a thread. The sum must stay under tray_process._STOP_TIMEOUT (15 s) and CodeAuth.close under SHUTDOWN_SECONDS: test_shutdown.py test_the_whole_shutdown_fits_in_the_trays_patience. A new part to close goes into the `closing` table, not before it. Never write to the disk on the event loop here, nor with asyncio.to_thread: the interpreter waits for those threads (up to 300 s), so use ending.within or ChatLog.flush_apart."
hash: "span2:fa8f2ba3c7b05ee9"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "shutdown"
ordinal: 0
kind: "how"
text: "Order at a stop: uvicorn waits for open replies (under the tray cli.STOP_REPLIES_SECONDS, else without end); lifespan writes chats.json and sends.db (write_records, RECORDS_SECONDS at most, whatever the disk does) before mcp.run and everything else ends; shutdown() closes all parts at the same time for SHUTDOWN_SECONDS, writes the records again (LAST_RECORDS_SECONDS), and ending.process_ends(END_SECONDS) ends a process that cli._serve armed and that still waits for a thread. The Chromes being started for turns that move (shared.STARTS.tasks()) are ended before RUNTIMES.close(), in added_accounts. The sum must stay under tray_process._STOP_TIMEOUT (15 s) and CodeAuth.close under SHUTDOWN_SECONDS: test_shutdown.py test_the_whole_shutdown_fits_in_the_trays_patience. A new part to close goes into the `closing` table, not before it. Never write to the disk on the event loop here, nor with asyncio.to_thread: the interpreter waits for those threads (up to 300 s), so use ending.within or ChatLog.flush_apart."
hash: "span2:d52ed2c2279a7db9"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/app.py"
symbol: "shutdown"
ordinal: 0
kind: "how"
text: "Order at a stop: uvicorn waits for open replies (under the tray cli.STOP_REPLIES_SECONDS, else without end); lifespan writes chats.json and sends.db (write_records, RECORDS_SECONDS at most) before everything else ends; shutdown() closes all parts at the same time for SHUTDOWN_SECONDS, writes the records again (LAST_RECORDS_SECONDS), and ending.process_ends(END_SECONDS) ends an armed process that still waits for a thread. The sign-ins (SIGNINS.tasks()) are cancelled first, as they may be starting a Chrome: added_accounts and web wait for that. The Chromes being started for turns that move (shared.STARTS.tasks()) end before RUNTIMES.close(). The sum must stay under tray_process._STOP_TIMEOUT (15 s) and CodeAuth.close under SHUTDOWN_SECONDS: test_shutdown.py. A new part to close goes into the `closing` table. Never write to the disk on the event loop here, nor with asyncio.to_thread: use ending.within or ChatLog.flush_apart."
hash: "span2:b61c9c7f7817bbb7"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/chat_accounts.py"
symbol: "remove"
ordinal: 0
kind: "how"
text: "Dashboard Forget and successful prune invalidate matching entries in the default or already running account cache before CHATS.remove_apart. Do not start a cold account to forget history. See test_chat_forget.py."
hash: "span2:e06e68403f5098ee"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/code_moving.py"
symbol: "CodeMoving"
ordinal: 0
kind: "how"
text: "One request's Qwen Code side in a group; app._code_of_group makes it (code_rules: rotation on, trusted caller, two or more enabled Code accounts). With exactly one it is a OneCode: the old path in _code_turn serves the turn, OneCode gives web_down for fallback and remembers when the account is back; None: rotation off, no group, untrusted caller. Per account: Turn.next (look = _look) -> confirm() + _look again (_trouble) -> CodeRoute.attempt -> a response, an Unserved (error None: nothing was sent) or a raised error (code/ id, or a non-streamed reply that broke off). confirm() must come before a verdict on the weekly %: until then route.web is NoWeb and the % looks unknown. A move is booked by _moved, called through posting= right before the POST: a refused project or a login that cannot be renewed books none, a token the gateway itself refuses (401) does. then() wraps web_turn: a web limit is told with the Code accounts' troubles. With two or more web accounts a conversation too long for the first one is a 429 or goes with a summary (moving._address), where rotation off sends it whole. Tests: test_code_moving.py, test_code_order.py, test_rotation_together.py."
hash: "span2:4316e2c90bcc80ab"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/code_moving.py"
symbol: "CodeMoving"
ordinal: 0
kind: "how"
text: "One request's Qwen Code side in a group; app._code_of_group makes it (code_rules: rotation on, trusted caller, two or more enabled Code accounts). Otherwise OneCode.of may serve the old path in _code_turn (see its entry). Per account: Turn.next (look = _look) -> confirm() + _look again (_trouble) -> CodeRoute.attempt -> a response, an Unserved (error None: nothing was sent) or a raised error (code/ id, or a non-streamed reply that broke off). confirm() must come before a verdict on the weekly %: until then route.web is NoWeb and the % looks unknown. A move is booked by _moved, called through posting= right before the POST: a refused project or a login that cannot be renewed books none, a token the gateway itself refuses (401) does. then() wraps web_turn: a web limit is told with the Code accounts' troubles. With two or more web accounts a conversation too long for the first one is a 429 or goes with a summary (moving._address). Tests: test_code_moving.py, test_code_order.py, test_rotation_together.py."
hash: "span2:4316e2c90bcc80ab"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/code_moving.py"
symbol: "_web_is_down"
ordinal: 0
kind: "trap"
text: "\"Down\" (QWEN_CODE_MODE=fallback) is what THIS turn can reach. When moving.web_rules does not let it leave at a block or captcha, only its own web account counts, else it would get a 503 although Qwen Code is free. When it may leave, another account at a limit counts as down as well: Moving would find nobody and wait 3 minutes at the captcha. Tests: test_code_moving.py."
evidence: "`return rules is None or not rules.leaves(event) or all(rotation.why_not(m, ask) is not None for m in everyone)`"
hash: "span2:453de8548ad5dfc7"
quote: "quote:19ec47e2729e7223"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/code_moving.py"
symbol: "of"
ordinal: 0
kind: "how"
text: "OneCode.of: a group with browser accounts gives a OneCode only with two or more enabled ones and rotation on (`fallback` then looks at them; with one, None: it looks at the linked one as with rotation off). A group whose browser list is empty, with exactly one enabled Code account, gives one also with QWEN_PROXY_ROTATE=0, so that its limit is a 429. None for an untrusted caller. Tests: test_code_moving.py, test_rotate_default.py."
hash: "span2:71475556c90908a0"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/code_moving.py"
symbol: "take"
ordinal: 0
kind: "how"
text: "Can run twice in one request (again after the web route stalled twice): _tried keeps an account from being asked again. With continues[1] (part of the reply is out) the order and the return are off, so no other account is taken for them. That is reached for real by QWEN_CODE_MODE=fallback and a web turn whose reasoning went out and that stalls twice: test_rotation_together.py -k without_a_change_of_account. An attempt runs under waits.answering, only confirm() counts in the request's clock."
evidence: "`if continues is not None and continues[1]:  # part of the reply is out: no other account for the order or the return`"
hash: "span2:5ca372c59fb94ca1"
quote: "quote:25d45777b59b6b97"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/control_api.py"
symbol: "add_routes"
ordinal: 0
kind: "how"
text: "GET /ui/api/control exposes the start id, availability, costs, pending settings, expected address and rollback notes. Both POSTs require dashboard writes and may_restart (_trusted_caller). /control/restart rejects stale ids, recomputes waiting from dashboard._pending excluding flag/env/.env overrides, sends running and stored values to APP.restart. 202 means the app accepted, not that a new server started. /control/put-back/seen clears notes and returns updated state. Tests: tests/test_restarting.py."
hash: "span2:f0f2bda116a00003"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/control_api.py"
symbol: "add_routes"
ordinal: 0
kind: "how"
text: "Registers desktop_api with the same writes guard. /control gives start id, running costs, pending settings, address and rollback; restart rechecks id and _waiting (exclude UNUSED and flag/env/.env winners). _after warns peers about cut_off. APP.restart acceptance (202) is not proof of startup. See test_restarting.py."
hash: "span2:d6b556dd0f6a2f70"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
text: "create_app installs /ui after RequestGuard so UiHeaders covers refusals. GET/HEAD under /ui/api/ refuse supplied Sec-Fetch-Site other than same-origin or none; /session checks Origin and only accepts same-origin when Sec-Fetch-Site is present. Writes require X-QP-Token and same_origin (trusted WireGuard requires Origin; primary requires same-origin Fetch Metadata). Status advertises tunnel URLs only to trusted peers. /captcha/recheck uses current_backend, not get_backend: the default startup and watcher use client._backend outside the app getter, whereas an injected factory uses only app.state.backend. No client creation for this POST. GET /usage/history is SendLog.report in a thread (sends.db); no page uses it yet."
hash: "span2:82354804b1cd294d"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "create_app installs /ui after RequestGuard so UiHeaders covers refusals. GET/HEAD under /ui/api/ refuse supplied Sec-Fetch-Site other than same-origin or none; /session checks Origin and only accepts same-origin when Sec-Fetch-Site is present. Writes require X-QP-Token and same_origin (trusted WireGuard requires Origin; primary requires same-origin Fetch Metadata). Status advertises tunnel URLs only to trusted peers. What a caller who may not use the added accounts sees: told_of_accounts (app._trusted_caller(reads=True), or accounts.ever() is False) closes /logs and /logs/stream with a 403 (an open stream ends) and strips the request list (RequestSummary.as_dict(accounts=False)); usage/history keeps only the default account. captcha/focus and captcha/recheck take {account} (server/attention.py); without one, recheck uses current_backend, not get_backend: the default startup and watcher use client._backend outside the app getter, whereas an injected factory uses only app.state.backend. No client creation for recheck. The accounts' and the estimate's routes: accounts_api.add_routes. GET /usage/history is SendLog.report in a thread (sends.db); no page uses it."
hash: "span2:fea28698e2da0096"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "create_app installs /ui after RequestGuard so UiHeaders covers refusals. GET/HEAD under /ui/api/ refuse supplied Sec-Fetch-Site other than same-origin or none; /session checks Origin. Writes require X-QP-Token and same_origin. Status advertises tunnel URLs only to trusted peers. told_of_accounts (app._trusted_caller(reads=True), or accounts.ever() is False): else /logs and /logs/stream are a 403 (an open stream ends), the request list is stripped and usage/history keeps only the default account. captcha/focus and captcha/recheck take {account} (server/attention.py); without one, recheck uses current_backend and creates no client. `signed_in` (from app) is told when somebody signed in in an account's Chrome. Account and estimate routes: accounts_api.add_routes. GET /usage/history is SendLog.report in a thread; history.js shows it. POST /chats/prune with older_than passes `unused` to chats.delete_chats."
hash: "span2:8794674f8d53e6d2"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "create_app installs /ui after RequestGuard so UiHeaders covers refusals. GET/HEAD under /ui/api/ refuse supplied Sec-Fetch-Site other than same-origin or none; /session checks Origin. Writes require X-QP-Token and same_origin. Before the catch-all, accounts_api.add_routes gets signed_in and control_api.add_routes gets the same writes dependencies for restart and acknowledging put-backs. Status advertises tunnel URLs only to trusted peers. Without told_of_accounts, logs are refused (open stream ends) and requests stripped. Usage history calls SendLog.report in a thread, restricting untrusted readers to default. captcha/focus and captcha/recheck take {account}; without one, recheck uses current_backend. /chats/prune with older_than passes unused to chats.delete_chats."
hash: "span2:6bd2eb75527dfa31"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/dashboard.py"
symbol: "install_dashboard"
ordinal: 0
kind: "how"
text: "Register routes before the /ui catch-all. Retitle, accounts, control (including desktop), live and setup receive writes (token + same_origin); each gates sensitive actions separately. Live gets state.live, setup calls _save_settings. Legacy /chats without account differs from the account-aware list. See test_dashboard_api_security.py and test_chat_accounts.py."
hash: "span2:0215a2bd003bfd91"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
text: "Middleware always installed for /v1/*, even without UI. _CURRENT and timing.CURRENT point to one request summary and its Timing. keep runs once after final body send, or from finally (unfinished response marked errored). RequestLog.add adds timing.tool_calls to a separate running total only for 2xx /v1/chat/completions with no error. CodeRoute._attempt marks relayed gateway errors; server.errors._report marks generated error frames. RequestLog.clear resets both summaries and total. health_body uses REQUESTS.tool_calls for /health and /ui/api/status; timing_health medians still use the latest 50 timed rows. Never note prompt or reply text."
see_also: "tests/test_tool_counts.py, tests/test_request_timing.py"
hash: "span2:13a658886fd1ba7e"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "RequestRecorder"
ordinal: 0
kind: "how"
text: "Middleware always installed for /v1/*, even without UI. It calls REQUESTS.begin(summary) at once; add() takes it out of the open ones, and REQUESTS.answering(account_id) says whether an unfinished request is on that account (server/removing.py refuses then). _CURRENT and timing.CURRENT point to one request summary and its Timing. keep runs once after the final body send, or from finally (unfinished response marked errored). RequestLog.add adds timing.tool_calls to a running total only for 2xx /v1/chat/completions with no error. Never note prompt or reply text. Tests: tests/test_tool_counts.py, tests/test_request_timing.py."
hash: "span2:c6a189aad8f6542c"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "RequestRecorder"
ordinal: 0
kind: "how"
text: "Middleware for HTTP /v1/* even without UI. REQUESTS.running counts calls around await self.app on the event loop, decremented in finally; /control shows that count. Distinct from REQUESTS.begin → add: keep runs once at final body send or from finally (unfinished marked errored), ending answering(account_id) used by server/removing.py. _CURRENT and timings.CURRENT hold the summary and Timing. RequestLog.add totals tool calls only for successful 2xx /v1/chat/completions. Never note prompt or reply text. Tests: test_tool_counts.py, test_request_timing.py, test_restarting.py::test_running_requests_are_counted."
hash: "span2:db37195cf84081f3"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "RequestRecorder"
ordinal: 0
kind: "how"
text: "For /v1 requests REQUESTS.running spans await self.app, unlike keep() at final body or failure. eventlog.hold enters the request's ExitStack until finally, including disconnect: app.chat_completions uses this to protect a named chat before login or project waits. See test_chat_accounts.py and test_restarting.py."
hash: "span2:ed58f9ab5972b55c"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/eventlog.py"
symbol: "as_dict"
ordinal: 1
kind: "how"
text: "RequestSummary for the request list. accounts=False (dashboard.told_of_accounts said no) leaves out account, account_label, moves and backend_reason, and cuts the error to its code, as those texts name accounts and groups. A new field that can name an account must be handled here. Log lines have no such gate: dashboard.may_read_log closes the log as a whole. Tests: test_rotation_together.py -k \"request_list or log_is_closed\"."
hash: "span2:1eb36d701765700b"
written: "2026-12-24"
commit: "389bc71"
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

---
file: "src/qwen_proxy/server/live_api.py"
symbol: "Live"
ordinal: 0
kind: "how"
text: "One run per dashboard state at a time. start requires current id and confirmation, then runs live_check.from_page on a daemon thread against loopback. answer matches run, question and offered choice. Timeout or cancellation wakes the worker through the condition. Snapshot separates directions from report. Even GET is trusted-only."
hash: "span2:fab9339ff6e89c85"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "Moving"
ordinal: 0
kind: "how"
text: "One web turn over the accounts of its group (rotation step 4; QWEN_PROXY_ROTATE off by default). app.web_turn makes one only when web_rules(chosen) is not None (rotation on, group with 2+ enabled accounts, trusted caller) and the request is t2t/search without files, conversation_id or parent_id; else HEAD's path. begin() prepares the first account before the stream starts (so a refused project is a 400); events() passes _turn_events on; the FIRST event means landed: home kept in HOMES, no move after it. An ErrorEvent as first event still moves. Each account gets a request of its own from app.prepared (login, project, ChatRequest), sharing one SendBudget, with hold (client.create_chat asks it before a backup model takes over) and all_files on an account moved to. rotation.Turn decides everything; _look adds too_long and not_running to why_not; what can only be asked (Chrome runs: usable, signed in, project: carry_project) is checked in prepared, and a failure there before a send passes the account over. Final error: limits give Turn.final's verdict, any other failure is told as it is. Tests: test_moving.py, and one move over the real BrowserTransport in test_account_groups.py."
hash: "span2:3d7b9761b6805d3c"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "Moving"
ordinal: 0
kind: "how"
text: "One web turn over the accounts of its group (rotation step 4; QWEN_PROXY_ROTATE off by default). app.web_turn makes one only when web_rules(chosen) is not None (rotation on, group with 2+ enabled accounts, trusted caller) and the request is t2t/search without files, conversation_id or parent_id; else HEAD's path. begin() prepares the first account before the stream starts (so a refused project is a 400); events() passes _turn_events on; the FIRST event means landed: home and what the conversation carries kept in HOMES, no move after it. An ErrorEvent as first event still moves. Each account gets a request of its own from app.prepared (login, project, ChatRequest); _address adds one shared SendBudget, hold (client.create_chat asks it before a backup model takes over), all_files and preface. An account counts as asked only when SendBudget.posted rose (chats/new, a tab that cannot be attached or a block noticed before the post do not count): else it is passed over. Size: _look measures the request without a project early, _address again with preface and the target project's instruction, client.create_chat once more on the prepared turn (files written into the prompt), all against model_info.prompt_cap. Final error: Turn.final. Tests: test_moving.py, and one move over the real BrowserTransport in test_account_groups.py."
hash: "span2:9d597deee50a2651"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "Moving"
ordinal: 0
kind: "how"
text: "One web turn over the accounts of its group (QWEN_PROXY_ROTATE, off by default). app.web_turn makes one only when web_rules(chosen) is not None (rotation on, group with 2+ enabled accounts, trusted caller) and the request is t2t/search without files, conversation_id or parent_id; else the path without a group. begin() prepares only the turn's own account, so a refused project is a 400; another account, or a wait for the person, is left to events() (self._picked), because a client that leaves is noticed only there. The FIRST event means landed: home and what the conversation carries kept in HOMES, no move after it; an ErrorEvent as first event still moves. Each account gets a request of its own from app.prepared; _address adds what this module says about it. An account counts as asked only when SendBudget.posted rose (chats/new, a tab that cannot be attached or a block noticed before the post do not count): else it is passed over. Size: _look measures the request without a project early, _address with preface and the target project's instruction, client.create_chat once more on the prepared turn, all against model_info.prompt_cap. A scout is given back at the first event, at an error and in events' finally. Final error: Turn.final, plus a sentence when the breaker ended the moves. Tests: test_moving.py, test_moving_start.py, test_moving_captcha.py, test_rotation_together.py; one move over the real BrowserTransport in test_account_groups.py."
hash: "span2:2d589738adc6ac6f"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "Moving"
ordinal: 0
kind: "how"
text: "One web turn over the accounts of its group (QWEN_PROXY_ROTATE, on by default). app.web_turn makes one only when web_rules(chosen) is not None (rotation on, group with 2+ enabled accounts, trusted caller) and the request is t2t/search without files, conversation_id or parent_id; else the path without a group. begin() prepares only the turn's own account, so a refused project is a 400; another account, or a wait for the person, is left to events() (self._picked), because a client that leaves is noticed only there. The FIRST event means landed: home and what the conversation carries kept in HOMES, no move after it; an ErrorEvent as first event still moves. Each account gets a request of its own from app.prepared; _address adds what this module says about it. An account counts as asked only when SendBudget.posted rose: else it is passed over. Size: _look measures the request without a project early, _address with preface and the target project's instruction, client.create_chat once more on the prepared turn, all against model_info.prompt_cap. A scout is given back at the first event, at an error and in events' finally. Final error: Turn.final. Tests: test_moving.py, test_moving_start.py, test_moving_captcha.py, test_rotation_together.py, test_rotate_default.py."
hash: "span2:19668f178affddf6"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_address"
ordinal: 0
kind: "how"
text: "What the prepared request gets from this module: the one SendBudget, hold, may_send, all_files, preface, carry. Three cases for the size. `moved` (another account) and `arrives` (the own account, for a turn Qwen Code could not take and whose conversation no chat there holds: from_code, no home, not _has_chat): _carry gives a summary where the whole is too long, and without one _must_fit raises before anything is sent. Else only handoff.again. For `arrives` the instruction of the own account's project is read by _instruction (cached by ProjectRegistry.details), as Prepared.project has none there. from_code is set in app.web_turn BEFORE begin(), together with of_group.web. Tests: test_rotation_together.py."
evidence: "`arrives = not moved and self.from_code and self.turn.home is None and not _has_chat(ready)`"
hash: "span2:10de05d7ceed310c"
quote: "quote:388c3cd22c8469d4"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_address"
ordinal: 0
kind: "how"
text: "What the prepared request gets from this module: the one SendBudget, hold, may_send, all_files, preface, carry. Three cases for the size. `moved` (another account) and `arrives` (the own account, for a turn Qwen Code could not take and whose conversation no chat there holds: from_code, no home, not _has_chat): _carry gives a summary where the whole is too long, and without one _must_fit raises before anything is sent. Else only handoff.again when handoff.enabled(moves=True). For `arrives` the instruction of the own account's project is read by _instruction, as Prepared.project has none there. from_code is set in app.web_turn BEFORE begin(). Tests: test_rotation_together.py."
evidence: "`arrives = not moved and self.from_code and self.turn.home is None and not _has_chat(ready)`"
hash: "span2:9b02fd97820243e1"
quote: "quote:388c3cd22c8469d4"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_at_captchas"
ordinal: 0
kind: "trap"
text: "app.web_turn(role_sent=True) turns the rules off (part of the reply is out) but keeps their other fields, so `rules.captcha` alone still says `now`. Ask rules.on or Rules.leaves(), never the field. LEAVES and AGAIN are ContextVars that _try clears: set them again before each run. Tests: test_moving_captcha.py."
evidence: "`captcha.LEAVES.set(self._leaves_captcha if member is not None and self.turn.rules.on else None)`"
hash: "span2:5833bd29cd85206e"
quote: "quote:32abfb46d89566cc"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_may_leave"
ordinal: 0
kind: "trap"
text: "A captcha or a block moves a turn only when Qwen cannot have it, or it could be answered twice. The send whose own challenge is the error is counted in budget.posted too: exc.taken False takes off that one only, an earlier post on this account (a stall) still counts. Do not simplify it to `not exc.taken`. Tests: test_moving_captcha.py."
evidence: "`taken = posted > (0 if exc.taken else 1)`"
hash: "span2:fa1500fb243bb895"
quote: "quote:1109c29861a299c7"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_person"
ordinal: 0
kind: "how"
text: "With QWEN_PROXY_ROTATE_CAPTCHA=wait a turn waits here at a captcha that was there before it, and sends nothing into it. SendBudget.stopped holds the captcha a summary of this request met there. It is dropped when the captcha was solved while waited for, or when none is pending and captchas are kept until solved (captcha._kept()). With `never` \"not pending\" can also mean that a wait ended, so there it stays and the account is not asked again in this request. Tests: test_rotation_together.py -k who_answers, test_moving_captcha.py."
evidence: "`if captcha._kept() and not (state.pending or state.blocked):`"
hash: "span2:7b49542af9fa2170"
quote: "quote:bacc7c6d03c02ffa"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "_try"
ordinal: 0
kind: "how"
text: "Prepares the turn for one account. The own one: _person (a captcha that was there before), _still, prepare, _address, _remember_project. Another one: app's reach (the own project through moving.held FIRST, the size with its instruction, the group again, then usable), SCOUTS.go, prepare, _address. `needed` = the turn's own account has a trouble; without it (least_used, return) reach gets start=False and there is no scout, and an account passed over for an AccountError goes back to the end of the queue, as it may be started once the turn needs it. captcha.LEAVES/AGAIN are cleared in the finally, so _attempts sets them again before each run. A scout is given back on every way out but success. Tests: test_moving_start.py, test_moving_captcha.py, test_account_order.py, test_rotation_at_once.py."
hash: "span2:878d766d6868eb08"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "in_group"
ordinal: 0
kind: "how"
text: "check_group, read again while accounts.json is just being replaced (shared.once_readable). A group can be edited while a turn waits, so it is asked after every wait, for the turn's own account too: in _try before that one is prepared, in app.reach before a Chrome is started, in app.prepared before the project is touched, in captcha.AGAIN (before a challenged request goes out again) and in ChatRequest.may_send, which client.create_chat awaits right before each send. check_group wants the home still in the group, but only `member` on. Tests: test_moving_start.py, test_rotation_together.py."
hash: "span2:176281bdc910de29"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "place"
ordinal: 0
kind: "how"
text: "The turn's project on the account it moves to; held() is the same question on its own account, and both go through app._look_up_project, which has the fallbacks of _resolve_project. Files of the own account must all be there (Counter of (name, size); unknown counts as missing). Instruction: created with the first project's; empty there = filled in by projects.set_instruction (PUT, never tried live; after a failure the project is read again, as it may have been set); different there = left alone, and Carried goes with the conversation: HOMES keeps it, _address puts it into every NEW chat as ChatRequest.preface (payload.build_prompt; never in a follow-up, never in request.messages, by which chat reuse and HOMES know the conversation). A later move compares with the FIRST project's text, not that of the account in between. Not covered: somebody edits the target project by hand to the same text while the conversation runs; its next new chat has it twice."
hash: "span2:3e644830aa43247b"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/server/moving.py"
symbol: "still_on"
ordinal: 0
kind: "how"
text: "Whether an account is in the group and on, asked before its project is read for a turn that goes elsewhere (app.reach, code_moving._read_project). Else nothing more goes to it and only what is known counts: held(asked=False) reads ProjectRegistry.last_details, and a project never read keeps the turn at its limit error. Tests: test_rotation_together.py -k switched_off."
hash: "span2:764eeb2f6c41ff36"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/removing.py"
symbol: "remove"
ordinal: 0
kind: "how"
text: "DELETE /ui/api/accounts/{id}. Browser account (_browser): `leaving` is set first so no request slips in, then _idle (409 while it answers), cancel its sign-in and Chrome start, close it, cdp.close_browser for a Chrome a command or earlier server started, then account_changes.removed + save. Until the save every failure sets leaving back; after it nothing raises, and what could not be deleted is said in `notice`. With the last added account the groups go too unless one still matters (account_changes._matters_alone). Tests: test_accounts_signin.py."
hash: "span2:264935f106ea06f4"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/retitle_api.py"
symbol: "add_routes"
ordinal: 0
kind: "how"
text: "Both /chats/retitle/preview and /chats/retitle require trusted writes for one account. Apply recomputes each proposal, excludes active ids and uses chats.original_login. _rename rechecks before send; only confirmed changes reach set_title(before=...) and save_apart. Never retry an uncertain result here. See test_retitle_api.py."
hash: "span2:a9d467382bcaaae0"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/setup_api.py"
symbol: "allow"
ordinal: 0
kind: "how"
text: "locked_why distinguishes expert locks from caller restrictions. allow gates TRUSTED changes and combines browser, tunnel, topic and model questions before saving. Its return means confirmed managed start, not general permission. follow forwards live model changes to MLX.follow. See test_setup_api.py."
hash: "span2:4119ef029fa4652c"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/shared.py"
symbol: "Scouts"
ordinal: 0
kind: "how"
text: "When many turns meet a limit at once, one goes to the next account (per account and model) and the others wait for its first event, unless that account answered within GOOD_SECONDS. go() returns the Scout to the turn that is one, and whoever got it MUST call back(), also when it leaves: Moving does at the first event, at an error and in events' finally. The waiting ones look every LOOK_SECONDS whether the scout met a trouble, and go on after SCOUT_SECONDS. A test that puts a Scout into SCOUTS._out by hand must give it back. Tests: test_moving_start.py, test_rotation_at_once.py."
hash: "span2:c845b68f846177b8"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/shared.py"
symbol: "Starts"
ordinal: 0
kind: "how"
text: "The Chromes being started for turns that move: one task per account in an empty context, waited for by all turns and cancelled by none; app.shutdown ends STARTS.tasks() before the accounts are closed. A turn waits min(START_SECONDS from the start's beginning, waits.left()). A failure is kept AGAIN_SECONDS (trouble(), read by Moving._look); a signed-out account is not kept here by a start: moving.usable passes it over by switches.logged_in while its Chrome is closed. Shown as /health.rotation.starting. Tests: test_moving_start.py."
hash: "span2:3eda3a4129b1621c"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/shared.py"
symbol: "Starts"
ordinal: 0
kind: "how"
text: "The Chromes being started for turns that move: one task per account in an empty context, waited for by all turns; app.shutdown ends STARTS.tasks() before the accounts are closed, stop(id) ends one of an account that is being removed, forget(id) drops the kept failure after a sign-in. A turn waits min(START_SECONDS from the start's beginning, waits.left()). A failure is kept AGAIN_SECONDS (trouble(), read by Moving._look). AccountNotSignedIn and LoginUnchecked are logged as \"cannot take turns over\", not as a Chrome that could not be started. Shown as /health.rotation.starting. Tests: test_moving_start.py."
hash: "span2:8a064b1a27f9ef93"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---
