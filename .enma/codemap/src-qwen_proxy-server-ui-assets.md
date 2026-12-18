# Code map: src/qwen_proxy/server/ui/assets

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/server/ui/assets/code.js"
symbol: "createCode"
ordinal: 0
kind: "how"
text: "Status tab's Qwen Code card (GET /ui/api/code, POST /code/login, /code/login/cancel, /code/logout). Hidden until the first GET answers; a 404 (older server) hides it for good and also hides the Settings 'Qwen Code' group link (settings.js gets {code} from app.js: available(), reveal(), refresh()). Polls every 2 s while login.state is pending, else 60 s, nothing while the page is hidden. The login callout is rebuilt only when the login object changes (flowKey) so polling does not steal focus. The approval link is offered only for URLs starting https://chat.qwen.ai/. Rows \"Cached input\" (cached_tokens/prompt_tokens, hidden while prompt_tokens is 0), \"Repeated tool results\" (duplicate_chars/history_chars, hidden while history_chars is 0/missing; \", removed: N\" when deduped_chars > 0; else a hint whose btn-link calls openSettings(\"Qwen Code\") = settings.js reveal(name), wired in app.js) and \"Empty replies\" (only when > 0) read router.CodeState running totals. settings.reveal sets location.hash=settings and scrolls/focuses the group after its load (clearing a filter that hid it)."
evidence: "`}, pending() ? PENDING_MS : POLL_MS);`"
see_also: "_scratch/dashboard/frontend/mock_server.py: /mock/code-history?v=none|zero|share|removed plus the code-* toggles; requests carry random `history`"
hash: "span:92dfd27a1dc65ed0"
quote: "quote:a354b8d627f02974"
written: "2026-12-18"
commit: "8258931"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/requests.js"
symbol: "SEGMENTS"
ordinal: 0
kind: "how"
text: "Requests tab timing bar/legend/details are driven by SEGMENTS [field, name, title, optional], in the order of eventlog.timing_line: queued, retry, rollover*, upload*, setup*, first_byte, waiting* (\"model silent\"), thinking, answer (* optional). These 9 plus \"other\" sum to total_ms (timing.Timing.as_dict: upload is made in client._prepare BEFORE timing.attempt(), so it is disjoint from setup_ms (began->sent) and retry_ms; rollover's summary runs under its own Timing). \"other\" = total_ms minus all 9, floored at 0. Optional items: details show them only when > 0 (upload also when uploads > 0, with \"(N uploads)\"; rollover with the request's `rollover` mode), legend only when some shown row has the field > 0. Colours in app.css: --seg-upload = ok 50% + warn (lime, all themes), --seg-rollover = --info (--bad in Slate/Tundra/Nebula); both measured CIE76 dE >= 38 from every other segment, the wait outline and the track in all 6 themes."
see_also: "_scratch/dashboard/frontend/mock_server.py make_timing: rows sum exactly; ~40% older rows without setup/waiting/upload"
hash: "span:de7d0dc4d5197669"
written: "2026-12-18"
commit: "8258931"
by: "frontend"
---

---
file: "src/qwen_proxy/server/ui/assets/requests.js"
symbol: "summarise"
ordinal: 0
kind: "how"
text: "Requests tab summary line, over the shown requests with a timing (applyFilter passes the requests, not the timings): count, median total and first byte, captcha count over ALL of them; then \"; on the web chat (N turns, median T): model silent X (a%), thinking Y (b%)\" over rows with backend !== \"code\" AND a numeric timing.waiting_ms only (a row without backend counts as web: only the router sets it, and only \"code\" means Qwen Code). Each % is that field's median over T (the web rows' median total). No such rows: no web part and no tooltip."
evidence: "`const web = turns.filter((req) => req.backend !== \"code\" && typeof req.timing.waiting_ms === \"number\").map((req) => req.timing);`"
see_also: "_scratch/dashboard/frontend/mock_server.py POST /mock/requests?v=mixed|code|old|random: fixed rows with the expected numbers in a comment above FIXED_REQUESTS"
hash: "span:d37e73f755fb0b20"
quote: "quote:9516e49415bff55a"
written: "2026-12-18"
commit: "8258931"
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
---
