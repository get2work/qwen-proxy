# Code map: src/qwen_proxy

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/apikey.py"
symbol: "access_token"
ordinal: 0
kind: "how"
text: "Within EARLY_REFRESH (2 x REFRESH_MARGIN = 240 s) of the JWT exp, a request gets the current pair at once and _refresh_later starts one background task per key (_Entry.ahead; set KeyStore._background) running the same locked _refresh; a failure is logged (type + status, key's last 6 chars only) and recorded in _Entry.ahead_failed so that access token is not tried in the background again. Within REFRESH_MARGIN (or force_refresh) the request refreshes itself under the key's lock, as before, and so waits for a background refresh already holding it. KeyStore.close() cancels the tasks (called from QwenClient.close)."
see_also: "tests/test_background_checks.py; tests/test_e_apikey.py"
hash: "span2:ed6918b786ff212d"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/attachments.py"
symbol: "file_part"
ordinal: 0
kind: "how"
text: "file/input_file parts -> FilePart (cleaned filename, data repr=False, content_type for Qwen, kind document|text|image); the decoding is in _decode, which first runs check_encodable (lone surrogate in any string or key of the part -> 400 naming the field; check_messages does the same for image_url/input_image parts). Names: clean_name = last path component (/ and \\), Cc/Cf/Zl/Zp/Cs removed, Zs made plain; 1-255 chars after cleaning else 400. Kind by extension, then declared type, then bytes; kind \"text\" ONLY if _decoded: UTF-8 or BOM UTF-16 decodes cleanly AND no C0 control but \\t \\n \\f \\r (_CONTROLS) in either branch; text-named/declared bytes that are not = (\"document\", text/plain), with a NUL = 400. BMP is not in IMAGE_TYPES (file part refused; image_url BMP still uploaded). Decoded ONCE per request: check_messages sets the ContextVar _DECODED (id(part) -> (part, FilePart)); file_part reads it; client._attach_parts calls forget() after upload/inline. Base64 via binascii.a2b_base64(strict_mode=True) over a memoryview of url.encode(). Tests: tests/test_file_parts.py; mutants _scratch/file_parts/mutants.py (54/54 on 2026-12-18)."
evidence: "`found = memo.get(id(part)) if memo is not None else None`"
hash: "span2:7188a23c6a3af9fa"
quote: "quote:72e78125fc0cf10d"
written: "2026-12-18"
commit: "b84227a"
by: "coder"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_captcha_up"
ordinal: 0
kind: "trap"
text: "The activity tick also stays idle while an auto-login runs: it checks RELOGIN.running (the shared shielded task), not a _humans counter, because a request that gives up mid-login leaves the login running. browser.py imports RELOGIN by NAME (like CAPTCHA), so a test that monkeypatches relogin.RELOGIN (test_relogin.py's `fast` fixture does) is not seen by the tick; test_relogin_wiring.py uses the module object that conftest clears."
evidence: "`return bool(self._humans or CAPTCHA.pending or CAPTCHA.solving or RELOGIN.running)`"
see_also: "tests/test_relogin_wiring.py test_the_tick_waits_while_the_tab_logs_in_even_after_the_caller_gave_up"
hash: "span2:6ea2440bad5c376e"
quote: "quote:ad6878a656c2c2d8"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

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
text: "The activity tick (QWEN_PROXY_ACTIVITY mouseMoved paths a minute + FOCUS_JS every rate-th tick) runs from the first _ensure until close(). It must stay idle during any captcha: a stray mouse move during the auto-solver's drag (captcha.CAPTCHA.solving) or a person's breaks the drag. _captcha_up() checks _humans, CAPTCHA.pending and CAPTCHA.solving; it is re-checked before each step of _move. Also waits while _busy. Since 2026-12-17 each tick also reads tab_state.read (TAB_JS + Browser.getWindowForTarget) and skips when tab_state.is_hidden (document hidden OR window minimized; focus emulation does not change document.hidden). A movement already begun when the tab turns hidden finishes (up to 8 inputs). NOTE: browser.py imports CAPTCHA by name, so tests that monkeypatch captcha.CAPTCHA do not reach _captcha_up."
evidence: "`while self._busy or self._captcha_up():`"
see_also: "tests/test_fewer_challenges.py; tests/test_hidden_tab.py test_the_tick_sends_nothing_into_a_hidden_or_minimised_tab"
hash: "span2:7e80ee85d6b08df7"
quote: "quote:29c7859826dcf70c"
written: "2026-12-17"
commit: "58deec6"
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
symbol: "_hard_block"
ordinal: 0
kind: "how"
text: "Hard block (QWEN_PROXY_BLOCK_BACKOFF, default 300 s, 0 = old wait, read via get_settings() at use, NOT the transport's own Settings). wait_for_human: raises QwenBlocked at once if CAPTCHA.blocked; first waiter reads tab_state (counted in CAPTCHA.tab); _hard_block before the solver, after it, and every _BLOCK_CHECK (2 s) in the human wait: kind 'block' (#waf_nc_block) -> code waf_nc_block; slider + _NC_JS state 'blocked' -> code 300. CAPTCHA.block() + WARNING + _block_alert task (focus once, beep while blocked; CAPTCHA.unblock() cancels it). BrowserTransport._check_block (in _start, before any *.qwen.ai send) raises captcha.block_error() unless BAXIA_READY_JS's page load differs from _block_load (set in _human on QwenBlocked) -> clear_block. server/errors.retry_after maps QwenBlocked.retry_after to Retry-After. conftest's _reset_process_state calls CAPTCHA.unblock()."
see_also: "tests/test_hidden_tab.py; tests/test_captcha_solver.py test_hard_block_after_the_drag_answers_every_waiter_at_once; _scratch/hidden_tab/mutants.py"
hash: "span2:6e2404dede862591"
written: "2026-12-17"
commit: "58deec6"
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
text: "Every non-zero nc.js analyze code escalates; none is a plain retry (nc_pc.js onScaleReadyCallback). _NC_JS now reports `escalation`: 100 = #nc_<i>_clickCaptcha shown, 200 = #nc_<i>_imgCaptcha shown (both exist HIDDEN in nc's template, so visibility must be checked), 260 = #nc_<i>_cc .nc-cc-body. After a failed drag _escalation waits up to _ESCALATION_WAIT (3 s) for one; results escalated:100|200|260, blocked:300 (.errloading \"(error:\" = verdict 300/69634; the (error:XXXXXX) code is a hash of the token, NOT the verdict), else 'failed'. Only 'short'/'failed' allow a second drag."
evidence: "`return await _escalation(page, state)`"
see_also: "tests/test_captcha_solver.py test_an_escalation_is_named; tests/fixtures/captcha/nc_fake.js esc=; _scratch/waf_research/alicdn/nc_pc.js @165012 @174735 @138305 (T=\"nc-cc\")"
hash: "span2:6ce442a666a42802"
quote: "quote:0891d47e9c26917c"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_chars"
ordinal: 0
kind: "trap"
text: "The reuse size count strips base64 data: URLs (attachments.without_data). The conversation KEY (_content_key) must still tell files apart: since 2026-12-18 it replaces each data: URL by its header + sha256 (_digested, hashed in 1 MB slices) instead of the full base64 (which copied a 27 MB string ~4 times). So _content_key(content) alone is already small; the old mutant \"count without without_data\" became equivalent and was replaced by \"count _canonical(content)\". Proven by tests/test_file_parts.py::test_a_later_turn_reuses_the_chat_without_uploading_the_old_turns_file_again and ::test_the_reuse_key_holds_a_digest_of_a_file_not_its_base64."
evidence: "`size = len(_content_key(without_data(message.get(\"content\"))))`"
hash: "span2:cb418fca80e5cb64"
quote: "quote:e58ab7b211a8592b"
written: "2026-12-18"
commit: "b84227a"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_mismatch"
ordinal: 0
kind: "trap"
text: "\"too large\" is checked BEFORE \"busy\", and with QWEN_PROXY_ROLLOVER=full the rollover still never recovers: the new chat gets the whole history, its record counts it, so every later turn is \"too large\" again (21 in a row on the user's 8090 log, 2026-12-17). Since 2026-12-18 _plan stores the outgrown record in plan.rollover and chat() hands the turn to _roll_over; in the default summary mode the new chat holds summary + tail and the loop is gone (tests/test_rollover_wiring.py, both modes asserted). A busy outgrown chat reaches _roll_over as \"too large\", whose ask() refuses it (SummaryFailed -> full)."
evidence: "`if size > limit:`"
see_also: "tests/test_backup_models.py test_reuse_is_capped_by_the_models_context_window"
hash: "span2:429f974c522197fa"
quote: "quote:180b9eed7dd1d3e1"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "how"
text: "Entered from chat()'s new-chat path when _plan saw \"too large\". Mode = QWEN_PROXY_ROLLOVER (unknown -> full). The request's fallback.SendBudget (request.sends, or a new one) is shared: ask() runs the summary turn in the OLD chat (tools=None, fallback=True, history=None, sends=_Share(budget) = half of budget.left rounded down, drawn from the same budget), so summary + turn + their backups never exceed MAX_SENDS (8) per client request; the turn gets the rest. A RateLimited (not QuotaExhausted) raised once the share is used up becomes SummaryFailed -> full history, not a 429. Own timing.Timing (only captcha time added to the turn); old.busy while it runs; reply cached in old.asked keyed by old.parent_id (a re-run never asks twice). rollover.decide re-raises AuthError/CaptchaRequired/RateLimited; start(): summary -> reduced messages + _title_text; the old record is deleted at the new chat's reusable DoneEvent, before the yield."
evidence: "`share = _Share(budget)`"
see_also: "tests/test_forwarding.py test_a_rollover_request_sends_at_most_the_budget..., test_a_summary_turn_out_of_its_share...; tests/test_rollover_wiring.py"
hash: "span2:a93b79c0594f4ce7"
quote: "quote:4981fb0b31f90a3b"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "trap"
text: "Whether the outgrown chat's record is dropped depends on the SETTING (QWEN_PROXY_ROLLOVER), not on decision.mode: setting summary drops it even when the summary failed and fell back to full; setting full keeps it (byte-identical to HEAD d970c62 per _scratch/review_batch5/scenario_full.py). The summary-gap counter (summarized) is carried across full rollovers via turn_plan."
evidence: "`if (mode == \"summary\" and isinstance(event, DoneEvent) and event.reusable`"
hash: "span2:ea7ce66da3e17aec"
quote: "quote:e904d43394d4b893"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_store"
ordinal: 0
kind: "how"
text: "Record key = _link(plan.end, message_key(reply)), plan.end = chain over the REQUEST's non-system messages (style-seeded); record.chars = plan.chars + _chars(reply). Since the rollover wiring (2026-12-18) plan.chars of a REUSED turn is record.chars + suffix chars (what the chat holds), not the client's whole history: identical for ordinary chats, and what keeps a summary-opened chat small on later turns. A new record copies plan.handoff/plan.tail (the summary it was opened with and the client's first non-system message it holds verbatim) so a rejected follow-up can be moved with rollover.rebuild instead of the whole history."
evidence: "`key = _link(plan.end, message_key(reply))`"
see_also: "tests/test_rollover_wiring.py; _scratch/rollover/mutants.py reuse_counts_whole_history"
hash: "span2:a89dd694eca74d5f"
quote: "quote:695fa341326861db"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "left"
ordinal: 0
kind: "how"
text: "ChatRequest.on_leave(chat_id, why): why is \"rejected\" or \"stalled\" (client.create_chat). left() forgets the chat and sets last_reason from the module's _LEFT map (\"follow-up rejected\" / \"follow-up stalled\"); _run's moved branch and chat()'s \"reused\" update never overwrite a _LEFT_REASONS value. Tests: test_e_chat_cache::test_a_chat_the_backend_leaves_is_forgotten_with_its_own_reason, test_stall_guard reused-chat stall test."
hash: "span2:3176689fd24b700f"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_attach_parts"
ordinal: 0
kind: "how"
text: "The upload pass of a turn (_prepare calls it). 1) Scans request.messages for image_url parts (kind image) and file parts (FilePart.kind), deduped, checking every part before any upload. 2) Calls _offload_large_results (HEAD b84227a's code, verbatim): every tool result > LARGE_RESULT_CHARS uploaded first, preview inline; they are NOT in attachments.fit and never give way. 3) attachments.fit over the parts' kinds with room = MAX_DOCUMENTS/MAX_IMAGES minus the request's OWN files (`own`, taken before the offload) by file_class: text gives way first (inline_text part), then oldest PDFs/Office and images -> left_out text part. One WARNING; timing.not_attached += left. Files order: own, offloaded results, parts in message order. A request without file/image parts sends HEAD's exact completion payload (_scratch/file_parts/run_compare.cmd). Tests: tests/test_file_parts.py test_large_tool_results_*."
evidence: "`own = request.files`"
hash: "span2:9b9a0a5912077bee"
quote: "quote:1840e2108ac474a2"
written: "2026-12-18"
commit: "b84227a"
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
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = _model_limit(model), raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. The live 17:09:56 'remembered limit -> 429 in 50 ms, no switch' was NOT this loop but the rollover summary turn (chat_cache._roll_over ask had fallback=False; rollover._PASS_ON re-raises RateLimited); repro _scratch/forwarding/test_repro.py. Tests: tests/test_forwarding.py; mutants _scratch/forwarding/mutants.py (22/22)."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:fd6737b0f2d7fa5d"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-18"
commit: "adeca54"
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
file: "src/qwen_proxy/fallback.py"
symbol: "reason_for"
ordinal: 0
kind: "how"
text: "Which errors forward to the next backup (2026-12-18 forwarding round): 'upstream' for UpstreamStalled with output False, EmptyReply, UpstreamRejected (a content verdict too unless _INPUT matches: input/输入), a plain QwenError 5xx; 'rate_limit' for RateLimited/ModelQuotaExhausted; 'unavailable' for ModelUnavailable. None for AuthError/401/403, CaptchaRequired/WafBlocked (QwenBlocked too), InvalidRequest, ProjectError, QuotaExhausted (account), plain UpstreamTimeout/TransportError, uploads (_NOT_THE_MODEL), non-QwenErrors, anything after output. Removing a type from the exclusion tuple alone is usually an equivalent mutant (no later branch returns a reason for it): _scratch/forwarding/mutants.py forwards them outright instead. Tests: tests/test_fallback.py test_reason_for, tests/test_forwarding.py."
evidence: "`if _SECURITY.search(said) and (_INPUT.search(said) or not isinstance(exc, UpstreamRejected)):`"
hash: "span2:4bb29314c6eedbf9"
quote: "quote:2c272b9d990fb999"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
---

