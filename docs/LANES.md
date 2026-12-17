# Lanes

This is the brief for each parallel agent. The spec is `D:\code\qwen-portal\_scratch\originality\SPEC.md`, cited below as §N.

## Rules for every lane

- **Write fresh code.** Do not read, copy or paraphrase `D:\code\qwen-portal\qwen_portal` or its tests. Take the facts from the spec.
- **Shared modules are frozen:** `errors.py`, `contracts.py`, `settings.py`, `tests/conftest.py`, `tests/fakes.py`. If one is wrong, report it to Core; do not edit it. Fakes you need go in your own test files.
- **Write only your own files.** Each lane owns the files listed for it (and `tests/test_<module>.py` for those modules). Replace the docstring in your stub files, but keep the public API it names. Extra private helpers are fine; extra public names must be prefixed with `_` or listed in your report.
- **Every lane may import** `qwen_proxy.errors`, `qwen_proxy.contracts` and `qwen_proxy.settings`, plus the stdlib and the base dependencies (`aiohttp`, `fastapi`, `uvicorn`, `python-multipart`, `python-dotenv`, `cryptography`). Lane H may also import `mcp`.
- **Cross-lane imports:** only the names in your "may import" row. Import them **inside functions** (or behind `TYPE_CHECKING`), because the other lane is being written at the same time. Your tests must pass against the stubs: use `tests/fakes.py` (`FakeTransport`, `FakeBackend`) or your own fakes, never another lane's real implementation.
- **Settings:** read settings at use time via `get_settings()`. Never mutate `os.environ`.
- **Errors:** raise `qwen_proxy.errors` classes, and use `classify()` for HTTP mapping.
- **Python:** >= 3.10 (no `except*`, no `TaskGroup`, no 3.11+ stdlib APIs). Async tests use `pytest-asyncio` in auto mode.
- **Tests:** run `.venv\Scripts\python -m pytest -q` in `D:\code\qwen-proxy`. Your lane is done when its tests pass, the whole suite stays green, and `python -c "import qwen_proxy.<your modules>"` works.
- **Commits:** none. Core commits after review.

## Scope (decided 2026-12-17)

| In | Out |
|---|---|
| Chrome transport (default) **and** browser-less HTTP transport (`QWEN_BROWSER=0` + `QWEN_API_KEY`) as full peers | Python SDK (no `sdk.py`, no public library API; `qwen_proxy.__init__` exports only `__version__`) |
| Images (generate/edit), video, TTS endpoints | OAuth device login (`auth.py`) |
| Uploads and TTS go through the active **Transport**, so they run in the page in browser mode (§15) | TUI, REPL, agent launchers |

## Contracts in one screen (`contracts.py`)

