# Code map: src/qwen_proxy/server/ui/assets

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "where"
text: "Accounts tab over GET /ui/api/accounts (poll 15 s, rebuilt only when the JSON changed, not while a dialog is open or a change is under way). Focus survives a rebuild through data-key/focusOn(). direct() = changes on a card (switch, order), saver() = changes in a dialog. unchanged()/vacant() read again before each PUT, which replaces the whole group. `error` with configured=false is the untrusted caller, not a damaged file. Add and sign in only show the CLI commands. Tests: tests/ui/accounts.test.mjs."
hash: "span:ad271249fca9249f"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "where"
text: "Accounts tab over GET /ui/api/accounts (every 15 s, 2 s while a sign-in is waited for; rebuilt only when the JSON changed). Add, sign in, cancel, remove and take_over are done on the page (addForm, openProgress, signinPart, openRemove; words and steps in signin.js). byButton() = some account has `signin`; an older server gets the CLI commands (addSteps, openAddCommands, openRemoveCommands). The default Qwen Code login has no `signin` from the server: it is made from GET /code `login` (fromCodeLogin). canMove() is the page's own copy of rotation.moving_groups. direct() = changes on a card, saver() = changes in a dialog. unchanged()/vacant() read again before each PUT, which replaces the whole group. `error` with configured=false is the untrusted caller, not a damaged file. Tests: tests/ui/signin.test.mjs; accounts.test.mjs (rows without `signin`)."
hash: "span:9ebc1a669c967bdd"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "where"
text: "Accounts tab: GET /ui/api/accounts. byButton() checks for `signin` in at least one row; otherwise the add/remove commands are shown. The new account request sets take_over when the group is empty. openProgress follows its sign-in. unsaved() reports edits to restart.js, empty until the tab was opened. Tests: tests/ui/signin.test.mjs and accounts.test.mjs."
hash: "span:66e4214bccca67e7"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "how"
text: "Only the newest state is drawn: load() drops an answer when a change was answered since it began (`answered`) or a later read is drawn (`shownRead`); send() wraps every change and tells its caller to read again when another change was answered meanwhile. rotation.js learn() counts its lists for the same reason."
evidence: "`const old = () => began !== answered || read < shownRead;`"
hash: "span:ad271249fca9249f"
quote: "quote:ee8142ae002c921a"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "how"
text: "Only the newest state is drawn: load() drops an answer when a change was answered since it began (`answered`) or a later read is drawn (`shownRead`), and one that arrives while a change is under way; send() wraps every change and tells its caller to read again when another change was answered meanwhile. An open dialog stops redraws unless it is the sign-in one (`progress`). rotation.js learn() counts its lists for the same reason."
evidence: "`const old = () => began !== answered || read < shownRead;`"
hash: "span:9ebc1a669c967bdd"
quote: "quote:ee8142ae002c921a"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/accounts.js"
symbol: "createAccounts"
ordinal: 0
kind: "how"
text: "load() discards a read overtaken by an answered change or by a newer drawn read. send() wraps changes and signals when the caller must read again; an open dialog stops redraws unless it is the sign-in one (progress). unsaved() handles the never-opened tab (!data) since the restart bar asks on every tab."
evidence: "`const old = () => began !== answered || read < shownRead;`"
hash: "span:66e4214bccca67e7"
quote: "quote:ee8142ae002c921a"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/app.css"
kind: "trap"
text: "A .visually-hidden span (position:absolute) inside a scroll box whose ancestors are all static can lengthen the document (earlier measurement: scrollHeight 2866 on a 900 px chat page). Buttons, including #verify's Jump Desktop link, and scroll boxes are positioned here; preserve that when adding a scroll container or an icon button with a hidden label. At <=450px the endpoint copy button uses absolute positioning inside a relative .endpoint."
evidence: "`.btn, .icon-btn, .seg-btn, .chat-scroll, .log-view, .table-wrap, .dialog-body, .palette-list, .msg, .att-tray { position: relative; }`"
hash: "content:d224f12b8c2a56a4"
quote: "quote:541b64df3c163685"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/app.css"
kind: "trap"
text: "A .visually-hidden label inside a scroll box whose ancestors are all static can lengthen the document (earlier measurement: scrollHeight 2866 on a 900 px chat page). Keep buttons and scroll boxes positioned when adding a scroll container or an icon button with a hidden label."
evidence: "`.btn, .icon-btn, .seg-btn, .chat-scroll, .log-view, .table-wrap, .dialog-body, .palette-list, .msg, .att-tray { position: relative; }`"
hash: "content:734c02fe17778eb3"
quote: "quote:541b64df3c163685"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/app.css"
kind: "trap"
text: "Keep scroll boxes and icon buttons positioned so .visually-hidden labels inside cannot extend the document. Check scrollHeight in a real browser; dom_stub has no layout."
evidence: "`.btn, .icon-btn, .seg-btn, .chat-scroll, .log-view, .table-wrap, .dialog-body, .palette-list, .msg, .att-tray { position: relative; }`"
hash: "content:c030cc4d260048a4"
quote: "quote:541b64df3c163685"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "beat"
ordinal: 0
kind: "how"
text: "One heartbeat reads /ui/api/status and discards the snapshot when statusRevision changed meanwhile (recheck, entering or leaving #verify, document hidden). updateCaptchas(health) comes first and on its own: captchas.pick chooses the account shown, updateCaptcha draws it (health.code only for the default account). #verify polls every 5 s and returns before overview, usage and MCP updates; it shares the banner's Show the browser and Recheck proxy tab buttons and the watchWebCooldown(blocked.remaining) clock with verify.js. Only recheckTab posts /captcha/recheck; both buttons send {account} for an added one (whose()). Outside #verify: learnStatus(health.accounts) remembers the labels, status.update feeds createConnections (server.base_url, health.mcp_url) and createAssistance (health.mlx, health.tool_calls), usage.setSeveral says whether there are several accounts. tabs.mcp.updateEndpoint also runs when that tab is hidden. /ui/api/mcp is a separate downstream list. Tests: tests/ui/{overview,cooldown,recheck,captcha_accounts,account_names}.test.mjs."
hash: "span:6131b464582d96fc"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "beat"
ordinal: 0
kind: "how"
text: "Heartbeat reads /status, discards if statusRevision changed meanwhile (recheck, crossing #verify, document hidden), updates captchas first, returns on #verify. Otherwise learns account labels, feeds Overview, usage and MCP URLs, calls restart.read() (/control) and on Overview gets recent requests. #verify shares the banner buttons and watchWebCooldown. Tests: tests/ui/{overview,cooldown,recheck,captcha_accounts,account_names,restart_page}.test.mjs."
hash: "span:4b9fbbc03a4ce26d"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "beat"
ordinal: 0
kind: "how"
text: "Reject stale /status via statusRevision. Update captchas first; #verify returns here. Otherwise feed account labels, Overview, usage, MCP and settings.learn, call restart.read() and fetch recent requests only on Overview."
hash: "span:fa195a725793c5b0"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "restart"
ordinal: 0
kind: "how"
text: "Add a loss check here for a new form outside a dialog. Settings, Code mode, Accounts and Chat each answer separately, including before their tab first loads. createRestart reports a failed check as unknown without dropping other answers. Only an open dialog with input/select/textarea counts, not sign-in progress. Old chat cleanup is a separate confirmation cost. Test: tests/ui/restart_fresh.test.mjs."
hash: "span:c184c4c604047c3a"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "restart"
ordinal: 0
kind: "how"
text: "Register unsaved input here even for unopened tabs: Settings, Code mode, Accounts, Chat, Live check report and editable dialogs. Cleanup, retitle and live work are separate interruptions. Desktop shares these checks. See restart_fresh.test.mjs."
hash: "span:4c549f3285ce01ea"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "select"
ordinal: 0
kind: "how"
text: "\"#verify/<id>\" is the page of an added account: route() splits the hash, select sets `opened` and captchas.choose(account); the same tab with another account only redraws. Entering #verify closes native dialogs topmost first before verifyPanel.focus(). On either boundary select calls syncDashboard() after the URL is set (history.replaceState does not emit hashchange). dom.js watchDashboard deduplicates transitions and also handles document visibility. Usage refresh passes dashboardVisible as shouldSend to api.js send so the guard runs after awaiting session(), including token retry. A new tab goes into TABS, `tabs`, index.html and tests/ui/assets.mjs loadDashboard. tests/ui/verify_navigation.test.mjs simulates delayed session, Enter, hash and replaceState exit, delayed dialog close; verify_account.test.mjs the account in the address."
hash: "span:c5217f00e4b89d40"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/ui/assets/app.js"
symbol: "select"
ordinal: 0
kind: "how"
text: "The hash is \"#tab[/rest]\" (route() splits it). \"#verify/<id>\" is the page of an added account: select sets `opened` and captchas.choose(account). \"#settings/<sub-tab or KEY>\" goes to tabs.settings.go(place); the hash written back is tabs.settings.address(). Entering #verify closes native dialogs topmost first before verifyPanel.focus(). On either boundary select calls syncDashboard() after the URL is set (history.replaceState does not emit hashchange). Usage refresh passes dashboardVisible as shouldSend to api.js send so the guard runs after awaiting session(). A new tab goes into TABS, `tabs`, index.html and tests/ui/assets.mjs loadDashboard. Tests: tests/ui/{verify_navigation,verify_account,settings_address}.test.mjs."
hash: "span:c84e83a9551b3afd"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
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
file: "src/qwen_proxy/server/ui/assets/captchas.js"
symbol: "createCaptchas"
ordinal: 0
kind: "how"
text: "Which account the banner and #verify are about; draws nothing. pick(health, opened): the account in the page's address stays, open or not; else the one chosen by a click, then a pending one before a blocked one, then the one shown, then who has waited longest. A login left to the person counts as a captcha that waits (login: true). A status without the accounts changes nothing for 12 s (accounts.json is just being replaced). Tests: tests/ui/captcha_accounts.test.mjs, verify_account.test.mjs."
hash: "span:5edcbd643a2673b4"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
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
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/chat.js"
symbol: "createChat"
ordinal: 0
kind: "how"
text: "Chat tab's fetch POST /v1/chat/completions SSE (Authorization: Bearer only with key filled). readStream/readEvents consume data; usage.onChange marks picker options with limits; 429 calls onLimit for usage refresh, limitCard handles model_quota_exhausted. Conversation, attachments and key live in memory only. kept() for restart checks messages, pending attachments and composer, not the key on its own. Tests: tests/ui/{chat,limits,restart_page}.test.mjs."
hash: "span:47372155126a8d72"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/chat.js"
symbol: "createChat"
ordinal: 0
kind: "how"
text: "Streams /v1/chat/completions via fetch; 429 calls onLimit. Conversation, attachments and key stay in memory. kept() warns restart and update even for just the key or whitespace in the composer. See desktop_chat.test.mjs."
hash: "span:2ac61dc9aa844a9b"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/ui/assets/chats_clean.js"
symbol: "createCleanup"
ordinal: 0
kind: "how"
text: "\"Delete chats unused for N days\" on the Qwen chats tab. The ids are fixed by the question; before each batch of 200 GET /chats?older_than= is read again and only ids still in it are sent, so a chat used meanwhile stays and none is added. Stops at a failure, \"stopped: ...\", any error or Stop. The post waits 15 min (the route waits up to 3 min for a captcha). Progress is in the page, not a dialog, or the captcha banner would be inert. Tests: tests/ui/chats_clean.test.mjs."
hash: "span:2367bb06a358110d"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/chats_clean.js"
symbol: "createCleanup"
ordinal: 0
kind: "how"
text: "Confirm fixed ids grouped by owner, refresh /chats with age, project and account before each batch and drop newly protected or missing rows. POST /chats/prune one account at a time. Account failures stop that account; Stop or network loss stops the rest. See chat_owners.test.mjs and chats_clean.test.mjs."
hash: "span:e6754e59f7447473"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/server/ui/assets/code.js"
symbol: "createCode"
ordinal: 0
kind: "how"
text: "Overview tab's Qwen Code card (app.js passes code.section to createStatus's `sections`). GET /ui/api/code, POST /code/login, /code/login/cancel, /code/logout. Hidden until the first GET answers; a 404 (older server) hides it for good and available() turns false, which settings.js uses to hide its link. \"When to use it\" is a select for QWEN_CODE_MODE, saved by its own button (POST /settings); it stands outside `kv`, which every poll rebuilds, and an unsaved choice survives a poll (showMode). Polls every 2 s while login.state is pending, else 60 s; watchDashboard stops it when the document is hidden or #verify is open. The login callout is rebuilt only when the login object changes (flowKey) so polling does not steal focus. The approval link is offered only for URLs starting with APPROVE_PREFIX (https://chat.qwen.ai/, also used by signin.js). Tests: tests/ui/from_the_page.test.mjs."
hash: "span:1ea5f2ee88b6f169"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/code.js"
symbol: "createCode"
ordinal: 0
kind: "how"
text: "Overview Qwen Code card (app.js passes code.section to createStatus). GET /code, POST /code/login, /code/login/cancel, /code/logout. available() false if gone or no data. When to use it is saved by POST /settings, outside the kv rebuilt on every poll; unsaved() compares mode.value to modeShown. Pending login rebuilt only on flowKey change to preserve focus. watchDashboard stops polling when hidden or verifying. Tests: tests/ui/from_the_page.test.mjs."
hash: "span:84814a049be2d4f8"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/estimate.js"
symbol: "shareOf"
ordinal: 0
kind: "how"
text: "The words of a row and the ends of its bar. With at_least (used_pct is then [X, 100]) only the low end says something: \"at least X%\", and nothing for less than 1. Why a figure is missing or low is the server's `reason`, shown as it comes: the page has no texts of its own for it. Tests: tests/ui/rotation.test.mjs."
hash: "span:22fbe3525251fac3"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/estimate.js"
symbol: "usedRange"
ordinal: 0
kind: "how"
text: "used_pct of GET /ui/api/usage/estimate as whole percents: ends closer than 2 points are moved 5 apart, so it never reads as one exact figure, except 0 to 1 (hardly anything used). Equal ends stay equal and usedText says \"about\". Rows of Qwen Code are dropped in load(); a 404 hides the block. Tests: tests/ui/rotation.test.mjs."
hash: "span:d5c861b788bb0aac"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/history.js"
symbol: "stacked"
ordinal: 0
kind: "how"
text: "A .table-stack table draws its rows as grid blocks at 600 px and below, which takes a table's meaning from screen readers; stacked() adds the table roles. Use it for such a table: the usage history dialog and projects.js do."
hash: "span:59e2c9246e7b05ae"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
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
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/ui/assets/limits.js"
symbol: "liveText"
ordinal: 0
kind: "trap"
text: "All countdown spans share one setInterval started lazily by the first liveText (stopLive ??= everySecond(...)) and stopped when no span is left to draw: gone from the page, or in a tab that called pauseLive(panel) when it was left (resumeLive starts it again; the Accounts tab does). A Node test that fakes timers (mock.timers setInterval) must be the FIRST to create a liveText in its file, or the real interval from an earlier test is still running and the faked ticks never fire; after mock.timers.reset() the module keeps a dead timer id, so later tests in that file get no ticks. tests/ui/limits.test.mjs orders its countdown test first for this reason."
evidence: "`stopLive ??= everySecond(tickLive);`"
hash: "span:02254561555a055b"
quote: "quote:e704fe6bcb2c1dc6"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/logs.js"
symbol: "createLogs"
ordinal: 0
kind: "trap"
text: "Lines are drawn in requestAnimationFrame; a browser panel that nobody looks at gives few frames, so a script that drives the page must wait for .log-line. Copy and Download take the lines on the screen, not the buffer; over plain HTTP there is no navigator.clipboard (toClipboard falls back)."
evidence: "`if (queue.length && !frame) frame = requestAnimationFrame(flush);`"
hash: "span:1ca036eb4f4e8f35"
quote: "quote:13a641dddd6753f7"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/logs.js"
symbol: "createLogs"
ordinal: 0
kind: "trap"
text: "Wait for .log-line, not only the response: Copy and Download use displayed lines and background tabs may get few frames. The desktop crash report is a separate control."
evidence: "`if (queue.length && !frame) frame = requestAnimationFrame(flush);`"
hash: "span:f2a3b343c277281b"
quote: "quote:13a641dddd6753f7"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
file: "src/qwen_proxy/server/ui/assets/mcp.js"
kind: "where"
text: "MCP tab. The names of the tools that qwen-proxy itself offers are written out in its text and must be kept in step with mcp/server.py TOOL_SPECS by hand; the servers listed below them are the downstream ones of GET /ui/api/mcp. app.js beat calls updateEndpoint also while the tab is hidden."
hash: "shape:dc7d51f9dc07bbd7"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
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
file: "src/qwen_proxy/server/ui/assets/restart.js"
symbol: "createRestart"
ordinal: 0
kind: "how"
text: "Heartbeat and Settings saves call read() for GET /control until absent (e.g. 404). ask refreshes before confirmation; send posts the current id. While waiting (also on another device’s under_way), under() suppresses the offline banner. A separate visible-page poller checks the original address every second, 5 s in lost. A different id or /control 404 triggers session(true); session 404 means no reload. Auto-reload needs every current loss name in agreed (captured at send), otherwise show Reload. Tests: tests/ui/restart.test.mjs, restart_page.test.mjs."
hash: "span:2b914bcbf0be14a1"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/restart.js"
symbol: "createRestart"
ordinal: 0
kind: "how"
text: "read() checks /control unless absent, installing or waiting. After a restart, look polls the original address and refreshes the session before reload. Input during the wait clears agreed losses; any new loss or onReturn veto leaves a Reload button. Desktop install borrows interruptions and losses but owns its wait."
hash: "span:c8ab25803fd8162d"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/ui/assets/restart.js"
symbol: "signInCost"
ordinal: 0
kind: "how"
text: "One warning covers all sign-ins: control_api._signing_in returns labels without kinds. server/app.py shutdown cancels SIGNINS tasks and closes LOGIN; BrowserTransport.close stops Chrome only when it owns _proc, not when attached to a manually opened browser."
hash: "span:91452d5c1cd0df57"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
---

