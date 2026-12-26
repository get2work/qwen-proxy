---
label: "testing-send-log"
kind: "testing"
title: "The on-disk record of sends, limits and uploads (sends.db)"
scope: ["src/qwen_proxy/send_log.py","src/qwen_proxy/client.py","src/qwen_proxy/code/backend.py","src/qwen_proxy/code/router.py","src/qwen_proxy/browser.py","src/qwen_proxy/tts.py","tests/test_send_log.py"]
anchors: []
created: "2026-12-23T20:39:12.721Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- tests/test_send_log.py (~25 s): every kind of send, limit episode and upload as rows of the real SQLite file, over create_app + QwenClient on FakeQwen, FakeQwenCode (HTTP) and, for re-posts after a captcha or a lost page, BrowserTransport on FakeChrome. Two processes, a killed writer, a damaged and a read-only file are real; the full disk is SQLite's max_page_count. A new path that sends to Qwen needs a test here with its row. The POSIX permission test is skipped on Windows. Not shown by the fakes: which sends Qwen counts toward a limit. <!-- {"id":"i154795","origin":"ai","by":"coder","at":"2026-12-23T20:39:12.721Z"} -->
- The limits a running account remembers (usage.py: which turn ends one, looking without a probe, a caller's own key, chats/new in browser mode) are not this file: tests/test_limits_read.py. After changing them also run test_model_limit, test_upload_limit, test_usage_server and test_accounts_state. <!-- {"id":"ice6a11","origin":"ai","by":"coder","at":"2026-12-23T21:48:23.635Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

- Read WHICH test killed a mutant, not only that one did: a flaky two-process test once "killed" a client.py mutant it cannot reach. After changing how rows are written, repeat the two-process write (the _WRITER script of test_two_processes_write_every_row_and_one_episode) at least 25 times: the single run passed often while rows were being lost in 10 of 25. <!-- {"id":"if843d5","origin":"ai","by":"coder","at":"2026-12-23T21:12:23.098Z"} -->

## Known failures and traps

- Rows are written by a thread: call SENDS.flush() before reading the file (rows() in the test file does; in an async test use asyncio.to_thread). conftest's no_disk_waits turns off SQLite's fsync for every test, else each new sends.db costs up to a second; so no test covers a power cut. In real use synchronous is NORMAL. <!-- {"id":"i0c3e7c","origin":"ai","by":"coder","at":"2026-12-23T20:39:12.761Z"} -->
- test_a_locked_file_never_holds_up_a_request warms up one create_app and local(app) client, flushes SENDS off-loop, then times only the second POST under the SQLite lock with longest_stall. Do not include app startup or shutdown in that measurement. <!-- {"id":"i866fb6","origin":"ai","by":"agent-20","at":"2026-12-26T08:36:48.632Z"} -->

<!-- history
{"id":"r582ce2","at":"2026-12-23T20:39:12.721Z","origin":"ai","by":"coder","reason":"New module; records how it is tested","op":"create","after":"The on-disk record of sends, limits and uploads (sends.db)"}
{"id":"re5fedd","at":"2026-12-23T20:39:12.721Z","origin":"ai","by":"coder","reason":"New module; records how it is tested","op":"add","section":"select","itemId":"i154795","after":"tests/test_send_log.py (~25 s): every kind of send, limit episode and upload as rows of the real SQLite file, over create_app + QwenClient on FakeQwen, FakeQwenCode (HTTP) and, for re-posts after a captcha or a lost page, BrowserTransport on FakeChrome. Two processes, a killed writer, a damaged and a read-only file are real; the full disk is SQLite's max_page_count. A new path that sends to Qwen needs a test here with its row. The POSIX permission test is skipped on Windows. Not shown by the fakes: which sends Qwen counts toward a limit."}
{"id":"rfe5030","at":"2026-12-23T20:39:12.761Z","origin":"ai","by":"coder","reason":"Traps found while writing the tests","op":"add","section":"known","itemId":"i0c3e7c","after":"Rows are written by a thread: call SENDS.flush() before reading the file (rows() in the test file does; in an async test use asyncio.to_thread). conftest's no_disk_waits turns off SQLite's fsync for every test, else each new sends.db costs up to a second; so no test covers a power cut. In real use synchronous is NORMAL."}
{"id":"r2a06ca","at":"2026-12-23T21:12:23.098Z","origin":"ai","by":"coder","reason":"Found while running the mutants","op":"add","section":"prove","itemId":"if843d5","after":"Read WHICH test killed a mutant, not only that one did: a flaky two-process test once \"killed\" a client.py mutant it cannot reach. After changing how rows are written, repeat the two-process write (the _WRITER script of test_two_processes_write_every_row_and_one_episode) at least 25 times: the single run passed often while rows were being lost in 10 of 25."}
{"id":"rd9fd05","at":"2026-12-23T21:48:23.635Z","origin":"ai","by":"coder","reason":"New test file for the in-memory limits, next to the on-disk record.","op":"add","section":"select","itemId":"ice6a11","after":"The limits a running account remembers (usage.py: which turn ends one, looking without a probe, a caller's own key, chats/new in browser mode) are not this file: tests/test_limits_read.py. After changing them also run test_model_limit, test_upload_limit, test_usage_server and test_accounts_state."}
{"id":"ra08c9c","at":"2026-12-26T08:36:48.632Z","origin":"ai","by":"agent-20","reason":"The locked-file test now reuses one app.","op":"add","section":"known","itemId":"i866fb6","after":"test_a_locked_file_never_holds_up_a_request warms up one create_app and local(app) client, flushes SENDS off-loop, then times only the second POST under the SQLite lock with longest_stall. Do not include app startup or shutdown in that measurement."}
-->
