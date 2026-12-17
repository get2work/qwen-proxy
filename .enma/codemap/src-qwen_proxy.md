# Code map: src/qwen_proxy

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/browser.py"
symbol: "_headers"
ordinal: 0
kind: "how"
text: "In browser mode we only send content-type/source/version/Authorization: the bx-* WAF headers come from Aliyun baxiaCommon 2.5.38, which the Qwen SPA loads and which REPLACES window.fetch (initFetch -> preRequest -> addNCParamToRequest) and appends bx-ua (+bx-umidtoken when needUmidToken) as headers for URLs matching its checkApiPath list (main.js Im: /api/v2/chat/completions, /api/v2/chats, /api/v2/files/getstsToken ...). So our in-page fetch is signed for free - but only as well as the uab module is warmed: preRequest waits only awscTimeout+200 ms for AWSC, then sends a 'default_not_loaded' UA, and the uab token is built from mouse/keystroke/focus logs (MaxMTLog/MaxKSLog/MaxFocusLog in initPostAWSC). The page's own gate before such calls is Fm()/Pm() (window.AWSC.configFYEx && window.baxiaCommon && __baxia__.baxiaPromptInit && window.baxiaInitialized && getFYModule.getUidToken()); we never wait for it. Also: on a challenge baxia keeps our fetch promise pending (init.baxiaData.defer) and resolves it with the RESENT response after the captcha is solved - hence a parked stream can resume with no re-send from us."
evidence: "`headers = {\"content-type\": \"application/json\", \"source\": \"web\", \"version\": self._version}`"
see_also: "_scratch/waf_research/alicdn/baxia-2.5.38.js; D:\\code\\qwen-portal\\_scratch\\projects_research\\js\\main.js ~159535"
hash: "span2:467d0258ccf7091c"
quote: "quote:81cca22e8aa09949"
written: "2026-12-17"
commit: "7781ded"
by: "researcher"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "fetch_entitlement"
ordinal: 0
kind: "trap"
text: "The locale (la/tz) and X-DeviceId for Qwen's usage service are read with their own page.evaluate (LOCALE_JS, DEVICE_JS), NOT through the __qpxCall helper. Changing _HELPER_JS needs a _HELPER_VERSION bump, and a bumped helper fights any other qwen-proxy version attached to the same tab (the user's 8090 instance): each re-installs window.__qpxCall, whose closure holds in-flight request state, so the other's polls see 'page lost the request'. Test fakes: tests/test_usage.py patches FakeTab.evaluate for these two expressions."
evidence: "`device = await page.evaluate(DEVICE_JS, await_promise=False, timeout=10)`"
hash: "span2:231b27a5f3c1c601"
quote: "quote:beebf87dc3c85496"
written: "2026-12-17"
commit: "4bd6e9b"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_title_once"
ordinal: 0
kind: "how"
text: "Each chat create_chat creates goes into the local `untitled` dict with its title source (computed and stored in chats.json by _record_chat). It is titled (background _set_title) once: on its DoneEvent, or in create_chat's finally for chats left behind (refusal in a new chat, rejected-turn move, failures, chat limit). Before 2026-12-17 only the DoneEvent path titled, and tool-result first turns were skipped: the cause of 'Untitled chat'. _set_title logs WARNING with exc.status; chats.rename_chat treats data.status false as failure."
evidence: "`request, source = untitled.pop(chat_id)`"
hash: "span2:11e26b3822793348"
quote: "quote:66f074f838519aef"
written: "2026-12-17"
commit: "4947217"
by: "coder"
---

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
file: "src/qwen_proxy/context_blocks.py"
symbol: "split_text"
ordinal: 0
kind: "how"
text: "Splits one user message into the person's request and harness Blocks. _units tokenizes into header lines ([...] at line start, not a link), fences, multi-line XML elements, paragraphs. A machine header (MACHINE_HEADERS prefix match, >=3 words, a bare [tag] line, or a QWEN_PROXY_TITLE_SKIP hit) takes its line rest (chained [..] [..] headers stripped), the next unit, then every block-shaped unit (fence/xml/heading/list/table/indented/metadata); the first plain paragraph ends it. USER_HEADERS ([Mid-run message from the user]) drop only the header. Outside blocks, context XML tags (CONTEXT_TAGS or a name with -/_) and METADATA_LINES go to background. Only header lines are ever dropped. Used by chat_log.title_source (titles) and user_style.render_user (QWEN_PROXY_PROMPT_STYLE=user)."
evidence: "`if current is not None and (take_next or _block_shaped(unit, skip)):`"
hash: "span2:78b6e3cf84816374"
quote: "quote:8b677f90b9509121"
written: "2026-12-17"
commit: "4947217"
by: "coder"
---