---
file: "src/qwen_proxy/server/ui/assets/rotation.js"
kind: "where"
text: "Words for rotation events, account labels (learn/learnStatus/learnFor/nameOf), the request details' Account and Moved rows, moving.place's notes in words (NOTES), and the checkboxes of QWEN_PROXY_ROTATE_ON (eventChoices writes the text field, which is what is saved). A new event in rotation.EVENTS needs a line in EVENTS and, if it can be set, in CHOICES; without one it shows as its plain name. Labels: each id is asked for once; a list without the id makes it \"a removed account\"; `unread` holds the ids whose list could not be read (shown with the label the row carries, asked again, but not after a 404); on a server without GET /accounts the labels of the status are used. Tests: tests/ui/rotation.test.mjs, account_names.test.mjs."
hash: "shape:d55c92c1787e6b2c"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/server/ui/assets/settings.js"
symbol: "createSettings"
ordinal: 0
kind: "where"
text: "Settings tab: five sub-tabs (SETTINGS_TABS lists the dashboard._GROUPS of each; a group not listed there lands in \"Other\"), one search over all of them, \"Changed only\", unsaved marks. Addresses \"#settings/<sub-tab or KEY>\" (go, address, reveal(name) for other tabs and the palette). The search never looks at a secret's value. Tests: tests/ui/settings.test.mjs, settings_address.test.mjs."
hash: "span:5f3aade43ffe27ed"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by frontend, 2026-12-26"
retired_by: "frontend"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/settings.js"
symbol: "createSettings"
ordinal: 0
kind: "where"
text: "Five sub-tabs per SETTINGS_TABS plus unlisted groups under Other, search and Changed only over all, unsaved() returns dirty row names for the restart. Current value searched except secrets. go(place), address(), reveal(name) handle #settings/<sub-tab or KEY>, also from the palette. Tests: tests/ui/{settings,settings_address,restart_page}.test.mjs."
hash: "span:83afe01b6b803c5f"
written: "2026-12-26"
commit: "0153d13"
by: "frontend"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/settings.js"
symbol: "createSettings"
ordinal: 0
kind: "where"
text: "Six SETTINGS_TABS plus Other for unknown groups. settings_cards.arrange groups the rows; #settings/phone opens alerts and WireGuard, models includes Local assistance. unsaved includes the setup guides as well as dirty rows. See setup_page.test.mjs and settings_address.test.mjs."
hash: "span:f90cb18e7b97ab21"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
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
see_also: "rt_ui (another project): ui_style.em UI_THEME_ROWS; ui_cards.em ui_theme_card"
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
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/server/ui/assets/verify.js"
symbol: "createVerify"
ordinal: 0
kind: "how"
text: "Standalone /ui#verify (or #verify/<account id>) in a sibling main. app.js select moves the two actual banner buttons and captchaAsides (the note and \"Also waiting for you\") into createVerify.enter(), restores on exit; it never creates a second action path. update(captcha, {label, solved, others}) names the account when there are several; \"Solved\" is shown only for a captcha that was open while this page was. Only pending or blocked shows the fixed Jump Desktop link. Static phoneAlerts() details sit outside the status updates with a fixed ntfy web link, no configuration lookup. app.js beat feeds update and watchWebCooldown feeds countdown. dom.js watchDashboard gates code, usage and update pollers; usage.js also checks dashboardVisible after GET /usage to stop a stale response posting /usage/refresh after navigation. tests/ui/verify.test.mjs loads app.js via loadDashboard(t,responses,'#verify') with mocked fetch; verify_account.test.mjs."
hash: "span:24d86e024d94baba"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/server/ui/assets/verify.js"
symbol: "createVerify"
ordinal: 0
kind: "how"
text: "#verify[/account] borrows the banner buttons and note via app.js select; beat and watchWebCooldown drive updates. The phone link opens #settings/phone instead of reading the topic here. See verify{,_navigation,_account}.test.mjs."
hash: "span:3ee91a9e73fd13aa"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---