```python
class Transport(Protocol):                       # lane B: BrowserTransport, lane C: HttpTransport
    kind: Literal["browser", "http"]
    async def start(self) -> None
    async def fetch_json(self, path, payload=None, *, method="POST", token=None) -> dict
    async def create_chat(self, *, model, chat_type, chat_mode, token, project_id) -> str
    def stream(self, path, payload, *, token=None) -> AsyncIterator[str]     # raw SSE text; completion_path()/tts_path()
    async def send_raw(self, method, url, *, headers=None, body=None) -> RawResponse   # OSS PUT
    async def logged_in(self) -> bool
    async def refresh_tokens(self, refresh_token) -> TokenPair
    async def close(self) -> None

class ChatBackend(Protocol):                     # lane C: QwenClient
    def create_chat(self, request: ChatRequest) -> AsyncIterator[StreamEvent]
    async def fetch_models(self, token=None) -> list[str]
    async def logged_in(self, token=None) -> bool
    async def upload(self, source: UploadSource, *, token=None) -> UploadedFile
    async def speech(self, request: SpeechRequest) -> SpeechResult
    async def tts_config(self, token=None) -> dict
    transport: Transport                          # property
    async def close(self) -> None

StreamEvent = ContentEvent(text) | ReasoningEvent(text, title) | UsageEvent(input_tokens, output_tokens, total_tokens)
            | MediaEvent(url, kind="image"|"video") | MediaDoneEvent(kind) | ToolCallsEvent(calls: tuple[ToolCall])
            | DoneEvent(conversation_id, parent_id, reusable) | ErrorEvent(error: QwenError)
ChatRequest(model, messages, chat_type="t2t", reasoning_effort="medium", thinking_mode=None, tools=None,
            token=None, account=None, project_id=None, conversation_id=None, parent_id=None, files=[],
            aspect_ratio=None, followup=False, emit_tool_calls=True)      # validates in __post_init__
ToolCall(name, arguments, id="call_<24hex>").to_openai(index=None)
UploadSource(path|url|data, filename, content_type); SpeechRequest(text, model, voice, token, project_id, wav=True)
SpeechResult(audio, format="wav"|"pcm16", sample_rate=24000); TokenPair(access, refresh); RawResponse(status, headers, body)
CaptchaSnapshot TypedDict; constants CHAT_TYPES, ASPECT_RATIOS, REASONING_EFFORTS, THINKING_MODES, DEFAULT_MODEL, QWEN_BASE_URL
```

Event contract:
- Errors before the first event are **raised**. `ErrorEvent` is only for errors after output.
- Every successful stream ends with exactly one `DoneEvent`. `ToolCallsEvent` comes just before it.
- 429 retries live in C (§2.6).
- **401 handling lives in F:** C raises `AuthError`. F asks lane E's `KEYS` for a refreshed pair (once per request) and calls the backend again, only if nothing was yielded yet.
- `ChatRequest.account` is the stable login id (sha256 of the API key, or None for the browser login). Projects and chat reuse key on it, never on the short-lived access token.

## Lane table

| Lane | Files | Spec | May import (inside functions) | Waits for |
|---|---|---|---|---|
| A WAF | `waf/fingerprint.py`, `waf/ssxmod.py`, `waf/bxua.py`, `waf/midtoken.py` | §2.1 midtoken, §2.3 | nothing else | – |
| B Browser | `cdp.py`, `browser.py`, `captcha.py`, `notify.py` | §2.2 browser, §2.7, §2.8 | own files only | – |
| C Client | `sse.py`, `payload.py`, `client.py`, `upload.py`, `tts.py`, `http_transport.py` | §2.1, §2.2 HTTP, §2.4–2.6, §5 (server mode, large results) | A (`waf.*`), B (`browser.BrowserTransport`, only in `make_transport`), D (`tools.*`) | – |
| D Tools | `tools.py` | §5, §2.4 step 2 | nothing else | – |
| E State | `apikey.py`, `projects.py`, `chat_cache.py` | §2.9, §4, §6 | nothing else (Transport/ChatBackend via contracts) | – |
| F Server | `models.py`, `server/__init__.py`, `server/app.py`, `server/errors.py` | §2.10, §3, §6 resolution order | B (`captcha.CAPTCHA`), C (`client.get_backend`, `close_backend`), E (`apikey`, `projects`, `chat_cache`) | integration after C, E |
| G CLI | `settings_store.py`, `cli.py`, `migrate.py`, `warmup.py`, `__main__.py` | §7 storage/masking, §8, §16 | B (`cdp.probe`, `cdp.launch_chrome`, `notify.set_sound`, `notify.set_focus`), F (by import string `"qwen_proxy.server.app:app"`), H (`mcp.config.*`, `mcp.manager.McpManager` for `mcp tools`) | – |
| H MCP | `mcp/__init__.py`, `mcp/config.py`, `mcp/manager.py`, `mcp/agent.py`, `mcp/server.py` | §9, §10, §8 `mcp` file format, §16 mcp merge | F (`models.parse_model_id`, `models.DEFAULT_MODEL`, which is pure), F by import string for `--start-server` | – |

There is no lane I. The SDK is out of scope.

