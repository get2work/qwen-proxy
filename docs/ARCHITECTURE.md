# Architecture

qwen-proxy is one Python package, `qwen_proxy` (src layout), with one command:
`qwen-proxy` (`cli:main`). The behaviour it implements is specified in [SPEC.md](SPEC.md)
(§N below); user-facing behaviour is in the [README](../README.md).

## Layers

```
OpenAI client ──HTTP──> server/app.py ─┬─> apikey.KEYS        (which login, refresh after 401)
                                       ├─> projects.PROJECTS  (project id, before any output)
                                       └─> chat_cache.CACHE   (continue a Qwen chat, t2t/search only)
                                               │
                                               v
                                   client.QwenClient  (ChatBackend)
                                   payload · sse · tools · upload · tts
                                               │
                                               v
                          Transport: browser.BrowserTransport  (default, Chrome over CDP)
                                  or http_transport.HttpTransport (QWEN_BROWSER=0, forged WAF via waf/*)
                                               │
                                               v
                                         chat.qwen.ai

MCP client ──Streamable HTTP──> /mcp ──> mcp/server.py ──HTTP──> the same proxy's /v1 routes
                                            └─ qwen_agent: mcp/agent.py + mcp/manager.py
                                                               └─> configured MCP servers
```

The two interfaces between layers are in `contracts.py`: **`Transport`** (how bytes reach
Qwen) and **`ChatBackend`** (one chat turn as a stream of events). Errors are classes in
`errors.py`, mapped to HTTP statuses by `errors.classify()`; `ErrorEvent` carries an error
only after output has started. Settings are read at use time with `settings.get_settings()`.

## Modules

