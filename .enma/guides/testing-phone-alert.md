---
label: "testing-phone-alert"
kind: "testing"
title: "Offline manual verification phone alerts"
scope: ["src/qwen_proxy/phone_alert.py","tests/test_phone_alert.py"]
anchors: []
created: "2026-12-20T01:02:24.799Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- tests/test_phone_alert.py: replaces aiohttp.ClientSession with Publisher, uses test_b_captcha.FakePage through wait_for_human (automatic outcome stubbed), create_app with FakeBackend and port 0 for shutdown. No ntfy service or browser. Also run tests/test_block_cooldown.py tests/test_recheck_tab.py with PYTEST_ADDOPTS=--basetemp=_scratch/<fresh-name>. <!-- {"id":"i9431a6","origin":"ai","by":"coder","at":"2026-12-20T01:02:24.799Z"} -->
- test_ntfy_settings.py stubs phone_alert._publish for notify-test (status, error and timeout without the topic) and uses test_dashboard_api.serve for untrusted changes. test_setup_api.py covers trusted changes and subscription. test_dashboard_settings_meta.py uses a real port-0 socket; test_g_cli.py busy_port uses loopback. <!-- {"id":"i74a302","origin":"ai","by":"agent-20","at":"2026-12-26T08:39:11.522Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

- How often one captcha alerts hangs on captcha._Way.due, not on hand_to_human's return any more: test_captcha_told.py. On a scratch copy of src with PYTHONPATH pointing at the copy: removing phone_alert.close() from the parts app.shutdown closes makes test_stalled_post_does_not_hold_waiter_and_is_cancelled_on_shutdown leave the POSTs uncancelled. <!-- {"id":"ia19440","origin":"ai","by":"coder","at":"2026-12-24T19:47:50.680Z"} -->

## Known failures and traps

<!-- history
{"id":"rfb0f96","at":"2026-12-20T01:02:24.799Z","origin":"ai","by":"coder","reason":"Record the isolated entry point and scope of the phone alert tests; the general testing guide is at its size limit.","op":"create","after":"Offline manual verification phone alerts"}
{"id":"rdafbf3","at":"2026-12-20T01:02:24.799Z","origin":"ai","by":"coder","reason":"Record the isolated entry point and scope of the phone alert tests; the general testing guide is at its size limit.","op":"add","section":"select","itemId":"i9431a6","after":"tests/test_phone_alert.py: replaces aiohttp.ClientSession with Publisher, uses test_b_captcha.FakePage through wait_for_human (automatic outcome stubbed), create_app with FakeBackend and port 0 for shutdown. No ntfy service or browser. Also run tests/test_block_cooldown.py tests/test_recheck_tab.py with PYTEST_ADDOPTS=--basetemp=_scratch/\u003cfresh-name\u003e."}
{"id":"r23765a","at":"2026-12-20T01:04:21.178Z","origin":"ai","by":"coder","reason":"Identify the three existing CLI cases that otherwise use real ports during offline ntfy verification.","op":"add","section":"select","itemId":"i74a302","after":"tests/test_ntfy_settings.py stubs phone_alert.send for cli.main(['notify-test']) and uses test_dashboard_api.serve in process. In test_dashboard_settings_meta.py test_port_0_uses_the_reserved_port binds a real socket; test_g_cli.py's two busy_port cases listen on loopback. To run without network ports, substitute an in-memory socket at cli.socket and test_g_cli.socket for those cases (_scratch/ntfy_settings/offline_ports.py)."}
{"id":"r2fe2ae","at":"2026-12-20T01:04:34.900Z","origin":"ai","by":"coder","reason":"Both controls failed at the intended assertions; record how to check the one-shot guard and async shutdown.","op":"add","section":"prove","itemId":"ia19440","after":"On a scratch copy of src with PYTHONPATH pointing at the copy: ignoring hand_to_human's return (still call it) makes test_only_first_handoff_per_episode record two posts for one episode. Removing await phone_alert.close() in app.shutdown makes test_stalled_post_does_not_hold_waiter_and_is_cancelled_on_shutdown leave the POSTs uncancelled."}
{"id":"r79e744","at":"2026-12-24T19:47:50.680Z","origin":"ai","by":"coder","reason":"since c2a7ea6 a request without another account calls _tell whatever hand_to_human returned, and _Way.due holds the second alert back, so the old first proof no longer shows anything (read in the code, not run)","op":"edit","section":"prove","itemId":"ia19440","before":"On a scratch copy of src with PYTHONPATH pointing at the copy: ignoring hand_to_human's return (still call it) makes test_only_first_handoff_per_episode record two posts for one episode. Removing await phone_alert.close() in app.shutdown makes test_stalled_post_does_not_hold_waiter_and_is_cancelled_on_shutdown leave the POSTs uncancelled.","after":"How often one captcha alerts hangs on captcha._Way.due, not on hand_to_human's return any more: test_captcha_told.py. On a scratch copy of src with PYTHONPATH pointing at the copy: removing phone_alert.close() from the parts app.shutdown closes makes test_stalled_post_does_not_hold_waiter_and_is_cancelled_on_shutdown leave the POSTs uncancelled.","was":{"origin":"ai","by":"coder","at":"2026-12-20T01:04:34.900Z"}}
{"id":"rd6d3cb","at":"2026-12-26T08:39:11.522Z","origin":"ai","by":"agent-20","reason":"Explicit test alerts now use send_test rather than send.","op":"edit","section":"select","itemId":"i74a302","before":"tests/test_ntfy_settings.py stubs phone_alert.send for cli.main(['notify-test']) and uses test_dashboard_api.serve in process. In test_dashboard_settings_meta.py test_port_0_uses_the_reserved_port binds a real socket; test_g_cli.py's two busy_port cases listen on loopback. To run without network ports, substitute an in-memory socket at cli.socket and test_g_cli.socket for those cases (_scratch/ntfy_settings/offline_ports.py).","after":"test_ntfy_settings.py stubs phone_alert._publish for notify-test (status, error and timeout without the topic) and uses test_dashboard_api.serve for untrusted changes. test_setup_api.py covers trusted changes and subscription. test_dashboard_settings_meta.py uses a real port-0 socket; test_g_cli.py busy_port uses loopback.","was":{"origin":"ai","by":"coder","at":"2026-12-20T01:04:21.178Z"}}
-->