## Public API per lane

Signatures are binding. Defaults may be added, but parameters must not be removed or renamed.

### A – WAF artefacts (pure, deterministic with an injected `rng`/`now_ms`)
```python
# waf/fingerprint.py
FINGERPRINT_FIELDS = 37
PRESETS: dict[str, dict[str, dict[str, str]]]          # {"platform": {...}, "screen": {...}, "locale": {...}}
def fingerprint(*, platform: str | None = None, screen: str | None = None, locale: str | None = None,
                rng: random.Random | None = None, now_ms: int | None = None) -> str
def parse_fingerprint(fp: str) -> list[str]
# waf/ssxmod.py
def lz_encode(text: str) -> str
def ssxmod_cookies(fp: str, *, rng: random.Random | None = None, now_ms: int | None = None) -> dict[str, str]  # {"ssxmod_itna", "ssxmod_itna2"}
# waf/bxua.py  (AES via `cryptography`)
def bx_ua(fp: str, *, now_ms: int | None = None, rng: random.Random | None = None) -> str
def decode_bx_ua(value: str, fp: str) -> dict
# waf/midtoken.py
class MidToken:
    def __init__(self, session_factory: Callable[[], aiohttp.ClientSession] | None = None, *, max_uses: int = 100) -> None
    async def get(self) -> str
    async def attach(self, headers: dict[str, str]) -> dict[str, str]
```
Tests:
- Golden vectors: the layout and determinism of §2.3, field indices, and the encoder alphabet.
- Midtoken rotation after 100 uses, and a single fetch under concurrency (fake session).
- Before rewriting the encoder, capture golden values from qwen-portal by RUNNING it (fixed seed/time). Store only the outputs as fixtures; do not read its code.

### B – Browser transport
```python
# cdp.py
DEFAULT_PORT = 9222
async def probe(port: int = DEFAULT_PORT) -> dict | None
def chrome_candidates() -> list[Path]
async def launch_chrome(*, port: int, profile: Path, headless: bool, executable: Path | None) -> subprocess.Popen
class CDPPage:
    ws_url: str; closed: bool
    @classmethod
    async def attach(cls, port: int = DEFAULT_PORT, *, url_contains: str = "chat.qwen.ai") -> "CDPPage"
    @classmethod
    async def connect(cls, ws_url: str) -> "CDPPage"                     # second session on the same tab (refresh)
    async def send(self, method: str, params: dict | None = None, *, timeout: float = 30) -> dict
    async def evaluate(self, expression: str, *, await_promise: bool = True, timeout: float = 60) -> Any
    def on_event(self, method: str, callback: Callable[[dict], Any]) -> Callable[[], None]
    async def close(self) -> None
# captcha.py
CHALLENGE_MARKERS: tuple[str, ...]
def is_challenge(body_head: str) -> bool
class CaptchaState:
    def begin(self, timeout: float = 180) -> None
    def end(self, outcome: str) -> None
    def snapshot(self) -> CaptchaSnapshot
CAPTCHA: CaptchaState
async def visible_captcha(page: CDPPage) -> Literal["puzzle", "slider", "block"] | None
async def wait_for_human(page: CDPPage, *, appear_timeout: float = 5, timeout: float = 180) -> None   # raises CaptchaRequired
# notify.py
def set_sound(enabled: bool | None) -> None;  def set_focus(enabled: bool | None) -> None
def sound_enabled() -> bool;  def focus_enabled() -> bool     # override, else get_settings().captcha_sound/_focus
async def focus_chrome(page: CDPPage) -> None;  def beep() -> None
# browser.py
class BrowserTransport:                     # contracts.Transport, kind = "browser"
    def __init__(self, settings: Settings | None = None, *, port: int = DEFAULT_PORT) -> None
```
Requirements:
- `send_raw` runs as an in-page `fetch` (cross-origin to OSS), so uploads work under the WAF.
- `stream()` serves both completions and TTS.
- Read the page's FE version (§2.2) and send it as `version`.
- Tests: §2.7 refresh nonce/cookie injection and cleanup, retry-once rules, no re-send after a parked captcha, a fake DevTools websocket server for reconnect, CaptchaState refcount/snapshot, concurrent `send` ids.

