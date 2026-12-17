# Architecture

qwen-proxy is one Python package, `qwen_proxy` (src layout), with two commands:
`qwen-proxy` (`cli:main`) and `qwen-proxy-mcp` (`mcp.server:main`). The behaviour it
implements is specified in [SPEC.md](SPEC.md) (§N below); user-facing behaviour is in the
[README](../README.md).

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

MCP client ──stdio──> mcp/server.py ──HTTP──> a running qwen-proxy (never imports client)
                         └─ qwen_agent: mcp/agent.py + mcp/manager.py ──> configured MCP servers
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
| `cli.py` | `qwen-proxy [serve] / config / mcp / warmup / chats` (§8). `serve` installs the settings and runs `uvicorn.run("qwen_proxy.server.app:app")`; bare flags mean `serve`. |
| `migrate.py` | `config import-portal`: one-time copy from `~/.qwen-portal` (§16). |
| `warmup.py` | Opens the DevTools Chrome at chat.qwen.ai to log in or finish a captcha. |
| `server/app.py` | FastAPI app: `/v1/chat/completions`, `/v1/completions`, `/v1/models`, `/v1/embeddings`, images, video, `/v1/audio/speech`, `/v1/audio/voices`, `/health` (§3). `create_app(backend_factory=)` for tests. |
| `server/errors.py` | OpenAI-shaped error bodies and the SSE error frame. |
| `server/guard.py` | `RequestGuard` middleware: 403 for a non-loopback `Host` or a foreign `Origin` (QWEN_PROXY_ALLOWED_HOSTS / _ORIGINS, QWEN_PUBLIC_URL). |
| `models.py` | Model-id grammar `base[-suffix…][@project]` (`parse_model_id`), fallback catalog, `/v1/models` variants. |
| `apikey.py` | API-key forms, `account_id` (sha256 of the key), `KEYS` token store with refresh, `pick_key`. |
| `projects.py` | `project_from_request` (header > `@suffix` > prompt directory > default) and `PROJECTS` registry (find/create, 60 s re-check, prompt-name fallback to the default) (§6). |
| `chat_cache.py` | `CACHE`: hash chain over messages; a request that extends a known conversation is posted as a follow-up into the same Qwen chat (§4). |
| `client.py` | `QwenClient`: create chat, stream, decode, 429 retry, tool-call split, large tool results uploaded as files; `make_transport(settings)`, process-wide `get_backend`/`close_backend`. Records each chat it creates in `chat_log.CHATS` and renames it in a background task after the first reply. |
| `chat_log.py` | `CHATS`: `~/.qwen-proxy/chats.json`, the chats qwen-proxy created (debounced, merge-on-write, corrupt file moved aside, 5000 max); `build_title` for `QWEN_PROXY_CHAT_TITLE`. |
| `chats.py` | Qwen chat endpoints: rename, delete one, `batch_delete` in chunks of 200; on Not_Found it skips the leading gone chats (GET) and sends the batch once more, then falls back to single deletes `PAUSE` (1 s) apart (`chats prune`). `DELETE /api/v2/chats/` deletes every chat; `contracts.refuse_delete_all` stops it in both transports. |
| `payload.py` | Qwen request bodies; `build_prompt` (tools injected, history merged into one user text). |
| `sse.py` | SSE framing, Qwen v2 chunk decoding (A/B answers, cumulative thinking summary), in-band errors, redacted dumps. |
| `tools.py` | OpenAI tools ↔ Qwen text: tool prompt, history rendering, parsing calls from the reply (§5). |
| `upload.py`, `tts.py` | STS + OSS PUT upload; text to speech. Both go through the active Transport. |
| `browser.py`, `cdp.py`, `captcha.py`, `notify.py` | Browser transport: in-page `fetch()` over the DevTools protocol, token refresh, captcha wait for a human, beep/focus (§2.2, §2.7, §2.8). |
| `http_transport.py` | Browser-less transport (aiohttp); every request carries WAF headers from `waf/`. |
| `waf/fingerprint.py`, `ssxmod.py`, `bxua.py`, `midtoken.py` | Fingerprint row, `ssxmod_itna*` cookies, `bx-ua`, `bx-umidtoken` (§2.3). Import from the submodules; the package re-exports nothing. |
| `mcp/config.py` | `mcp.json` (Claude Code format), validation, masking for listings, `mcp import claude`, recursion guard, `probe_tools`. |
| `mcp/manager.py` | `McpManager`: one owner task per MCP server, tool naming `server__tool`, calls with timeouts. |
| `mcp/agent.py` | `Agent`: the tool loop over `/v1/chat/completions` (§9). |
| `mcp/server.py` | `qwen-proxy-mcp`: `ask_qwen`, `list_qwen_models`, `qwen_agent`; `--start-server` runs the app in a uvicorn thread (`LocalServer`) (§10). |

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
6. Streaming responses wait up to 0.5 s for the first event (so early errors are HTTP errors),
   then send a role chunk, one chunk per event, keep-alives during silence, and an error frame
   if the stream fails later.

When the cache continues a chat it posts only the new messages; tool results get the name of
the call they answer from the matched assistant message, because that message is not resent.

## Tests

`tests/`, run with `.venv\Scripts\python -m pytest -q`. Unit tests per module
(`test_<lane>_<module>.py`) use fakes from `tests/fakes.py` (`FakeTransport`, `FakeBackend`).
`test_integration_chat.py` and `test_integration_entrypoints.py` run the real modules together
with fakes only at the edge: a scripted Transport, a local aiohttp "Qwen" for `HttpTransport`,
a stubbed `uvicorn.run`, and a fake MCP SDK connection. Nothing talks to the live Qwen; the
live check (browser and `QWEN_BROWSER=0` modes) is manual (§15).
