> This is the behaviour spec the qwen-proxy implementation was built from (2026-12-17); where it and the code differ, the code and the README are current.

# qwen-proxy: specification for a from-scratch, headless rewrite of qwen-portal

Source of truth: the qwen-portal working tree, 2026-12-17. That is HEAD f76d199 plus the uncommitted MCP batch (mcp_config.py, cli.py `mcp` command). Every fact below was read from the code. Wherever qwen-portal hard-codes a value, the value is quoted. File references (`qwen_portal/x.py:Symbol`) point at the qwen-portal code that implemented the behaviour.

**Scope.** qwen-proxy keeps the OpenAI-compatible server, the Python SDK (optional, see §11), the integrated Streamable HTTP endpoint `/mcp`, the MCP client/agent loop, the `config` and `mcp` CLI commands, and the warmup command.
**Out of scope:** the Textual TUI, the line REPL test terminal (`cli.py:Repl`, `run_repl`), the agent launcher menu (`--gemini/--cursor/--menu`), and the OAuth device login (`auth.py`; see §11).

## 0. Naming (qwen-portal → qwen-proxy)

| qwen-portal | qwen-proxy |
|---|---|
| package `qwen_portal` | `qwen_proxy` |
| `qwen-portal`, `qwen-portal-mcp`, `qwen-portal-warmup` | `qwen-proxy`, Streamable HTTP at `/mcp` (§10), `qwen-proxy warmup` |
| `~/.qwen-portal/config.env`, `~/.qwen-portal/mcp.json`, `mcp-servers.log` next to it | `~/.qwen-proxy/config.env`, `~/.qwen-proxy/mcp.json`, `~/.qwen-proxy/mcp-servers.log` |
| `QWEN_PORTAL_CONFIG` | `QWEN_PROXY_CONFIG` |
| `QWEN_PORTAL_DUMP_SSE` | `QWEN_PROXY_DUMP_SSE` |
| `QWEN_PORTAL_CAPTCHA_SOUND` / `_FOCUS` | `QWEN_PROXY_CAPTCHA_SOUND` / `_FOCUS` |
| `QWEN_PORTAL_MCP_CONFIG` | `QWEN_PROXY_MCP_CONFIG` |
| `QWEN_PORTAL_URL` | `QWEN_PROXY_URL` (unused legacy setting) |
| `QWEN_PORTAL_MCP_MODEL` / `_TIMEOUT` / `_LOG_LEVEL` | `QWEN_PROXY_MCP_MODEL` / `_TIMEOUT` / `_LOG_LEVEL` (only `_LOG_LEVEL` is unused) |
| unchanged, Qwen-facing: `QWEN_API_KEY`, `QWEN_TOKEN`, `QWEN_HOST`, `QWEN_PORT`, `QWEN_DEBUG`, `QWEN_PUBLIC_URL`, `QWEN_BROWSER`, `QWEN_BROWSER_HEADLESS`, `QWEN_BROWSER_PROFILE`, `QWEN_CHROME`, `QWEN_PROJECT*`, `QWEN_REUSE_*` | same |
| refresh nonce query param `qwen_portal_refresh` | `qwen_proxy_refresh` (Qwen ignores it; any name works) |
| in-page globals `window.__qwenFetch`, `__qwenBufs`… | any private names |
| FastAPI title "Qwen-Portal API", models `owned_by: "qwen-portal"` | "qwen-proxy" |
| `/health` | adds `"service": "qwen-proxy"` |
| recursion guard matches `qwen-portal-mcp` and `qwen_portal.mcp_server` | rejects legacy qwen-portal and qwen-proxy MCP commands in outbound server entries (§9) |
| example API key in docs `qwen-portal` | `qwen-proxy` (any non-JWT string; see §3.1) |

## 1. Architecture (behaviour, not code)

```
OpenAI client ──HTTP──> qwen-proxy server (FastAPI) ──> QwenClient ──> Transport
                                                                     ├─ BrowserTransport (default): CDP → a real chat.qwen.ai tab; requests run as in-page fetch()
                                                                     └─ HttpTransport (QWEN_BROWSER=0): aiohttp + locally forged WAF headers/cookies
MCP client ──Streamable HTTP──> qwen-proxy server /mcp
qwen_agent ──HTTP──> qwen-proxy server /v1/chat/completions
           └─stdio, Streamable HTTP or legacy HTTP+SSE──> third-party MCP servers
```