---
file: "src/qwen_proxy/payload.py"
symbol: "feature_config"
ordinal: 0
kind: "how"
text: "Effort -> site thinking mode via _MODES (minimal/low Fast, medium Auto, high Thinking; none = no mode). Shape copied from chat.qwen.ai FE 0.3.65 main.js: thinking_enabled = mode in (Thinking, Auto), so Fast is thinking OFF on the site; thinking_format only when thinking is on (vendor js adds it only if thinking_enabled||auto_thinking). Model suffixes -thinking/-fast/-nothink (models._EFFORT_SUFFIXES) feed it; server/app.py chat_completions lets the body's reasoning_effort beat the suffix and maps minimal->low (contracts.REASONING_EFFORTS lacks minimal). client._turn stamps timing.Timing.thinking from thinking_mode_of(feature_config) -> /ui/api/requests timing.thinking_mode and the 'timing ...' log line ', mode X)'."
evidence: "`thinking = mode in (\"Thinking\", \"Auto\")`"
see_also: "tests/test_thinking_modes.py; D:\\code\\qwen-portal\\_scratch\\projects_research\\js\\main.js (search thinking_enabled:[\"Thinking\",\"Auto\"])"
hash: "span2:f9dbb7156aa938ad"
quote: "quote:ca1c68eb12337646"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/projects.py"
symbol: "_lookup"
ordinal: 0
kind: "how"
text: "Only a lookup with no cached id is synchronous (under the per-loop lock). A cached id past `recheck` (60 s) is returned at once and _recheck_later starts ONE background task per key (self._rechecks, ignored if from another loop) running _still_exists; Not_Found deletes the entry so the NEXT request resolves again (this one goes to the deleted project's id, which Qwen accepts); errors are logged and keep the id without updating `checked`. ProjectRegistry.close() cancels them; QwenClient.close() calls PROJECTS.close() and apikey KEYS.close() before closing the transport."
see_also: "tests/test_background_checks.py; tests/test_e_projects.py"
hash: "span2:6e3721eec465d5de"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "ReloginState"
ordinal: 0
kind: "trap"
text: "The cooldown and refused passwords are persisted in relogin_state.json next to the config file and re-read on every cooldown()/refused() call; clear() resets only memory. A test (or code) that wants a truly fresh state must also unlink ReloginState.path(). cooldown() is max(in-memory monotonic, file wall-clock last_attempt), clamped to _COOLDOWN."
evidence: "`self.__init__(self._clock, self._wall)`"
hash: "span2:9812ee9c4844e73b"
quote: "quote:d0657e7e90edc7c5"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "relogin"
ordinal: 0
kind: "how"
text: "Auto-login after a logout (QWEN_PROXY_AUTO_LOGIN off|google|password; settings auto_login/login_email/login_password). relogin(page, base=, headless=) -> Outcome(result, method, reason); .ok = logged_in/by_person/already. One shared shielded task per logout (RELOGIN._task, RELOGIN.running); after it ends, _COOLDOWN (600 s) answers 'cooldown'; password without both credentials -> 'no_credentials'; a refused password (sha256 of email+password) -> 'refused', never sent again. google: login page, 'Continue with Google', chooser clicked once (RELOGIN.email, else the only account), popups via Target.setDiscoverTargets; password: Qwen form via Input.insertText. Hand-off = focus + beep + 180 s wait. WIRED (2026-12-17) through browser.py BrowserTransport._log_back_in, called by _check_login (no token), _renew_or_log_in (AuthError/KeyExpired from _renew), renew_login and logged_in; /health 'login' = RELOGIN.snapshot()."
evidence: "`task = RELOGIN._task = asyncio.ensure_future(_attempt(page, method, base, headless, email, password))`"
see_also: "tests/test_relogin.py (real _attempt, headless Chrome); tests/test_relogin_wiring.py (browser.py wiring, _attempt faked); _scratch/relogin_wiring/mutants.py"
hash: "span2:2573a0f70c5729f3"
quote: "quote:1b6d2bedd9a899ee"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "decide"
ordinal: 0
kind: "how"
text: "Summary length is capped by summary_limit(cap) = min(10% of cap, 40_000): used for the reserve in the planned reduce, the prompt's length target, and summary_problem. `recent` (chat_cache _Record.summarized: turns since the conversation last ASKED, success or failure) < SUMMARY_GAP (3) -> full with a WARNING, no ask. Rollover.asked tells chat_cache to reset the counter to 0."
evidence: "`if recent is not None and recent < SUMMARY_GAP:`"
hash: "span2:b21500109f0e5728"
quote: "quote:1c5cf498e85daf0d"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "reduce"
ordinal: 0
kind: "how"
text: "Wired into chat_cache._roll_over (2026-12-18). reduce() builds the new chat's messages = system messages before the tail + summary_messages() (a user ask + ASSISTANT reply; assistant text renders verbatim in both prompt styles, user/system text goes through context_blocks.split_text in the user style) + messages[tail:]. Groups (group_starts): every non-system message but a tool result starts one; the group holding the first new message is always kept; tail = whole groups from the end within tail_budget = min(limit*TAIL_SHARE, limit - summary pair - new); an orphan first result is skipped. Reduced.dropped = the tail's index among non-system messages, which rebuild() uses to recreate the chat for a move. chars counts like chat_cache._chars (imported lazily: chat_cache imports this module)."
evidence: "`out = _assemble(messages, tail, pair)`"
see_also: "tests/test_rollover.py; _scratch/rollover/mutants.py (38/38 killed 2026-12-18)"
hash: "span2:e33b2c41c3ede277"
quote: "quote:3a4aded4011e50ee"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/sse.py"
symbol: "_decode"
ordinal: 0
kind: "trap"
text: "The limit marker is ANY boolean extra.update_member on an answer delta (FE 0.3.65 main.js WF @1209886: typeof === \"boolean\"); a Pro account's per-model limit came with update_member FALSE (live capture 2026-12-18, tests/fixtures/model_limit/qwen4_max_limit.sse). Checking `is True` (7781ded..2280c41) let the sentence through as a 200 answer. Since the 2026-12-18 fix round it raises WHEREVER the chunk arrives (the old `not self.events` guard let a limit after reasoning/text through with literal {time}); the client decides the outcome: nothing sent yet -> raise (429 / backup), answer already streamed -> client._turn notes the model and yields ErrorEvent (SSE error frame). quota_error picks ModelQuotaExhausted (whole text matches MODEL_LIMIT) or QuotaExhausted. recovery_epoch makes bad/far (> RECOVERY_MAX_SECONDS, 10 days) times None. Mutants: _scratch/model_limit/mutants.py (39/39)."
evidence: "`if isinstance(extra.get(\"update_member\"), bool) and phase in (None, \"answer\"):`"
hash: "span2:682e5cc5c94a1564"
quote: "quote:7f3c285555b97fae"
written: "2026-12-18"
commit: "2280c41"
by: "coder"
---

