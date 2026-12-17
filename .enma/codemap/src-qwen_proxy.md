# Code map: src/qwen_proxy

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/browser.py"
symbol: "_headers"
ordinal: 0
kind: "how"
text: "Per-send headers (rebuilt on every fetch_json loop and stream start, so a re-send gets a new X-Request-Id): content-type, source: web, version, Accept: application/json, Accept-Language `<locale>,<lang>;q=0.9`, X-Request-Id uuid4, Timezone (Python-formatted `new Date().toString()` minus the zone name, from the page's UTC offset), X-Accel-Buffering: no on /api/vN/chat/completions only, + Authorization. Locale/offset come from PAGE_ENV_JS, read in _await_baxia once per page load (performance.timeOrigin) or after _ENV_EVERY. Never bx-ua: baxia (2.5.38, loaded by the SPA) replaces window.fetch and signs our in-page fetch itself, and its isAppend() SKIPS signing when bx-ua is already present. fetch_entitlement and the refresh path build their own headers. Every qwen.ai _start first awaits _await_baxia (BAXIA_READY_JS = the site's Pm(): AWSC.configFYEx, baxiaCommon, __baxia__.baxiaPromptInit, baxiaInitialized, getFYModule.getUidToken()); a load that never gets ready warns once and is not waited on again. These evaluates are outside __qpxCall, so _HELPER_VERSION was not bumped."
evidence: "`\"X-Request-Id\": str(uuid.uuid4()), \"Timezone\": _date_string(offset, time.time()),`"
see_also: "tests/test_fewer_challenges.py; docs/SPEC.md §2.7 Fewer challenges; _scratch/waf_research/alicdn/baxia-2.5.38.js"
hash: "span2:bc2220f1bfa8e3d5"
quote: "quote:846709087188d796"
written: "2026-12-17"
commit: "de30113"
by: "coder"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_keep_active"
ordinal: 0
kind: "trap"
text: "The activity tick (QWEN_PROXY_ACTIVITY mouseMoved paths a minute + FOCUS_JS every rate-th tick) runs from the first _ensure until close(). It must stay idle during any captcha: a stray mouse move during the auto-solver's drag (captcha.CAPTCHA.solving) or a person's breaks the drag. _captcha_up() checks _humans, CAPTCHA.pending and CAPTCHA.solving; it is re-checked before each step of _move, not only per tick. Also waits while _busy (in-page requests). Tests: test_fewer_challenges.py test_the_tick_waits_while_a_captcha_is_pending_or_being_solved / test_a_movement_stops_when_the_auto_solver_starts."
evidence: "`while self._busy or self._captcha_up():`"
hash: "span2:877c5ca80f33001d"
quote: "quote:29c7859826dcf70c"
written: "2026-12-17"
commit: "de30113"
by: "coder"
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
file: "src/qwen_proxy/captcha.py"
symbol: "_solve"
ordinal: 0
kind: "how"
text: "Slider auto-solver (QWEN_PROXY_CAPTCHA_SOLVE, read with getattr so it works before settings.py declares it). wait_for_human -> _auto_solve (one shared, shielded task per captcha episode in CAPTCHA._solve; CAPTCHA._drags caps drags at solve_attempts(), 1..2) -> _solve: Page.bringToFront if focus is on, then _find_widget polls _NC_JS with {fx,fy} until state 'ready' (handle nc_<i>_n1z found by id regex in #baxia-dialog-content's contentDocument or #baxia-nc-container; distance = track.offsetWidth - handle.offsetWidth; press point mapped to top-viewport px incl. iframe scale; elementFromPoint must hit the handle, else 'covered') -> _attempt (approach moves, press, _drag_path, pause, release at distance+1 px, scaled) -> _verdict polls _NC_JS(null): btn_ok then dialog gone = solved, btn_warn/nc_err = failed, .errloading '(error:' = blocked, left back at 0 = short. Only 'short'/'failed' allow a 2nd drag. Anything not solved -> the unchanged human wait (beep, focus); CAPTCHA.handed_to_human counts those once per episode."
see_also: "tests/test_captcha_solver.py; tests/fixtures/captcha/; _scratch/captcha_solver/mutants.py; _scratch/waf_research/alicdn/nc_pc.js (real handler and CSS: handle z-index 2 over text z-index 1, 1px border so 42 px wide)"
hash: "span2:63571e6824768ceb"
written: "2026-12-17"
commit: "de30113"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_verdict"
ordinal: 0
kind: "trap"
text: "'failed' covers every non-zero nc.js analyze code, and none of them is a plain retry. nc_pc.js onScaleReadyCallback sets btn_warn/nc_err and then 100 = click-captcha (#nc_<i>_clickCaptcha), 200 = image code (#nc_<i>_imgCaptcha), 260 = ImgCategoryCaptcha (onScale260, 'select images'), 300/69634 = .errloading (blocked). A second drag never helps after 'failed'. To tell the escalation apart, read those elements; the class alone does not say which."
evidence: "`if kind in (\"failed\", \"blocked\"):`"
see_also: "_scratch/waf_research/alicdn/nc_pc.js @165012 and @174735; _scratch/research_captcha/REPORT.md §3b"
hash: "span2:ba174130dcad4d57"
quote: "quote:3d86d016017b60ba"
written: "2026-12-17"
commit: "de30113"
by: "researcher"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_mismatch"
ordinal: 0
kind: "trap"
text: "The \"too large\" rollover never recovers. Once a conversation's chars exceed min(QWEN_REUSE_MAX_CHARS, model_info.reuse_limit), the turn moves to a NEW chat carrying the whole history. _store records that chat with chars = whole history + reply, which is still over the limit, so the next turn is \"too large\" again: every later turn becomes a new chat until the client compacts. On the user's 8090 log (2026-12-17) there were 21 consecutive rollovers, at 1.02 M to 1.42 M chars, against the 800 k default. The model cap for qwen4-max is 1 573 856 chars."
evidence: "`if size > limit:`"
see_also: "_scratch/research_latency/REPORT.md item 2"
hash: "span2:429f974c522197fa"
quote: "quote:180b9eed7dd1d3e1"
written: "2026-12-17"
commit: "de30113"
by: "researcher"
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
text: "Send pacing applies before EVERY send, re-sends included: QWEN_PROXY_MIN_INTERVAL (default 1.0 s), QWEN_PROXY_MAX_PER_MINUTE, and for a new-chat send (pace(new_chat=True)) an extra random 0.2-1.5 x QWEN_PROXY_NEWCHAT_JITTER. QwenClient.create_chat calls it. The wait is counted from the LAST START of any send, so a lone sequential agent never waits. The test suite turns pacing off with conftest's autouse no_turn_pacing (TURNS._fixed_interval = 0.0, _fixed_jitter = 0); without it the suite takes ~190 s instead of ~50 s. Pacing tests use their own TurnLimiter with a fake clock (tests/test_concurrency_pacing.py). FIFO order comes from the per-loop asyncio.Lock; the while-recheck alone would let a late arrival jump ahead."
evidence: "`async with self._lock():`"
hash: "span2:9ee5968302ab4103"
quote: "quote:508676f348019649"
written: "2026-12-17"
commit: "de30113"
by: "researcher"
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
symbol: "_as_call"
ordinal: 0
kind: "how"
text: "Name resolution + wrapper unwrapping for JSON calls. Each name goes through _resolve: exact declared name, else (only if the name has a \"_\" inside, so one-word \"file\"/\"script\" never resolve) the ONE declared tool ending \"_\"+name (INFO log \"tool name 'x' resolved to 'y'\"); 0 or 2+ matches = undeclared. An undeclared call is unwrapped (up to _UNWRAP=2 levels) only when its arguments hold a call per _nested_call: a name AND an \"arguments\" key that is a dict or a JSON string of a dict ({\"name\": \"read_file\"} alone is plain data, not a call; \"parameters\" does not count). A chain that reaches no tool goes to `dropped` -> ONE \"dropped N tool call(s) wrapped in a name that is not an offered tool: A -> B\" WARNING, spans excluded from _warn_leftovers. Empty slots/doubled commas repaired by _loads only when the object starts {\"tool_calls\": (_ENVELOPE). No-call replies: _strip_lone_openers removes only an unpaired <tool_call> line outside fences; _BARE_TAG is used only beside kept calls. Tests: tests/test_tool_envelopes.py."
evidence: "`inner = _nested_call(call[1])`"
hash: "span2:06feb7404f571619"
quote: "quote:48cbbb470d8eee65"
written: "2026-12-17"
commit: "de30113"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "JSON calls count when the object starts a statement (_starts_statement: line start, after [ , >, or after a ```lang fence opener at line start), OR when it is a {\"tool_calls\":[...]} wrapper followed only by whitespace/``` to end of line (_LINE_END). A call-shaped object that fails that goes into `rejected` with a reason (\"mid-sentence\"); wrapper chains that reached no tool go to `dropped` (statement position only). split_tool_calls -> _warn_leftovers logs ONE warning per reply for any declared-tool call sign not inside a removed or dropped span. Name resolution/unwrapping: see _as_call. Tests: tests/test_fix_tool_leak.py, tests/test_d_parse.py, tests/test_tool_envelopes.py."
evidence: "`if _starts_statement(text, pos) or (_is_wrapper(value) and _LINE_END.match(text, end)):`"
hash: "span2:bde70dc125bd5b5f"
quote: "quote:2d36f14a2475ef62"
written: "2026-12-17"
commit: "de30113"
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