### C – Qwen client and HTTP transport
```python
# sse.py
async def iter_sse_data(chunks: AsyncIterator[str]) -> AsyncIterator[str]
def raise_for_chunk(chunk: dict) -> None
class ChunkDecoder:
    response_id: str | None; reusable: bool
    def feed(self, chunk: dict) -> list[StreamEvent]
def redact(text: str) -> str
class SseDump:                                     # QWEN_PROXY_DUMP_SSE
    def __init__(self, folder: Path) -> None
    def write(self, text: str) -> None
    def close(self) -> None
# payload.py
def feature_config(reasoning_effort: str | None, thinking_mode: str | None) -> dict
def build_prompt(request: ChatRequest) -> str
def completion_payload(request: ChatRequest, *, chat_id: str, prompt: str, chat_mode: ChatMode) -> dict
def tts_payload(chat_id: str, response_id: str) -> dict
# upload.py
async def upload(transport: Transport, source: UploadSource, *, token: str | None) -> UploadedFile
def oss_put_headers(*, sts: dict, content_type: str, now: datetime | None = None) -> dict[str, str]
def file_object(sts: dict, *, filename: str, size: int, content_type: str) -> UploadedFile
# tts.py
def wav_wrap(pcm: bytes, sample_rate: int = TTS_SAMPLE_RATE) -> bytes
async def tts_config(transport: Transport, token: str | None) -> dict
async def speech(backend: ChatBackend, request: SpeechRequest) -> SpeechResult
# http_transport.py
class HttpTransport:                               # contracts.Transport, kind = "http"
    def __init__(self, settings: Settings | None = None, *, session_factory: Callable[[], aiohttp.ClientSession] | None = None) -> None
# client.py
class QwenClient:                                  # contracts.ChatBackend
    def __init__(self, transport: Transport, *, settings: Settings | None = None) -> None
def make_transport(settings: Settings) -> Transport         # settings.browser ? BrowserTransport : HttpTransport
async def get_backend() -> QwenClient                       # process-wide, lazy
async def close_backend() -> None
```
Requirements:
- The HTTP transport is a full peer. It needs a token for every Qwen call (no browser login; `logged_in()` is False), and its `refresh_tokens` is a direct GET with the `refresh_token` cookie.
- Media: `t2i`/`image_edit`/`t2v` yield `MediaEvent(kind=...)`.
- Video for a guest with no token → `AuthError("t2v disabled for guests")`.
- Large tool results (> 30 000 chars) are uploaded as a text file (§5).
- Tests: v2 protocol (A/B, cumulative summary, index 0), SSE framing, feature_config shapes, 429 retry, TTS payload/URL/WAV, OSS signing against a fixed clock, and both transports against fakes.

### D – Tools (pure)
```python
def tool_names(tools: list[OpenAITool]) -> list[str]
def tool_prompt(tools: list[OpenAITool]) -> str
def inject_tools(messages: list[Message], tools: list[OpenAITool]) -> list[Message]
def tool_reminder(tools: list[OpenAITool]) -> str
def preprocess(messages: list[Message]) -> list[Message]      # system prefix, tool_calls/tool results as text
def render_history(messages: list[Message]) -> str           # one merged "[User]\n...\n\n[Assistant]\n..." text
def parse_tool_calls(text: str, tools: list[OpenAITool]) -> list[ToolCall]
```
Tests: every rule of §5. This is the most important table; port the behaviour of `test_tool_parsing`.