---
file: "src/qwen_proxy/contracts.py"
symbol: "entitlement_url"
ordinal: 0
kind: "how"
text: "The allowlist for Qwen's usage service: both transports' fetch_entitlement call it first. A URL passes only if (method, hostname, path) is exactly in ENTITLEMENT_CALLS (sg-entitlement.qwen.com / sg-member.qwen.com, 5 reads + reset_card/use), https, no port/userinfo/fragment, netloc == lowercase host, only the FE's query keys, each once; non-ASCII/%u/backslash refused. Tests: tests/test_usage.py test_anything_else_is_refused + the browser/http refusal tests."
evidence: "`or not set(keys) <= _ENTITLEMENT_QUERY or (method, parts.hostname, parts.path) not in ENTITLEMENT_CALLS):`"
hash: "span2:947bd9f8da3381e2"
quote: "quote:e7a1313c88b984e2"
written: "2026-12-17"
commit: "4bd6e9b"
by: "coder"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "how"
text: "Per-request timing. RequestRecorder sets timing.CURRENT to summary.timing for every /v1/* request (a ContextVar, so _EventPump/_collect tasks see it). QwenClient.create_chat: timing.failed() before slot.acquire (a 401 re-run) and at each loop top (closes a failed attempt into retry), queued = base + slot.waited after each pace (limiter clock), attempt() resets the per-attempt stamps. _turn (via _TurnInfo.timing): send() before transport.stream, chunk(events, decoder.function_calls or decoder.generating) after every decoder.feed, end() in the stream finally and again after video polling. captcha.wait_for_human adds its wait via note_captcha (inside the phase it interrupted, not a separate segment). Stamps use the module attribute timing.clock (tests monkeypatch it); queued uses TURNS.clock. A summary's timing is shown/logged only when attempts > 0."
see_also: "tests/test_request_timing.py; _scratch/timing/mutants.py (17/17 killed); docs/DASHBOARD.md requests timing table"
hash: "span2:c460911411752672"
written: "2026-12-17"
commit: "7781ded"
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

---
file: "src/qwen_proxy/updates.py"
symbol: "UpdateState"
ordinal: 0
kind: "how"
text: "UPDATES: installed() = pip direct_url.json vcs_info.commit_id (git install), else file:// url + git_head (editable/source; HEAD read from .git files incl. packed-refs/worktrees), else package dir's checkout, else unknown. check(): off -> no request; cached CHECK_EVERY 12 h unless force; GET /repos/{repo}/commits/main then /compare/{installed}...main, behind = compare's ahead_by. 403/429/other failures keep the last answer, set error, log DEBUG. watch() runs from app.lifespan only when create_app has no backend_factory; tests' conftest replaces UPDATES._fetch with an offline fake."
hash: "span2:01af5550581e4ef4"
written: "2026-12-17"
commit: "4bd6e9b"
by: "coder"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "how"
text: "USAGE: read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the {success, httpCode, data, errMsg} envelope, keeps each part's last good value when a later read of it fails (errors[part] names the failure), caches CACHE_SECONDS (180) per monotonic read_at. 'unavailable' when the transport has no fetch_entitlement, http transport without a key, or the browser is logged out. use_reset_card re-reads (card must be listed), POSTs once, treats 409 by its body like the FE, re-reads, logs WARNING. Chat limit: note_chat_limit/note_chat_ok called from client.py; chat() clears itself after recovers_at. GET /ui/api/usage returns summary() only (no Qwen call); POST /ui/api/usage/refresh reads."
hash: "span2:7dc5ea0c6766e6b4"
written: "2026-12-17"
commit: "4bd6e9b"
by: "coder"
---
