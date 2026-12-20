---
label: "testing-tray-process"
kind: "testing"
title: "Testing tray child ownership and the instance lock"
scope: ["src/qwen_proxy/tray_process.py","tests/test_tray_process.py"]
anchors: []
created: "2026-12-20T00:29:26.849Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- Run `.venv\Scripts\python.exe -m pytest -q tests/test_tray_process.py` with PYTEST_ADDOPTS=--basetemp=_scratch/tray_process/<fresh-name> (parent must exist). The lock subprocess requires qwen_proxy importable under -I. Lifecycle tests substitute only the worker command (-I -u -c synthetic helper); they exercise real subprocess pipes, timeouts, exits, port 0 and loopback HTTP but never launch a real proxy, desktop or WireGuard interface. <!-- {"id":"i9f114d","origin":"ai","by":"coder","at":"2026-12-20T00:29:26.849Z"} -->
- tests/test_tray_lifecycle.py pairs ProxyProcess with the real -I tray_worker (pythonw.exe when available on Windows). Use the same scratch basetemp as test_tray_process. Skips if -I cannot import the tested package. Checks actual port-0 /health and /ui, graceful exits and released loopback ports without starting the desktop tray. Making _ready expect ready_port instead of port fails the first running check. <!-- {"id":"icd4912","origin":"ai","by":"coder","at":"2026-12-20T00:36:45.561Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

- test_tray_process.py: listener(ui_status=200|404|302|None) serves /health then /ui on a synthetic loopback port, withholding the dashboard body (None stalls before headers). test_external_ui_uses_server_not_settings_and_close_does_not_touch_it sets the opposite UI preference. test_unconfirmed_shutdown_cannot_launch_second_child forces _shutdown=False on a real helper, then retries Stop with real shutdown. <!-- {"id":"i83c32b","origin":"ai","by":"coder","at":"2026-12-20T00:50:14.435Z"} -->

## Known failures and traps

<!-- history
{"id":"rdcbf26","at":"2026-12-20T00:29:26.849Z","origin":"ai","by":"coder","reason":"The whole-project guide is at the size limit. Record the isolated interpreter requirement and boundary of the headless process checks.","op":"create","after":"Testing tray child ownership and the instance lock"}
{"id":"rb4ecb6","at":"2026-12-20T00:29:26.849Z","origin":"ai","by":"coder","reason":"The whole-project guide is at the size limit. Record the isolated interpreter requirement and boundary of the headless process checks.","op":"add","section":"select","itemId":"i9f114d","after":"Run `.venv\\Scripts\\python.exe -m pytest -q tests/test_tray_process.py` with PYTEST_ADDOPTS=--basetemp=_scratch/tray_process/\u003cfresh-name\u003e (parent must exist). The lock subprocess requires qwen_proxy importable under -I. Lifecycle tests substitute only the worker command (-I -u -c synthetic helper); they exercise real subprocess pipes, timeouts, exits, port 0 and loopback HTTP but never launch a real proxy, desktop or WireGuard interface."}
{"id":"r8df062","at":"2026-12-20T00:36:45.561Z","origin":"ai","by":"coder","reason":"Distinguish the new real parent/worker integration path from the synthetic process tests.","op":"add","section":"select","itemId":"icd4912","after":"tests/test_tray_lifecycle.py pairs ProxyProcess with the real -I tray_worker (pythonw.exe when available on Windows). Use the same scratch basetemp as test_tray_process. Skips if -I cannot import the tested package. Checks actual port-0 /health and /ui, graceful exits and released loopback ports without starting the desktop tray. Making _ready expect ready_port instead of port fails the first running check."}
{"id":"r879eea","at":"2026-12-20T00:50:14.435Z","origin":"ai","by":"coder","reason":"Document the external probe controls and which shutdown failure is simulated.","op":"add","section":"prove","itemId":"i83c32b","after":"test_tray_process.py: listener(ui_status=200|404|302|None) serves /health then /ui on a synthetic loopback port, withholding the dashboard body (None stalls before headers). test_external_ui_uses_server_not_settings_and_close_does_not_touch_it sets the opposite UI preference. test_unconfirmed_shutdown_cannot_launch_second_child forces _shutdown=False on a real helper, then retries Stop with real shutdown."}
-->
