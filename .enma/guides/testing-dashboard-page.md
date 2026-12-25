---
label: "testing-dashboard-page"
kind: "testing"
title: "The dashboard page's own tests, and deleting old chats"
scope: ["src/qwen_proxy/server/ui/**","tests/ui/**","tests/test_ui_page.py","src/qwen_proxy/chats.py","tests/test_prune_used_since.py"]
anchors: []
created: "2026-12-25T14:01:46.422Z"
origin: "ai"
by: "agent-20"
---

## Which tests, and how to pick them

- Page tests in tests/ui/, over tests/ui/dom_stub.mjs and a fake /ui/api: settings.test.mjs and settings_address.test.mjs (sub-tabs, search, addresses through app.js), signin.test.mjs and accounts.test.mjs (Accounts tab), chats_clean.test.mjs (delete old chats), history.test.mjs (usage history), from_the_page.test.mjs (project switches and folders, Qwen Code mode, log copy and download, offline and update help). tests/test_ui_page.py runs the node tests and checks that every file in ui/assets is served and referenced. <!-- {"id":"ia6f7ef","origin":"ai","by":"agent-20","at":"2026-12-25T14:01:46.422Z"} -->
- POST /ui/api/chats/prune with older_than (a chat used since it was chosen stays): tests/test_prune_used_since.py, the real route, chat record and client, BrowserTransport over test_b_browser's fake Chrome for the captcha case. <!-- {"id":"ie366bd","origin":"ai","by":"agent-20","at":"2026-12-25T14:01:46.473Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

- The DOM stand-in has no layout: overflow and focus rings need a browser. How the real chat.qwen.ai page sends a parked delete again after a captcha is not tested. <!-- {"id":"ib10c2e","origin":"ai","by":"agent-20","at":"2026-12-25T14:01:46.539Z"} -->

## How to prove a fix

## Known failures and traps

- client.create_chat runs inside `with CHATS.running(...)`: a test that replaces chat_log.CHATS needs MagicMock(spec=...), a plain Mock is no context manager (tests/test_mcp_http.py). <!-- {"id":"i5772e8","origin":"ai","by":"agent-20","at":"2026-12-25T14:01:46.514Z"} -->

<!-- history
{"id":"reb1bc7","at":"2026-12-25T14:01:46.422Z","origin":"ai","by":"agent-20","reason":"new page tests; the general testing guide is full","op":"create","after":"The dashboard page's own tests, and deleting old chats"}
{"id":"r8c03bb","at":"2026-12-25T14:01:46.422Z","origin":"ai","by":"agent-20","reason":"new page tests; the general testing guide is full","op":"add","section":"select","itemId":"ia6f7ef","after":"Page tests in tests/ui/, over tests/ui/dom_stub.mjs and a fake /ui/api: settings.test.mjs and settings_address.test.mjs (sub-tabs, search, addresses through app.js), signin.test.mjs and accounts.test.mjs (Accounts tab), chats_clean.test.mjs (delete old chats), history.test.mjs (usage history), from_the_page.test.mjs (project switches and folders, Qwen Code mode, log copy and download, offline and update help). tests/test_ui_page.py runs the node tests and checks that every file in ui/assets is served and referenced."}
{"id":"r7968a2","at":"2026-12-25T14:01:46.473Z","origin":"ai","by":"agent-20","reason":"new test file with 90fbf58","op":"add","section":"select","itemId":"ie366bd","after":"POST /ui/api/chats/prune with older_than (a chat used since it was chosen stays): tests/test_prune_used_since.py, the real route, chat record and client, BrowserTransport over test_b_browser's fake Chrome for the captcha case."}
{"id":"re2016a","at":"2026-12-25T14:01:46.514Z","origin":"ai","by":"agent-20","reason":"trap met when 90fbf58 came","op":"add","section":"known","itemId":"i5772e8","after":"client.create_chat runs inside `with CHATS.running(...)`: a test that replaces chat_log.CHATS needs MagicMock(spec=...), a plain Mock is no context manager (tests/test_mcp_http.py)."}
{"id":"r765ccb","at":"2026-12-25T14:01:46.539Z","origin":"ai","by":"agent-20","reason":"limits stated in the tests","op":"add","section":"cannot","itemId":"ib10c2e","after":"The DOM stand-in has no layout: overflow and focus rings need a browser. How the real chat.qwen.ai page sends a parked delete again after a captcha is not tested."}
-->
