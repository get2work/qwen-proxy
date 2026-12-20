# Code map: src/qwen_proxy/server/ui/assets

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/ui/assets/app.css"
kind: "trap"
text: "A .visually-hidden span (position:absolute) inside a scroll box whose ancestors are all static can lengthen the document (earlier measurement: scrollHeight 2866 on a 900 px chat page). Buttons, including #verify's Jump Desktop link, and scroll boxes are positioned here; preserve that when adding a scroll container or an icon button with a hidden label. At <=450px the endpoint copy button uses absolute positioning inside a relative .endpoint."
evidence: "`.btn, .icon-btn, .seg-btn, .chat-scroll, .log-view, .table-wrap, .dialog-body, .palette-list, .msg, .att-tray { position: relative; }`"
hash: "content:f1691712b42ec431"
quote: "quote:541b64df3c163685"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "beat"
ordinal: 0
kind: "how"
text: "One heartbeat reads /ui/api/status. Discards stale snapshots on statusRevision changes (recheck, entering #verify, document hidden). updateCaptcha gets health.captcha and health.code. #verify polls every 5 s while visible, returns before overview/MCP updates and shares the banner's Show the browser and Recheck proxy tab buttons and watchWebCooldown(blocked.remaining) clock with verify.js. Only recheckTab posts /captcha/recheck. Outside #verify, status.update feeds createConnections (server.base_url, /models appended, health.mcp_url for Local MCP) and createAssistance (health.mlx, health.tool_calls). The returned count is independent of MLX state and the recent requests ring. mlx_support.suggest times both repairs and reviews in last_ms but only increments attempts for repairs. tabs.mcp.updateEndpoint also runs when that tab is hidden. /ui/api/mcp is a separate downstream list; incoming tool names in mcp.js mirror mcp/server.py TOOL_SPECS. Overview opens Settings via openSettings -> settings.reveal('Local assistance'). Tests: tests/ui/{overview,cooldown,recheck}.test.mjs."
hash: "span:464f4d60a32a841f"
written: "2026-12-20"
commit: "0156b3d"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "select"
ordinal: 0
kind: "how"
text: "Entering #verify closes native dialogs topmost first before verifyPanel.focus(). On either boundary select calls syncDashboard() after the URL is set (history.replaceState does not emit hashchange). dom.js watchDashboard deduplicates transitions and also handles document visibility. Usage refresh passes dashboardVisible as shouldSend to api.js send so the guard runs after awaiting session(), including token retry. tests/ui/verify_navigation.test.mjs simulates delayed session, Enter, hash and replaceState exit, delayed dialog close."
hash: "span:553a6d1f5f135de3"
written: "2026-12-20"
commit: "29392b1"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/attachments.js"
symbol: "attachment"
ordinal: 0
kind: "how"
text: "Chat attachments. Limits mirror src/qwen_proxy/attachments.py (MAX_FILE_BYTES 20 MB, MAX_DOCUMENTS 5 = MAX_FILES_PER_MESSAGE for file parts, 255-char names; image_url parts have no count limit); keep them in step by hand. attachment() refuses at once (state \"error\") folders, empty, oversize, bad names and surely-binary types (BINARY_EXTENSIONS, audio/video); unknown types are left to the server. read() uses FileReader.readAsDataURL and rewrites an octet-stream data: header to the type guessed from the extension. Raster images (png/jpeg/gif/webp/bmp) become image_url parts, everything else a file part (part()). Thumbnails are canvas data: URLs because the CSP's img-src 'self' data: refuses blob: (checked on the real app 2026-12-18: a blob: image logged a CSP violation). isText() decides the code/ route warning in chat.js."
evidence: "`else if (file.size > MAX_FILE_BYTES) refuse(att, `${fmtBytes(file.size)}: over the ${fmtBytes(MAX_FILE_BYTES)} limit per file`);`"
hash: "span:7ecdf646b9d1fe34"
quote: "quote:13c3236f2a4f695d"
written: "2026-12-18"
commit: "b84227a"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/chat.js"
symbol: "createChat"
ordinal: 0
kind: "how"
text: "Chat tab. Plain fetch POST /v1/chat/completions (stream: true, no X-QP-Token: /v1 is not /ui/api; Authorization: Bearer only when the in-memory API key field is filled), SSE parsed in readStream/readEvents (data: events; ':' comments are keep-alives -> 'Qwen is quiet'; a data {\"error\":...} frame ends as an error card). Conversation, attachments and the key live only in module memory; localStorage keeps only the model id (qwen-proxy.chat.model). history() sends user turns' `content` as the very value first sent. Attachments: add() -> attachments.js; syncAttachments() owns the tray/note/is-blocked Send. A 429 calls onLimit -> usage.refresh(). Per-model limits: createChat({usage}) (app.js passes the usage object); syncLimits() marks picker options and the #chat-limit note on usage.onChange; renderError hands code model_quota_exhausted to limitCard (no Retry-After countdown; 'Send to X' = switchTo -> retryFrom). run() normalizes qwen_blocked for both the card and announcer before final paint; countdown uses the individual reply's Retry-After header or SSE error.retry_after (not the status heartbeat)."
see_also: "tests/ui/chat.test.mjs, tests/ui/limits.test.mjs"
hash: "span:5e88ade732f86b96"
written: "2026-12-19"
commit: "afe2c42"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/code.js"
symbol: "createCode"
ordinal: 0
kind: "how"
text: "Overview tab's Qwen Code card (app.js passes code.section to createStatus's `sections`). GET /ui/api/code, POST /code/login, /code/login/cancel, /code/logout. Hidden until the first GET answers; a 404 (older server) hides it for good (goneNow) and available() turns false, which settings.js uses to hide its 'Qwen Code' group link. Polls every 2 s (PENDING_MS) while login.state is pending, else 60 s (POLL_MS); watchDashboard stops polling and the countdown when the document is hidden or #verify is open. The login callout is rebuilt only when the login object changes (flowKey) so polling does not steal focus. The approval link is offered only for URLs starting https://chat.qwen.ai/ (APPROVE_PREFIX). Rows 'Cached input' (hidden while prompt_tokens is 0), 'Repeated tool results' (duplicate_chars/history_chars; removed when deduped_chars > 0; else a hint links to Qwen Code settings) and 'Empty replies' (only when > 0)."
hash: "span:8492743a5ffbb266"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/limits.js"
symbol: "limitFor"
ordinal: 0
kind: "how"
text: "Per-model limits (usage `models`, absent on older servers -> modelLimits() = []). limitFor(id) maps an id to its entry via baseOf: lower-case, strip @project and -thinking/-fast/-nothink; code/ ids never match (Qwen Code's own limit). Users: usage.js (strip pill + fit() compaction classes is-tight/is-tighter, dialog row, hero .hero-models; re-reads once when anyDue), models.js (limit-badge per row), chat.js (syncLimits on picker options + #chat-limit note; limitCard for 429 model_quota_exhausted with error.model/error.recovers_at, 'Send to X' alternatives), requests.js (rowLimit: row.error starts 'model_quota_exhausted:'). Countdowns are liveText spans driven by ONE module interval (everySecond), pruned when disconnected."
evidence: "`const base = baseOf(id);`"
see_also: "tests/ui/limits.test.mjs; _scratch/ui_redesign/mock_server.py /mock/model-limits, '/429model', --ui src"
hash: "span:124be0449449c492"
quote: "quote:06d6eec0684e864f"
written: "2026-12-18"
commit: "2280c41"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/limits.js"
symbol: "liveText"
ordinal: 0
kind: "trap"
text: "All countdown spans share one setInterval started lazily by the first liveText (stopLive ??= everySecond(...)) and stopped only when every span has left the page. A Node test that fakes timers (mock.timers setInterval) must be the FIRST to create a liveText in its file, or the real interval from an earlier test is still running and the faked ticks never fire; after mock.timers.reset() the module keeps a dead timer id, so later tests in that file get no ticks. tests/ui/limits.test.mjs orders its countdown test first for this reason."
evidence: "`stopLive ??= everySecond(tickLive);`"
hash: "span:02254561555a055b"
quote: "quote:e704fe6bcb2c1dc6"
written: "2026-12-18"
commit: "2280c41"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/markdown.js"
symbol: "urlEnd"
ordinal: 0
kind: "how"
text: "Bare URLs: BARE_URL takes everything up to a space, <, > or CJK sentence punctuation (、。！，：；？), then urlEnd drops trailing .,;:!?*_~ and any closing bracket/quote whose opener the URL does not hold (OPENERS; symmetric quotes count parity), so **url** / (url) / 「url」 keep markers outside the href. SPECIAL uses (?<![A-Za-z0-9]) not \\b so _url_ links. Tests: tests/ui/markdown.test.mjs URL_EDGES."
hash: "span:6bf2404abadf5528"
written: "2026-12-18"
commit: "b84227a"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/requests.js"
symbol: "SEGMENTS"
ordinal: 0
kind: "how"
text: "Requests tab timing bar/legend/details are driven by SEGMENTS [field, name, title, optional], in the order of eventlog.timing_line: queued (\"wait\"), retry, rollover*, upload*, setup*, first_byte, waiting* (\"model silent\"), thinking, answer (* optional). These 9 plus \"other\" sum to total_ms (timing.Timing.as_dict). \"other\" = total_ms minus all 9, floored at 0. Optional items: details show them only when > 0 (upload also when uploads > 0, \"(N uploads)\"; rollover with the request's `rollover` mode; retry gets \"(N stalled attempts)\" from timing.stalls), legend only when some shown row has the field > 0. Not segments: timing.bytes/empty_chunks/alternative_chunks -> details row \"Web stream\" (streamDetail, absent on older servers), timing.stalls -> \"Stall guard\" row, a \"stalled\" badge in the status cell, the word \"stalled\" for the text filter. Colours: classes seg-* in app.css on --seg-* variables in tokens.css (fixed hues per light/dark mode, independent of the accent)."
hash: "span:de7d0dc4d5197669"
written: "2026-12-18"
commit: "b84227a"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/requests.js"
symbol: "summarise"
ordinal: 0
kind: "how"
text: "Requests tab summary line, over the shown requests with a timing (applyFilter passes the requests, not the timings): count, median total and first byte, captcha count, then \", N stalled\" when any has timing.stalls > 0; then \"; on the web chat (N turns, median T): model silent X (a%), thinking Y (b%)\" over rows with backend !== \"code\" AND a numeric timing.waiting_ms only (a row without backend counts as web). Each % is that field's median over T. No such rows: no web part and no tooltip. Also updates the sparkline (total_ms, oldest first) and hides optional legend items no shown row has."
evidence: "`const web = turns.filter((req) => req.backend !== \"code\" && typeof req.timing.waiting_ms === \"number\").map((req) => req.timing);`"
hash: "span:5be0106fde6044e3"
quote: "quote:9516e49415bff55a"
written: "2026-12-18"
commit: "b84227a"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/settings.js"
symbol: "inputOf"
ordinal: 0
kind: "how"
text: "Settings rows render by the server's per-row `input` (toggle/select/number/text/secret/list); a row without it (older server) falls back to a switch for kind bool, a password field for secret, else a text box. A select without choices is a text box. Toggles save on change; every other control saves with its row's Save (Enter), Escape reverts; a select never saves on change because arrow keys on a closed select fire change. Number fields only refuse non-numbers client-side (numberProblem); ranges and integers are the server's check (settings.check_value, which accepts values off `step`, e.g. 1.05 s), shown via serverMessage with the \"KEY: \" prefix stripped. Secrets: the field starts empty, only typed text is sent, Clear sends null. Checked against a real serve on 2026-12-17 (62 rows, 12 groups)."
evidence: "`if (INPUTS.has(s.input)) return s.input;`"
hash: "span:7e987168705da542"
quote: "quote:17a76ed892b3894f"
written: "2026-12-18"
commit: "d970c62"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/settings.js"
symbol: "separator"
ordinal: 0
kind: "trap"
text: "The API names no list separator. QWEN_PROXY_TITLE_SKIP and QWEN_PROXY_REFUSAL_PATTERNS are input \"list\" but kind \"str\" split on ';;' (regexes may hold commas); the page infers ';;' from the placeholder, ';' from kind map, else ','. A `separator` field from settings.py would replace the guess (s.separator is read first if the server ever sends \";;\" or \"map\")."
evidence: "`if (s.kind !== \"map\" && String(s.placeholder ?? \"\").includes(\";;\")) return SEPARATOR[\";;\"];`"
hash: "span:390cce00885c9a27"
quote: "quote:0dcf20b97c4e68b6"
written: "2026-12-18"
commit: "d970c62"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/themes.css"
kind: "trap"
text: "Generated: one block per rt_ui theme preset (Vermilion default, Basalt, Slate, Cinder, Tundra, Nebula). Edit _scratch/dashboard/frontend/gen_themes.py (ports rt_ui ui_theme_derive / ui_button_look / ui_sync_accent) and re-run it; hand edits are lost. theme-boot.js (classic script in <head>) applies data-theme + custom accent from localStorage 'qwen-proxy.theme' before first paint; theme.js is the picker."
evidence: "`/* GENERATED by _scratch/dashboard/frontend/gen_themes.py from rt_ui/ui_style.em (UI_THEME_NAMES,`"
see_also: "D:/code/scripts/rt_ui/ui_style.em UI_THEME_ROWS; ui_cards.em ui_theme_card"
hash: "content:452fe863099cc410"
quote: "quote:a880c4e5d6e60a0f"
written: "2026-12-17"
commit: "acef810"
by: "frontend"
retired: true
reason: "themes.css was removed by the dashboard redesign (2026-12-18): palettes and the six accent names now live in src/qwen_proxy/server/ui/assets/tokens.css, written by hand; _scratch/dashboard/frontend/gen_themes.py no longer has an output in src."
retired_by: "frontend"
retired_at: "2026-12-18"
---

---
file: "src/qwen_proxy/server/ui/assets/verify.js"
symbol: "createVerify"
ordinal: 0
kind: "how"
text: "Standalone /ui#verify in a sibling main. app.js select moves the two actual banner buttons and note into createVerify.enter(), restores on exit; it never creates a second action path. Only pending or blocked shows the fixed Jump Desktop link. Static phoneAlerts() details sit outside the status updates with a fixed ntfy web link, no configuration lookup. app.js beat feeds update and watchWebCooldown feeds countdown. dom.js watchDashboard gates code, usage and update pollers; usage.js also checks dashboardVisible after GET /usage to stop a stale response posting /usage/refresh after navigation. tests/ui/verify.test.mjs loads app.js via loadDashboard(t,responses,'#verify') with mocked fetch."
hash: "span:b1695388a3b92d4e"
written: "2026-12-20"
commit: "29392b1"
by: "frontend"
---
