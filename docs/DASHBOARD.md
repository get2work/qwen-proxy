# Dashboard API

The page at `/ui` (files in `src/qwen_proxy/server/ui/`) talks only to the routes below, all served by
`src/qwen_proxy/server/dashboard.py`. This file describes what the server actually does; where that differs
from the first contract (`_scratch/dashboard/CONTRACT.md`), the difference is marked **(deviation)**.

## Serving and security

- `GET /ui`, `GET /ui/` → `index.html`; `GET /ui/assets/{file}` → `.css`, `.js`, `.svg` from `ui/assets/` only.
  A name with `..`, `/`, `\`, `:`, a NUL or a leading dot, another extension, or a file that resolves outside
  `ui/assets/` is 404. Any other `/ui` path is 404. Missing `index.html` is 503 `ui_missing`.
- Every `/ui*` response carries `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` and the CSP
  `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`.
- The Host/Origin guard (`server/guard.py`) runs first. `/ui*` never gets CORS headers or preflight answers,
  even for origins in `QWEN_PROXY_ALLOWED_ORIGINS` **(deviation: stricter than the API)**.
- `QWEN_PROXY_UI=0` (`serve --no-ui`) makes every `/ui*` path 404. The page reads the value per request, but a
  change made from the dashboard is reported as needing a restart.
- Write bodies must be `Content-Type: application/json` (415 otherwise).
- Errors: `{"error": {"message", "type", "code"}}`; validation errors of forms add `"fields": {field: message}`.

### Tokens and origins

| Route kind | Needs |
|---|---|
| `GET /ui/api/session` | `Sec-Fetch-Site` absent or `same-origin`, and no `Origin` other than the page's own → else 403 `forbidden` |
| other `GET /ui/api/*` | `Sec-Fetch-Site` absent (curl, scripts), `same-origin` or `none` (typed in the address bar) → else 403 `forbidden` |
| every POST/PUT/DELETE | `X-QP-Token` (403 `bad_ui_token`, constant-time compare) AND `Sec-Fetch-Site: same-origin` (403 `forbidden`) |

No GET starts a process, calls Qwen, writes a file or changes the server's state. That is why listing an MCP
server's tools (it starts the server) and listing Claude Code's servers (it replaces the import keys) are POSTs
**(deviation from the first contract, where both were GETs)**. The page is always same-origin, so the
`Sec-Fetch-Site` rule costs it nothing; it stops other tools and pages from making changes by accident.

The token is `secrets.token_urlsafe(32)`, made when the app is built and kept only in memory.

## Read routes

- `GET /ui/api/session` → `{"token", "version"}`
- `GET /ui/api/status` → `{"health": <the /health object>, "doctor": [{"id","label","state","detail","fix"}], "server": {"version","base_url","started_at","uptime_s","transport"}}`.
  `doctor` rows: `config`, `transport`, `login`, `memory`, `custom_instruction`, `tools`, `update`, from what the server
  last read (nothing is sent to Qwen by this GET). `login` is `unknown` until the server or a recheck has looked.
- `GET /ui/api/logs?after=&limit=(1-500)&level=` → `{"lines": [{"seq","t","level","logger","message"}], "next", "dropped"}`.
  An `after` beyond the newest line (the server restarted) starts again from the oldest.
- `GET /ui/api/logs/stream?after=` → SSE, one line object per `data:` event, `: keep-alive` after 15 s of
  silence. It ends when the client leaves and when the server stops (also on Ctrl+C while the page is open).
- `GET /ui/api/requests?limit=(1-200)` → `{"requests": [...]}` newest first, fields as in the contract plus
  `"queued_ms"` **(addition)**: time spent waiting for a concurrency slot and for send pacing, summed over every
  send of the request (re-sends and the re-run after a 401 included), and `"timing"` **(addition)**: null for a
  request that sent no chat turn to Qwen, else, in ms on a monotonic clock (`qwen_proxy/timing.py`, measured in
  `QwenClient` where the upstream chunks are decoded, not after the server's holds):

  | field | what |
  |---|---|
  | `total_ms` | the request's whole duration (`duration_ms`) |
  | `queued_ms` | as above |
  | `retry_ms` | attempts that did not answer (429 re-sends, backup models, refusal re-sends, the run before a 401 re-run) and the waits between them, pacing excluded |
  | `attempts` | sends of the turn to Qwen |
  | `first_byte_ms` | the answering attempt: from its completion request to Qwen's first SSE data line |
  | `thinking_ms` | first reasoning event to the first answer event; 0 without reasoning |
  | `answer_ms` | first content, tool call (Qwen's own `function_call` included), or image/video generation chunk to the end of the stream; for a video, the task polling too |
  | `captcha_ms` | time spent in `captcha.wait_for_human` during this request; it is inside the phase it interrupted, not added to the others |
  | `reasoning_chars`, `answer_chars` | characters decoded (counts only, never text) |

  What no field covers (creating a new chat, the readiness gate, a captcha on `chats/new`, uploads, the proxy's own
  work) is `total_ms` minus the others, never below 0; the page shows it as "other". Each finished chat request also
  logs one INFO line whose phases add up to the total, e.g.
  `timing qwen4-max@rt_sp: total 35.2s = wait 0.0 + first byte 4.1 + thinking 18.7 + answer 12.4 + other 0.0 (attempts 1, captcha 0.0, mode Auto)`
  (`+ retry N` joins the sum when an earlier attempt failed). `/health.timing` is
  `{"requests", "total", "first_byte", "thinking", "answer", "wait"}`: medians in ms over the latest 50 requests with a
  `timing` (failed ones included), null before the first.
  `"backend"` and `"backend_reason"` **(addition)**: for a chat request, the route that answered (`"code"`, the
  Qwen Code route, or `"web"`) and why (`code/router.py`), e.g. `"weekly Agent limit 80% left > 20% reserve"`;
  null for the other endpoints.
  `"tab"` **(addition)**: how the Qwen tab was at the request's last send in browser mode (`tab_state.py`, read by
  the readiness gate's own evaluate), else null: `{"state": visibilityState, "hidden", "focus": document.hasFocus(),
  "input_s": seconds since the page's last trusted input (a person's or the proxy's mouse moves; null = none since
  the page loaded), "tick_s": seconds since the proxy's own last mouse move (null = none yet)}`. Focus emulation
  makes `focus` true while qwen-proxy is attached. The request's details show it as "Qwen tab at send".
- The captcha banner (from `/health.captcha`): "waiting for you" or "dragging the slider" while a captcha is pending;
  during a hard block (`captcha.blocked` not null) it turns red and says Qwen is blocking for now, how long requests
  still get 503, and that reloading the Qwen tab ends it sooner. The Status tab's Captcha tile reads "Blocked" then,
  and counts captchas by tab: "N with the tab hidden, M visible".
- `GET /ui/api/projects` →
  `{"default", "allowed", "map", "from_prompt", "header", "known", "last", "warning", "models": [str], "restart": bool, "entries": [...], "note": str|null}`.
  `entries` cover every configured name (allowed, mapped, default), each
  `{"name", "directories", "default", "allowed": bool, "qwen_id", "last_used", "models": [str]}`
  **(addition: `allowed`, per-entry `models`, and `note`)**. `models` lists `base@name`,
  `base-thinking@name`, `base-fast@name` and `base-nothink@name` for the live (else built-in) base models, only while `QWEN_PROJECT_HEADER=1`.
- `GET /ui/api/chats?older_than=&project=` → as in the contract. `total` counts all recorded chats of this
  login before the filters **(clarification)**. `prunable` is false for ids that are not UUIDs.
- `GET /ui/api/mcp` → `{"path", "servers": [...], "warning"}`; each server
  `{"name","transport","target","command","args","env","headers","url","disabled","timeout","auto_approve","allowed_tools","is_self"}`.
  `args` and `url` are masked as in `qwen-proxy mcp list`; `env` and `headers` values are always `"***"`.
  A mask is `***` or `***` + the last 4 characters (values over 12 characters). Masked: arguments after a
  `--key`/`--token`-like flag, `KEY=value` with a secret-looking key, known key prefixes (`sk-`, `ghp_`, ...), and in
  every URL the userinfo password (or a bare userinfo), every query value, the fragment, path segments of 16+
  characters with at least 2 letters and 2 digits, and the segment after one named like key/token/secret.
- `GET /ui/api/settings` → as in the contract. `kind` is `"str"` for path and decimal (`QWEN_PROXY_MIN_INTERVAL`)
  settings **(deviation)**. Secrets show `"set"` or null and their `default` is null. Each row also has
  `"locked": bool` **(addition)**: true for the settings the dashboard may not change (see `POST /ui/api/settings`).
- `GET /ui/api/usage` → the `/v1/usage` object as last read **(addition)**. It never reads Qwen (no GET does); the
  page reads with `POST /ui/api/usage/refresh`. `available` is null until the first read.
- `GET /ui/api/update` → `{"enabled","repo","installed": {"version","commit","short","kind","where"},"latest": {"sha","short","date","message"}|null,"behind","ahead","checked_at","error","command"}`
  from the last check **(addition)**; nothing is sent to GitHub.
- `GET /ui/api/models` → as in the contract, each model with `"project": name|null` **(addition)**;
  `model@project` ids are listed while `QWEN_PROJECT_HEADER=1` and `QWEN_PROXY_LIST_PROJECT_MODELS=1`.

## Routes that start something, and write routes

- `POST /ui/api/mcp/{name}/tools` (body `{}` or none) → `{"ok","tools": [{"name","description","allowed","auto"}],"error"}`.
  Starts the server, up to 20 s **(deviation: a GET in the first contract)**.
- `POST /ui/api/mcp/import/claude/list` (body `{}` or none) →
  `{"candidates": [{"key","name","transport","target","source","status","note"}]}` **(deviation: was
  `GET /ui/api/mcp/import/claude`)**. Each listing makes new keys (a hash of a random listing id, the source, the
  name and the target); keys of an earlier listing stop working, and every key expires after 5 minutes.
- `POST /ui/api/settings` `{"key","value"|null}` → `{"ok", "applied", "restart", "note"}`.
  The settings that widen who can reach the server or choose a program, profile, folder or config it uses are
  refused with 403 `setting_locked` ("… change this with `qwen-proxy config set`"), set or unset:
  `QWEN_HOST`, `QWEN_PUBLIC_URL`, `QWEN_PROXY_ALLOWED_HOSTS`, `QWEN_PROXY_ALLOWED_ORIGINS`, `QWEN_PROXY_UI`,
  `QWEN_PROXY_BROWSER_PATH`, `QWEN_CHROME`, `QWEN_BROWSER_PROFILE`, `QWEN_PROXY_MCP_CONFIG`, `QWEN_PROXY_URL`,
  `QWEN_PROXY_DUMP_SSE`, `QWEN_PROXY_ALLOW_API_RESET`, `QWEN_PROXY_UPDATE_REPO` (`dashboard.LOCKED`).
  `applied` is true only when the running server now uses the value. When a flag, the environment or a `.env`
  file wins, the answer is `applied: false, restart: false` with a `note` saying which source wins
  **(deviation: a restart would not help)**; settings read only at start give `restart: true`.
- `POST /ui/api/chats/prune` `{"ids","confirm": "DELETE <n>"}` → `{"deleted","gone","failed","errors"}`;
  ids must be UUIDs in this login's record, at most 200, no repeats; deletion goes through `chats.delete_chats`.
- `POST /ui/api/chats/forget` `{"ids"}` → `{"forgotten"}`.
- `POST /ui/api/mcp/{name}` `{"disabled"?, "auto_approve"?: {tool: bool}, "allowed"?: {tool: bool}}` → the server object.
  Blocking a tool of a server with no `allowedTools` lists its tools once (starts it).
- `POST /ui/api/captcha/focus` → `{"ok"}`; false when no browser tab is open (it never launches one).
- `POST /ui/api/usage/refresh` `{"refresh"?: true}` → the usage object. Reads Qwen when the last read is over 3 min old;
  `refresh: true` reads now, at most every 30 s **(addition)**.
- `POST /ui/api/usage/reset` `{"grantId", "confirm": "USE <grantId>"}` → `{"ok", "grant_id", "note", "usage"}`. Spends the
  reset card (it must be one Qwen lists now); restores the weekly Agent limit only. 400 `fields.confirm` without the exact
  text, 404 `unknown_reset_card`, 409 `reset_conflict`. Logged at WARNING. Works whatever `QWEN_PROXY_ALLOW_API_RESET`
  says (that setting is for `POST /v1/usage/reset` only, and is locked here) **(addition)**.
- `POST /ui/api/update/check` → the update object after asking GitHub (at most every 30 s; otherwise the last check)
  **(addition)**.
- `POST /ui/api/account/recheck` → a bare JSON array of doctor rows **(deviation: not wrapped in an object)**;
  reads Qwen at most once per 30 s.

### MCP servers

- `POST /ui/api/mcp` body `{"name","transport","command","args","env","url","headers","timeout","disabled"}` →
  the new server object. Unknown fields are a field error. A new server never has auto-approved tools.
  400 with `fields` for invalid input; 400 `mcp_self` (field `command`) for a server that would run
  qwen-proxy-mcp; 409 `mcp_exists` for a taken name.
- `PUT /ui/api/mcp/{name}` same body, every field optional → the updated object. Fields left out keep their
  value; a new `name` renames the server in place (409 if taken). Unknown keys of the entry,
  `autoApprove` and `allowedTools` are kept. For `env`/`headers`: `"***"`, `""` or the mask of the stored value keeps
  it, `null` removes the key, a key left out is kept. **(Addition)** A mask in `args` or `url` stands for the stored
  secret it was shown for, wherever it now is: a masked argument goes back to the stored one after the same flag,
  else at the same index, else the only one shown that way; a masked piece (a whole argument, a `KEY=` value, a URL
  password, path segment, query value or fragment) to the stored piece with that mask at the same place, else the
  only one with that mask. A value in the exact mask form that matches no stored secret, or several that nothing
  tells apart, is a 400 field error (`fields.args`/`url`/`env`/`headers`: "re-enter the secret value for …") and
  nothing is saved; the same holds for `POST /ui/api/mcp`, which has no stored secrets. A value stored as it is
  (even one that looks like a mask) is kept. Changing `transport` clears the fields of the old one.
- `DELETE /ui/api/mcp/{name}` body `{"confirm": "<name>"}` → `{"removed": true}`; 400 (`fields.confirm`) otherwise, 404 if missing.
- `POST /ui/api/mcp/import/claude` body `{"keys": [...]}` → `{"imported": [name], "skipped": [{"name","reason"}]}`.
  An unknown, expired or superseded key is 400 `stale_import` and nothing is imported. Only candidates that
  were `new` when listed AND are still new against the file are imported (`merge_candidates`); used keys stop working.
- Each add, edit, delete and import is logged at WARNING with the name and the masked target, never `env` or `headers`.

### Projects

- `POST /ui/api/projects` `{"name", "directory"?, "make_default"?}` → the `GET /ui/api/projects` object.
  Adds the name to `QWEN_PROJECTS_ALLOWED`, maps `directory=name` in `QWEN_PROJECT_MAP` (replacing another
  mapping of the same folder), and with `make_default` sets `QWEN_PROJECT` and drops `QWEN_PROJECT_ID`
  (a pinned id would otherwise still win). 400 `fields.name` for an empty name, over 150 characters, spaces at
  either end, or one with `=` `;` `,` `@` `/` `\` `?` `#` `%`, `..` or a control character (`projects.check_project_name`,
  the same check `config set` applies to `QWEN_PROJECT`, `QWEN_PROJECTS_ALLOWED` and the `QWEN_PROJECT_MAP` names;
  `/v1/models` and the dashboard never list a name it refuses); `fields.directory` for a folder with `=` or `;`.
  The page puts names into paths with `encodeURIComponent`.
- `DELETE /ui/api/projects/{name}` → the updated object; removes the name from the allowed list, the map and
  the default (case-insensitively). 404 when no setting names it. Nothing is created or deleted at Qwen.
- Values are written with `settings_store.set_values` (the checks of `config set`, one write) and applied to
  the running server unless a flag, the environment or a `.env` file sets that key; then `restart` is true
  (until a later save applies it) and `note` names the winning source.