---
file: "src/qwen_proxy/stall.py"
symbol: "StallWatch"
ordinal: 0
kind: "how"
text: "QWEN_PROXY_STALL_TIMEOUT (client reads it per create_chat into _TurnInfo.stall; t2t only, STALL_CHAT_TYPES). client._turn builds StallWatch(limit, decoder, timing, chat_id) and iterates iter_sse_json(_teed(guarded(raw, watch))): received() on each raw chunk (bytes; arms `last` at the first byte), fed() after decoder.feed (ChunkDecoder.useful = an event, a function_call delta or a media phase resets `last`), check() at every loop turn of guarded (WARNING once at WARN_AFTER=30 s, also with limit 0; a captcha pending/solving resets `last`; at the limit raises stalled() = UpstreamStalled with seconds/response_id and timing.stalls += 1). close() in _turn's finally adds bytes/empty_chunks/alternative_chunks to the request's Timing (request-wide, not reset by attempt()). _turn's except: _stop_later (POST client.STOP_PATH in the background), sets exc.output; create_chat moves a first stall before output to a new chat (on_leave + _whole), raises the second. Server: app.chat_completions after_stall / code_frames -> CODE.serve(stalled=True, continues=(head, role)). Tests: tests/test_stall_guard.py; mutants _scratch/stall_guard/mutants.py (27/27)."
evidence: "`raise self.stalled(quiet)`"
hash: "span2:6d220f470cf3b0e2"
quote: "quote:6fe0631efe849db7"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/stall.py"
symbol: "guarded"
ordinal: 0
kind: "trap"
text: "The transport's read runs in its own task (asyncio.ensure_future(_next(source))) so the guard can wake without bytes; cancelling that task is what closes the stream (BrowserTransport.stream's finally aborts the in-page fetch, possibly mid-CDP-call). Wall time is only polled every TICK (1 s, read at use); silence is measured on timing.clock. tests/test_stall_guard.py sets stall.TICK = 0 and moves a fake timing.clock from the fake stream (SILENT = +1 s then asyncio.sleep(0)), so with a fake clock nothing advances unless the fake stream does. With the guard on, an UpstreamTimeout the transport raises after the first byte (browser no-data limit) is re-raised as UpstreamStalled (so it is resent); before the first byte it stays a plain 504."
evidence: "`raise watch.stalled(timings.clock() - watch.last, f\", {exc.message}\") from exc`"
hash: "span2:b40aa46c3f072c11"
quote: "quote:b90e23c0f44c7b05"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/tab_state.py"
kind: "where"
text: "Tab visibility/focus/input reads. TAB_JS is embedded in browser.BAXIA_READY_JS (key `tab`), so _await_baxia stores it in BrowserTransport._tab on every send and _start's _note_tab puts it (+ tick_s) on eventlog.RequestSummary.tab. read() = TAB_JS + Browser.getWindowForTarget windowState (used at a captcha and before each tick). Input listener state lives under window[Symbol.for('input-seen')]. Test fakes: test_b_browser.FakeTab answers TAB_JS/BAXIA_READY_JS from tab.hidden/has_focus/input_s and getWindowForTarget from tab.window."
hash: "shape2:1ff1340b954fc705"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "how"
text: "Per-request timing. RequestRecorder sets timing.CURRENT to summary.timing for every /v1/* request (ContextVar); total_ms = summary.duration_ms. QwenClient.create_chat: failed() at entry (before _chat_mode/_prepare) and at each loop top, queued = base + slot.waited after each pace, attempt() resets per-attempt stamps (began). _prepare's uploads go through client._timed_upload -> Timing.uploaded (upload/uploads, request-wide). _turn: send() before transport.stream, chunk() after every decoder.feed, end() in the stream finally and after video polling; stall.StallWatch.close() adds bytes/empty_chunks/alternative_chunks there and stalled() counts stalls (request-wide). as_dict phases: queued, retry, rollover, upload, setup (began->sent), first_byte (sent->first_byte), waiting (first_byte->first reasoning/answer), thinking (thought->answered), answer (answered->ended); plus the counts; eventlog.timing_line's \"other\" = total minus all phases, \", stalls N\" in its brackets. code/router.py stamps the same object (attempt+send back to back: setup 0; _Watch sets first_byte/thought/answered). Shown/logged only when attempts > 0."
see_also: "tests/test_request_timing.py; tests/test_timing_code_route.py; tests/test_stall_guard.py"
hash: "span2:ca6b34dad98eb171"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "trap"
text: "Web route: first_byte is Qwen's `response.created` (~0.8 s after the send); the first DECODED reasoning is a `thinking_summary` after a silent stretch, often in the same drain as the first answer chunk. That silence is `waiting_ms` (first_byte -> min(thought, answered), derived in as_dict), so thinking_ms can be 0 while reasoning_chars > 0 by design. failed() books the open attempt as retry AND clears its time stamps (not the counts/finish_reason: router._empty_reason reads finish_reason after failed()); attempt() calls failed() first. Without the clearing a failed attempt followed by no new attempt (re-upload / 401 re-run / web leg failing before its attempt) was counted twice. `upload` is request-wide and must never overlap an open attempt (client.create_chat calls failed() BEFORE _chat_mode/_prepare, _whole before re-uploading). bytes/empty_chunks/alternative_chunks/stalls (2026-12-18, stall.StallWatch) are request-wide too and are NOT reset by attempt(). total_ms is wall time (RequestRecorder), the phases use timing.clock: compare phase sums with fake-clock elapsed in tests."
evidence: "`self.sent = self.first_byte = self.thought = self.answered = self.ended = None`"
see_also: "tests/test_request_timing.py test_random_call_orders_never_count_time_twice; tests/test_timing_code_route.py; tests/test_stall_guard.py test_the_phases_add_up_with_the_stalled_attempt_as_retry_time; _scratch/timing_waiting/mutants.py"
hash: "span2:ca6b34dad98eb171"
quote: "quote:8b9353d34664561c"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per split (_find makes it, _legacy_calls/_json_calls pass it to _read_object). object_end(start) == the old _scan_object (end, missing } count, None if text ends in a string) from a table built once by a backward pass over quote/backslash/brace positions x string state (OUT/IN/ESC): per node next node, {-minus-} sum to the end, ends-in-string, first node where the sum reaches -1. envelope(start) wraps _balanced and skips starts in self.failed: a failed _balanced that reached the end adds every still-open frame whose own scan fails the same way (in a string, or too many missing). Makes an unclosed 200 KB reply ~0.1 s instead of 10-40 s. Tests: tests/test_tool_envelopes.py test_the_scan_table_answers_like_a_scan_from_each_start (random fuzz vs reference_scan), test_a_long_unclosed_reply_is_parsed_quickly."
evidence: "`return _balanced(self.text, start, self.failed)`"
hash: "span2:8c947261245ab8ac"
quote: "quote:31299722b3095604"
written: "2026-12-18"
commit: "d970c62"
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
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS missing brackets in a {\"tool_calls\": ...} envelope. End-of-text repair depends on where the text was cut: if only the outer envelope frame is still open (len(stack) == 1: the list's ] is in the text), it is completed whatever the calls hold, so `{\"tool_calls\": [{\"name\": X}]` becomes a call with {} (same as d970c62). If the cut is inside the list, the last call object (a _Frame with call=True: a { directly in the tool_calls list) must have an \"arguments\"/\"parameters\" key, itself or in its closed \"function\" object (propagated in pop()); otherwise None and the text stays (with the leftover WARNING). Tests: tests/test_tool_envelopes.py test_a_closed_list_missing_only_the_final_brace_is_completed, test_a_cut_inside_the_list_with_no_arguments_stays_text."
evidence: "`if len(stack) > 1 and not (any(frame.args for frame in stack[open_call:]) if open_call is not None`"
hash: "span2:a30dee834f6611bc"
quote: "quote:2f5b97e136b1d7e5"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_find"
ordinal: 0
kind: "how"
text: "Order: native, legacy, _json_calls (fills `data`, `between`), drop native/legacy inside data, fence rule (fenced calls with >PROSE_LIMIT prose after the fence), then the per-call prose rule: walking distinct call ends from the last, the first end with >PROSE_LIMIT prose after (markup + `between` excluded) rejects every JSON call ending there or earlier. Before 2026-12-18 only the LAST call was checked, so a mid-answer example ran beside a real tail call (this also means a real call followed by an invented result + pages + a quoted example now leaks while the example runs — HEAD ran both). No `until`/invented-turn cut any more. Then _frames/_surplus markup and de-dup. rollover.summary_problem also calls _find."
evidence: "`for last in sorted({c.end for c in loose}, reverse=True):`"
hash: "span2:0bde87ef12e2a35b"
quote: "quote:1dbe713b74974227"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_flat_arguments"
ordinal: 0
kind: "how"
text: "Bare (keyless) value -> parameter: candidates are ALL properties of its type (required or optional); exactly one, and it must be required. Only the first member right after `\"name\": \"X\":` (fused=True from _flat_call) excludes keyed params from the candidates; any other bare value (after a comma) competes with keyed params too, so write_file `\"content\": \"x\", \"y\"` leaks. \"Unfilled\" means not keyed: earlier bare values do not shrink the set (else `pair: 5, \"x\"` would fire). Tests: test_tool_leak_tag.py FLAT_OK/FLAT_BAD; mutants _scratch/tool_leak4/mutants.py."
evidence: "`fits = [p for p in props if (n or not fused or p not in keyed) and _fits(value, props[p])]`"
hash: "span2:a9602a8b66d65f47"
quote: "quote:9ec7279e78719ff3"
written: "2026-12-19"
commit: "e07a477"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_frames"
ordinal: 0
kind: "how"
text: "Called from _find after the example guards, on the spans of kept non-native calls: adds markup spans for a JSON list whose items are ALL kept calls (brackets + commas), a `<tool_calls>` tag (or a bare `tool_calls>` only at line start) right before, and `</tool_calls>` right after. Before it, `tool_calls>\\n[{call}x5]\\nprose` parsed 5 calls but left `tool_calls>\\n[, , , , ]`. A list with any non-call item keeps its brackets."
evidence: "`out.append((_tag_before(text, start), close.end() if close else end))`"
hash: "span2:6f9deb6da3e43a3d"
quote: "quote:02f82b72d1ad4ac6"
written: "2026-12-18"
commit: "2280c41"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_invented_turn"
ordinal: 0
kind: "how"
text: "Called first in split_tool_calls. Finds the FIRST line-start result heading (`[User]\\n[Tool response: NAME (id=..)]` taking its whole line, or user style `Result of NAME (id=..):`) outside fences whose NAME resolves to an offered tool. If a call parsed from text[:heading] ends right before it (only whitespace/}/] between) and NAME is among those calls -> split_tool_calls cuts the text there (WARNING \"dropped the last N chars of the reply ...\"). Otherwise its position becomes _find(until=...): every call starting after it is rejected (\"it follows a tool result the model wrote itself\"). Only the first heading counts. Live cause of the 2026-12-18 qwen3.8-max leaks (model invented the result and kept writing; >1000 chars prose rule dropped the call). Tests: tests/test_tool_leak_tag.py LIVE_INVENTED/NOT_INVENTED; mutants _scratch/tool_leak3/mutants.py."
evidence: "`return cut, named, bool(last and named in {c.name for c in calls} and _CLOSERS.fullmatch(text, last.end, cut))`"
hash: "span2:a407c6f5586c2903"
quote: "quote:3531fc67d370332e"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
retired: true
reason: "Removed 2026-12-18 fix round: a call + result heading + prose is textually identical to a quoted transcript (review case D ran a quoted rm -rf), and `until` dropped real calls after a quoted heading (C/C2). Such calls stay text as at HEAD."
retired_by: "coder"
retired_at: "2026-12-18"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "JSON calls count when the object starts a statement OR is a {\"tool_calls\":[...]} wrapper ending its line. Broken envelopes: _salvage only at a _salvage_site. Every successful read goes into `data`. A call-shaped `{` (_CALL_START) that does not parse becomes a broken `data` span ONLY if its raw brackets close (_raw_ends: one stack pass, types and strings ignored); one that never closes (a mention, an elided example) holds nothing. Inside a broken span a parsed call is data UNLESS: it is the next item of the envelope's own list (`item` chain), OR it stands in list position (_list_item: after [ or , — or `:` after a `}` or at list depth — and before , or ]) and is either outside a string by a naive quote count from the span start or at the list's raw depth (2), OR only whitespace/closers follow it to the end of the text (a tail call, as at HEAD). `between` = broken text between two such calls, excluded from _find's per-call prose rule. Invariant (checked by _scratch/tool_leak3/diff3.py): never runs a call HEAD does not run. Tests: tests/test_tool_leak_tag.py; mutants _scratch/tool_leak3/mutants_fix.py (7/7)."
evidence: "`if pos < broken[1] and (pos == item or _list_item(text, pos, end, depth == listed)`"
hash: "span2:b2b27ebef9fac8e8"
quote: "quote:baffd731c38b9a28"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_salvage"
ordinal: 0
kind: "how"
text: "Call-by-call recovery of a {\"tool_calls\": [ envelope that _read_object rejects (qwen3.8-max shapes A-D). Gate in _json_calls: _salvage_site (envelope at column 0, i.e. text[pos-1]==\"\\n\" or pos 0; outside fences, or on the line right below a ``` / ```json* opener), at most _SALVAGES=4 attempts per reply, and _brackets_closed(text before it, less parsed-call spans). _salvage_call: keys in _CALL_KEYS, no key twice, values valid JSON without NaN (_DECODER parse_constant), `:` accepted for `,` between pairs, a call left open (no `}`) only before `,`/`]` and only if its arguments hold no object (else a `}` lost inside would move pairs). Between calls only commas; after them a `]`, no comma after it, then only whitespace/closers to the END of the reply (or to a closing fence that ends it). A cut list is NOT accepted. Every name via _resolve, arguments a dict. Tests: tests/test_tool_leak_tag.py (SHOWN/TAIL/OTHER tables, fuzz); mutants _scratch/tool_leak2/mutants.py (29/29 killed 2026-12-18)."
evidence: "`if i < len(text):`"
hash: "span2:71ea309b8d792e8a"
quote: "quote:5dbbf192fad0bc8b"
written: "2026-12-18"
commit: "2280c41"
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
text: "USAGE: read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the {success, httpCode, data, errMsg} envelope, keeps each part's last good value when a later read fails (errors[part]), caches CACHE_SECONDS (180). 'unavailable' without fetch_entitlement, http transport without a key, or a logged-out browser. use_reset_card re-reads, POSTs once, 409 read like the FE. Chat limit: note_chat_limit/note_chat_ok from client.py; chat() clears after recovers_at. Per-model limits: model_limits keyed by model_key (parse_model_id base, lower); note_model_limit (WARNING for a new limit or a changed reset time, INFO for a refused probe of the same one) / note_model_ok (any answered turn on the model, client._note_chat_ok) / model_limit(model) -> a fresh ModelQuotaExhausted while it holds (client.create_chat raises it without a send, so fallback.reason_for 'rate_limit' moves it to a backup), None after recovers_at, and once per MODEL_PROBE_SECONDS (900) whatever the reset time (probe; next_probe set at note time). server/errors.retry_after caps a model limit's Retry-After at MODEL_PROBE_SECONDS. summary()['models'] = models(). GET /ui/api/usage returns summary() only (no Qwen call). Wall clock = self._wall (tests monkeypatch it)."
hash: "span2:2ebd967c7d902e07"
written: "2026-12-18"
commit: "2280c41"
by: "coder"
---