### E – API keys, projects, chat reuse
```python
# apikey.py
def parse_api_key(value: str) -> TokenPair | None
def looks_like_api_key(value: str | None) -> bool
def jwt_expiry(token: str) -> float | None
def account_id(key: str) -> str                                  # sha256 hex, used as ChatRequest.account
class KeyStore:
    def __init__(self, max_keys: int = 32) -> None
    async def access_token(self, key: str, transport: Transport, *, force_refresh: bool = False) -> TokenPair
KEYS: KeyStore
def pick_key(body_token: str | None, auth_header: str | None, api_key_header: str | None, settings: Settings) -> str | None
# projects.py
@dataclass(frozen=True)
class ProjectRef:
    name: str | None; id: str | None; source: Literal["header", "suffix", "prompt", "default"]; creatable: bool
def project_from_request(*, header: str | None, suffix: str | None, messages: list[Message], settings: Settings) -> ProjectRef | None
class ProjectRegistry:
    async def ensure(self, ref: ProjectRef, transport: Transport, *, token: str | None, account: str | None) -> str | None
    def health(self) -> dict          # {name, id, warning, last}
PROJECTS: ProjectRegistry
# chat_cache.py
def message_key(message: Message) -> str
class ChatCache:
    def __init__(self, max_chats: int = 256, idle_seconds: float = 7200) -> None
    def chat(self, request: ChatRequest, backend: ChatBackend) -> AsyncIterator[StreamEvent]
    def health(self) -> dict          # {enabled, cached_chats, reused, new, last_reason}
CACHE: ChatCache
```
Tests: §2.9 key forms, refresh timing and LRU; §6 registry/recheck/negative cache/limits/precedence; §4 match reasons, follow-up shape, tool_calls held until done, rejection fallback (`UpstreamRejected` before output). All of these run against `FakeTransport`/`FakeBackend`.

### F – Server
```python
# models.py
DEFAULT_MODEL  # re-export of contracts.DEFAULT_MODEL
FALLBACK_MODELS: tuple[str, ...]
VARIANT_SUFFIXES: tuple[str, ...]
@dataclass(frozen=True)
class ModelRef:
    base: str; chat_type: str | None; reasoning_effort: str | None; project: str | None
def parse_model_id(model: str) -> ModelRef
def expand_variants(base_ids: Iterable[str]) -> list[str]
# server/errors.py
def install_handlers(app: FastAPI) -> None
def error_response(exc: BaseException) -> JSONResponse
def sse_error_frame(exc: BaseException) -> str
# server/app.py
def create_app(backend_factory: Callable[[], Awaitable[ChatBackend]] | None = None) -> FastAPI
app: FastAPI                      # module level, real backend; target "qwen_proxy.server.app:app"
```
Endpoints (§3.1):
- `/v1/models`, `/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`
- `/v1/images/generations`, `/v1/images/edits`
- **`/v1/videos/generations`**: `{prompt, model, size, token}` → `{created, data:[{url}]}`, chat_type t2v.
- **`/v1/audio/speech`**: OpenAI shape `{model, input, voice, response_format: "wav"|"pcm"}` → audio bytes via `backend.speech`.
- **`GET /v1/audio/voices`** → `backend.tts_config`.
- `/health`

Behaviour:
- §3.3 streaming: preflight, role chunk, heartbeat, error frame.
- §3.4 mapping via `classify`.
- Resolve the project before any stream starts.
- 401 → `KEYS.access_token(force_refresh=True)`, one retry before output.
- Lifespan shutdown → `close_backend()`.

Tests use `create_app(backend_factory=lambda: FakeBackend)` with `httpx`/`TestClient`.