| Module | Role |
|---|---|
| `contracts.py` | `Transport`, `ChatBackend`, `ChatRequest`, stream events (`ContentEvent` … `DoneEvent`, `ErrorEvent`), `ToolCall` (ids are `call_<24 hex>`, from `new_call_id`), constants. |
| `errors.py` | `QwenError` hierarchy and `classify()` (status, OpenAI error type and code). |
| `settings.py` | Setting registry, `Settings`, precedence flags > env > `.env` > `~/.qwen-proxy/config.env` > defaults (§7). |
| `settings_store.py` | `config set/unset/list`: quoting, masking, atomic writes. |
| `cli.py` | `qwen-proxy [serve] / config / mcp / warmup / accounts / chats / doctor / usage / update / live-check` (§8). Bare flags mean `serve`. It runs one uvicorn app on loopback by default. The optional [WireGuard listener](../README.md#wireguard) adds a private IP on the same actual port, not another process. |
| `wireguard.py` | `interface` validates the private IPv4 address and prefix. `trusted` checks the actual socket addresses, source subnet, exact `Host` and same origin, rejecting forwarded requests. Both `RequestGuard` and `/mcp` use it. |
| `tunnel.py` | `TUNNEL`: the listener on the WireGuard address, opened when this computer has the address and looked after while the server runs; what the dashboard says about it. |
| `migrate.py` | `config import-portal`: one-time copy from `~/.qwen-portal` (§16). |
| `warmup.py` | Opens the DevTools Chrome, or an added account's, at chat.qwen.ai to log in or finish a captcha. `wait_for_login`: until Qwen names the login there, for the command and the server. |
| `signin.py` | The sign-ins the server waits for (`SIGNINS`): one task per account, which opens its Chrome (`BrowserTransport.open_window`) or runs its Qwen Code device login, waits, compares the login (`accounts.check_login`) and keeps how it ended for the page. While one is open, `WebAccount.check_usable` refuses that account's requests. |
| `accounts.py` | `~/.qwen-proxy/accounts.json`, the added accounts ([ACCOUNTS.md](ACCOUNTS.md)): strict validation, atomic writes, and which Qwen login each one is (`check_login`, a fingerprint per account). Also the groups (`Group`): which accounts a project may use, each account and project in one at most. |
| `rotation.py` | Pure logic for moving a turn between the accounts of a group: rules (`QWEN_PROXY_ROTATE*`), `moving_groups` (where something can move at all), `event_of` an error, `why_not` a member can take a turn, order, one `Turn` (never outside the group, never the same model twice on an account, never after output began; a backup model once, on the conversation's own account) and its `verdict` (the account that is back first; a 429 when any is at a limit), `Homes`. `returning`: whether a conversation may go back to the group's first account now; `Turn.by_use`: least used first; `Turn.why_left`: what a move is recorded as (None: none). |
| `server/moving.py` | Drives a `Turn` for the web chat (`QWEN_PROXY_ROTATE`, on by default; `web_rules` is None without a second enabled account): `Moving` around `app._turn_events`, `HOMES` (which account a conversation is on), the project on the own and on the other account (`held`, `place`: files compared by name and size, an instruction that differs goes along as `ChatRequest.preface`), `/health.rotation`. An account counts as asked only once a turn was posted there (`SendBudget.posted`); what is sent must fit `model_info.prompt_cap`, measured by `client.new_chat_chars`. The app prepares the turn anew for each account; `ChatRequest.hold` keeps a backup model back while another account can take the model. `_address` measures a turn that goes to another account, and one that comes from Qwen Code (`from_code`) and has no chat here; `ChatRequest.carry` brings a summary where it is too long. `reach` (the own project first, then `usable`: start or find the Chrome) runs before a scout is sent; `_may_leave` decides about captchas and blocks with `QwenError.taken`; `begin` leaves everything slow to `events`, where a client that leaves is noticed. `ChatRequest.may_send` (`in_group`) is awaited right before each send, also of a summary in the old chat, and `still_on` before the own account is asked about its project: an account that was switched off gets nothing more. |
| `server/shared.py` | What the turns of all requests share when they move: `STARTS` (one start per account), `SCOUTS` (one turn finds out for the others), the turns that wait for the person, and what `/health.rotation` says of now. |
| `waits.py` | One clock per client request for everything it waits for other than Qwen's answer: `begin` (in `chat_completions`), `go_on` (the web turn begins; until then only `waiting` counts), `left`, `answering`, `waiting`, `person`, `person_left` (keeps `MOVE` for the next account). |
| `breaker.py` | `BREAKER`: a captcha or block on two accounts within 10 minutes stops such moves for 10 minutes. `captcha.py` notes them. |
| `account_changes.py` | Edits of accounts.json that the CLI and the dashboard share: `change()` holds the lock around load, edit and save; `add_browser`, `add_code`, `removed`, `taking_over` (the group of an account that takes over), and which files may be deleted or overwritten (`keep_reason`, `foreign_file`); `notes()` are the sentences about chats that stay behind. |
| `chat_estimate.py` | Pure: which part of a web chat model's limit is used, from the send log's rows. `None` until three periods agree. |
| `server/accounts_api.py` | The dashboard's account routes and `/ui/api/usage/estimate`. |
| `server/setup_api.py` | The dashboard's routes for the phone alerts and the local model, and the rule for the settings only a trusted caller changes: `allow` (who, whether the value works here, what is asked first). |
| `server/removing.py` | Takes an account out of a running server: nothing new begins there, its sign-in and Chrome are ended, then accounts.json and what was asked for go. |
| `server/code_moving.py` | Drives a `Turn` over the Qwen Code accounts of a group (`CodeMoving.take`), around `CodeRoute.attempt`, which says why it did not serve (`Unserved`). Reads the project's instruction once, decides whether the group's web route is down (`fallback`), and merges the limits of both lists into one answer (`then`). `OneCode`: a group with one usable Qwen Code account and two or more browser accounts, or none (its limit is then the answer, with rotation off too). |
| `handoff.py` | A conversation that a limit sends where it does not fit (`QWEN_PROXY_HANDOFF`): who summarizes it, and what opens the new chat (`hand_off`). |
| `account_runtime.py` | One object per account with all its state: `WebAccount` (client, usage, captcha, relogin, pacing, chat reuse, projects, model list) and `CodeRuntime` (`CodeAuth`, `CodeRoute`, `LoginFlow`). `DEFAULT_WEB` / `DEFAULT_CODE` read the module-level singletons at use. `RUNTIMES.choose` picks the accounts of a request, `RUNTIMES.of_group` those of a group (`app._choose`, `_grouped`); a `CDPPage` carries its owner in `page.account`. |
| `server/app.py` | FastAPI app: `/v1/chat/completions`, `/v1/completions`, `/v1/models`, `/v1/embeddings`, images, video, `/v1/audio/speech`, `/v1/audio/voices`, `/health` (§3) and the `/mcp` endpoint with the `mcp` extra (§10). `create_app(backend_factory=)` for tests. |
| `server/errors.py` | OpenAI-shaped error bodies and the SSE error frame. |
| `server/dashboard.py` | The dashboard: `ui/` page files (extension allowlist, CSP and no-store headers via `UiHeaders`) and `/ui/api`. Writes need `X-QP-Token` (from `/ui/api/session`) and a same-origin check (`Sec-Fetch-Site` on the primary listener, exact `Origin` on WireGuard). They reuse the CLI's functions (`settings_store`, `chats.delete_chats`, `mcp.config`). `QWEN_PROXY_UI=0` makes every `/ui` path 404. API: [DASHBOARD.md](DASHBOARD.md). |
| `server/chat_accounts.py` | Whose chats the dashboard lists, why an account's cannot be deleted now, and the deletion with that account's login only. |
| `server/attention.py` | Which account a captcha button of the dashboard is for. |
| `server/eventlog.py` | In-memory log ring (2000 lines, `mask`ed) and request summaries (200, `RequestRecorder` middleware on `/v1/*`); lanes add to the current summary with `note()` (a context variable). |
| `server/guard.py` | `RequestGuard` middleware: checks `Host` and `Origin` (loopback by default). The optional private listener restricts peers to the configured CIDR. `/ui` and `/mcp` get no CORS. |
| `models.py` | Model-id grammar `base[-suffix…][@project]` (`parse_model_id`), fallback catalog, `/v1/models` variants. |
| `apikey.py` | API-key forms, `account_id` (sha256 of the key), `KEYS` token store with refresh (in the background ahead of expiry), `pick_key`. |
| `projects.py` | `project_from_request` (header > `@suffix` > prompt directory > default) and `PROJECTS` registry (find/create, 60 s re-check in the background, prompt-name fallback to the default) (§6). |
| `chat_cache.py` | `CACHE`: hash chain over messages; a request that extends a known conversation is posted as a follow-up into the same Qwen chat (§4). |
| `attachments.py` | File parts of chat messages (`file` / `input_file`, base64 `data:` URL): decoding, the limits and the accepted types (`check_messages`, called by `server/app.py` before routing), Qwen Code's inline text (`inline_text_files`), and `without_data` for chat reuse's size count (§3.5). |
| `client.py` | `QwenClient`: create chat, stream, decode, the attempt loop (below), tool-call split, large tool results uploaded as files, `image_url` and file parts uploaded and attached (`_attach_parts`); `make_transport(settings)`, process-wide `get_backend`/`close_backend`. Records each chat it creates in `chat_log.CHATS` and renames it in a background task after the first reply. `REFUSALS` holds the refusal counters and the branch switch. |
| `fallback.py` | Pure: backup-model rules (`QWEN_PROXY_FALLBACK_MODELS`), `plan()` (the attempts of one request), `reason_for()` (which errors fall back), `is_rejection()` / `is_client_rejection()`, `SendBudget` (`MAX_SENDS` = 8), `FALLBACKS` counters. |
| `refusals.py` | Pure: refusal detection on the opening of an answer (`decide_early`) and on a whole reply, `QWEN_PROXY_REFUSAL_PATTERNS`. |
| `model_info.py` | Context windows and output limits: the live `/api/v2/models/` entry (`LIVE`), a built-in table, overrides; model cards for `/v1/models`; `reuse_limit` for chat reuse. |
| `concurrency.py` | `TURNS`: the one gate before Qwen. FIFO limit of chat turns at once (`QWEN_PROXY_MAX_CONCURRENT`), and `pace()` before every send, re-sends included (`QWEN_PROXY_MIN_INTERVAL` between starts, `QWEN_PROXY_MAX_PER_MINUTE` in a sliding 60 s window). Each added account has its own `TurnLimiter`; `ACROSS` keeps `QWEN_PROXY_ACCOUNT_GAP` between two accounts' sends. |
| `timing.py` | `Timing`: where one chat request's time went (queue, failed attempts, uploads, setup, first byte, silent waiting, thinking, answer, captcha), filled in by `QwenClient` at the decoder and by `captcha.wait_for_human`; `server/eventlog.py` keeps it on the request summary, logs it and gives `/health.timing`. |
| `account.py` | `ACCOUNT`: the account's memory and custom-instruction switches, read (GET only) at start and hourly for `/health.account` and a warning. |
| `usage.py` | `USAGE`: Qwen's plan, weekly Agent limit, credits and reset cards from `sg-entitlement.qwen.com` / `sg-member.qwen.com` (envelope `{success, httpCode, data, errMsg}`), each part read on its own, cached 3 min; `use_reset_card` (409 read as the FE does); the chat limit (`QuotaExhausted`) as the client last met it. Every request goes through the transport's `fetch_entitlement`, which sends only `contracts.ENTITLEMENT_CALLS` (`contracts.entitlement_url`). |
| `live_check.py` | [Live checks](LIVE_TEST.md) over HTTP. `server/live_api.py` runs `from_page` in a worker; `cli.py` calls `main` for `qwen-proxy live-check`. Both share a lock and undo record. `Kit.text()` builds the shareable report from fixed sentences and values checked by `harmless`. The dashboard shows private directions separately. Only the CLI also writes a private transcript. |
| `updates.py` | `UPDATES`: the installed commit (pip's `direct_url.json` `vcs_info.commit_id`, else the checkout's `HEAD`, read from `.git` files) against GitHub's `main` (`/commits/main`, then `/compare/{installed}...{latest_sha}` using the full SHA from that response), at start and every 12 h; reports only. `qwen-proxy update` prints the pip command with the path of its own Python (`python_here`); `/health` and the dashboard say `python`, without a path. |
| `clocks.py` | `age_clock`, for ages and cooldowns that must go on while the computer sleeps (`usage`, `account`, `updates`, `relogin`). Waits keep `time.monotonic`. |
| `ending.py` | The end of the server's process although something hangs: what the shutdown writes runs on daemon threads (`within`), and `serve` arms a last resort for stuck threads of others (`process_ends`) |
| `chat_log.py` | `CHATS`: `~/.qwen-proxy/chats.json`, the chats qwen-proxy created (one daemon for reads and debounced writes, CLI and server merge under `chats.json.lock`, corrupt file moved aside, 5000 max; each record keeps `title_source` for `chats retitle` and `owner`, a login fingerprint for `chats.delete_recorded`); `title_source` / `chat_title` / `build_title` for `QWEN_PROXY_CHAT_TITLE`. |
| `send_log.py` | `SENDS`: `~/.qwen-proxy/sends.db` (SQLite), one row per send, limit episode and upload, per account, never text. One writer thread behind a queue puts all that waits into one transaction (several processes, a kill); a full or read-only disk costs rows and one WARNING. A `Send` begins right before the request goes out (`QwenClient._turn`, `CodeBackend._post`, `tts.speech`) and ends in `QwenClient._recorded` / `CodeStream.finish`; the browser's second post of a turn is a row too (`browser._posting_again`, through `Timing.sending`). `totals`, `periods` and `report` read it (`qwen-proxy usage history`, `/ui/api/usage/history`). |
| `context_blocks.py` | What a harness wrote into a user message (`[...]` headers and their blocks, context XML, metadata lines; data-driven pattern tuples + `QWEN_PROXY_TITLE_SKIP`) told apart from what the person typed (`split_text`), and the sentence a title is made of (`request_sentence`). Shared by titles and the `user` prompt style. |
| `user_style.py` | `QWEN_PROXY_PROMPT_STYLE=user`: `render_user` writes a turn as framing + background + transcript + request; `payload.build_prompt` picks it per request (`payload.prompt_style`). |
| `chats.py` | Qwen chat endpoints: rename (`rename_chats` for `chats retitle`, paced), delete one, `batch_delete` in chunks of 200; on Not_Found it skips the leading gone chats (GET) and sends the batch once more, then falls back to single deletes `PAUSE` (1 s) apart (`chats prune`). `DELETE /api/v2/chats/` deletes every chat; `contracts.refuse_delete_all` stops it in both transports. |
| `payload.py` | Qwen request bodies; `build_prompt` (tools injected, history merged into one user text). |
| `sse.py` | SSE framing, Qwen v2 chunk decoding (A/B answers, cumulative thinking summary; per chunk whether it gave the reply anything, and counts of the empty and the alternative-response chunks), in-band errors, redacted dumps. |
| `stall.py` | The stall guard (`QWEN_PROXY_STALL_TIMEOUT`): `guarded` wraps a completion stream in `QwenClient._turn` and raises `UpstreamStalled` when, after Qwen's first byte, the reply has sent nothing usable for the limit (`StallWatch`, seconds on `timing.clock`); its WARNING at 30 s (only with a limit over 30 s) and the per-request counts in `Timing`. |
| `tools.py` | OpenAI tools ↔ Qwen text: tool prompt, history rendering, parsing calls from the reply (§5). |
| `upload.py`, `tts.py` | STS + OSS PUT upload, and `parse_file` (Qwen's document parse, waited for); text to speech. Both go through the active Transport. |
| `browser.py`, `cdp.py`, `captcha.py`, `notify.py` | Browser transport: in-page `fetch()` over the DevTools protocol, token refresh, captcha wait for a human, beep/focus (§2.2, §2.7, §2.8). `fetch_entitlement` and `locale` (outside the `Transport` protocol) serve `usage.py`; they read the page's locale and device id with their own evaluates, so the page helper's version stays the same and another qwen-proxy sharing the tab keeps its helper. `captcha.py`: with moves at captchas on, `CaptchaState.keep` keeps a captcha pending until it is solved, and `attend` counts the requests that wait for the person: one that begins to wait after the captcha's time has the keeper raise the window and sound again, and sends one more alert; `LEAVES` is asked at the hand-over whether the turn goes to another account (not set: it cannot move, all is as without rotation), and `AGAIN` is awaited before a request goes out again after a captcha. |
| `chrome_process.py` | Which process an account's Chrome is (the one the proxy started, else the listener on its DevTools port), and bringing exactly that one to the front on macOS (§2.8). |
| `front_window.py` | `FRONT`: whose Chrome is in front when several accounts need the person at once; `notify.focus_chrome` asks it. No request waits there. |
| `http_transport.py` | Browser-less transport (aiohttp); every request carries WAF headers from `waf/`. |
| `waf/fingerprint.py`, `ssxmod.py`, `bxua.py`, `midtoken.py` | Fingerprint row, `ssxmod_itna*` cookies, `bx-ua`, `bx-umidtoken` (§2.3). Import from the submodules; the package re-exports nothing. |
| `mcp/config.py` | `mcp.json` (Claude Code format), validation, masking for listings, `mcp import claude`, recursion guard, `probe_tools`. |
| `mcp/manager.py` | `McpManager`: outbound connections over stdio, Streamable HTTP or SSE, one owner task per MCP server, tool naming `server__tool`, calls with timeouts. |
| `mcp/agent.py` | `Agent`: the tool loop over `/v1/chat/completions` (§9). |
| `mcp/http.py` | `McpEndpoint`: stateless Streamable HTTP at `POST /mcp` for loopback clients and, if enabled, permitted WireGuard peers. The app lifespan starts and stops the SDK session manager (§10). |
| `mcp/server.py` | `build_server` exposes `QwenTools` (`ask_qwen`, `list_qwen_models`, `qwen_agent`) to the MCP client (§10). |

## One chat request

1. `server/app.py` parses the body and the model id (`models.parse_model_id`); the suffix's
   project goes to `projects.project_from_request` as `None` (no `@`) or the text after `@`.
   A bare `@` is a 400 `project_error`.
2. `apikey.pick_key` chooses the login: body `token`, a Qwen-looking `Authorization` /
   `x-api-key`, then `QWEN_API_KEY`; none means the browser's own login.
3. The project is resolved before any output, so refusals are real 400s.
4. The turn runs through `chat_cache.CACHE` (t2t/search without files or explicit
   `conversation_id`) or directly on the backend. An `AuthError` before output refreshes the
   key once and retries.
5. `QwenClient` builds the prompt (`tools`), streams through the Transport, decodes chunks
   (`sse`), holds content when tools are offered and splits tool calls at the end.
   Only if parsing fails on a complete reply of bare, invalid tool-call JSON can the optional
   local model suggest punctuation changes. It receives the structure with values masked,
   never images. A suggestion cannot supply names or values. A rejected suggestion or a
   timeout leaves the text alone. This is not a chat route or a backup model.
   [Answer review](../README.md#optional-answer-review) is a separate opt-in. It sends a bounded,
   potentially sensitive assistant excerpt, not history, to classify suspect unparsed replies
   with tools (`suspicious`) or also buffer and check ordinary web answers (`all`). Only a
   high-confidence leak or simulated result backed by the proxy's own checks can trigger a fixed
   warning in place of the answer. Review never turns generated text into calls or answer edits.
6. Streaming responses wait up to 0.5 s for the first event (so early errors are HTTP errors),
   then send a role chunk, one chunk per event, keep-alives during silence, and an error frame
   if the stream fails later.

When the cache continues a chat it posts only the new messages; tool results get the name of
the call they answer from the matched assistant message, because that message is not resent.

## The attempt loop

`QwenClient.create_chat` is the only place a turn is sent again on its account; the server only re-runs it
once after a 401, and the cache never retries. With `QWEN_PROXY_ROTATE` on, `server/moving.py`
(`Moving.events`) sends it on the next account of its group, out of the same `SendBudget`. Until content, tool calls or media reach the
caller, each failed or refused attempt goes on as `fallback.plan` allows:

- **429**: the same chat and model up to 3 times, 2 s apart, then the next backup model.
- **Chat limit** (`QuotaExhausted`, Qwen's `quota_exhausted`): never sent again and no backup model
  (`fallback.reason_for` returns None): the limit is the account's. Recorded in `usage.USAGE`; the
  server answers 429 with `Retry-After` (`server/errors.retry_after`).
- **Model limit** (`ModelQuotaExhausted`, `model_quota_exhausted`): one model's limit, from
  `sse.quota_error` when Qwen's text is the per-model sentence (`sse.MODEL_LIMIT`), or from
  `_turn`'s backstop on a whole answer that is that sentence. Recorded per model in `usage.USAGE`
  (`note_model_limit`); while it holds, `create_chat` raises it for that model without sending
  (`USAGE.model_limit`, but for one probe turn every `MODEL_PROBE_SECONDS`), so the next backup model
  takes the turn (`reason_for` gives `rate_limit`) where the limited one would have gone (`undo`
  `again`: the same target, never an edit of a message that was not sent), and a backup remembered as
  limited is skipped the same way, without a send. Not noted again. The rollover's summary turn
  (`ChatCache._roll_over` `ask`) keeps backups on for this reason (it stays in the old chat: no
  history). After streamed answer text, `_turn` notes it and yields it as an `ErrorEvent`.
- **Upload limit** (`UploadQuotaExhausted`, `upload_quota_exhausted`): the account's daily limit, from
  `upload._limit_error`. Recorded in `UsageState.upload`; while it holds `QwenClient.upload` raises it without
  asking. `_attach_parts` then keeps large tool results and text files in the prompt, names other files of earlier
  messages, and raises it for one of the newest user message, before the attempt loop: no resend, no backup
  model. `_fitted` shortens tool results and older text files per attempt to the model's size. Another
  `RateLimited` refusal of an upload is a plain, short one and is not recorded.
- **Other errors** (`fallback.reason_for`): the next backup model (`QWEN_PROXY_FALLBACK_ON`) for every
  error another model could answer: `ModelUnavailable`, `UpstreamRejected` (a content verdict too,
  unless about the input), a 5xx, `EmptyReply`, `UpstreamStalled` before output. Never `AuthError`,
  `CaptchaRequired`/`WafBlocked`, `InvalidRequest`, `ProjectError`, `QuotaExhausted`, a plain
  `UpstreamTimeout`/`TransportError`, an input verdict, a client that left.
- **The final error**: only when the plan (or the send budget) ran out. When the requested model was
  limited (`requested_limit`), it is that model's `ModelQuotaExhausted` (`_limited_too`), naming the
  backups that were limited or failed; a non-forwardable error (a 401 the server refreshes) stands.
- **Backup note** (`QWEN_PROXY_FALLBACK_NOTE`, default off): one `ReasoningEvent` (`_backup_note`)
  right before the answering attempt's first content, tool-call, media or done event. Never content,
  so a tool-call reply and the text the tool parser reads are unchanged; never before that, so a
  failure still raises before the response began.
- **Refusals**: `_turn` holds the opening of the answer (or, with tools, the whole reply and
  its reasoning) and raises `_Refused`; the turn goes to the next backup, or to the same model
  `QWEN_PROXY_REFUSAL_RETRIES` times.
- **Where the re-send goes** (`_undo`): no chat yet: again; a chat exists: an edit-style branch
  (`user_action: "edit"`, same parent) while `QWEN_PROXY_REFUSAL_UNDO` and
  `REFUSALS.undo_in_chat` allow; otherwise a new chat with the whole history (`_whole`, from a
  follow-up's `history`). `RefusalStats` switches branching off for 10 minutes after 3
  bad-request rejections of a branch in a row (`fallback.is_client_rejection`); an accepted branch
  switches it back on.
- **Rejections** (`fallback.is_rejection`): a turn rejected in a chat that existed before the
  request, and a rejected branch, each move the turn once to a new chat with the whole history.
  `ChatRequest.on_leave(chat_id, why)` tells the cache, which forgets the rejected chat at once
  (`last_reason` `follow-up rejected`; `follow-up stalled` when `why` is `stalled`).
- **Stalls** (`UpstreamStalled`, t2t only): one before output moves the turn to the next backup model
  in a new chat (`on_leave(chat_id, "stalled")`), while the plan has one and the turn can move. With no
  backup left, the first one moves the turn to a new chat with the same model and the whole history the
  same way, whether the chat is old or new (Qwen may still be writing the
  stalled reply in it: `_turn` asks it to stop, `client.STOP_PATH`, in the background and outside the request's context; the page's
  own request is quoted in `_scratch/stall_guard/stop_request_evidence.md`). A second
  one, or a turn that cannot move, is raised; `server/app.py` (`after_stall`, and `code_frames` for a
  stream that began) then offers the turn to `CODE.serve(..., stalled=True)`, which treats it like a
  captcha (`decide(stalled=True)`), else the 504 stands. A stall after output is an `ErrorEvent`.
- **Bounds**: at most `fallback.MAX_SENDS` (8) sends per request, counted in
  `ChatRequest.sends` (a `SendBudget` the server creates, so the 401 re-run shares it). The last
  allowed send returns even a refusal. Image, video and TTS turns never change model or chat, and
  a video is never sent twice.
- The turn holds a `concurrency.TURNS` slot from its first send to its end (a video gives it
  back before polling); the cache closes the backend's generator when its consumer stops, so
  the slot frees at once. Every send in the loop first waits `TURNS.pace()`, so re-sends are paced
  like first sends.

The response's `model` stays the requested one; `X-Qwen-Model` and `qwen_model` name the model
that answered (`ChatRequest.on_model`). The cache keys a reply under the requested model, so
the next turn continues the same chat starting from the requested model again.

## At start

`server/app.py` `_background`: start or attach to the browser; when it is logged in, read the
live model list (`model_info.LIVE`, so chat-reuse caps use Qwen's numbers), the account
settings (`account.ACCOUNT`) and Qwen's usage (`usage.USAGE`), then read the account again every hour.
All are GETs (and the member plan's read-only POST query); a failure is only logged. `_watch_updates`
runs `updates.UPDATES.watch()` (GitHub, unless `QWEN_PROXY_UPDATE_CHECK=off`). Neither runs when
`create_app` gets a `backend_factory` (tests).

[Local assistance](../README.md#local-assistance) is off by default. `external` uses an existing
loopback server such as llama.cpp on Windows or MLX-VLM. An explicit `QWEN_PROXY_MLX_URL` selects
the standard OpenAI Chat Completions request body. No endpoint credentials are sent. Without a URL,
the proxy uses `127.0.0.1` and `QWEN_PROXY_MLX_PORT`. `QWEN_PROXY_MLX_MODEL_ID` overrides the MLX
preset's model ID for external requests. Only an explicit local choice of `managed` on Apple Silicon
allows startup to install MLX-VLM in a private virtual environment and download and load the
selected weights. Weekly upgrades of that environment are a separate opt-in, checked at startup.

## Tests

`tests/`, run with `.venv\Scripts\python -m pytest -q`. Unit tests per module
(`test_<lane>_<module>.py`) use fakes from `tests/fakes.py` (`FakeTransport`, `FakeBackend`).
`test_integration_chat.py` and `test_integration_entrypoints.py` run the real modules together
with fakes only at the edge: a scripted Transport, a local aiohttp "Qwen" for `HttpTransport`,
a stubbed `uvicorn.run`, and a fake MCP SDK connection. Nothing talks to the live Qwen; the
live check (browser and `QWEN_BROWSER=0` modes) is manual (§15).
