---
label: "testing-live-check"
kind: "testing"
title: "The live-test kit (python -m qwen_proxy.live_check)"
scope: ["src/qwen_proxy/live_check.py","src/qwen_proxy/server/live_api.py","src/qwen_proxy/server/ui/assets/live_check.js","docs/LIVE_TEST.md","tests/test_live_check.py","tests/test_live_api.py","tests/ui/live_check.test.mjs"]
anchors: []
created: "2026-12-24T19:48:03.823Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- test_live_check.py: the kit as a real second process against create_app on a free port, one fake Qwen per account; `Person` answers its questions. Every run also checks that each line to send is a sentence of the source with harmless values. Not covered: a real Qwen, Chrome, captcha or Mac. <!-- {"id":"i2db566","origin":"ai","by":"coder","at":"2026-12-24T19:48:03.823Z"} -->
- Overview → Live check: test_live_api.py drives real loopback against two fake Qwens (WireGuard peer via ASGI): confirmation, abandoned questions, cancellation, restart continuation, report privacy and undo from replies only. tests/ui/live_check.test.mjs uses fake fetch for stale answers, polling and copying; desktop_report.test.mjs checks reconnect. <!-- {"id":"i79c5cc","origin":"ai","by":"agent-20","at":"2026-12-26T08:39:41.294Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

- Both live test modules use local_connections_only. Audit hooks cannot be removed: keep the active flag scoped to the module and clear it in finally. Child guards are separate: BOOT includes CHILD_GUARD; guarded_python supplies it through temporary sitecustomize.py for direct module and lazy-import checks. The guards exclude non-loopback connections and ports 8090 and 9222. <!-- {"id":"i41e538","origin":"ai","by":"agent-20","at":"2026-12-26T08:39:41.301Z"} -->

<!-- history
{"id":"r5f5b7c","at":"2026-12-24T19:48:03.823Z","origin":"ai","by":"coder","reason":"came with d621e8e; the guide `testing` has no room left","op":"create","after":"The live-test kit (python -m qwen_proxy.live_check)"}
{"id":"rd1e9ab","at":"2026-12-24T19:48:03.823Z","origin":"ai","by":"coder","reason":"came with d621e8e; the guide `testing` has no room left","op":"add","section":"select","itemId":"i2db566","after":"test_live_check.py: the kit as a real second process against create_app on a free port, one fake Qwen per account; `Person` answers its questions. Every run also checks that each line to send is a sentence of the source with harmless values. Not covered: a real Qwen, Chrome, captcha or Mac."}
{"id":"r8d122d","at":"2026-12-26T08:39:11.522Z","origin":"ai","by":"agent-20","reason":"The server now loads the kit on demand.","op":"scope","before":"[\"src/qwen_proxy/live_check.py\",\"docs/LIVE_TEST.md\",\"tests/test_live_check.py\"]","after":"[\"src/qwen_proxy/live_check.py\",\"src/qwen_proxy/server/live_api.py\",\"src/qwen_proxy/server/ui/assets/live_check.js\",\"docs/LIVE_TEST.md\",\"tests/test_live_check.py\",\"tests/test_live_api.py\",\"tests/ui/live_check.test.mjs\"]"}
{"id":"rf57f21","at":"2026-12-26T08:39:41.294Z","origin":"ai","by":"agent-20","reason":"Document the dashboard entry point alongside the CLI.","op":"add","section":"select","itemId":"i79c5cc","after":"Overview → Live check: test_live_api.py drives real loopback against two fake Qwens (WireGuard peer via ASGI): confirmation, abandoned questions, cancellation, restart continuation, report privacy and undo from replies only. tests/ui/live_check.test.mjs uses fake fetch for stale answers, polling and copying; desktop_report.test.mjs checks reconnect."}
{"id":"r193d6b","at":"2026-12-26T08:39:41.301Z","origin":"ai","by":"agent-20","reason":"Explain how isolation extends to children without constraining later modules.","op":"add","section":"known","itemId":"i41e538","after":"Both live test modules use local_connections_only. Audit hooks cannot be removed: keep the active flag scoped to the module and clear it in finally. Child guards are separate: BOOT includes CHILD_GUARD; guarded_python supplies it through temporary sitecustomize.py for direct module and lazy-import checks. The guards exclude non-loopback connections and ports 8090 and 9222."}
-->