### G – CLI and config
```python
# settings_store.py
def quote_value(value: str) -> str
def mask(key: str, value: str) -> str
def set_value(key: str, value: str, *, force: bool = False, path: Path | None = None) -> str | None   # returns override note
def unset_value(key: str, *, path: Path | None = None) -> bool
def list_lines(*, all_keys: bool = False) -> list[str]
# cli.py
def main(argv: list[str] | None = None) -> int
def pick_port(host: str, port: int, *, explicit: bool) -> int
def settings_from_args(args: argparse.Namespace) -> Settings     # flags -> load_settings({KEY: raw})
# migrate.py
@dataclass
class ImportReport:
    copied: list[str]; skipped: list[str]; mcp: list[str]
def import_portal(*, dry_run: bool = False, overwrite: bool = False) -> ImportReport
def portal_hint() -> str | None
# warmup.py
async def warmup(settings: Settings) -> int
```
Requirements:
- The CLI grammar is §8; headless only.
- Warn once for each `settings.legacy_env_vars()`.
- The `mcp` subcommand delegates to H's `mcp.config`.
- Tests: §7 quoting/masking/precedence/project flags, pick_port, import-portal on a fake `~/.qwen-portal`, and the serve path with uvicorn stubbed.

### H – MCP
```python
# mcp/config.py
@dataclass
class ServerEntry:
    name: str; transport: Literal["stdio", "http", "sse"]; command: str | None = None; args: list[str] = []
    env: dict[str, str] = {}; cwd: str | None = None; url: str | None = None; headers: dict[str, str] = {}
    allowed_tools: list[str] | None = None; auto_approve: list[str] = []; disabled: bool = False
    timeout: float = 120; extra: dict = {}
def config_path(explicit: Path | None = None) -> Path
def load_servers(path: Path) -> list[ServerEntry]                 # ConfigError on a bad file
def save_server(path: Path, entry: ServerEntry) -> None            # atomic; keeps unknown keys
def remove_server(path: Path, name: str) -> bool
def set_disabled(path: Path, name: str, disabled: bool) -> bool
def expand_vars(entry: ServerEntry, environ: Mapping[str, str] | None = None) -> ServerEntry
def is_self_command(command: str, args: Sequence[str]) -> bool     # matches qwen-proxy-mcp AND qwen-portal-mcp
@dataclass
class ImportCandidate:
    entry: ServerEntry; source: str; status: Literal["new", "self", "duplicate", "conflict", "shadowed"]
def claude_candidates(*, projects: Sequence[Path] = (), cwd: Path | None = None) -> list[ImportCandidate]
def merge_candidates(path: Path, candidates: Sequence[ImportCandidate], *, dry_run: bool = False) -> list[ImportCandidate]
# mcp/manager.py
@dataclass
class ToolInfo:
    name: str; server: str; tool: str; description: str; schema: dict; auto_approve: bool
class McpManager:
    def __init__(self, entries: Sequence[ServerEntry], *, log_path: Path | None = None, connect: Callable | None = None) -> None
    async def start(self) -> None
    def tools(self) -> list[ToolInfo]
    def report(self) -> dict[str, str]
    async def call(self, name: str, arguments: dict) -> str
    async def close(self) -> None
# mcp/agent.py
@dataclass
class AgentResult:
    answer: str; calls: list[str]; steps: int; stopped: str
class Agent:
    def __init__(self, manager: McpManager, *, base_url: str, model: str, approver: Callable | None = None,
                 allow_all: bool = False, allowed: Sequence[str] = (), max_steps: int = 10,
                 on_event: Callable[[str, dict], None] | None = None, http: Any = None) -> None
    async def run(self, task: str, *, system: str | None = None) -> AgentResult
# mcp/server.py
def main(argv: list[str] | None = None) -> int
```
Requirements:
- Talk to the server only over HTTP; never import `client`.
- Tests: §9 loop decisions/truncation/recursion guard, the manager with an injected fake `connect`, §10 model flags/catalog/error texts, a stdio round trip, `--start-server`, and mcp.json round-trip/import statuses.

## Integration (one agent, after all lanes)

1. Wire C to A, B and D, and F to C, E and B. Then run the whole suite.
2. Live smoke test (§15), in both modes:
   - Browser mode: chat, stream, tools, project, image, video, TTS, and an upload.
   - `QWEN_BROWSER=0` with an API key: a chat, and the WAF result recorded either way.