Why the browser transport is the default: since the 2026 WAF rollout, `/api/v2/*` requires baxia signing (a `bx-ua` signed with the page's `performance.now()`) plus the full cookie state (`acw_tc`, `cna`, `tfstk`, `isg`, `ssxmod_itna`…). A browserless client gets the Aliyun WAF JS challenge (`aliyun_waf_aa`) or `RGV587_ERROR::SM`. Inside the page, Qwen's own baxiaCommon.js signs each request.

## 2. Qwen protocol facts (must be preserved)

Status legend: **[T]** = pinned by an existing qwen-portal test (name given); **[L]** = verified live, per the memory notes/comments; **[–]** = no test, not re-verified.

### 2.1 Hosts and endpoints
| Purpose | Request | Notes |
|---|---|---|
| Create chat | `POST https://chat.qwen.ai/api/v2/chats/new` body `{"chatId":"","models":[model],"project_id":pid or "","timestamp":ms,"chat_type":ct,"chat_mode":"guest"|"normal"}` → `{success, data:{id}}` | [T] test_server_endpoints / test_browser_transport. With a deleted project_id it still succeeds [L]. |
| Completion (SSE) | `POST /api/v2/chat/completions?chat_id={id}` body §2.4 | `stream:false` is rejected upstream with Bad_Request [L, comment], so the request always asks for SSE. |
| Models | `GET /api/v2/models/` → `data.data[]` or `data[]` items with `id` | Guests get a reduced catalog [L]. |
| Login check | `GET https://auth.qwen.ai/api/v2/auths/` with `Authorization: Bearer`, `source`, `Version`, `Timezone`, `X-Request-Id`, `x-request-origin: https://chat.qwen.ai` (as FE 0.3.74 asks; `contracts.AUTHS_URL`, `read_login`) | `id` and `email`, in `data` or at the top level = signed in [L, 2026-12-24]. A refused token is an **HTTP 200** with `success:false, data.code "Unauthorized"` [L]. Anything else says nothing about the login. For good logins `chat.qwen.ai/api/v1/auths/` answers 401 and `chat.qwen.ai/api/v2/auths/` 200 without `id` and `email` [L, 2026-12-24]: neither is used. [T] test_relogin, test_c_client |
| Token refresh | `GET https://auth.qwen.ai/api/v2/auths/refresh` reads ONLY the httpOnly `refresh_token` cookie on `.qwen.ai`; a Bearer refresh token is refused | → `{success, data:{access_token, refresh_token, …profile}}`. Access token lives ~15 min, refresh token ~30 days and is NOT rotated [L]. Outside a browser it answers with the WAF challenge [L]. An extra query param is accepted [L]. |
| Projects | `GET /api/v2/projects/`, `POST /api/v2/projects/` `{name, icon:"icon=icon-line-folder-01&style=text-primary", custom_instruction:"", memory_span:"project_only", files:[]}` → `data:{id}`; `GET /api/v2/projects/{id}` (deleted → `success:false, data.code "Not_Found"`); `GET /api/v2/projects/{id}/files` → `data.files[]` (each with `name` and `size`); `PUT /api/v2/projects/{id}` `{custom_instruction}` → `data.status` (as built, only for a project without an instruction on an account a turn moves to; read from FE 0.3.65, not tried live); `GET /api/v2/configs/` → `data.features.limits.project.project_max_count` (10) | [L] memory note "qwen projects api"; [T] test_projects. Expired login comes back as HTTP 200 `success:false, data.code "unauthorized"` [L]. NEVER call `DELETE /api/v2/chats/` (deletes all chats). |
| File upload (STS) | `POST /api/v2/files/getstsToken` `{filename, filesize, filetype}` → `data:{file_url, file_id, bucketname, file_path, access_key_id, access_key_secret, security_token}`; then `PUT file_url-without-query` to Aliyun OSS, signed OSS4-HMAC-SHA256, region `ap-southeast-1`, `x-oss-content-sha256: UNSIGNED-PAYLOAD`, signed headers `content-type;x-oss-content-sha256;x-oss-date;x-oss-security-token;x-oss-user-agent` | [T] test_tool_handling (large result upload, stubbed). The OSS signature is not verified by any test [–]. |
| Document parse (as built 2026-12-18, `upload.parse_file`) | `POST /api/v2/files/parse` `{file_id}`, then `POST /api/v2/files/parse/status` `{file_id_list:[id]}` → `data:[{file_id, status: running\|success\|failed}]`, polled every 2 s (`PARSE_POLL_SECONDS`) up to 120 s (`PARSE_TIMEOUT`) | [L] for project files only (memory note "qwen project files"); for a chat attachment it is assumed the same (qwen2api's `parseDocumentIfNeeded` also parses chat documents) [–]. |
| Uploaded-file object (goes into `messages[0].files`) | `{type: image|video|audio|file, file:{created_at, data:{}, filename, hash:null, id, meta:{name,size,content_type}, update_at}, id, url, name, collection_name:"", progress:0, status:"uploaded", greenNet:"success", size, error:"", itemId:uuid, file_type, showType, file_class: vision|video|audio|document, uploadTaskId:uuid}` | [–] |
| TTS config | `GET /api/v2/tts/config?omni_speakers=v1&audio_tts_speakers=v1&omni_language=v1&audio_tts_language=v1` → `data` | [T] test_fetch_tts_config_url |
| TTS | `POST /api/v2/tts/completions?chat_id={chat}` body `{"chat_id", "timestamp":ms, "messages":[{"id": <response_id of an assistant reply>, "role":"assistant","sub_chat_type":"tts"}]}` → SSE; each chunk `choices[0].delta.tts` = base64 PCM16 mono 24 kHz | Flow: run a chat turn first, then voice its reply. Optional WAV wrap. [T] test_tts (stubbed transport) |
| Midtoken | `GET https://sg-wum.alibaba.com/w/wu.json`, extract with regex `(?:umx\.wu|__fycb)\('([^']+)'\)` → header `bx-umidtoken`; reuse 100 times, then refetch; 2 attempts with 1 s sleep; one fetch even under concurrency | [T] test_midtoken. HTTP transport only. |

### 2.2 Headers
- **Browser transport** (in-page fetch, `credentials:'include'`): only `content-type: application/json`, `source: web`, `version: <FE_VERSION>`, and `Authorization: Bearer <token>`. The token is the API key's access token, else `localStorage.getItem('token')`. Without the Bearer header the page acts as a guest even when logged in: the httpOnly `token` cookie is ignored [L].
- **HTTP transport** (`client.py:DEFAULT_HEADERS`): Chrome 138 UA, `Accept */*`, `Origin`/`Referer` chat.qwen.ai, `Sec-Fetch-*` (cors/same-origin), `X-Requested-With: XMLHttpRequest`, `source: web`, `version: FE_VERSION`, `X-Accel-Buffering: no`, sec-ch-ua (Chromium 138, Windows), `timezone: "Tue Oct 27 2026 15:11:03 GMT-0500"` format, `Cookie: ssxmod_itna=…;ssxmod_itna2=…;qwen_age_verification=passed`, `bx-umidtoken`, `bx-v: 2.5.37`, `x-request-id: uuid4`, a fresh `bx-ua` per request.
- `FE_VERSION` is `"0.3.26"` in code. The live SPA sends `0.3.65`, and the old value still worked [L]. A stale version is a documented cause of silent 0-byte SSE. Recommendation: read the version from the page, the way the bookmarklet does (`/qwen-chat-fe\/([\d.]+)\//` in the page HTML), and fall back to a constant.
- Refresh request headers (in-page, `credentials:'omit'`): `source: web`, `Version`, `Timezone: new Date().toString()` with the `(…)` suffix stripped, `x-request-origin: location.origin`. The cookie `refresh_token=<ours>` is injected by CDP (§2.7).

### 2.3 WAF artefacts (HTTP transport only)
- **Fingerprint**: 37 `^`-separated fields. Defaults (macOS/Chrome template, `fingerprint.py:DEFAULT_TEMPLATE`): deviceId = 20 hex chars, sdkVersion `websdk-2.3.15d`, initTimestamp `1765348410850`, language `zh-CN`, tz `-480`, platform `MacIntel`, webgl `ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)|Google Inc. (Apple)`, vendor `Google Inc.`, mode `P`. Field 16 = `pluginCount|rand32`; 17, 18, 31, 34 = rand32; 33 = now ms; 36 = rand 10..100; fixed literals at 19–22 `1,0,1,0`, 24–27 `0,0,0,416`. Presets: platform (macIntel/macM1/win64/linux), screen, locale. [T] test_fingerprint (37 fields, preset, round-trip parse).
- **ssxmod cookies**: re-randomise fields 16 (second half), 17, 18, 31, 34, 36; set 33 = now. `ssxmod_itna = "1-" + enc(fields)`. `ssxmod_itna2 = "1-" + enc([f0, f1, f23, 0,"",0,"","",0,0,0, f32, f33, 0,0,0,0,0])`. `enc` is LZString-style `compressToBase64` (6-bit) with the custom alphabet `DGi0YA7BemWnQjCl4_bR3f8SKIF9tUz/xhr2oEOgPpac=61ZqwTudLkM5vHyNXsVJ` and no padding. [T] test_cookies: shape, 37 fields, hashed fields replaced, field 33, itna2 indices, determinism with fixed random/time. No test pins the encoder against a known-good vector [–]. **Add a golden vector before rewriting.**
- **bx-ua**: `"231!" + base64(AES-128-CBC/PKCS7(json))`. key = sha256(seed)[0:16], iv = sha256(seed)[16:32], seed = the fingerprint. json = `{"v":"231","ts":ms,"fp":fp,"d":{deviceId,sdkVer,lang,tz,platform,renderer,mode,vendor},"rnd":1000..9999,"seq":1,"cs":md5(fp+ts+rnd)[:8]}`, compact separators. [T] test_bxua (decrypts to valid JSON, deterministic, shape).
- Whether this forged path still passes the live WAF is unknown [–]. The code's own docstring says a browserless client gets challenged. **Uploads (`getstsToken`), TTS and the midtoken ALWAYS use this aiohttp path, even when QWEN_BROWSER=1**, so they may fail under the WAF. Re-verify live or route them through the browser.

### 2.4 Completion request body (`client.py:_build_message_payload`)
```json
{"stream":true,"version":"2.1","incremental_output":true,"chatId":C,"parentId":P or "","chat_id":C,
 "chat_mode":"guest"|"normal","model":M,"parent_id":P or null,
 "messages":[{"id":null,"fid":uuid,"parentId":P or null,"childrenIds":[uuid],"role":"user","content":PROMPT,
   "user_action":"chat","files":[...],"timestamp":sec,"models":[M],"model":"","chat_type":CT,
   "feature_config":FC,"extra":{"meta":{"subChatType":CT}},"sub_chat_type":CT,"parent_id":P or null}],
 "timestamp":sec, "size":"16:9" (only when aspect_ratio)}
```
- `chat_mode` is `"normal"` when an access token is sent or the page holds a login, else `"guest"`.
- **feature_config** (`_build_feature_config`) [T] test_reasoning_effort:
  - Effort → mode: `minimal`/`low` → `Fast`, `medium` (and `None`) → `Auto`, `high` → `Thinking`; an explicit `thinking_mode` wins. `none` → `{thinking_enabled:false, output_schema:"phase"}` (no `thinking_format`: the page adds it only when `thinking_enabled || auto_thinking`).
  - Otherwise `{thinking_enabled: mode∈{Thinking,Auto}, output_schema:"phase", research_mode:"normal", auto_thinking: mode=="Auto", thinking_mode: mode, [thinking_format:"summary" only when thinking_enabled], auto_search:true}`, as the page builds it (FE 0.3.65), so `Fast` is thinking off.
  - Model suffixes `-thinking`/`-fast`/`-nothink` set `high`/`low`/`none`; the outermost wins; `@project` stays last. An explicit body `reasoning_effort` beats the suffix. The effective mode (`Auto|Thinking|Fast|off`) is recorded as `timing.thinking_mode`.
  - Never send `thinking_budget`.
  - As built: chat.qwen.ai's page sends `thinking_format` from the model's `info.meta.thinking_format` when thinking is on, and drops it on a retry with a changed thinking config. Every model in the live list that has the key says `summary`; the page's JS names no other value, and no request field sets the summary's language (the completion POST carries no `Accept-Language`). So `summary` stays, and the summaries can come in Chinese.
  - Levels are `none|minimal|low|medium|high`, case-insensitive. Anything else is an error.
- Chat types: `t2t search artifacts web_dev deep_research t2i image_edit t2v travel learn slides`. Aspect ratios: `1:1 4:3 3:4 16:9 9:16`.
- **Prompt construction** (`create_chat`). For a new chat:
  1. Inject the tool prompt (§5).
  2. Preprocess: system/developer messages become a `[System]\n…` prefix on the next user/tool message. Assistant tool_calls are rendered as `{"tool_calls":[{"name","arguments"}]}`. Tool results become user messages `[Tool response: NAME (id=ID)]\ncontent`.
  3. Merge everything into ONE user message: `[User]\n…\n\n[Assistant]\n…`.
  4. The prompt is the last user text. With tools, append the format reminder.

  A follow-up (`followup=True`) merges only the new messages, without the tool prompt. [T] test_tool_handling::test_developer_content_blocks…, test_chat_reuse.

  As built, that is `QWEN_PROXY_PROMPT_STYLE=labeled` (the default; byte-identical to before the setting, [T] test_prompt_style goldens from `tests/fixtures/prompt_golden.json`). With `user` (`user_style.render_user`, read per request; `ChatRequest.prompt_style` pins it, and the chat cache pins it for a turn) the first message of a new chat reads like a person typing:
  1. a framing line (only when something comes before the request);
  2. `Background for this conversation:` then the tool prompt (its result sentence says `starting with "Result of NAME (id=...):"`), the system/developer text and every harness block of the user messages (`context_blocks.split_text`: the `[...]` header lines go, their content stays);
  3. earlier turns as `Earlier, I asked: …` / `You answered: …` (calls as the same `{"tool_calls": [...]}` JSON) / `Result of NAME (id=ID): …`;
  4. the messages after the last assistant turn, last; then the format reminder (§5).

  A follow-up is its new messages as plain text: harness blocks under `Background for this message:`, tool results as `Result of NAME (id=ID): …`. Nothing but header lines is ever dropped. [T] test_prompt_style.

### 2.5 SSE response format (`_events_from_chunk`, `_consume_sse`)
- Framing: `data:` lines, blank-line separated, multi-line data joined with `\n`, `[DONE]` ends the stream, invalid JSON is skipped, CRLF is tolerated. A non-SSE JSON body (an upstream rejection) is parsed as one chunk. [T] test_sse_stream; test_v2_protocol.
- Errors: a chunk with `error:{code,details}`, or `success:false, data:{code,details|message}`, raises. `Not_Found` with "model" in the details means the model is unavailable (HTTP 404 `model_not_found`). An empty reply (no events at all) is an error ("check the browser window for a captcha").
- Read only `choices` with `index` 0 (or no index). Delta mapping:
  - `phase:"image_gen", status:"typing"` → image url in `content`.
  - `status:"finished"` → image_done.
  - `phase:"thinking_summary"` → `extra.summary_thought.content` is the **cumulative** paragraph list. Emit only new paragraphs and prefix growth. A restart (the list shrinks or the first paragraph changes) emits `\n\n` and starts over. A rewritten paragraph is not re-sent. A `summary_title`-only chunk is a reasoning title, de-duplicated.
  - `delta.reasoning` → reasoning.
  - `content` with phase None or `answer` → content.
  - phase `think` → reasoning.
  - `usage` = `{input_tokens, output_tokens, total_tokens}`.
- **A/B responses**: `response.created:{response_id, response_index}`. Index `"0"` is the primary; other indices are alternatives, which are dropped. When an alternative streamed before its announcement and nothing was yielded yet, switch to the primary and replay its held chunks. When something was already yielded, keep the alternative and warn. When only an alternative was announced, use it and warn. Other ids are foreign: drop them, with one warning. The reply's `response_id` becomes the next `parent_id`, and `reusable` = reply is primary. [T] test_v2_protocol (ab_comparison, alternative, cumulative summary tests).
- **Limits in the stream** (as built 2026-12-18; `sse.quota_error`, `ChunkDecoder._decode`). chat.qwen.ai FE 0.3.65 (main.js `WF`) turns an assistant message whose `extra.update_member` is a boolean, true OR false, into its `quota_exhausted` error, fills `{time}` from `extra.recovery_time` (epoch ms; `error.recovery_time` first) and `extra.lang`, and shows "Conversation limit reached" when there is no time. The decoder does the same for an answer delta (phase None/`answer`) wherever it arrives (fix round 2026-12-18; before, only before any event): its text is never emitted. After reasoning only, or after answer text the client has not been sent (non-stream, tools held, a held opening), it is the 429 with Qwen's reset time; after answer text already streamed, `_turn` marks the model (with its reset time) and ends the stream the way a mid-stream upstream error does, with an SSE error frame `model_quota_exhausted` (+ `model`, `recovers_at`). A streamed turn without tools whose reasoning already went out gets that error frame too (headers are sent). Live capture (2026-12-18, `tests/fixtures/model_limit/qwen4_max_limit.sse`, 600 bytes, a Pro account): `response.created`, then ONE delta `{role: assistant, content: "You've reached the limit for Qwen4-Max. Quota resets: {time}. Switch to another model to continue.", phase: answer, status: finished, extra: {update_member: false, recovery_time: 1797639152000, lang: "en-US"}}` with `usage: {}`; no `[DONE]`. Before this, only `update_member: true` was caught and the sentence reached clients as an answer. The sentence is Qwen's (not in the FE bundles); the FE has no separate code for a per-model limit, so the proxy tells it apart by the text (`sse.MODEL_LIMIT`: `You['’]ve reached the limit for NAME. Quota resets: TIME. Switch to another model to continue.`, whole text, `{time}` or a filled time) and raises `ModelQuotaExhausted` (429 `model_quota_exhausted`, body adds `model` = the requested model's base id and `recovers_at` ISO or null, `Retry-After` until the reset, capped at `usage.MODEL_PROBE_SECONDS` = 900, and 900 when unknown). **Reset times** (`sse.recovery_epoch`, both the model and the account path): not a finite positive number (1e15 ms, NaN, inf, a string, a negative, an int too big for a float) or more than `sse.RECOVERY_MAX_SECONDS` = 10 days away (Qwen's longest window is a week: the weekly Agent limit, 7D reset cards) is unknown, never an exception (1e15 used to be a 500 `[Errno 22]` from `time.localtime`). Any other text stays `QuotaExhausted` (the account's chat limit). The same text in an `error`/`success:false` `quota_exhausted` is a model limit too. **Backstop** (`client._raise_model_limit`): an answer that is, as a whole, that sentence, with no usage and no tool call, raises the same error even without `update_member`; without tools `_turn` holds an answer while it can still become the sentence (`sse.may_be_model_limit`: it starts with "You've reached the limit for " and is at most 400 chars), with tools the held reply is checked before the tool-call split. **Remembered** in `usage.USAGE.model_limits` (by `usage.model_key`: suffixes and `@project` dropped): while it holds, `create_chat` raises it for that model without a send, pacing or a send-budget unit, so `fallback.reason_for` (`rate_limit`) moves the turn to a backup model; no 429 resend. Cleared at `recovers_at` and by any answered turn on that model; whatever the reset time, one turn is let through every 900 s as a probe (a refused probe ends as the same 429 or backup switch, logged at INFO when the reset time is unchanged; an answered one clears it), so bad data heals itself. One WARNING per new limit (model, reset time); none for a remembered refusal. When the requested model and every backup tried are limited, the 429 is the REQUESTED model's (`model`, `recovers_at`, `Retry-After`) and its message adds "the backup model(s) X is/are limited too" (`client._limited_too`). Usage block: `models: [{model, exhausted, recovers_at, seen_at, message}]` on `/v1/usage`, `/health.usage`, `/ui/api/usage`. Not routed to Qwen Code: as for `QuotaExhausted`, the Qwen Code decision is taken before the web turn and only a captcha, a block or a stall makes `QWEN_CODE_MODE=fallback` use it; a `code/…` model never reads a web model's mark. Automatic switching is `QWEN_PROXY_FALLBACK_MODELS` (e.g. `qwen3.8-max`). [T] test_model_limit (incl. Qwen Code on code_fakes.FakeQwenCode), test_review_lows.
- Raw dump: `QWEN_PROXY_DUMP_SSE=<dir>` writes each stream to `sse-<ts>-<hex8>.txt`, redacting Bearer/cookie values/JWTs/token keys. [T] test_server_endpoints (`_redact_secrets`, dump folder).

### 2.6 Errors and retries (`create_chat`, `_raise_for_status`)
- HTTP 429 → rate limit, 401 → auth, `text/html` → "WAF blocked", else `HTTP n: message`.
- A 429 before any output: up to 3 sends, 2 s apart, each in a new chat (a follow-up stays in its own chat). After output it is not retried. [T] test_tool_handling.
- A 401 before any output with a refreshable API key: refresh once (unless this request already refreshed) and resend. A refused refresh → `KeyExpired`, no retry. [T] test_tool_handling, test_apikey.
- **As built** (qwen-proxy, not qwen-portal): one attempt loop in `client.QwenClient.create_chat` handles 429s (same chat), backup models (`QWEN_PROXY_FALLBACK_MODELS`), refusal retries, the edit-style branch in the same chat (`user_action:"edit"`, same parent; [L] accepted with a model switch, mid-chat and on a first turn), and a once-only move to a new chat with the whole history when Qwen rejects a turn in a chat that existed before the request, or rejects a branch. Forwarding (2026-12-18): every error before output that another model could answer goes to the next backup and the client gets that model's answer: unavailable model, 429 and a model's limit (remembered ones too, without a send), a rejection (a content verdict unless about the input), 5xx, an empty reply, a stall (in a new chat); refusals as before. Not: 401/403, captcha/WAF (Qwen Code route), 400, project errors, the account's chat limit, an input verdict, a plain timeout or transport failure, a client that left. The error comes only when the plan ran out; a limited requested model's 429 wins over a backup's own failure. `QWEN_PROXY_FALLBACK_NOTE` adds one reasoning line naming the backup, never content. [T] test_forwarding. Branching is off for 10 min after 3 bad-request branch rejections in a row. At most 8 sends per request, the 401 re-run included. Media never changes model or chat; a video is sent once. See docs/ARCHITECTURE.md "The attempt loop". [T] test_backup_models, test_fix_review5.
- **A stall** (as built 2026-12-18, §2.7 Stall guard): before any output (no content, tool call or media yielded; reasoning may have been, and an opening held for the refusal check has not), the turn moves once to a new chat with the whole history, the same move as a rejected turn (`on_leave(chat_id, "stalled")` makes the chat cache forget the stalled chat, `last_reason = "follow-up stalled"`; `_whole` re-prepares a follow-up's history, re-uploads included), and the switch is recorded with reason `stall`; while a backup model is left, the new chat goes to that backup instead (reason `upstream`, 2026-12-18). A second stall with no backup left, or a turn that cannot move (a client-chosen `conversation_id`), is raised; the server then asks `CODE.serve(..., stalled=True)`, whose `decide` counts the stall as the web route being down (same rules as a captcha: `QWEN_CODE_MODE` fallback or prefer, login, `QWEN_CODE_MODELS`, the 402/429 marks, `QWEN_CODE_RESERVE`), and a streamed turn goes on in the web route's stream (its `id` and `model`, no second role: `_Sent(head, role)`; after the web route's reasoning went out, a `[switched to code/MODEL]` reasoning chunk before Qwen Code's first reasoning, as `[retrying MODEL]` marks a web resend); else the stall's 504 stands (an SSE error frame once the stream began). A stall after output ends the turn as any mid-stream upstream error: `ErrorEvent`, an error frame, no resend, no Qwen Code (`UpstreamStalled.output`); a non-streamed reply has sent nothing, so it may still go to Qwen Code. [T] test_stall_guard.

### 2.7 Browser transport (`browser.py`, `cdp.py`)
- **CDP**:
  - `GET http://127.0.0.1:9222/json/version` probes. `/json/list` finds a `page` whose URL contains `chat.qwen.ai`, else `PUT /json/new?about:blank`. Connect the ws with no message size cap. Commands go directly on the target ws: `Runtime.evaluate {returnByValue, awaitPromise, userGesture:true}`, `Page.navigate`, `Network.setCookie`, `Input.dispatchMouseEvent`, `Fetch.enable/continueRequest/disable`, `Browser.getWindowForTarget/setWindowBounds`, `Page.bringToFront`.
  - Concurrent calls must each get their own response (match by id) [T] test_cdp.
  - A dead ws (ConnectionError, aiohttp connection errors, non-TEXT frame) → `ConnectionLost`, and the page is marked closed.
- **Attach or launch**: the server and `warmup` attach if DevTools answers on 9222. `warmup` warns that the existing browser may use a different profile; it neither prepares nor switches profiles on attach. On launch it prints the resolved path. Chrome is the default on macOS and Windows; auto-detection also checks Chromium, Edge and Brave.
- **Dedicated profile** (`cdp.profile_path`): expand `~`; the default `~/.qwen/browser-profile` and absolute paths are unchanged. Relative `QWEN_BROWSER_PROFILE` paths now resolve against `config_dir()` (`~/.qwen-proxy`), not the working directory. No automatic migration. Reject drive-relative or drive-less rooted Windows paths. Request `0700` only for a newly created leaf where supported; do not change existing permissions. Report path and access errors; an early browser exit reports the exit code and suggests checking for another process using that profile. [T] test_profile_start.
- **Launch** flags: `--remote-debugging-port=9222 --user-data-dir=<profile> --no-first-run --no-default-browser-check --disable-blink-features=AutomationControlled --disable-background-networking --disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows [--headless=new] about:blank` (the last three, 2026-12-17: a hidden or covered Qwen tab keeps its timers; a Chrome the user started is never changed, and attaching to one logs an INFO hint once: own window, not minimised); wait up to 20 s for DevTools. On timeout or server shutdown terminate only the process launched by the proxy. [T] test_b_cdp.
- **New tab**: set cookie `qwen_age_verification=passed` on `.qwen.ai`, navigate to `https://chat.qwen.ai/`, wait until `readyState==='complete' && fetch` exists (20 s), then a warm-up: about 10 random mouse moves, scroll 260 and back, ~0.8 s. An existing tab is used as is.
- **Fewer challenges (as built, 2026-12-17)** - the site's own habits, from FE 0.3.65 `main.js` (Pm/Fm, Nz, Kz, kV):
  - Readiness gate: before every in-page request to a `*.qwen.ai` URL (`_start`) and when a tab is attached (`_ensure`), evaluate `BAXIA_READY_JS` = `typeof AWSC.configFYEx === 'function' && baxiaCommon && __baxia__.baxiaPromptInit && baxiaInitialized && !!__baxia__.getFYModule.getUidToken()` plus `performance.timeOrigin` (the page load). Poll every 0.2 s up to 10 s; never fails: on timeout one WARNING and that page load is not waited for again. A reload (new timeOrigin) is gated again. Evaluated outside the `__qpxCall` helper (no `_HELPER_VERSION` change).
  - Headers on `fetch_json`/`stream`, rebuilt for every send (a re-send gets a new id): `Accept: application/json`, `X-Request-Id` (uuid4), `Timezone` (`new Date().toString()` minus the zone name, e.g. `Wed Dec 16 2026 15:11:03 GMT+0100`, formatted in Python from the page's UTC offset), `Accept-Language: <locale>,<lang>;q=0.9` (locale = `localStorage.locale || navigator.language`), and `X-Accel-Buffering: no` on `/api/v2/chat/completions` only; plus the existing `source: web`, `version`. Locale and offset (`PAGE_ENV_JS`) are read once per page load, and again after an hour. Never `bx-ua`: baxia's `isAppend()` skips signing a request that has it, and nothing in `waf/` is used in browser mode.
  - Activity tick (`_keep_active`, started with the first attached tab, cancelled in `close`): `QWEN_PROXY_ACTIVITY` (default 4, 0 = off, re-read live) short `Input.dispatchMouseEvent` `mouseMoved` paths a minute (4-8 samples, 60/rate s +-25% apart), and on every `rate`-th tick `FOCUS_JS` (blur+focus the chat `textarea` when nothing else on the page has the focus). Never a click, key or navigation. A tick waits while an in-page request (`_busy`), a captcha wait (`_humans`, set in `_human`), `captcha.CAPTCHA.pending` or `CAPTCHA.solving` (the auto-solver's drag) is on, stops a movement half-way when one starts, skips while `visible_captcha` is true, and never reconnects.
  - Tab state (`tab_state.py`, 2026-12-17): `TAB_JS` = `{state: visibilityState, hidden, focus: hasFocus(), input_s}`; its first run per page load adds passive capture listeners (pointermove/pointerdown/keydown/wheel/touchstart, `isTrusted` only, so CDP input counts) keeping the last input time under `Symbol.for('input-seen')` (no named global). It rides inside `BAXIA_READY_JS` (`tab` key), so every send records it at no extra round trip: `_start` puts it, plus `tick_s` (seconds since our last synthetic input), on the request summary (`eventlog.RequestSummary.tab`) and logs it at DEBUG. `tab_state.read` = `TAB_JS` + `Browser.getWindowForTarget` `windowState`; `is_hidden` = hidden, or `visibilityState` hidden, or the window `minimized`.
  - Focus emulation: `Emulation.setFocusEmulationEnabled {enabled:true}` on our session from `_await_baxia` whenever the (page, page load) pair is new: on every attach/re-attach and after a reload. It makes `hasFocus()` true; it does not change `document.hidden`.
  - Hidden tab: before each activity tick `tab_state.read`; `is_hidden` skips the tick (no move, no `FOCUS_JS`).
  - New-chat jitter: `concurrency.TurnLimiter.pace(new_chat=True)` (client passes it when the send has no chat yet) adds a random `uniform(0.2, 1.5) x QWEN_PROXY_NEWCHAT_JITTER` (default 1.0, 0 = off) to `min_interval` after the last start; an idle gap is not lengthened.
  - [T] tests/test_fewer_challenges.py; `_scratch/unattended_b/mutants.py` (24/24 killed). Not verified live: whether a gated first request really draws fewer captchas, and whether Chrome fires focus events for `FOCUS_JS` while the window is in the background.
- **In-page JSON fetch**:
  - Start a fetch that stores `{done,status,ct,text,err}` in a page-global map under a counter id. Poll every 0.15 s with a 60 s timeout.
  - While polling, a visible captcha → wait for a manual solve. More than 3 solves → "WAF keeps re-challenging" error.
  - Status 200 and not a challenge → JSON. A challenge body → wait for the captcha and retry once. Other statuses → `{success:false,status,raw}`.
  - Challenge markers (first 800 chars): `FAIL_SYS_USER_VALIDATE`, `RGV587`, `rgv587`, `_____tmd_____`, `aliyun_waf_aa`.
- **Streaming**:
  - A page fetch reads `r.body.getReader()`, pushes decoded chunks into a buffer array, and sets done/err/status flags plus an abort flag. Python drains every 0.1 s (`splice(0).join('')`).
  - If the first 800 chars are a challenge: abort, solve, re-send ONCE. Never re-send a request that was parked behind a captcha after Qwen accepted it, since that would duplicate the user message.
- `QwenError.taken` (as built): False when a challenge or the WAF's page came instead of Qwen's answer to the request that posts the turn, and no earlier post of it was lost. Only then, or before any post, may a turn go to another account at a captcha or block [T] test_moving_captcha.
  - Idle checks: poll for a captcha every 5 idle ticks. Idle limits are 60 s with no byte at all, or 15 s after a solve, measured in seconds on `timing.clock` since the last byte (as built 2026-12-18; before, 600 and 150 ticks of 0.1 s, which a slow CDP round trip stretched), then `UpstreamTimeout`. Abort the page fetch on any non-normal exit. Status ≥400 maps to errors as in §2.6.
  - [T] test_browser_transport, test_server_endpoints (fake DevTools socket).
- **Stall guard** (as built 2026-12-18, `stall.py`, `QWEN_PROXY_STALL_TIMEOUT`, int seconds, default 120, 0 = off, soft, 0-3600; t2t turns only, on any transport): `client._turn` wraps the transport's stream in `stall.guarded` with a `StallWatch`. From the first byte the stream yields, it measures on `timing.clock` the time since the last chunk that gave the reply in use something (`ChunkDecoder.useful`: an event, a native `function_call` delta, an image/video phase). Chunks that decode to nothing (`response.created`, usage-only, empty deltas, search/memory phases: `ChunkDecoder.empty_chunks`) and chunks of another response (`alternative_chunks`) do not reset it; a captcha wait (`captcha.CAPTCHA.pending`/`solving`) does. The transport's read runs in a task that the guard looks at every `stall.TICK` (1 s); nothing is watched before the first byte (queueing, pacing, uploads, chat creation, a captcha before the answer), where only the transport's own idle limit applies, unchanged: 504, never re-sent. At 30 s of silence one WARNING `Qwen has sent nothing usable for 30 s: N bytes, M empty chunks, K alternative-response chunks (chat ID)` (only with a limit over 30 s: nothing with the setting at 0 or for a chat type not watched); at the limit it raises `UpstreamStalled` (an `UpstreamTimeout`: 504 `upstream_timeout`, "Qwen stalled: nothing usable for N s after its first byte (counts)"), which cancels the read (the browser aborts the in-page fetch, as on a client disconnect) and posts `POST /api/v2/chat/completions/stop?chat_id=ID {chat_id, response_id}` with `X-Accel-Buffering: no` in the background, in an empty context (it never touches the request's timing or record) (what the page's Stop button sends, FE 0.3.65 `stopCompletion`, quoted in `_scratch/stall_guard/stop_request_evidence.md`; the page's `resumeCompletion` shows Qwen goes on generating after a fetch is dropped; [L] not tried). With the guard on, the transport's own no-data limit after the first byte counts as a stall too. What follows is `create_chat`'s (§2.6). [T] test_stall_guard.
- **Self-healing**:
  - A closed page → reconnect under a lock, re-running start.
  - Retry once ONLY for safe ops: logged_in, GET fetch_json, attaching the refresh session.
  - Never retry POSTs or streams.
  - [T] test_server_endpoints (QwenTabSocket/ReconnectingChrome).
- **Token refresh through the page** (`refresh_tokens`) [T] test_browser_transport [L]:
  1. Under a global lock, open a SECOND CDP session on the same tab (ws_url).
  2. `Fetch.enable` with pattern `REFRESH_URL?qwen_proxy_refresh=<nonce>` (requestStage Request).
  3. In the page: `fetch(url, {credentials:'omit', headers…})`, with the promise stored under the nonce.
  4. On `Fetch.requestPaused` for a GET whose URL contains the nonce: continue it with the original headers minus Cookie, plus `Cookie: refresh_token=<ours>`. Continue every other paused request untouched.
  5. Await the result (30 s), and delete it from the page whether it succeeds, fails or is cancelled.
  6. `Fetch.disable` and close the session, best-effort.
  7. Result handling: `success` and `data.access_token` → tokens. A challenge → captcha error. Otherwise → KeyExpired, with a message pointing to the bookmarklet.
- `logged_in` = `!!localStorage.getItem('token')`.

### 2.8 Captcha (baxia) handling (`captcha.py`, `notify.py`)
- Visible check (JS):
  - `#aliyunCaptcha-img` visible → `puzzle`.
  - `#baxia-dialog-content` visible → `slider`.
  - `#waf_nc_block` visible, with display not none and visibility not hidden → `block`.
- By default the captcha goes to a person. The flow (`captcha.wait_for_human`):
  1. Wait up to 5 s for it to appear; if it does not, raise "no captcha appeared".
  2. `CAPTCHA.begin(timeout=180)`.
  2a. As built: with `QWEN_PROXY_CAPTCHA_SOLVE` on (bool, default off) and a `slider`, the auto-solver (`_auto_solve`/`_solve`, shared by every waiter of that captcha) drags the NoCaptcha handle (`nc_<i>_n1z` in the `#baxia-dialog-content` iframe) with CDP `Input.dispatchMouseEvent`, after checking with `elementFromPoint` that the handle is what is pressed. `QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS` (int 1-2, default 1, soft) caps the drags per captcha; a second only after a `short` or `failed` drag. A pass ends the wait (`auto-solved`; the page resends the request). A hard block, a `puzzle`/`block` captcha, no widget, or a failed drag goes on to step 3 unchanged. Headless Chrome never gets here (it fails with `captcha_required` first).
  3. Focus Chrome, best-effort: CDP `Browser.getWindowForTarget`; `setWindowBounds normal` only if minimized; `Page.bringToFront`; read `document.title`; then the OS step for the process of that Chrome only (`chrome_process.process_of`: the one started, else the listener on the DevTools port; none is raised when it is not known), with a 5 s cap. Windows: EnumWindows `Chrome_WidgetWin_1` of that process, the one with that title first → AttachThreadInput/SetForegroundWindow, ALT tap, FlashWindowEx. macOS: `osascript` with NSRunningApplication, then System Events. With several accounts `front_window.FRONT` decides whose turn it is: first come first, and a hard block after what can be solved. A click on *Show the browser* raises its window at once and makes it the first if it can be solved. A raise whose turn has come is tried once more when it fails. The raise and the ntfy alert come once in 180 s for the same captcha (same tab and kind, not seen gone; `look_again` checks before each send while nobody waits), also when 180 s are over during a wait. Each has its own pause (`_Way`), which only what got through starts: a failed one is tried again by the next request that comes, and every 15 s while one waits. A captcha that is only kept tells once more for the first request that must wait after its time, and a returning request raises its window again when another account's came forward since.
  4. Play an alert (Windows MessageBeep, macOS without a terminal `afplay`, else BEL on stderr), and repeat it every 30 s.
  5. Poll every 0.25 s until the captcha is gone (solved) or 180 s pass (timeout → `captcha_required` 503).
  6. `CAPTCHA.end(outcome)`.
- As built (2026-12-17): the first waiter of a captcha reads `tab_state.read` before anything brings the window forward, counts it in `CAPTCHA.tab` (`hidden`/`visible`/`unknown`, `last_tab`) and logs it at INFO.
- Hard block (`QWEN_PROXY_BLOCK_BACKOFF`, default 300 seconds): a `block` kind, or `_NC_JS` state `blocked` (`.errloading` with `(error:`, nc.js verdict 300/69634), checked before and after the solver and every 2 s during the human wait, starts `CAPTCHA.block(seconds, code "300"|"waf_nc_block", detail)`. Waiters raise `QwenBlocked` (§3.4); outcome `blocked`. During this local cooldown `BrowserTransport._check_block` stops web sends unless it detects a changed page load on the same attachment for the same block. The browser is brought forward once and the beep repeats every 30 s.
- **Manual check**: *Show the browser*, verify if prompted in the attached Qwen tab, refresh it, then *Recheck proxy tab*. The [dashboard](DASHBOARD.md) authenticates `POST /ui/api/captcha/recheck` as a same-origin write. `recheck_captcha` can end an active local cooldown only for the same block and attached tab, with a newer, fully loaded `https://chat.qwen.ai` document after the block and no detected verification. It sends no chat and cannot confirm upstream clearance.
- Escalations: `_NC_JS` reports `escalation` 100 (`#nc_<i>_clickCaptcha` shown), 200 (`#nc_<i>_imgCaptcha` shown) or 260 (`#nc_<i>_cc .nc-cc-body`), per nc_pc.js `onScaleReadyCallback`. After a failed drag `_verdict` waits up to 3 s for one; solver results `escalated:100|200|260`, `blocked:300`, else `failed`.
- `CaptchaState` is refcounted. `count` goes up only on the first waiter. `snapshot()` = `{pending, since, waited, remaining, count, last_outcome, state, blocked, blocks, tab, last_tab, solver}` (`state` none|waiting|solving|blocked; `blocked` null or `{since, until, remaining, code, detail}`), `solver` = `{enabled, solving, attempts, solved, failed, handed_to_human, last}` (`CaptchaSolverSnapshot`): drags made and their outcomes since start, captchas handed to a person, and the last drag's result (`solved`, `escalated:100|200|260`, `blocked:300`, `failed`, `short`, `timeout`, `stuck`, `error`, or null). [T] test_baxia, test_notify, test_captcha_solver.
- Auto-login (as built, `relogin.py`, `QWEN_PROXY_AUTO_LOGIN` off|google|password): `BrowserTransport._log_back_in` calls `relogin()` when `_check_login` finds no `localStorage.token`, when `_renew` raises `AuthError`/`KeyExpired` (from `_check_login` and `renew_login`), when `renew_login` finds no token, and when `logged_in(relogin=True)` would answer False (only `client._chat_mode`, before a new chat; `doctor`, `usage`, the dashboard recheck, `_watch_account` and startup call `logged_in()`, which only asks); success clears `_renewed_at`/`_renew_failed`. One shared shielded attempt per logout, then a 600 s cooldown (none after `already`); the time of the last attempt and salted PBKDF2 fingerprints of refused (email, password) pairs are kept in `relogin_state.json` next to the config file and read at every attempt; what needs a person is handed off as a captcha (focus, beep, ntfy alert, 180 s). The activity tick waits while `RELOGIN.running`. `/health` `login` = `RELOGIN.snapshot()` = `{method, attempts, last, reason, cooldown, running, waiting}` (`waiting` null or `{since, waited, remaining}` while a person is asked). [T] test_relogin, test_relogin_wiring.
- Toggles: `QWEN_PROXY_CAPTCHA_SOUND` and `QWEN_PROXY_CAPTCHA_FOCUS` (default on), read at each captcha. CLI flags `--no-captcha-sound` and `--no-captcha-focus` override them for the process.

### 2.9 API key (`apikey.py`) [T] test_apikey [L]
- Accepted forms: `base64(access|refresh)`, `access|refresh`, a bare JWT, or any of these with a `Bearer ` prefix. A url-safe base64 alphabet is tolerated.
- `looks_like_api_key` = the access part is a JWT (`eyJ…`, 3 non-empty parts). Placeholders such as `sk-…` or `qwen-proxy` therefore do not count.
- Refresh 120 s before the JWT `exp` claim (unverified), and after a 401. As built: a request that finds the token 240 s (`EARLY_REFRESH`) or less from `exp` starts one background refresh per access token and goes on with the current one; from 120 s (`REFRESH_MARGIN`) the request refreshes and waits. A failed background refresh logs one WARNING and leaves it to the request at 120 s. `KeyStore.close` cancels them at shutdown. A per-key lock applies, and a refresh is skipped when the stale token was already replaced. Keys live in an LRU of 32. Pairs are kept in memory only.
- Bookmarklet: run on chat.qwen.ai, fetch `auth.qwen.ai/api/v2/auths/refresh` with `credentials:'include'` and the headers of §2.2, then copy `btoa(access+"|"+refresh)`. Ship it in the README.
- Token precedence per request: body `token` > `Authorization: Bearer` or `x-api-key` header **only if it looks like a Qwen key** > `QWEN_API_KEY` / `QWEN_TOKEN` > the browser's own login.

### 2.10 Model catalog fallback (`models.py`)
- `DEFAULT_MODEL = "qwen4-max"`.
- The fallback list is the list of ids in `qwen_portal/models.py:models`.
- `MODELS_REQUIRE_THINKING` is defined but unused by the payload logic.

## 3. HTTP server (`server/app.py`)

### 3.1 Endpoints
| Endpoint | Request | Response |
|---|---|---|
| `GET /v1/models` | – | `{object:"list", data:[{id, object:"model", owned_by:"qwen-proxy", created}]}`. Each base model plus `-search`, `-thinking`, `-search-thinking`, `-fast`, `-nothink`, `-web-dev`, `-deep-research`, `-artifacts`, `-slides`. A live catalog failure, or a captcha, falls back to the built-in list. A live list without the default model logs a "not logged in" warning. |
| `POST /v1/chat/completions` | `{model, messages, stream=false, chat_type="t2t", reasoning_effort="medium", thinking_mode: Auto\|Thinking\|Fast\|null, tools, token, conversation_id, parent_id, files:[uploaded objects], aspect_ratio}`; message parts `image_url`/`input_image` and `file`/`input_file` (§3.5) | Non-stream: `chat.completion` with `message{role, content or null, reasoning_content or null, tool_calls}`, `finish_reason` `tool_calls`\|`stop`, and usage `{prompt_tokens, completion_tokens, total_tokens}` mapped from input/output/total. Stream: §3.3. |
| `POST /v1/completions` | `{model, prompt: str or [one], n=1, stream, token}` (other OpenAI fields are accepted and ignored) | `text_completion`. Reasoning is off (`none`), no tools. More than one prompt, or n≠1 → 400. |
| `POST /v1/embeddings` | `{input, encoding_format float\|base64, dimensions ≤4096 (default 1536)}` | **Zero vectors** (placeholder so clients do not 404). |
| `POST /v1/images/generations` | `{prompt, model, n=1, size, response_format:"url", token}` | `{created, data:[{url}]}`; chat_type t2i. `size` maps to an aspect ratio: `1024x1792`→9:16, `1792x1024`/`1280x720`/`1920`→16:9, `1024x768`→4:3, `768x1024`→3:4, else 1:1. n≠1 or b64 → 400. |
| `POST /v1/images/edits` | multipart (`image` file, `prompt`, `model`, `size`, `token`) or JSON (`image` = URL/path/uploaded dict) | Same shape; chat_type image_edit; the image is uploaded first. Missing image or prompt → 400. |
| `GET /health` | – | `{status:"ok", service:"qwen-proxy", captcha: snapshot, chat_reuse:{enabled, cached_chats, reused, new, last_reason, rollovers:{summary, full}}, project:{name, id, warning, last:{name,id,source}\|null}}`. Clients rely on `status`; the other keys are additive. `mcp_url` gives the local MCP endpoint when available (§10); `mlx` reports `{mode, state, version, model, attempts, repaired, rejected, last_ms, error, auto_update, review, reviews, flagged, last_verdict}` (§5). As built it also has `refusals:{seen, tool, text, retried, recovered, undo_in_chat, branch_rejected, undo_back_in}`, `fallback:{by_reason, retries, last}`, `models:{largest:{id, context}}`, `concurrency:{limit, active, queued, peak}`, `account:{memory, custom_instruction}` (each `on`/`off`/`unknown`, from `GET /api/v2/users/user/settings` at start and hourly; never written) and `timing:{requests, total, wait, upload, setup, first_byte, waiting, thinking, answer}` (medians in ms of the latest 50 chat requests' `timing`, `eventlog.timing_health`; docs/DASHBOARD.md). `accounts` (`{browser: [...], code: [...]}`, once accounts were added; `error` when accounts.json cannot be used) and `rotation` (`{moves, by_event, last, starting:[{account, seconds, waiting}], scouts:[{account, model, seconds, waiting}], captchas:[{account, since, remaining, waiting}], breaker:{open, until, accounts}}`, with `QWEN_PROXY_ROTATE` on and a group in which something can move, `rotation.moving_groups`) are left out, here and in `/ui/api/status`, unless the caller is on this computer or a trusted WireGuard peer [T] test_accounts_server. |

`/mcp` (§10) serves Streamable HTTP on the actual `serve` port (default `http://127.0.0.1:8090/mcp`). It requires the optional `[mcp]` extra and a loopback bind, works independently of `/ui` and accepts only local clients by default.

**Optional [WireGuard listener](../README.md#wireguard).** Substitute the proxy machine's actual WireGuard address and the prefix for your trusted subnet. In this example, `10.77.0.5/24` keeps `127.0.0.1` and binds the private interface address `10.77.0.5` on the same actual port. The prefix permits source addresses in `10.77.0.0/24` on the second listener. Peers get `/v1`, `/mcp` with the SDK and `/ui` when enabled, including dashboard administration. The [dashboard's same-origin and token checks](DASHBOARD.md#tokens-and-origins) still apply.

As built (`tunnel.py`): a private address that this computer does not have at the start is no failure. `serve` runs on loopback at once; `TUNNEL` tries the address every 3 s from uvicorn's main loop on, and adds a listener on exactly that address and port to the running server. A listener that is open stays open when the tunnel goes down (the system accepts there again once the address is back); one that the system closed is opened anew. `GET /ui/api/status` and the log say which it is. While the address is missing, `RequestGuard` keeps the tunnel's `Host` reserved as ever.

Trust every permitted peer with the paid account and full dashboard access, including adding MCP servers that run as the user on this computer. There is no additional API password. The address and CIDR checks do not establish or verify a tunnel. This mode neither binds publicly nor configures a WireGuard daemon or firewall. Restrict access with private network and firewall rules.

### 3.2 Model id grammar (`_parse_model_suffix`) [T] test_special_modes, test_server_endpoints
`base[-suffix…][@project]`.
- `@project` is split off at the FIRST `@`.
- Suffixes are stripped repeatedly from the end:
  - `-thinking` → reasoning_effort `high`, `-fast` → `low`, `-nothink` → `none`
  - `-deep-research`, `-deepresearch` → deep_research
  - `-web-dev`, `-webdev`, `-full-stack`, `-fullstack` → web_dev
  - `-artifacts`, `-artifact` → artifacts
  - `-slides`, `-slide` → slides
  - `-learn` → learn
  - `-travel` → travel
  - `-search` → search
  - `-image`, `-t2i` → t2i
  - `-video`, `-t2v` → t2v
- An explicit `chat_type` other than t2t wins over the suffix. The suffix reasoning wins over the body's `reasoning_effort`.

### 3.3 Streaming behaviour
- **Preflight**: wait up to 0.5 s for the first upstream event. A failure inside that window → a plain HTTP error (status per §3.4). Otherwise commit to `text/event-stream`, with headers `Cache-Control: no-cache`, `Connection: keep-alive`, `X-Accel-Buffering: no`.
- The first chunk is the role chunk `delta:{role:"assistant", content:""}`. This is required by AI SDK/OpenCode.
- Then one chunk per event:
  - `delta.content`
  - `delta.reasoning_content` (as built: none with `QWEN_PROXY_REASONING=off`, read per request; the non-stream `reasoning_content` is then null)
  - usage chunks with `choices:[]`
  - tool calls: one chunk per call with `delta.tool_calls:[tc]` (each tc = `{index, id:"call_<24hex>", type:"function", function:{name, arguments-json}}`), then `finish_reason:"tool_calls"`, then `[DONE]`
  - done: `finish_reason:"stop"`, then `[DONE]`
- **Heartbeat**: `: keep-alive\n\n` every 10 s of upstream silence (captcha, tool buffering). On client disconnect, cancel upstream.
- **Error after commit**: `data: {"error":{…}}` (same error fields as §3.4) then `data: [DONE]`.
- Upstream ending without done → error "stream ended before the reply completed".

### 3.4 Error mapping (`errors.classify`) [T] test_server_endpoints
| Exception | HTTP | type | code |
|---|---|---|---|
| ProjectError | 400 | invalid_request_error | `project_error` / `project_not_found` / `project_limit_reached` / `project_routing_disabled` |
| Auth | 401 | authentication_error | `invalid_api_key` |
| KeyRevoked (Qwen refused an unexpired refresh token; logged once at WARNING) | 401 | authentication_error | `key_revoked`. `/v1/models` raises it too instead of serving the built-in list. |
| RateLimit | 429 | rate_limit_error | `rate_limit_exceeded` |
| QuotaExhausted (the account's chat limit) | 429 | rate_limit_error | `quota_exhausted`, `Retry-After` |
| ModelQuotaExhausted (one model's limit, §2.5) | 429 | rate_limit_error | `model_quota_exhausted`; the body adds `model` and `recovers_at`; `Retry-After` |
| UploadQuotaExhausted (the account's daily upload limit, §3.5) | 429 | rate_limit_error | `upload_quota_exhausted`; the body adds `recovers_at`; `Retry-After` |
| ModelUnavailable | 404 | invalid_request_error | `model_not_found`. The message explains guest vs logged-in, using the login check of §2.1. |
| Captcha | 503 | server_error | `captcha_required` |
| QwenBlocked (§2.8) | 503 | server_error | `qwen_blocked`; `Retry-After` |
| Timeout | 504 | server_error | `upstream_timeout` |
| other upstream (QwenError, CDP, connection errors) | 502 | server_error | `upstream_error` |
| AccountError ([several accounts](ACCOUNTS.md)) | 400 | invalid_request_error | `account_error`: nothing of the group can take the request, or (ConversationTooLong) the conversation is too long for the account |
| UnknownAccount, UnknownGroup | 400 | invalid_request_error | `unknown_account`, `unknown_group` |
| AccountNotSignedIn | 401 | authentication_error | `account_not_signed_in` |
| AccountDisabled, AccountForbidden | 403 | invalid_request_error | `account_disabled`, `account_forbidden` |
| WrongLogin, AccountConflict | 409 | invalid_request_error | `account_wrong_login`, `account_conflict` |
| AccountsUnreadable | 503 | server_error | `accounts_unreadable` |
| LoginUnchecked (Qwen did not say whose login an added account's Chrome has) | 503 | server_error | `account_login_unchecked` |
| a bug | 500 | server_error | `internal_error`. Logged as one line, traceback at debug. |

The `error` object contains `message`, `type` and `code`. `model_quota_exhausted` adds `model` and `recovers_at`, `upload_quota_exhausted` and `quota_exhausted` (Qwen Code's weekly limit too) `recovers_at`. `qwen_blocked` adds `scope: "proxy_web_session"`, `retry_after` (seconds left at delivery, rounded up, minimum 1; matches HTTP `Retry-After`) and `retry_at` (ISO 8601 with offset). The deadline is local, not an upstream reset time. An already open stream keeps HTTP 200 and carries these fields in the SSE error instead. [T] test_block_cooldown.

### 3.5 File attachments (as built 2026-12-18; `attachments.py`, `client._attach_parts`, `upload.parse_file`) [T] test_file_parts
- **Shapes** (in any message's `content` list):
  - OpenAI: `{"type":"file","file":{"filename":"report.pdf","file_data":"data:application/pdf;base64,…"}}`
  - Responses: `{"type":"input_file","filename":"report.pdf","file_data":"data:…;base64,…"}`
  - Images as before: `image_url` / `input_image` (`data:` or http(s) URL; no size or count limit of their own; any image type the URL declares, BMP included, as at HEAD b84227a).
- **Limits** (`attachments.py`; from chat.qwen.ai's `/api/v2/configs/` limits, 2026-12-17, `_scratch/project_files/out/limits.json`): `MAX_FILE_BYTES` = 20 971 520 decoded bytes per file (`doc_max_size` 20 MB); `MAX_FILES_PER_MESSAGE` = 5 file parts per client message (`image_url` parts not counted); per Qwen message `MAX_DOCUMENTS` = 5 (`doc_max_count`; text files go up as text/plain and count) and `MAX_IMAGES` = 5 (`image_max_count`): FE 0.3.65 main.js `ig()` applies them per message and file class ("In a single-turn conversation, up to {{number}} documents can be uploaded"), with no total cap (`totalMaxCount` = Infinity). Whether the server enforces them is not known.
- **Names** (`clean_name`, also for an http(s) image's name in `upload._read`): the last path component (`/` and `\`), without characters of category Cc, Cf, Zl, Zp, Cs (controls, bidi and zero-width format characters, line/paragraph separators), other Zs spaces made plain, ends trimmed; then 1-255 characters, else 400. Errors name the cleaned name.
- **Types**, by the filename's extension first (browsers declare many files as `application/octet-stream`), then the declared type, then whether the bytes are text (`_decoded`: they decode cleanly as UTF-8, or UTF-16 with a BOM, in every branch, and the text holds no C0 control character but tab, LF, CR and FF):
  - documents, uploaded with their MIME type: `.pdf .doc .docx .ppt .pptx .xls .xlsx` (`DOCUMENT_TYPES`);
  - images, uploaded as images (vision, never parsed): `.png .jpg .jpeg .gif .webp` (`IMAGE_TYPES`). BMP is not on it, so a `file` part `x.bmp` is refused while an `image_url` BMP is uploaded as before: nothing in the repo shows the page takes BMP (`_scratch/project_files/out/limits.json`, the `/api/v2/configs/` limits, names counts and sizes, no types; FE 0.3.65 `ig()` was read for counts only), and refusing the `image_url` would break clients that send it today;
  - text (`kind` text: inlined on Qwen Code), uploaded as `text/plain` with the name kept: any file whose bytes are text as above unless its extension or declared type says image or document;
  - named (`TEXT_EXTENSIONS`: txt, md, csv, json, xml, html, yaml, code files …) or declared (`text/*`, JSON/XML/YAML) as text but not text as above (a legacy encoding, colour escapes in a log): a `text/plain` document (uploaded and parsed on the web, 400 on Qwen Code as `text/plain, not UTF-8 or UTF-16 text without control characters`); with a NUL byte: 400;
  - anything else is refused.
- **Errors** (400 `invalid_request_error`/`invalid_request`, checked in `chat_completions` before routing, login or upload; `W` = `messages[i].content[j]`, `F` = `file.` for `file` parts, empty for `input_file`):
  - `W: a file part needs a "file" object with filename and file_data`
  - `W: PATH holds a lone surrogate (half of a UTF-16 pair), which cannot be encoded; send it as valid Unicode` (`check_encodable`, first of all, for every string and key of a file or image part: PATH `file.filename`, `file.file_data`, `filename`, `image_url.url`, `image_url`, or `a key in file`; without it the reuse key, the upload or the answer failed with a 500. An all-ASCII string, such as a base64 URL, is known clean without a scan. Text parts and string content are not checked: a lone surrogate there fails as at HEAD b84227a, a 500)
  - `W: Ffile_id is not supported; send the file itself as Ffile_data (a base64 data: URL)`
  - `W: Ffilename is required`; `W: Ffilename must name a file in at most 255 characters (folders, control and invisible characters are left out)`
  - `W (NAME): the file is named or declared as text but holds binary data; send PDF, Word, …`
  - `W (NAME): Ffile_data must be a base64 data: URL (data:<type>;base64,<data>)`
  - `W (NAME): Ffile_data is not valid base64` (strict: no whitespace, no characters outside the alphabet)
  - `W (NAME): the file is empty`
  - `W (NAME): the file is over the 20971520-byte (20 MB) limit per file`
  - `messages[i]: N files in one message; the limit is 5`
  - `W (NAME): Qwen does not take TYPE files; send PDF, Word, Excel, PowerPoint, text or image (PNG, JPEG, GIF, WebP) files` (TYPE = the declared type, or `this type of`)
  - after upload: `Qwen could not read 'NAME': its parse failed` (400); still parsing after 120 s → 504 `upstream_timeout`.
- **Web route**: the turn's `image_url` and file parts are checked, then uploaded in message order, each distinct one once (`getstsToken` + OSS PUT; documents and text files then go through the parse, §2.1), and attached to the user message's `files` (`type:file, file_class:document` / `type:image, file_class:vision`). Uploads and the parse wait count in `timing.upload_ms` / `uploads`. Only the filename, type and size are logged.
- **Upload limit** (2026-12-23; `upload._limit_error`, `UsageState.upload`, `client._attach_parts`): getstsToken refuses an account's uploads, for every model, with `data: {code: "RateLimited", details: "You've reached the upper limit for today's usage. Please try again tomorrow.", template: "... Please wait {{num}} hours ...", num: 5}` [L]. It is the daily limit when `num` is a wait in hours (over 0, at most 24, and the template, if any, says hours) or the text says "daily" or "today"; `num` is whole hours (5 at 14:04 and at 14:09), so `recovers_at` is approximate, and unknown without a usable one. Any other `RateLimited` (never seen) is a plain `RateLimited`: not remembered, no `Retry-After`. The same bodies from the parse count too (not seen live).
  - **In the turn**: from the first such refusal on, tool results over 30 000 characters stay whole in the prompt and text files are written into it (`inline_text`); files uploaded before it stay attached. A PDF, Office file or image of the newest user message (with the user messages directly before it) raises the error before the attempt loop, so there is no resend, no backup model, and no mark on a model or the chat. Under the daily limit an older one, or one in a tool message, becomes a text part `Image NAME was attached here; it is missing: ...` (`attachments.missing`) with one WARNING; under a short limit it raises too, since a resend can still attach it.
  - **Size** (`client._fitted`, per attempt, so a smaller backup model gets its own cut): the prompt as it is sent, with what a reused chat holds, is counted by `model_info.prompt_chars`: characters, with dense text (non-ASCII, words with digits, runs of 40 or more base64 characters) counted double, about a token each. Over the model's figure (`model_info.reuse_limit`, §4 Size; not `QWEN_REUSE_MAX_CHARS`), these lose their ends down to 2000 characters, with a marker saying how much and why: large tool results before the last reply, oldest first, then text files of earlier messages, then the newest results. Typed text over the figure by itself goes out, as it does with uploads. A text file of the newest user message that does not fit is the error, naming the file and both sizes, unless it counts for 30 000 characters or less. The figure comes from the context window: **nothing shows that Qwen takes one prompt that long** (1 573 856 characters for qwen4-max). A refused one is, today, an ordinary rejection: the backup models in turn, then 502 `upstream_error` with Qwen's words, not a context-length error a client could act on (`_scratch/upload_limit/probes`, with DashScope's wording; chat.qwen.ai's is unknown).
  - **Remembered** per account while it holds, one upload let through every 900 s; cleared by an accepted upload. The limit of an API key a caller brings is not the account's and is not remembered. One WARNING per episode. A file named as missing, or a shortened text, stays so in that Qwen chat after the limit ends. [T] test_upload_limit.
- **One Qwen message** (`client._attach_parts`, `attachments.fit`): whatever the turn folds into its one user message (a follow-up's new messages, or a new chat's whole history: the first request, a rejected or stalled follow-up, a full rollover, a backup model in a new chat) is under the per-message caps, together with the request's own `files`. Tool results over 30 000 characters (§5) are offloaded exactly as at HEAD b84227a (`_offload_large_results`, every one uploaded first, before the attachments): they neither count toward the caps nor give way; a request without file or image parts sends the same completion payload as HEAD on every path (new chat, reused chat, refused follow-up, summary rollover, stall resend: `_scratch/file_parts/run_compare.cmd`). Over the document cap, text gives way first, oldest first: a text file part becomes a text part `File NAME:` + a backtick fence (`inline_text`); if the PDF/Office documents alone exceed the room, the oldest are replaced by a text part `File NAME was attached here; it is not attached again: one message carries at most 5 documents.` (`left_out`), images likewise, oldest first (`Image NAME … at most 5 images.`; a `data:` image is named `image-N.ext` by its place among the turn's images). The replacement text is plain (no bracketed header line, which the `user` prompt style drops). One WARNING per prepared turn: `Qwen takes at most 5 documents and 5 images in one message, and this turn holds D and I: written into the prompt as text N (names); named in it but not attached M (names)`; `timing.not_attached` += M (shown as `, not attached M` in the timing line). Untested against real Qwen: what it does with more than 5 of either.
- **Chat reuse** (§4): a file part is keyed like an image part (its canonical JSON with each base64 `data:` URL replaced by its header and a sha256 of it, `chat_cache._digested`: the same message gives the same key, another file another key); a follow-up uploads only the new messages' files; a move to a new chat with the whole history uploads them again under the caps above (a stall's resend of a new-chat request reuses the turn as prepared). The size count leaves base64 out (`attachments.without_data`), so an attachment does not roll the chat over. A summary rollover (§4) keeps the file parts of the messages it keeps verbatim (uploaded again in the new chat) and names those of the summarized messages after the summary (`rollover.SUMMARY_FILES`).
- **Decoding**: `check_messages` (in `chat_completions`, before routing) decodes each part once (`binascii.a2b_base64(strict_mode=True)` over a view of the URL's bytes) and keeps the result for the request in a ContextVar keyed by the part object; the web upload and the Qwen Code route take it from there, and `client._attach_parts` drops it once uploaded or written into the prompt. One 20 MB PDF through create_app + FakeQwen: 187 MB traced peak before (three decodes, the reuse key copying the base64 several times), 127 MB after, for a 27 MB body (`_scratch/file_parts/test_peak.py`).
- **Qwen Code** (no file upload on the gateway): a text file becomes a text part `File NAME:\n<fence>\n<text>\n<fence>` (`inline_text_files`/`inline_text`; the fence is backticks, one more than the longest run in the text and at least 3, so no line of the file can close it or pass for another file's header; the cleaned name has no line breaks). A `code/` id with any other file → 400 `code/MODEL: NAME (TYPE) cannot go to Qwen Code, which reads only text files; the web route takes it: use the model id without code/`. In `prefer`/`fallback` a turn with any other file stays on the web route (`backend_reason` `a file Qwen Code cannot read (NAME)`); images still keep a turn on the web route as before. A turn that stalls twice on the web route (§2.6) and holds such a file is NOT handed to Qwen Code: it ends with the stall's 504 (an error frame in a stream), `backend_reason` `web route stalled; a file Qwen Code cannot read (NAME)`; with only text files it goes to Qwen Code with them inline.
- **Request body size**: nothing caps it (FastAPI 0.168 `max_body_size` and Starlette 1.10 default to none; uvicorn 0.58's h11 limit applies to headers only), so 5 × 20 MB as base64 (~140 MB) is accepted; the whole body is held in memory while parsed.

## 4. Chat reuse (`chat_cache.py`) [T] test_chat_reuse

OpenAI clients resend the whole history each turn. When a request continues a conversation this server answered, post ONLY the new messages into the same Qwen chat, as a child of our last reply.
- **Applies to**: `/v1/chat/completions` with chat_type `t2t` or `search` and no `files`. An explicit `conversation_id` bypasses the cache and is passed through unchanged.
- **Key**: a sha256 chain, `chain_i = sha256(chain_{i-1} + "\n" + key(msg_i))`, over non-system messages.
  - `message_key` = canonical JSON of `[role, content]`. Content has whitespace collapsed; list parts keep text/input_text and canonical JSON for the rest.
  - For assistant messages it is `[role, content, [[name, canonical args]...]]`.
  - Ids and `name` are ignored.
  - System/developer messages form a separate chain keyed with their position (`turns:key`).
  - As built: the chain starts from `""` for the `labeled` prompt style (so its keys are what they were before the setting) and from `prompt-style:<style>` otherwise, so one Qwen chat never mixes styles; changing `QWEN_PROXY_PROMPT_STYLE` starts new chats.
- **Match**: scan assistant messages from the end; the longest cached prefix wins. Then check in order:
  1. `model|chat_type` → "model changed"
  2. account = sha256 of the token → "login changed"
  3. project id → "project changed"
  4. tools signature → "tools changed"
  5. system chain → "system changed"
  6. the remaining messages are only user/tool, starting with one → else "not a user or tool turn"
  7. size `record.chars + suffix chars > QWEN_REUSE_MAX_CHARS` (1 500 000) → "too large" (as built: base64 `data:` URLs of image and file parts count only their header, §3.5)
  8. the record lock is held → "busy"
- **Follow-up**: `create_chat(followup=True, conversation_id, parent_id=record.parent_id)` with only the suffix. No tool prompt, but the format reminder is added.
- **Store/advance**: when the done event arrives, BEFORE passing it on, re-key the record to `chain(end, key(reply))` and set `parent_id`. Only when `done.reusable` is set (the primary reply) and the chat id matches.
  - A `tool_calls` event is held until the following done event, because streaming clients stop reading at tool_calls.
  - Release the lock at done.
- **Rejection**: a follow-up refused upstream ("Qwen rejected the request…" or an HTTP 4xx) before any output falls back ONCE to a full new chat. That counts as `last_reason = "follow-up rejected"` (a follow-up that stalls moves the same way: `"follow-up stalled"`, §2.6). As built: any upstream rejection (UpstreamRejected, or an HTTP error such as a 500; not auth, captcha, 429 or an unknown model), and the backend moves the turn (`ChatRequest.history`); the cache forgets the rejected chat at once through `ChatRequest.on_leave`, even when the move fails too.
- **Size, as built**: the cap is the smaller of `QWEN_REUSE_MAX_CHARS` (1 500 000) and the model's own: 2 × (context − max output or 32 000 − 82 000) characters, at least 100 000, for a known window; 400 000 for an unknown one (`model_info.reuse_limit`).
- **Rollover, as built** (`QWEN_PROXY_ROLLOVER`, default `summary`; `rollover.py`, `ChatCache._roll_over`): on "too large" the old chat gets one follow-up asking for a handoff summary (`rollover.summary_prompt`; no tools, its own timing; backup models on since 2026-12-18, so a remembered model limit moves it to a backup in the same chat instead of failing the turn with a 429). The new chat gets the system messages of the summarized part, the summary as a fixed user ask (`SUMMARY_ASK`) plus an assistant reply, the newest whole message groups (a tool call stays with its results) within 25% of the cap or what the cap leaves beside the summary and new messages, whichever is less, and the new messages with the group that holds the first of them. Attachments: the messages kept verbatim keep their file and image parts, so the new chat's turn uploads and attaches them again (§3.5 caps); the names of the summarized messages' attachments (`attachments.part_names`, without decoding) end the summary reply: `SUMMARY_FILES` + `report.pdf, an image (image/png).` (`rollover.summary_messages`, the same in `rebuild`). Its record is keyed on the client's history but counts only what the chat holds, so later turns continue it; a move after a rejected follow-up rebuilds the same summary chat (`rollover.rebuild`); the outgrown chat's record is dropped. With `full` (the mode, not a fallback) the outgrown chat's record stays, as before the setting. Nothing is asked when the new messages alone would fill the cap, the whole history fits in the kept tail, or the conversation asked for a summary fewer than 3 turns ago (`rollover.SUMMARY_GAP`, counted by `_Record.summarized` across chats; one WARNING that the summary did not shrink the chat enough). Empty, tool-call, too-short (< 500 characters) or too-long (over `rollover.summary_limit`: 10% of the cap, at most 40 000 characters, which is also the length the prompt asks for) summaries, any other error in the summary turn, and a busy old chat fall back to the whole history with one WARNING; captcha, block, login and rate-limit errors (`AuthError`, `CaptchaRequired`, `RateLimited` and subclasses) reach the client. A re-run of the same turn reuses the old chat's answer instead of asking again. An unknown mode set in code counts as `full`. `/health.chat_reuse.rollovers` = `{summary, full}`, always present (both 0 until the first rollover).
- **Handoff, as built** (`QWEN_PROXY_HANDOFF`, default `auto` = with rotation, and only for a turn that `moving.Moving` drives (`handoff.enabled(moves=)`), so somebody with one account gets none; `handoff.py`): a turn whose whole history is over what its target is sent (`model_info.prompt_cap`, measured by `client.new_chat_chars` plus the project instruction there) opens a new chat with system text, `rollover.task_turns` (the first user messages, and the newest ones when none is in the tail), the files of the summarized part, the summary pair, and the tail. `moving.Moving._address` sets `ChatRequest.carry` for another account, and for the own one when the turn comes from Qwen Code and no chat there holds the conversation; `ChatCache._run` sets `ChatRequest.smaller`, which `QwenClient._smaller` calls when the next backup model is sent less than the requested one. Order of writers: the summary the old chat was opened with; at most two models in the old chat (the one asked for, the backup models, then qwen3.8-max; none that is known to be limited there); the target in pieces. Sends: `chat_cache._Share`, half of what is left of the 8 at the request's first summary (`SendBudget.summaries`, one for the whole request). Time: `handoff.SUMMARY_SECONDS`, 180 s per request, and never past `SendBudget.until`; with less than 30 s left of that none is begun. An existing summary goes along when the history is over the reuse limit there (`chat_cache._reuse_limit`), a new one is written only when it is over what is sent there at all. The chat reuse record keeps `handoff`, `tail` and `task`, keyed on the client's whole history. In `sends.db` a summary turn has kind `summary`. [T] test_handoff, test_rotation_together
  - What is no summary (`rollover.summary_problem`, for the ordinary rollover too): empty, under 500 characters, too long, a tool call (also when the client declared no tools), or a refusal: a phrase of `refusals` (as `QWEN_PROXY_REFUSAL_DETECT` says) that opens the reply, or follows only words in which the writer speaks of itself or of the request, below any heading. A reply with five or more different numbers, file names or settings (`_FACTS`) on three or more lines (`_FACT_LINES`) is taken as a summary whatever it opens with. So a refusal that lists five files as bullets still passes, and a summary that opens with its writer's own limit and has its facts on one or two lines is rejected. How ordinary turns are checked for refusals did not change.
  - `SendBudget.stopped` holds the accounts where a captcha or a block met a summary: `QwenClient.create_chat` raises that error for any further turn of the request there, before anything is sent.
  - `ChatCache._openings` keeps the summary a chat was opened with (idle time and count as the records), for a reply that is asked for again in the same project. Rollover's gap (`SUMMARY_GAP`) does not count a move's summary. A long tool result the target takes no upload of is summarized from its whole text, in pieces, or not at all. A conversation that was summarized for a backup model stays in that chat when the requested model is back.
- **Limits**: LRU of 256 chats, 2 h idle expiry. `QWEN_REUSE_CHATS=0` disables reuse.

### 4.1 Groups and moving a turn (as built; `rotation.py`, `server/moving.py`, `server/code_moving.py`) [T] test_rotation, test_moving, test_code_moving, test_account_groups
What it does for a user is in [ACCOUNTS.md](ACCOUNTS.md). The rules it must keep:
- `QWEN_PROXY_ROTATE` (default on) set to `0`, no group, a group without a second enabled account, a named account, a `conversation_id`/`parent_id`, Qwen `files` or the caller's own API key: nothing moves, and everything is as without this section, `/health` and the log included [T] test_rotate_default. One exception: a group with one Qwen Code account and no browser account answers a turn without a `code/` id with that account's 429 and `Retry-After` while it is at a limit, whatever the setting (no send more; without the group it is the 400 of `Chosen.no_web`) [T] test_code_moving
- Content goes only to members of the project's group. No id, file, project or login of one account is sent with another's login: the app prepares the turn anew for each account.
- A turn moves only before anything of the reply reached the client. Never the same model twice on one account in a request; the same model on the next account before a backup model; one backup run, on the conversation's own account.
- One `SendBudget` (`fallback.MAX_SENDS` = 8) per client request covers all web sends on all accounts, summaries included. Requests to Qwen Code are outside it: at most one attempt per account.
- History, files and instruction are never left out silently: what an account cannot be sent goes with a summary or not at all.
- All out: `rotation.verdict`, the error of the account that is back first, with its time as `Retry-After`. When that one is blocked and another is at a limit it is the limit's 429 with the block's end; a 503 only when no account is at a limit. The order does not matter: when the turn stays at a block on its own account, `Turn.final` looks at the others; with one of them free it is the block's 503, unless `block` is in `QWEN_PROXY_ROTATE_ON` and the turn moves.
- Callers that may not choose an account learn nothing about accounts or groups: not in answers, `/health`, `/ui/api/status`, `/ui/api/requests`, `/ui/api/usage/history` or the account routes. `/ui/api/logs` and its stream are closed to them (403) once this process has seen an accounts.json (`accounts.ever`), and a stream that is open then ends: a line can name an account anywhere in its text.
- An account that was switched off or left the group while a request is under way is sent nothing more: `may_send` before every send, `AGAIN` after a captcha, `still_on` before its project is read [T] test_rotation_together, test_moving_captcha. A turn that had left it goes on with what was read before (`ProjectRegistry.last_details`, a kept summary).
- `SendBudget.stopped` is cleared for an account once its captcha is gone while such captchas are kept (`QWEN_PROXY_ROTATE_CAPTCHA` not `never`): the account then answers itself. With `never` nobody knows that it was solved, and the account is not asked again in that request.
- Moves at a captcha or a block: [ACCOUNTS.md](ACCOUNTS.md#captchas-and-blocks); one clock for all waits of a request (`waits.py`): 240 s, streamed 420 s.

### 4.2 Adding, signing in and removing accounts on the dashboard (as built; `signin.py`, `server/removing.py`, `server/accounts_api.py`) [T] test_accounts_signin
- The rules and the code are the command line's (`account_changes`, `warmup.wait_for_login`, `accounts.check_login`). Every route that writes needs a trusted caller and the page's token.
- No request waits for a person: `SIGNINS` keeps one task per account, in an empty context. It ends when Qwen names the login, after `warmup.LOGIN_WAIT`, when the Chrome is closed, on a cancel, when the account is removed, and at the shutdown, before the accounts are closed.
- One Chrome per account at a time: `BrowserTransport.open_window` starts it under the lock that a turn's `_ensure` takes, with a window whatever `QWEN_BROWSER_HEADLESS` says. It is the transport's process, so the shutdown ends it, and never one that something else started.
- Fail closed: while somebody signs in, `_ensure` refuses the account's requests (`AccountNotSignedIn`), unless the account was confirmed before. The default account is never refused; no automatic log-in and no mouse movement happens in its tab meanwhile.
- Before a login becomes an account's, the default account is asked who it is when its Chrome runs, so that signing in with the everyday login is noticed at once. A login that is another account's is not kept (Qwen Code: revoked).
- Removing: `WebAccount.leaving` first, then the look whether it answers (`REQUESTS.answering`, the turns that hold a slot), so no request slips in between. Until accounts.json is saved a failure leaves the account as it was. After that it is gone and nothing raises: the answer is a 200 whose `notice` names what could not be deleted. The path that was checked is the path that is deleted: a runtime whose credentials file accounts.json no longer names is replaced (`Runtimes.running_code`), and a path that changes during the removal stops it. With the last added account the groups go too, unless one still does something (`account_changes._matters_alone`). A Chrome that the server did not start is closed over DevTools only when its command line names the account's profile (`cdp.close_browser`).
- An answer and the log never hold an email, a token or a path; a refused label is not logged.

`/health.chat_reuse` = `{enabled, cached_chats, reused, new, last_reason}`, plus `rollovers: {summary, full}` (as built, above; always present, both 0 until the first rollover).

## 5. Tool calls (OpenAI `tools` → Qwen text protocol) [T] test_tool_parsing, test_tools, test_tool_handling

- **Prompt** (prepended to the first system/developer message, or as a new system message):
  > Tool interface of this conversation: the calling application provides the functions listed below and runs them on its side. They are separate from the assistant's built-in tools, so a call is written in the reply text as a JSON object of this form: `{"tool_calls": [{"name": "TOOL_NAME", "arguments": {"param": "value"}}]}` / A reply may contain any number of calls. Each result arrives in a later message headed [Tool response: NAME (id=...)]. A reply that needs no function is plain text (Markdown is fine). / Available tools: a, b / Calls without parameters: `{"tool_calls": [{"name": "b", "arguments": {}}]}` / Parameter schemas (JSON Schema): {name: schema}

  Declarative on purpose: `qwen4-max` called an imperative version a "prompt injection" and answered without a call (live, 2026-12-17).
- **Refusal retry**: a new-chat turn with tools whose reply has no call and matches `tools.looks_like_tool_refusal` is sent again in a new chat, `QWEN_PROXY_REFUSAL_RETRIES` times (default 1, 0..3), chosen by `client.next_attempt`. Never for media, follow-ups or a client-chosen `conversation_id`, and never once anything was yielded (reasoning is held while a retry is possible). The last attempt's reply is returned as is, with `done.reusable` false when it refused. `/health.tool_refusals` = `{seen, retried, recovered}`.
- **Reminder**, appended to the prompt text of every turn that has tools: `[Tool format] To call tools (a, b), reply with {…}, listing one or more calls. Otherwise answer normally.` For weaker Qwen web models (Qwen 1–3, `qwen-plus` and `qwen-latest-series-invite-beta`, including variants), `payload.build_prompt` adds that the JSON starts on a new line and ends the reply, and each call has `name` and `arguments`, with even a single argument named inside `arguments`. When the exact tool `spawn_agent` is offered, the extra reminder specifies schema fields (naming `agent` and `task` only when declared) and listed enum values, separate objects with their own `arguments` in one `tool_calls` array for parallel calls, and no simulated results: the application supplies them later. This applies to both prompt styles and follow-ups, not to `qwen4-max` or Qwen Code.
- With tools present, content is buffered and parsed once at done. Without tools, content normally streams token by token; `QWEN_PROXY_MLX_REVIEW=all` buffers web text for review before delivery.
- **Parser** (`parse_tool_response`). It runs on the full reply and accepts:
  1. Qwen native markup `<tool_call><function=NAME><parameter=K>V</parameter></function></tool_call>`, where the outer tags are optional. The span includes the closing `</tool_call>`. Values are typed with the tool's JSON schema: `string` keeps the raw text minus ONE layout newline/space at each end; other types are parsed as JSON; an undeclared type is JSON if it parses, else text.
  2. The legacy history form `[Tool call: NAME] (id=X)\nArguments: {json}`.
  3. A whole reply that is a JSON list (code fences allowed).
  4. Any balanced `{…}` that is a `{"tool_calls":[…]}` wrapper, or a bare `{"name","arguments"}` object whose keys are a subset of name/tool/arguments/parameters/id/type/function, with a known name and dict arguments.

  Lenient JSON tolerates trailing commas (before any `]` or `}`) and one missing final `}`.

  Rules:
  - A JSON call must start a statement: line start, after `[`, `,` or `>`, or after a fence opener at the start of its line (```` ```json {...}``` ````). A mid-sentence example is skipped whole.
  - As built: a `{"tool_calls":[…]}` wrapper also counts when only whitespace (or a closing ```` ``` ````) follows it to the end of its line, even after prose on that line. qwen4-max wrote `…conventions: {"tool_calls": […]}, ]}` and it leaked as text (2026-12-17).
  - **Direct argument object**: `{"name":"lookup":{"query":"abc"}}` can be read as `{"name":"lookup","arguments":{"query":"abc"}}` only inside an unfenced `{"tool_calls":[…]}` wrapper starting at column zero and ending the reply, never inline after prose. The list must be intact and every call must match an offered tool's schema (known keys, required fields, types and enums). If the object could itself be one parameter, or any call fails the checks, the whole wrapper stays text.
  - As built: after parsing, anything left that looks like a call to an offered tool (`"name"/"tool"/"function": "NAME"`, `<function=NAME`, `[Tool call: NAME]`) is logged once per reply as a WARNING with the reason (mid-sentence, fenced example, trailing prose, not valid JSON) and a 160-char excerpt passed through `sse.redact`. Duplicates of a kept call are removed from the content too.
  - **Fenced example rule**: a code fence followed by more than 1000 chars of prose (call markup does not count as prose) is an example. Calls inside it are ignored, with a WARNING.
  - **Trailing-prose guard** (`PROSE_LIMIT`, 1000): measured per JSON call, after THAT call's end, not after the last call. A JSON call followed by more than 1000 chars of prose (call markup does not count) is treated as a quoted example and NOT executed, with a WARNING; every JSON call before it is dropped too, since prose after a call only grows towards the start. A real call at the tail still runs beside a dropped example earlier in the reply. Native calls are kept. Prose BEFORE a call never counts.
  - **Strings are data**: call markup or `{"tool_calls": …}` JSON inside a JSON string (a `write_file` content that documents the protocol, an example in an argument) is the argument's text, never a call, and does not count as a second envelope. So a tail envelope is parsed even when prose precedes it or its own arguments quote tool-call JSON. Intended rule while the parser is being reworked (2026-12-18): when it is unclear whether a call is the reply's tail call or a quoted example (substantial non-whitespace content follows it), it is not executed; an unattended client runs `write_file`/shell calls, so a missed call is the safe failure.
  - Unknown names are dropped. Duplicates (name+args) are removed. Order follows position.
  - Ids are `call_<uuid hex[:24]>` and unique across turns.
- **Local assistance** (off by default): only after the web tool parser fails, and only for a complete reply consisting solely of invalid tool-call JSON. Never send surrounding prose, fenced examples, partial calls or images. Mask argument values before requesting a punctuation repair on loopback. Accept only a structural edit that preserves the original names and values and passes tool validation. No invented tools, arguments or values. On rejection, timeout or an unavailable helper, keep the original text. Native Qwen Code calls do not use this parser.
- **Answer review** is independent of masked repair and requires explicit local opt-in. `suspicious` checks suspect tool-enabled replies with no parsed call; `all` also checks ordinary web text answers, delaying streaming. Send a bounded assistant text excerpt to the local model, not chat history or images. The excerpt may contain sensitive values. Classify leaked calls, simulated results and incomplete answers; a verdict is not proof. Only a high-confidence leak or simulated result with matching deterministic evidence permits replacing the answer with a fixed proxy warning. Never use generated review text to amend an answer or execute a call.
- **History rendering** for the next turn: §2.4 step 2.
- **Server mode** (`emit_tool_calls=True`): return the calls to the client; the server never executes them.
- **SDK mode** executes tools that carry a `url` (POST JSON by default, `method` overrides) and posts the result back as a follow-up in the same chat. Results over 30 000 chars are uploaded as a text file, with a 2 000-char inline preview. Up to 3 tries per follow-up on 429.

## 6. Qwen Projects (`projects.py`, `app._project_ref`) [T] test_projects, test_server_endpoints

- **Settings**:
  - `QWEN_PROJECT` = a name, created if missing.
  - `QWEN_PROJECT_ID` = a pinned existing id, never created; it beats a name.
  - `QWEN_PROJECT_HEADER=1` enables `X-Qwen-Project: name` and `model@name`.
  - `QWEN_PROJECT_FROM_PROMPT=1` reads the system prompt line `project directory: <dir>`.
  - `QWEN_PROJECT_MAP='dir=name;dir=name'`. Dirs are compared as forward slashes, no trailing slash, case-folded.
  - `QWEN_PROJECTS_ALLOWED=a,b` lists the header/suffix/prompt names that may be created.
- **Precedence**: header > `@suffix` > prompt > default.
  - A suffix without header routing enabled → 400 `project_routing_disabled`. A bare `@` → 400.
  - Prompt path: regex `\bproject directory:[ \t]*(`…`|"…"|'…'|\S+)` (case-insensitive). Strip trailing `.,;)]}>` and quotes. A mapped name may be created. Otherwise the basename is used, and it may be created only if it is in the allowed list.
  - Any ProjectError for a prompt-derived name falls back to the default project: INFO for not-found, WARNING otherwise. Header/suffix errors stay 400.
  - A name equal to `QWEN_PROJECT` resolves to the default, with its pinned id.
- **Registry**: key = (sha256(token), `name:`/`id:` + ref).
  - A cached id is fresh for 60 s, then re-checked with `GET /projects/{id}`; only Not_Found drops it. Recheck matters because Qwen silently accepts chats in deleted projects.
  - As built: the re-check runs in the background (`_recheck_later`, one per key at a time) and the request that started it uses the cached id, so after a deletion that turn, and any sent before the check answers, still goes to the deleted project; the next one resolves the name again. A failed check keeps the id, and the next request past the 60 s asks again.
  - A not-found, non-creatable name is cached negatively for 60 s.
  - One lock per event loop is shared by all names, so concurrent first requests create only one project.
  - Find by exact name in the list. Otherwise create, unless `len(projects) >= project_max_count` → `project_limit_reached`. If the create answer lacks an id, re-list to find it.
  - A name longer than 150 → error.
  - A project with an instruction or files → one WARNING, also in `/health.project.warning`, because Qwen applies them server-side to every chat.
- Resolution happens BEFORE any stream starts, so refusals are HTTP errors. It applies to chat, completions, images, and edits.

## 7. Settings and config (`user_config.py`, `server/config.py`) [T] test_cli_config

- **Precedence**: CLI flag > real env > `.env` found from the cwd upward > `~/.qwen-proxy/config.env` (`QWEN_PROXY_CONFIG` overrides the path) > default.
- `load_env` is idempotent and records each known key's source, for `config list --all`. The config file is loaded with `interpolate=False`.
- **Known settings**, as (key, kind, default):

| Key | Kind | Default |
|---|---|---|
| QWEN_API_KEY | secret | – |
| QWEN_TOKEN | secret (alias) | – |
| QWEN_PROXY_AUTO_LOGIN (as built) | str, soft | off; `off`, `google` or `password`: log a logged-out tab back in (`relogin.py`) |
| QWEN_PROXY_LOGIN_EMAIL, QWEN_PROXY_LOGIN_PASSWORD (as built) | secret | –; for `QWEN_PROXY_AUTO_LOGIN=password`; masked in logs (`eventlog.set_secrets`) |
| QWEN_HOST | | 127.0.0.1 |
| QWEN_PROXY_WIREGUARD | str | empty (disabled); RFC 1918 IPv4 host with explicit `/24` through `/32` for a second listener (§3.1), restart required |
| QWEN_PORT | int | 8090; 0-65535 (0: the system picks a free port); the next free port up to +100 when the default is busy, with a notice; an explicit `--port` is used as is; `serve` refuses a value out of range before it binds |
| QWEN_DEBUG | bool | |
| QWEN_PUBLIC_URL | | |
| QWEN_BROWSER | bool | 1 |
| QWEN_BROWSER_HEADLESS | bool | 0; captchas cannot be solved headless |
| QWEN_PROXY_DUMP_SSE | str | |
| QWEN_PROJECT, QWEN_PROJECT_ID | | |
| QWEN_PROJECT_HEADER, QWEN_PROJECT_FROM_PROMPT | bool | 0 |
| QWEN_PROJECT_MAP | map | |
| QWEN_PROJECTS_ALLOWED | list | |
| QWEN_PROXY_LIST_PROJECT_MODELS | bool | 1 |
| QWEN_PROXY_UI | bool | 1 |
| QWEN_REUSE_CHATS | bool | 1 |
| QWEN_PROXY_REASONING (as built) | bool | 1; `off` drops reasoning from /v1/chat/completions responses |
| QWEN_REUSE_MAX_CHARS | int | 1500000; 0 or more |
| QWEN_PROXY_ROLLOVER (as built) | str, soft | summary; summary or full |
| QWEN_PROXY_ROTATE, _ROTATE_ON, _ROTATE_CAPTCHA, _ROTATE_ORDER, _ROTATE_RETURN, _ROTATE_RESERVE (as built) | soft | on (`1`; a bad value is `0`) for the first, the others in the README's *Accounts* table (§4.1) |
| QWEN_PROXY_HANDOFF (as built) | str, soft | auto; auto, summarize or off (§4) |
| QWEN_CODE_MODE (as built) | str, soft | off; `off`, `explicit`, `prefer` or `fallback`: the Qwen Code route (`code/router.py`), decided in `app._code_turn` before the web login and project lookup. A streamed Qwen Code turn commits to SSE at the gateway's first event (a failure before it still goes to the web route as a plain turn), then relays reasoning live with `: keep-alive` every `HEARTBEAT_SECONDS` of silence, as on the web route. An empty reply (no content, no tool call) is asked again once, except after `finish_reason: length`; after that an automatic turn runs on the web route inside the same response (one `[DONE]`, one role chunk, the gateway's `id`/`model`) |
| QWEN_CODE_RESERVE (as built) | int, soft | 20; % of the weekly Agent limit kept for the user (0-100) |
| QWEN_CODE_MODELS (as built) | str, soft | qwen4-max,qwen3.8-max,qwen3.8-flash; `id` or `web-id=code-id`, comma-separated |
| QWEN_CODE_CACHE (as built) | bool, soft | 1; Qwen Code's `cache_control` markers on the system message and, on a streamed turn, the latest message (`code/backend.py cache_markers`); `off` sends the messages as they came |
| QWEN_CODE_DEDUPE (as built) | bool, soft | 0; `on` sends a `tool` message whose text (a string, or a list of plain text parts) is identical to an earlier tool result's in the same request and at least `DEDUPE_MIN` (2000) characters long as `[Same output as the earlier result of tool call ID (NAME), N characters, unchanged.]`, naming the first copy, only when the messages before it name that copy unambiguously (`_pointer`): its `tool_call_id` is on no other message before the repeat, exactly one assistant tool call before the first copy has that id (NAME is that call's), and ID and NAME are 1-120 characters of `[A-Za-z0-9_.:-]`; otherwise the repeat goes up whole (counted in `duplicate_chars`, not `deduped_chars`). `code/backend.py dedupe_tool_results`, run once per turn in `CodeRoute._dedupe` before the cache markers; the retry after an empty reply sends the same body. Only later copies change, and only from the messages before them, so every turn extends the last turn's messages exactly. `off` sends everything as before; both count `/health.code` `history_chars`, `duplicate_chars`, `deduped_chars` and the request record's `history`, for turns the gateway answered and that did not then go to the web route. A scan that fails (a bug) sends the turn as it came, uncounted, with one WARNING per process naming the exception type |
| QWEN_CODE_USER_AGENT (as built) | str | empty = `qwen-proxy/<version> (QwenCode-compatible; <platform>; <arch>)` |
| QWEN_PROXY_CAPTCHA_SOUND / _FOCUS | bool | 1 |
| QWEN_PROXY_NTFY_URL | secret | empty (disabled); full HTTPS topic URL for [ntfy alerts](../README.md#mobile-alerts-with-ntfy) when manual web verification is pending |
| QWEN_PROXY_NTFY_TARGET | str | `verify` (link to `/ui#verify`, or `/ui#verify/<account id>` for an added account, only with WireGuard, UI enabled and known port), `jump` (Jump Desktop web) or `none` (text only) |
| QWEN_PROXY_BLOCK_BACKOFF | int, soft | 300; local web cooldown in seconds after a verification block (§2.8) |
| QWEN_PROXY_CAPTCHA_SOLVE (as built) | bool | 0; drag the slider captcha once before calling a person |
| QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS (as built) | int | 1; 1-2 drags per slider captcha |
| QWEN_PROXY_MLX_MODE | str, soft | off; `off`, `external` (existing local OpenAI-compatible server, e.g. llama.cpp or MLX-VLM) or `managed` (Apple Silicon only) |
| QWEN_PROXY_MLX_PORT | int, soft | 8080; external server on `127.0.0.1` (1-65535) when `QWEN_PROXY_MLX_URL` is empty |
| QWEN_PROXY_MLX_URL | str, soft | empty; optional external HTTP or HTTPS endpoint (root, `/v1` or `/v1/chat/completions`), e.g. `http://127.0.0.1:8080/v1`. Only `localhost`, `127.0.0.1` or `[::1]`; no LAN or public hosts |
| QWEN_PROXY_MLX_MODEL_ID | str, soft | empty; optional external model ID or alias (e.g. `assistant-local`), otherwise the ID from `QWEN_PROXY_MLX_MODEL` |
| QWEN_PROXY_MLX_MODEL | str, soft | auto; `auto` (speed first) and `4b` select `mlx-community/Qwen3.5-4B-4bit`, `9b` selects `mlx-community/Qwen3.5-9B-4bit` |
| QWEN_PROXY_MLX_TIMEOUT | float, soft | 4; seconds per local model request (0.1-30) |
| QWEN_PROXY_MLX_AUTO_UPDATE | bool, soft | false; opt in to weekly managed MLX-VLM upgrades, checked at startup |
| QWEN_PROXY_MLX_REVIEW | str, soft | off; `off`, `suspicious` or `all` (§5) |
| QWEN_PROXY_MCP_CONFIG | | ~/.qwen-proxy/mcp.json |
| QWEN_PROXY_URL | | http://127.0.0.1:8090; unused legacy setting, kept for compatibility |
| QWEN_PROXY_MCP_MODEL | | qwen4-max; default model for `ask_qwen` and `qwen_agent` |
| QWEN_PROXY_MCP_TIMEOUT | int | 300; seconds per Qwen reply through `/mcp` (0 = no limit) |
| QWEN_PROXY_MCP_LOG_LEVEL | str, soft | INFO; unused legacy setting, kept for compatibility. Still accepts Python log levels, any case: DEBUG, INFO, WARNING, ERROR, CRITICAL, WARN, FATAL or NOTSET |
| QWEN_PROXY_BROWSER_PATH | str | auto; browser name or executable path (§2.7) |
| QWEN_CHROME | path | older name; `QWEN_PROXY_BROWSER_PATH` wins |
| QWEN_BROWSER_PROFILE | path | `~/.qwen/browser-profile`; relative paths use `config_dir()` (§2.7) |

- **Local assistance** (§5): a change on the dashboard, by this computer or a trusted WireGuard peer, is used at once (`MLX.follow`); one with `config set` at the next start. `QWEN_PROXY_MLX_MODE=managed` authorizes qwen-proxy to install MLX-VLM in a private virtual environment and download and load the selected weights, at once and at each start, without modifying the existing install; the dashboard asks first. `external` leaves installation, startup and updates to the operator. An explicit URL overrides `QWEN_PROXY_MLX_PORT` and selects the standard OpenAI Chat Completions request body without MLX's `enable_thinking` field. No endpoint credentials are sent. See [setup](../README.md#local-assistance).
- **Validation**:
  - Keys are uppercased and must match `[A-Z_][A-Z0-9_]*`. Values are one line.
  - Unknown keys are refused without `--force`.
  - bool accepts 1/0/true/false/yes/no/on/off and is stored as 1/0. int must parse. A map item needs `=`.
  - As built: a setting's `SettingSpec.choices` (compared case-insensitively; a bool as 1/0) and `minimum`/`maximum` are
    checked by `check_value` after its own `check`, so `config set`, `POST /ui/api/settings` and server start refuse the
    same values (`docs/DASHBOARD.md` lists them per setting). Ranges: `QWEN_PORT` 0-65535, `QWEN_PROXY_VIDEO_TIMEOUT`
    (0 = 600 s), `QWEN_PROXY_STALL_TIMEOUT` 0-3600 s (0 = off), `QWEN_PROXY_MCP_TIMEOUT` (0 = no limit), `QWEN_REUSE_MAX_CHARS`, `QWEN_PROXY_BACKOFF`,
    `QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MAX_PER_MINUTE` and `QWEN_PROXY_REFUSAL_RETRIES` 0 or more,
    `QWEN_CODE_RESERVE` 0-100. Every value these settings took before the ranges came in still works: at server start
    a refused stored `QWEN_PROXY_BACKOFF` or `QWEN_REUSE_MAX_CHARS` (a negative number, which turned them off) is
    logged and replaced by 0, which does the same. Messages read `KEY: must be from 0 to 3600 s`,
    `KEY: must be 0 or more`, `KEY: must be one of a, b`.
  - As built: `QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MIN_INTERVAL` (decimal seconds, 0-3600, default 1.0), `QWEN_PROXY_NEWCHAT_JITTER` (decimal seconds, 0-60, default 1.0), `QWEN_PROXY_MAX_PER_MINUTE` (default 0 = no cap), `QWEN_PROXY_ACCOUNT_GAP` (decimal seconds, 0-60, default 0.5), `QWEN_PROXY_ACTIVITY` (0-60 a minute, default 4), `QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS` (1-2, default 1), `QWEN_PROXY_REFUSAL_RETRIES` and `QWEN_PROXY_REFUSAL_UNDO` are soft: a value that does not parse, or a negative number, is logged at WARNING when settings load and the default is used; `config set` still refuses it.
- **Storage**: `KEY='value'`, single-quoted, dotenv-compatible: `\` is doubled only before `\`, `'` or the end of the value, and `'` is escaped. Rewrite in place, keep other lines, header comment on create.
- **Record of sends** (as built 2026-12-23; `send_log.py`, `QWEN_PROXY_SEND_LOG`, default 1) [T] test_send_log: `sends.db` (SQLite, format 1) next to `config.env`, tables `sends`, `limits` and `uploads`.
  - Send `kind`: `turn`, `retry` (the same model again), `move` (the same model on another account of the group), `backup` (another model or route), `resend` (the transport posted the turn again: the browser after a captcha or a lost page, the Qwen Code route after a 401 or without its cache markers), `summary` (rollover), `speech` and `voice` (the two requests of text to speech). `accepted`: 1 part of a reply came, 0 Qwen refused, null unknown (a timeout, a cut connection, a client that left before the first event). The row is written when the request goes out and again when it ends, so `outcome` null is a send whose process died.
  - Limit `kind`: `model`, `chat`, `upload`, `code_quota`, `code_rate`, `captcha`, `block`. The episode ends with the first accepted send (or upload) that started after its last refusal. A refusal more than an hour after the stated reset, or 25 hours after the last refusal when none was stated, is a new one. A plain web 429 is an outcome, not a limit. The audio of a reply (`voice`) ends only `captcha` and `block`. An episode last seen more than a minute in the future was met before the clock was set back, and ends with the next accepted send. Sends under `api-key` (many logins) have no episodes. The size limit drops no open episode, the 180 days do.
  - Not sends: creating or renaming a chat, uploads (own table), reading models or usage, polling a video, stopping an answer, `warmup` and `QWEN_PROXY_ACTIVITY`.
- **Masking**: secrets (setting kind secret, or a key matching KEY|TOKEN|SECRET|PASSWORD) show as `***` plus the last 4 chars when longer than 12, else `***`; a key with PASSWORD in it and the ntfy topic URL always as `***`.
- **Live apply**: dashboard saves update the running settings, including phone alerts and the local model, unless a higher source wins or the setting is in `restarting.AT_START` (including the browser and WireGuard). File edits need a restart.

## 8. CLI (`qwen-proxy`)

```
qwen-proxy [serve] [--host 127.0.0.1] [--wireguard IP/PREFIX] [--port N] [--no-captcha-sound] [--no-captcha-focus]
           [--project NAME] [--project-id ID] [--[no-]project-from-prompt] [--[no-]project-header]
           [--projects-allowed A,B] [--project-map 'DIR=NAME;...'] [--log-level LEVEL] [--no-ui]
qwen-proxy config set KEY VALUE [--force] | unset KEY | list [--all] | path | import-portal [--dry-run] [--overwrite]
qwen-proxy mcp [--mcp-config PATH] list | add NAME [--env K=V]... [--timeout S] [--disabled] (-- CMD ARGS... | --url URL [--header K=V]... [--sse])
              | remove NAME | enable NAME | disable NAME | tools NAME [--timeout 20] | path
              | import claude [NAMES...] [--all] [--project DIR]... [--dry-run]
qwen-proxy warmup [--browser PATH]  # attach on 9222 or launch a visible browser; open chat.qwen.ai
qwen-proxy accounts list | add browser LABEL | add code LABEL | login ID | rename ID LABEL | enable ID | disable ID | remove ID  # docs/ACCOUNTS.md; add browser and login wait for the sign-in in a terminal (warmup.LOGIN_WAIT)
qwen-proxy accounts group list | add NAME | remove NAME | use NAME ACCOUNT... | drop ACCOUNT | projects NAME [PROJECT...] | rest NAME [--off]
qwen-proxy notify-test             # send one test alert to the configured ntfy topic
qwen-proxy chats list | prune | retitle [--older-than AGE] [--dry-run] [--yes] | forget ID... | path
qwen-proxy usage history [--days N] [--json]  # what sends.db holds, per account and model (§7); no request
qwen-proxy update [--check]  # what is installed, what is new, and the line that updates it, with this Python's path; installs nothing
qwen-proxy live-check CHECK [options]  # docs/LIVE_TEST.md; every argument goes to live_check.main
```
- Headless is the only mode: run uvicorn on the main thread; Ctrl+C stops it. Lifespan shutdown writes the records of chats and sends first (`RECORDS_SECONDS`, 1.5 s at most, on daemon threads: a disk that hangs delays nothing further), then closes everything at once (the browser transport and a Chrome we launched, the added accounts, Qwen Code) in `SHUTDOWN_SECONDS` (6.5 s) at most: the tray ends the process 15 s after it asked. Under the tray, replies still running get 2 s first (`cli.STOP_REPLIES_SECONDS`). A Qwen Code token refresh that is not answered in 4 s is given up; a pair that has arrived is always saved. What closing changed is written last (1 s at most). A thread that is still stuck after that does not keep the process: `serve` ends it 1.5 s later (`ending.py`, exit code 1). `chats.json` is replaced whole, so a write that is cut off leaves the old file. `GET /ui/api/control` and `POST /ui/api/control/restart` (`server/control_api.py`, `restarting.py`) let the dashboard ask the tray app for its ordinary Restart; when that start, or one of the app's own after one that worked, fails, the app puts back the settings it brought in that can be the cause ([DASHBOARD.md](DASHBOARD.md#read-routes)).
- At startup, show the default model, the Web UI (`/ui` when enabled), the OpenAI base URL (`/v1`), `/v1/models` and `/v1/chat/completions`. The `MCP (HTTP)` line shows the local `/mcp` URL (§3.1) or why it is unavailable. With the second listener enabled, the `WireGuard` line gives its private address, actual port and available paths.
- `qwen-proxy --wireguard 10.77.0.5/24` adds the private listener for this run. `qwen-proxy config set QWEN_PROXY_WIREGUARD 10.77.0.5/24` saves it for the next start (§3.1). `QWEN_HOST` must be a literal loopback IP. `serve` binds the primary socket first, then the private address on the chosen port. A port that is taken on either stops startup; a private address that is not there yet is waited for (§3.1). Under the tray app, a new address that is missing while the one of the last start is there is put back, or the phone would lose the page.
- Routine console logs are off by default. See the dashboard's **Logs** tab, or enable console diagnostics with `--log-level info` or `QWEN_DEBUG=1`.
- Project flags override every source for this run. `--project` clears QWEN_PROJECT_ID, and vice versa. Booleans are stored as 1/0.
- **`config list --all`**: one line per known setting, `KEY  value  [source]`. `set`/`unset` print a note when a higher source (env, .env) overrides the stored value, and "takes effect the next time qwen-proxy starts".
- **`mcp`** (`mcp_config.py`) [T] test_mcp_config, test_cli_config:
  - `list` columns: name, transport (stdio/http/sse), on/off, auto-approve count, "all tools" or "N allowed", command or URL.
  - `add` takes exactly one of `--url` or `-- cmd`. It replaces a server with the same name, validates, and writes atomically (mkstemp in the same dir + os.replace).
  - The writer keeps unknown keys and other top-level keys. It rewrites managed keys and drops ones that no longer apply (`url` on a stdio entry). SSE is stored as `"type":"sse"`. Existing type/transport values are kept when they still match.
  - `tools` starts the server and lists its tools, flagged `A` (auto-approved) and `-` (not in allowedTools).
  - `import claude` sources, in order:
    1. `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json`): user `mcpServers`, then every `projects.<dir>.mcpServers`
    2. `.mcp.json` in the cwd and each `--project`
    3. Claude Desktop config (`%APPDATA%\Claude\claude_desktop_config.json` plus the MS Store `Packages/Claude_*` glob on Windows, `~/Library/Application Support/Claude/` on macOS, `~/.config/Claude/` on Linux)
  - Import status, in order: `self` (recursion guard, §9) > same name in our config (`duplicate` if the same server, else `conflict`) > same command+args or URL under another name (`duplicate`) > same name from an earlier source. Marks are `+ = ! x`.
  - In a TTY the user picks by number or name, and `all` takes every new one. Without a TTY: name the servers or pass `--all`; otherwise exit 2, or 0 with `--dry-run`.
  - Values are copied verbatim (`${VAR}` included). Claude's autoApprove/alwaysAllow are NOT copied.
  - The first importable candidate per name wins, re-checked against the file.
- **[Live check](DASHBOARD.md#live-check)**: Start a check under Overview → Checks → Live check. The dashboard and `qwen-proxy live-check` share a lock; only one check can run at a time. The report is separate from private directions. Only the CLI saves a private transcript.
- **Chat history** (`chat_log.ChatLog`) [T] test_chat_history, test_chat_log, test_shutdown. The server starts reading `chats.json` at startup. Account selection waits for that first read, not later writes, for a project or a possible continuation (`conversation_id`, `parent_id` or a previous assistant reply). A new request without a project can still run when the chat list is unavailable. A list refresh or removal waits up to 5 s per disk operation; a timeout or disk error gives `503 chats_unavailable`, not an empty list. Check the list before retrying: a late write goes on. If the account itself was already removed, the answer instead says what could not be forgotten.
  - The event loop owns the live records and running marks. One daemon reads and writes copies in order. The loop takes each result before starting another, keeping newer changes. A failed write logs a warning and leaves the changes for the next change or shutdown. The CLI still writes synchronously. The server and commands hold an OS lock on `chats.json.lock` through read, merge and replacement. Touching a chat never puts it back after Forget, changes its login or overwrites a title from another process. Running marks are local to this server.
- **Chat titles** (as built; `client._title_once`, `chat_log.title_source` / `chat_title`, `context_blocks`) [T] test_chat_title_sources, test_chat_titles:
  - Every chat the client creates is renamed exactly once (`POST /api/v2/chats/{id}` `{"title"}`; success is `{success:true, data:{status:true}}`, and `data.status:false` counts as a failure): after its first turn, or, for a chat the request leaves (a refusal re-sent in a new chat, a rejected turn moved, a failure, the chat limit), when the request ends. A failed rename is a WARNING with the status; the request never fails for it.
  - `{first}` is a sentence of the newest user message with words of the person's own (older ones when the newest has none; never a system prompt): `context_blocks.split_text` takes out bracketed harness headers with the block each introduces (`MACHINE_HEADERS`, any header of 3+ words, a bare `[tag]` line; `USER_HEADERS` such as `[Mid-run message from the user]` lose only the header), context XML elements and metadata lines (`METADATA_LINES`), plus `QWEN_PROXY_TITLE_SKIP` regexes (`;;`, case-insensitive). `request_sentence` strips fences and markdown and prefers, from the last paragraph back, a sentence ending in `?` or starting like a request (`REQUEST_STARTS`, Chinese markers). Titles are cut at a word to 100 characters. Nothing usable: `<project>: chat at HH:MM`.
  - The record (`chats.json`) keeps that sentence as `title_source` (at most 200 characters). On **Qwen chats**, **Preview titles** uses the local record, not the current title at Qwen. Confirming can overwrite remote edits. The dashboard skips records without `title_source` or a confirmed owner and checks the original login before renaming. The CLI selects by account, not owner: `chats retitle` re-titles recorded chats of the default browser or configured API key whose title is empty, `Untitled chat` or starts with `[`, a second apart, after a y/N prompt (`--yes`; no terminal and no `--yes` = exit 2); records without `title_source` are skipped and counted.
- **Chats used since they were chosen** (as built; `chats.delete_chats(unused=)`, `Transport.fetch_json(before_send=)`, `ChatLog.running`) [T] test_prune_used_since. `POST /ui/api/chats/prune` with `older_than` deletes a chat only if it is still that old when the request leaves:
  - `before_send` is called right before every send, after the waits for a login, baxia, a back-off or a captcha. It awaits a fresh read and checks the running marks afterwards; when a chat was used since, nothing is sent, and the batch goes out again without it. The one-by-one deletions look before each one.
  - A request with `before_send` that a captcha parks in the page is aborted before the wait and sent anew after it, because the page sends a parked request by itself as soon as the captcha is solved ([–]: that baxia does not send an aborted one is read from `fetch`, not tried live). Without `before_send` it stays parked, as before.
  - `last_used` is written when a turn ends, so `QwenClient.create_chat` marks the chat it continues, and one it makes, as running until it ends; a running one counts as used. A request that names its chat (`conversation_id`) holds it from the moment its body is read until its response is over, failed or given up (`eventlog.hold`), so also while it waits for its login or project.
  - This check also runs for selected chats (without an age test), older callers without `account`, and `qwen-proxy chats prune`. Running marks belong to this process only.
- **Chats of several accounts** (as built; `server/chat_accounts.py`, `browser.RUNNING_ONLY`) [T] test_chat_accounts, test_chat_owner. A record names the account that made its chat, and only that account's login deletes it:
  - A prune is for one account; a chat of another one refuses the whole request. `ChatRecord.owner` is the fingerprint of the login Qwen confirmed at creation. Unknown then (including older records): keep it; do not fill it in later. A failed check for the record never refuses an ordinary chat.
  - Even on the default account the browser asks Qwen after every wait and checks a random tag for that token in the same JS call that starts the fetch. At creation a mismatch leaves no owner; on deletion (including GET to check for a gone chat) it stops the run. An added account also needs the login already confirmed for it. For an API key, ask with the actual access token; the whole prune uses that same bearer.
  - `RUNNING_ONLY` (a context variable) makes `BrowserTransport._ensure` raise `ChromeNotRunning` instead of launching, and skips renewal and auto-login of the tab.
  - A captcha, a limit, a refused or another login end the run of that account; the page goes on with the next.
- **Dropped from qwen-portal**: the TUI, the line REPL (`-i/--plain`), `--menu` and the agent launchers (`--gemini --cursor --qwen --opencode --aider --openai`), and `--no-server`.

## 9. MCP client + agent loop (`agent.py`) [T] test_agent, test_mcp_server

- **Config** for third-party servers: `QWEN_PROXY_MCP_CONFIG` or `~/.qwen-proxy/mcp.json`. `qwen-proxy mcp --mcp-config PATH` overrides the path for that CLI invocation only. No file = no tools. The file needs an `mcpServers` object; anything else is a ConfigError.
- **Server entry**: `command`, `args`, `env`, `cwd` (stdio) | `url`, `headers` (streamable HTTP; `type`/`transport: "sse"` = legacy HTTP+SSE), plus `allowedTools`, `autoApprove`, `disabled`, `timeout` (s, default 120).
  - Bad entries are skipped with an error; `disabled` entries are skipped.
  - `${VAR}` and `${VAR:-default}` are expanded at start in command/args/env/cwd/url/headers. An unset variable without a default stays literal, with a warning.
- **Recursion guard** (`self_reason`): reject an outbound HTTP URL pointing back to `/mcp` or `/mcp/` on the proxy's port at either loopback or the configured WireGuard address. For stdio, `is_self_command` checks only the program position:
  - the command basename without .exe/.cmd/.bat/.py and without version pins/extras
  - a launcher's package (uvx/pipx/npx/bunx/pnpx: the first non-flag arg, skipping run/tool/exec/dlx and value flags such as `--from` and `--spec`)
  - python*/py `-m module` or the first script arg (`-X`/`-W` values skipped; `-c` stops the check)
  - a path ending `qwen_proxy/mcp_server.py`

  It matches the legacy MCP commands, modules and scripts of both qwen-proxy and qwen-portal. Other args never match. [T] test_agent::test_recursion_guard_*.
- **Manager**:
  - One asyncio owner task per server enters the SDK context (`stdio_client` / `streamable_http_client` / `sse_client` + `ClientSession.initialize`), lists the tools, then waits for close. The SDK's anyio contexts must exit in the task that entered them.
  - Connect timeout is 30 s. One failing server only marks its own state as error (FileNotFoundError → "command not found: X").
  - Tools are exposed as `server__tool`, with `[^A-Za-z0-9_-]` replaced by `_` and capped at 64 chars. They are filtered by allowedTools (raw or namespaced names); autoApprove marks them.
  - `call()` has a per-server timeout. Results: text parts joined; a resource's text or `[resource uri]`; other parts `[type content mime]`; no parts → structuredContent JSON.
  - Server stderr goes to `mcp-servers.log` next to the config. Close waits up to 10 s, then cancels.
  - Supports SDK v1 (≥1.27) and v2: v2 uses snake_case fields, v1 camelCase.
- **Loop** (`Agent.run`):
  - Each step POSTs `{model, messages, stream:false, tools}` to `/v1/chat/completions`.
  - No tool_calls → final (an empty answer is an error).
  - Otherwise append the assistant message with tool_calls. For each call: parse its args (invalid → bad_arguments), check for an unknown tool (the result lists the available tools), then decide:
    - name in the session's "always" set → always
    - is_auto → auto (`qwen_agent` uses only `ToolInfo.auto_approve`)
    - no approver → not_allowed
    - else ask: run / deny / always
  - Execute approved calls. Results go back as `role:"tool"` messages, truncated at 20 000 chars with a `[... truncated: showing X of Y characters]` note.
  - The denied text and not-allowed text are quoted in `agent.py:DENIED/NOT_ALLOWED`.
  - Stop on final, on `max_steps` (default 10), or on an llm error.
  - Without an approver, ONLY auto tools are offered.
  - More than 60 tools offered → one WARNING.
- Events (`on_event`): llm, text, call, result, final. Each call is recorded as `name(args≤120) - decision, N chars, T s, error`.

## 10. MCP server for other agents (`mcp/http.py`, `mcp/server.py`) [T] test_mcp_http, test_mcp_server

- **Streamable HTTP only**: start `qwen-proxy` with the `[mcp]` extra installed and give the local agent the `MCP (HTTP)` URL printed at startup (§3.1). The server owns the MCP session manager for its lifetime. No separate process or port.
- **Stateless endpoint**: `POST /mcp` without a redirect or session id. No standalone GET stream or session deletion (405). Only local clients and, on the optional private listener, peers in the configured CIDR (§3.1) may connect. Forwarded requests and foreign origins are refused (403), even if the OpenAI API permits that origin.
- **Settings**: the tools call `/v1` on the proxy's own loopback address and port. `QWEN_PROXY_MCP_MODEL` supplies the default model and `QWEN_PROXY_MCP_TIMEOUT` the timeout per chat reply (§7). The dashboard's MCP tab configures third-party servers (§9), not this endpoint. `qwen_agent` offers only tools approved by `autoApprove` in the proxy's MCP config.
- **Tools**:
  - `ask_qwen(prompt, system?, model?, thinking=false, search=false, include_reasoning=false)`:
    - Model id = base + `-search`? + `-thinking`?, never doubled; suffixes in the given id are parsed.
    - Check against `/v1/models` (cached 60 s, 20 s timeout). An unknown model → a tool error listing the base models. An unreachable catalog → send unchecked.
    - A single non-stream chat. With include_reasoning: `## Qwen reasoning\n\n…\n\n## Qwen answer\n\n…`.
  - `list_qwen_models()`: base ids (variants dropped), the default marked `(default)`, a note when the default is missing (not logged in), and a hint about the flags.
  - `qwen_agent(task, system?, model?, max_steps 1..50 = 10, servers?)`: §9 without an approver. It is an error when there is no config, the config is invalid, `servers` names an unknown server, no runnable tool exists (the message includes a per-server report), or the run stops without an answer.
    - Output: `answer\n\n## Tool calls (N, S step(s))\n<log>\nTools Qwen could run: …\n[Not allowed without approval (hidden from Qwen): …]\n[Servers not used: …]`.
- **Error texts for the calling agent** (`explain`): hard block, captcha, 401, 429, 504, unreachable proxy (start `qwen-proxy`), client timeout (check for a captcha, retry or raise `QWEN_PROXY_MCP_TIMEOUT`).

## 11. Python SDK (optional lane)
qwen-portal exports `Generative`, `Conversation`, `Image`, `ImageEdit`, `Video`, `TTS`, `create_chat`, `fetch_models`, `upload`, `resolve_files`, and the WAF helpers.
- `create_chat` events: `{type: content|reasoning|usage|image|image_done|tool_calls|done}`. `done` carries `conversation_id`, `parent_id` and `reusable`.
- `Conversation` keeps `conversation_id`/`parent_id` across sends.
- Video without a token and with no URLs → an error ("t2v disabled for guests").
- `auth.py` (OAuth device flow against `chat.qwen.ai/api/v1/oauth2/*`, client_id `f0304373b74a44d2b584a3fb70ca9e56`, creds in `~/.qwen/oauth_creds.json`) is used by NOTHING in the server or CLI. **Recommend dropping it.**
- Decide whether qwen-proxy ships an SDK at all. The server needs only an internal `QwenClient` (`create_chat` + `fetch_models` + upload).

## 12. Existing tests: what to port as spec

Port the behaviour each test asserts. Counts are `def test_` per file.

**Port as behaviour spec (high value):**
- `test_v2_protocol` (21): A/B responses, cumulative thinking summary, index-0 choices, image phases.
- `test_tool_parsing` (26): every parser rule in §5. This is the most important table to port. Use `_scratch/review_r4/` for the parser behaviour table.
- `test_chat_reuse` (17): §4 match reasons, follow-up shape, tool_calls held until done, rejection fallback.
- `test_projects` (48): §6 registry, recheck, negative cache, limits, precedence.
- `test_server_endpoints` (42): status/code mapping, preflight vs. SSE error, heartbeat, role chunk, `/health` keys, CDP reconnect via a fake DevTools socket (a good harness idea), dump redaction.
- `test_browser_transport` (22): the refresh nonce/cookie injection, result cleanup, retry-once rules, no re-send after a parked captcha.
- `test_apikey` (10): key forms, refresh timing, LRU.
- `test_agent` (24): loop decisions, truncation, recursion guard cases, manager with an injected fake connect.
- `test_mcp_server` (27): port the model id flags, catalog checks and error texts. Test the integrated `/mcp` round trip in `test_mcp_http` (§10).
- `test_mcp_config` (18): round-trip keeping unknown keys, import statuses and source order.
- `test_cli_config` (20): config precedence, quoting, masking, project flags.
- `test_shutdown` (8): server stop closes the browser; leftover sessions are closed at exit.
- `test_notify` (25): only the CaptchaState and toggle parts. The Win32 focus parts are platform detail.
- `test_reasoning_effort` (13): the exact feature_config shapes.
- `test_sse_stream` (8): SSE framing.
- `test_special_modes` (1): suffix parsing.
- `test_tool_handling` (13): the 429/401 retry semantics, emit_tool_calls, large-result upload.
- `test_midtoken` (3): rotation after 100 uses, a single fetch under concurrency.
- `test_tts` (10): payload, URL, WAV header.

**Golden vectors, not implementation:**
- `test_cookies` (8), `test_bxua` (6), `test_fingerprint` (4). They pin field layout and determinism. Capture a few (fixed random seed and time) → (ssxmod_itna, bx-ua) pairs as fixtures, so the encoder is pinned to known-good values.

**Out of scope (do not port):**
- `test_imports` (20): the SDK surface of qwen-portal. Port only if the SDK is kept.
- `test_auth_lock` (4): the OAuth file lock (auth.py, to be dropped).
- `test_tools` (7): duplicates `test_tool_parsing`.
- `test_cdp` (4): keep the idea (concurrent calls each get their own reply; a failed launch terminates the process) and drop the rest.
- `test_baxia` (2): covered by the §2.8 behaviour.
- `test_tui` (34) and most of `test_cli_repl` (43): TUI/REPL. Keep only the choose-mode and pick_port behaviour, which becomes headless-only.

**Nothing currently tests:**
- the OSS V4 signature
- the LZ encoder against a real Qwen-accepted value
- whether the HTTP transport passes the live WAF
- the in-page streaming JS against real Chrome (tests use a fake DevTools socket)
- Win32/macOS window focus
- the real captcha DOM selectors
- the TTS audio format (24 kHz is an assumption)

## 13. Module layout and lanes

```
qwen_proxy/
  __init__.py          version only (plus the SDK re-exports if lane H ships)
  errors.py            QwenError hierarchy + ProjectError codes (shared contract; written FIRST)
  contracts.py         Transport protocol + event TypedDicts (shared contract; written FIRST)
  waf/fingerprint.py  waf/ssxmod.py  waf/bxua.py  waf/midtoken.py   (lane A)
  cdp.py  browser.py  captcha.py  notify.py                          (lane B)
  sse.py  payload.py  client.py  upload.py  tts.py  http_transport.py (lane C)
  tools.py             tool prompt + parser + history rendering      (lane D)
  apikey.py  projects.py  chat_cache.py                              (lane E)
  server/app.py  server/settings.py  server/errors.py                (lane F)
  settings_store.py  cli.py  migrate.py  warmup.py                   (lane G)
  mcp/config.py  mcp/manager.py  mcp/agent.py  mcp/server.py  mcp/http.py (lane H)
  sdk.py (optional)                                                  (lane I)
```

**Step 0 (one agent, short):** `errors.py`, `contracts.py`, `pyproject.toml`, and the test harness (conftest that points `QWEN_PROXY_CONFIG` at a missing file). The contracts:
- `Transport`: `fetch_json(path, payload, method, token) -> dict` (`{success,…}` or `{success:false,status,raw}`); `create_chat(model, chat_type, chat_mode, token, project_id) -> id`; `stream_completion(chat_id, payload, token) -> AsyncIterator[str]`; `logged_in(*, relogin=False) -> bool`; `refresh_tokens(refresh) -> dict`; `close()`.
- Events: `{type, data}` as in §11.
- Every lane codes against these, so the lanes are file-disjoint and can start at once.

| Lane | Files | Public API used by others | Tests to write (from §12) | Waits for |
|---|---|---|---|---|
| A WAF artefacts | waf/* | `fingerprint()`, `ssxmod_cookies()`, `bx_ua()`, `MidToken.attach(headers)` | golden vectors, midtoken | 0 |
| B Browser | cdp.py, browser.py, captcha.py, notify.py | `BrowserTransport` (implements Transport), `CAPTCHA.snapshot()`, `set_sound/focus` | browser_transport, notify/captcha, fake-DevTools reconnect | 0 |
| C Qwen client | sse.py, payload.py, client.py, upload.py, tts.py, http_transport.py | `create_chat(...)`, `fetch_models`, `get_transport()/close_transport()`, `upload` | v2_protocol, sse, reasoning_effort, tool_handling retry, tts | 0 (A and B only through contracts; integration after A, B, D) |
| D Tools | tools.py | `inject_tools`, `tool_reminder`, `render_history`, `parse_tool_calls` | tool_parsing | 0 (pure) |
| E State | apikey.py, projects.py, chat_cache.py | `get_api_key`, `looks_like_api_key`, `PROJECTS.ensure`, `CACHE.chat` | apikey, projects, chat_reuse | 0 (fake create_chat/transport) |
| F Server | server/* | FastAPI `app` | server_endpoints | contracts; integration after C and E |
| G CLI/config | settings_store.py, cli.py, migrate.py, warmup.py | `load_env`, settings registry, `main` | cli_config, shutdown, migration | 0; runs F's app by import string |
| H MCP | mcp/* | `McpEndpoint` at `/mcp`, `Agent`, `McpManager`, MCP config editing for G's `mcp` subcommand | agent, mcp_server, mcp_http, mcp_config | 0; integrate `/mcp` with F's app |
| I SDK (optional) | sdk.py | `Conversation`, `Generative`, … | imports-style | C |

The integration pass (one agent, after all lanes): wire C↔A/B/D, F↔C/E, run the whole suite, then one live smoke test (§15).

## 14. Headless packaging

**qwen-portal today:**
- `pip install qwen-portal` pulls `aiohttp, pycryptodome, fastapi, uvicorn[standard], python-multipart, python-dotenv`.
- Extras: `tui` = textual, `mcp` = mcp>=1.27, `dev`.
- Scripts: `qwen-portal`, `qwen-portal-warmup`, `qwen-portal-mcp`.
- `cli.py` imports only `notify`, `user_config` and `models` at module level. `tui` is imported lazily, only in terminal mode, and imports cleanly without textual.
- Verified with textual blocked at import: `cli`, `server.app` and `mcp_server` all import, and neither textual nor `qwen_portal.tui` is loaded. `choose_mode(--headless)` → headless, and a non-TTY defaults to headless.
- So `qwen-portal --headless` works without textual. Uvicorn was not actually started in that probe.

**qwen-proxy:**
- Base deps: `aiohttp, fastapi, uvicorn[standard], python-multipart, python-dotenv`.
- Move `pycryptodome` to an `http` extra, or use `cryptography`, since bx-ua is needed only by the HTTP transport. NOTE: uploads/TTS currently use that path too; see §2.3.
- Extras: `mcp = ["mcp>=1.27"]`, `dev`. No `tui`.
- Script: `qwen-proxy = qwen_proxy.cli:main`.
- `qwen-proxy` with no subcommand runs the server.

## 15. Hard-to-verify parts (need live Qwen)
| Area | Why risky | How to verify |
|---|---|---|
| Token refresh via CDP Fetch interception | It depends on auth.qwen.ai's cookie-only refresh and the WAF; tests use fakes | Live: a key with an expired access token → one request succeeds; check the refresh happened in the log. |
| Captcha (baxia) | DOM ids (`aliyunCaptcha-img`, `baxia-dialog-content`, `waf_nc_block`) are Qwen's, and can change; the challenge appears on demand only | Use a fresh profile (that triggers it), then check `/health.captcha` pending→solved. |
| bx-ua / fingerprint / ssxmod / midtoken | The forged path is likely blocked by the 2026 WAF; nothing checks it live | Decide whether to keep `QWEN_BROWSER=0` at all. If kept, run a live probe. |
| Uploads/OSS, TTS | They always use aiohttp, never the browser; the OSS signature is untested | Live upload of an image edit, and TTS of one reply. |
| File attachments (§3.5) | Tests fake getstsToken, OSS and the parse; whether Qwen takes each document type this way, whether a chat file needs the parse at all, the parse status shape, and what the model sees of a PDF/Office file are unverified; so are what Qwen does with more than 5 documents or 5 images in one message, and whether it reads a text/plain upload in a legacy encoding | Live, on a test instance: one PDF, DOCX, XLSX, PPTX, MD and CSV each; ask for a line only the file holds. Then one message with 6 PDFs (does `chat/completions` refuse it, or drop some?) and a Windows-1252 CSV. |
| In-page streaming | Real Chrome reader behaviour, abort, 60 s idle | A live long reply, and a cancel mid-stream. |
| SSE shapes | Qwen changes them (phase/summary/A-B); FE_VERSION is stale | Capture dumps with `QWEN_PROXY_DUMP_SSE`, and keep them as fixtures. |
| Projects | A deleted project silently accepts chats | Covered by recheck. Live: create/delete per the memory note. |

## 16. Migration from qwen-portal

| Old | New |
|---|---|
| `~/.qwen-portal/config.env` | `~/.qwen-proxy/config.env` |
| `~/.qwen-portal/mcp.json` | `~/.qwen-proxy/mcp.json` |
| `QWEN_PORTAL_*` (CONFIG, DUMP_SSE, CAPTCHA_SOUND, CAPTCHA_FOCUS, MCP_CONFIG, URL, MCP_MODEL, MCP_TIMEOUT, MCP_LOG_LEVEL) | `QWEN_PROXY_*`, same suffix |
| `QWEN_*` (API_KEY, TOKEN, PORT, HOST, BROWSER*, PROJECT*, REUSE_*, CHROME, BROWSER_PROFILE) | unchanged |
| `qwen-portal --headless` | `qwen-proxy` |
| `qwen-portal-mcp` | [Streamable HTTP at `/mcp`](../README.md#use-qwen-from-other-agents) |
| `qwen-portal-warmup` | `qwen-proxy warmup` |
| Default Chrome profile `~/.qwen/browser-profile` | unchanged; see §2.7 for relative paths |

**Recommendation: a one-time import, not a silent fallback.** Add `qwen-proxy config import-portal [--dry-run] [--overwrite]`. It:
1. Copies `~/.qwen-portal/config.env` keys into `~/.qwen-proxy/config.env`, renaming `QWEN_PORTAL_*` to `QWEN_PROXY_*`, skipping keys already set unless `--overwrite`, and keeping the values verbatim.
2. Copies `~/.qwen-portal/mcp.json` to `~/.qwen-proxy/mcp.json` if the target is missing. Otherwise it merges with the same statuses as `mcp import claude`. Entries that run `qwen-portal-mcp` are flagged `self`.
3. Prints what it did and never deletes the old files.

At startup, if `~/.qwen-proxy/` is missing and `~/.qwen-portal/` exists, log ONE hint: "run `qwen-proxy config import-portal`".

Why not a silent fallback: two live config sources make the precedence (§7) ambiguous, and `config list --all` could not say where a value came from. Old `QWEN_PORTAL_*` environment variables are NOT read.
