---
label: "testing-tool-counts"
kind: "testing"
title: "Returned tool calls and health"
scope: ["src/qwen_proxy/server/eventlog.py","src/qwen_proxy/server/app.py","src/qwen_proxy/code/router.py","tests/test_tool_counts.py"]
anchors: []
created: "2026-12-20T05:17:00.201Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- tests/test_tool_counts.py: ASGI create_app with FakeQwen + loopback FakeQwenCode, MLX external I/O mocked. Covers /health and /ui/api/status, a one-slot ring, clear, success/error/retry, direct ASGI final send cancellation. Also run tests/test_request_timing.py tests/test_dashboard_api.py tests/test_timing_code_route.py. Isolated pytest: use separate sibling _scratch subfolders for bootstrap HOME/QWEN_PROXY_CONFIG and --basetemp (forward slashes). chat_log._REAL_DIRS protects the import-time config folder and all descendants: nesting --basetemp inside it makes dashboard prune/forget return 500. <!-- {"id":"i2347fb","origin":"ai","by":"coder","at":"2026-12-20T05:17:00.201Z"} -->
- tests/test_tool_counts.py -k test_code_counts_the_calls_in_the_reply compares CodeRoute.run's assembled JSON and byte-exact SSE with timing, /health and /ui/api/status. The same gateway events can give different totals: message-only events are not assembled; repeated unindexed IDs open new CodeAnswer slots. Include tests/test_code_router.py for gateway assembly and streamed relay. <!-- {"id":"i220080","origin":"ai","by":"coder","at":"2026-12-20T05:27:25.184Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r751960","at":"2026-12-20T05:17:00.201Z","origin":"ai","by":"coder","reason":"Record the counter checks and the isolated pytest layout that passed the dashboard tests. The whole-project testing guide is at capacity.","op":"create","after":"Returned tool calls and health"}
{"id":"r91be46","at":"2026-12-20T05:17:00.201Z","origin":"ai","by":"coder","reason":"Record the counter checks and the isolated pytest layout that passed the dashboard tests. The whole-project testing guide is at capacity.","op":"add","section":"select","itemId":"i2347fb","after":"tests/test_tool_counts.py: ASGI create_app with FakeQwen + loopback FakeQwenCode, MLX external I/O mocked. Covers /health and /ui/api/status, a one-slot ring, clear, success/error/retry, direct ASGI final send cancellation. Also run tests/test_request_timing.py tests/test_dashboard_api.py tests/test_timing_code_route.py. Isolated pytest: use separate sibling _scratch subfolders for bootstrap HOME/QWEN_PROXY_CONFIG and --basetemp (forward slashes). chat_log._REAL_DIRS protects the import-time config folder and all descendants: nesting --basetemp inside it makes dashboard prune/forget return 500."}
{"id":"r9862a0","at":"2026-12-20T05:27:25.184Z","origin":"ai","by":"coder","reason":"The route's final JSON is authoritative for non-streamed calls; the observer sees fragments on both paths.","op":"add","section":"select","itemId":"i220080","after":"tests/test_tool_counts.py -k test_code_counts_the_calls_in_the_reply compares CodeRoute.run's assembled JSON and byte-exact SSE with timing, /health and /ui/api/status. The same gateway events can give different totals: message-only events are not assembled; repeated unindexed IDs open new CodeAnswer slots. Include tests/test_code_router.py for gateway assembly and streamed relay."}
-->
