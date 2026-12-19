# Code map: src/qwen_proxy/mcp

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/mcp/config.py"
symbol: "self_reason"
ordinal: 0
kind: "how"
text: "Shared by Claude import, portal migration, dashboard, CLI URL add and McpManager.start (after expand_vars, before any owner task, including probe_tools). _upstream_path removes literal dot segments BEFORE percent decoding, preserving empty segments to match HTTPX/HTTPX2 then ASGI. Compare loopback and the configured WireGuard IP on settings.port, not proxy_url: cli._serve writes the picked port into settings. Tests: test_h_config, test_h_manager (FakeConnect), test_dashboard_api_config, test_wireguard_guard, test_g_mcp_cli, test_g_migrate."
hash: "span2:d821bf5b34015a7b"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/mcp/config.py"
symbol: "unmask_args"
ordinal: 0
kind: "how"
text: "Masking and unmasking share one walker: _map_arg/_map_url call fn(piece, secret, slot) for every piece that can hold a secret (slot = (\"user\",), (\"path\", i), (\"query\", key), (\"fragment\",), (\"value\", KEY), (\"arg\",)). mask_* pass _masker; unmask_* collect the stored pieces into _Secrets (by mask and by slot) and resolve each is_mask() piece: same slot first, else the only stored piece with that mask, else ValueError -> dashboard 400 're-enter the secret value'. unmask_args first matches whole masked args: after the same flag, else same index, else unique. A value equal to a stored arg is always kept. Change mask_* and unmask_* together or masks get saved as values."
hash: "span2:02a83c0dfaa08c69"
written: "2026-12-17"
commit: "acef810"
by: "coder"
---

---
file: "src/qwen_proxy/mcp/http.py"
symbol: "McpEndpoint"
ordinal: 0
kind: "how"
text: "create_app installs mcp.middleware behind RequestGuard (exact /mcp, no FastAPI route or Mount). Banner, lifespan and /health use endpoint_url; _manager_class caches SDK import success/failure per Settings. Each run builds fresh QwenTools from the loopback origin and a stateless manager. Either _local_request or wireguard.trusted must pass; remote tool callbacks still use loopback. test_mcp_http.py: SDK/uvicorn + FakeQwen. test_wireguard_guard.py: ASGI, call_tool URL stubbed. Enter and exit lifespan inside one test task: a pytest-asyncio yield fixture would close AnyIO's cancel scope in another task."
hash: "span2:d3669f2cea1688b0"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/mcp/manager.py"
symbol: "allow_transport_log"
ordinal: 0
kind: "how"
text: "_own marks the outbound MCP transport task via ContextVar; SDK child tasks inherit it. The eventlog handler filters these records before formatting, except for the manager's own safe summary. _describe alone cannot protect the dashboard: HTTPX/HTTPX2 independently logs the request URL at INFO. test_h_server.test_sse_setup_error_is_safe_for_mcp_and_dashboard drives /mcp + /ui/api/logs in process with only the outbound HTTP transport stubbed."
hash: "span2:f4ba4d89f002a1be"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/mcp/server.py"
symbol: "qwen_agent"
ordinal: 0
kind: "trap"
text: "The SDK cancels the handler under an AnyIO cancel scope on disconnect. Without shielding, the first pending await in McpManager.close() is interrupted too. _scratch/mcp_serve/backend/check.py uses a delayed fake close + ASGI disconnect and task cancellation; without this shield it timed out waiting for stopped, with it all three repeated lifespans close."
evidence: "`with CancelScope(shield=True):`"
hash: "span2:f1de8d59e15e5a46"
quote: "quote:a057bbbd5952731b"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---
