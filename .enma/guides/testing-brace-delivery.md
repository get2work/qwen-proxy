---
label: "testing-brace-delivery"
kind: "testing"
title: "Completion evidence for text tool repair"
scope: ["src/qwen_proxy/client.py","src/qwen_proxy/sse.py","tests/test_brace_delivery.py","tests/test_c_client.py"]
anchors: []
created: "2026-12-20T05:25:29.910Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- Run tests/test_brace_delivery.py tests/test_cross_channel_calls.py tests/test_mlx_repair.py tests/test_c_client.py. test_brace_delivery exercises create_app over ASGI with FakeQwen, MLX.suggest mocked and split_tool_calls wrapped (real parser). test_c_client.fake_tools replaces split_tool_calls, so cannot prove the repair gate. Use sse(answer(...)) for explicit completion: qwen_sse alone only supplies usage and [DONE]. <!-- {"id":"if0cd3b","origin":"ai","by":"coder","at":"2026-12-20T05:25:29.910Z"} -->
- Parser: tests/test_missing_args_open.py covers all positions, zero or all calls, and FakeQwen HTTP (both modes) using qwen_sse + sse(answer()). Keep --basetemp under _scratch but OUTSIDE the initial QWEN_PROXY_CONFIG parent: chat_log._REAL_DIRS records that parent before fixtures, so nesting pytest homes there triggers its write guard and fails caplog assertions in test_tool_envelopes.py. <!-- {"id":"i9add95","origin":"ai","by":"coder","at":"2026-12-20T05:31:44.391Z"} -->
- Tagged replies: tests/test_tool_close_tag.py exercises split_tool_calls directly; tests/test_tool_close_delivery.py runs create_app and QwenClient over FakeQwen via ASGI (JSON and streaming), asserting exact content, calls, finish and counters. MLX.suggest is mocked; tools are never executed. Include tests/test_rollover.py because summary validation also uses _tagged_head and _tagged_batch. <!-- {"id":"if750ed","origin":"ai","by":"coder","at":"2026-12-20T07:33:16.160Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r589500","at":"2026-12-20T05:25:29.910Z","origin":"ai","by":"coder","reason":"The main testing guide is full, and the new gate requires explicit completion in endpoint fixtures.","op":"create","after":"Completion evidence for text tool repair"}
{"id":"r71560b","at":"2026-12-20T05:25:29.910Z","origin":"ai","by":"coder","reason":"The main testing guide is full, and the new gate requires explicit completion in endpoint fixtures.","op":"add","section":"select","itemId":"if0cd3b","after":"Run tests/test_brace_delivery.py tests/test_cross_channel_calls.py tests/test_mlx_repair.py tests/test_c_client.py. test_brace_delivery exercises create_app over ASGI with FakeQwen, MLX.suggest mocked and split_tool_calls wrapped (real parser). test_c_client.fake_tools replaces split_tool_calls, so cannot prove the repair gate. Use sse(answer(...)) for explicit completion: qwen_sse alone only supplies usage and [DONE]."}
{"id":"rab9704","at":"2026-12-20T05:31:44.391Z","origin":"ai","by":"coder","reason":"Observed six caplog failures when nesting --basetemp in the import-time config folder; using sibling directories fixed all six.","op":"add","section":"select","itemId":"i9add95","after":"Parser: tests/test_missing_args_open.py covers all positions, zero or all calls, and FakeQwen HTTP (both modes) using qwen_sse + sse(answer()). Keep --basetemp under _scratch but OUTSIDE the initial QWEN_PROXY_CONFIG parent: chat_log._REAL_DIRS records that parent before fixtures, so nesting pytest homes there triggers its write guard and fails caplog assertions in test_tool_envelopes.py."}
{"id":"rd0c551","at":"2026-12-20T07:33:16.160Z","origin":"ai","by":"coder","reason":"Record the direct tagged parser and entry-point coverage and its offline limits.","op":"add","section":"select","itemId":"if750ed","after":"Tagged replies: tests/test_tool_close_tag.py exercises split_tool_calls directly; tests/test_tool_close_delivery.py runs create_app and QwenClient over FakeQwen via ASGI (JSON and streaming), asserting exact content, calls, finish and counters. MLX.suggest is mocked; tools are never executed. Include tests/test_rollover.py because summary validation also uses _tagged_head and _tagged_batch."}
-->
