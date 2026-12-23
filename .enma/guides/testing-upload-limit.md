---
label: "testing-upload-limit"
kind: "testing"
title: "Qwen's daily file-upload limit"
scope: ["src/qwen_proxy/upload.py","src/qwen_proxy/client.py","src/qwen_proxy/usage.py","src/qwen_proxy/model_info.py","src/qwen_proxy/attachments.py","tests/test_upload_limit.py","tests/ui/upload_limit.test.mjs"]
anchors: []
created: "2026-12-23T19:58:09.550Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- tests/test_upload_limit.py: create_app + QwenClient over FakeQwen with the refusal captured live on 2026-12-23 (JSON and streaming): text instead of uploads, prompt size (qwen3.5-omni-plus has the small cap), older and newest files, short rate limits, probe, two accounts, API keys, reused chats. tests/ui/upload_limit.test.mjs: Usage dialog and request details. Also run test_file_parts, test_usage_server, test_model_limit, test_fallback, test_request_timing, test_c_client. Filler for size tests must be prose ("line "): runs of 40+ letters, digits and non-ASCII count double (model_info.prompt_chars). Not shown by the fakes: whether Qwen takes prompts this long, how it words a refusal of one, and whether RateLimited ever means a short limit. <!-- {"id":"i2e3d3b","origin":"ai","by":"coder","at":"2026-12-23T19:58:09.550Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r691557","at":"2026-12-23T19:58:09.550Z","origin":"ai","by":"coder","reason":"New behaviour with its own test files; the main testing guide is at its size limit.","op":"create","after":"Qwen's daily file-upload limit"}
{"id":"r930d42","at":"2026-12-23T19:58:09.550Z","origin":"ai","by":"coder","reason":"New behaviour with its own test files; the main testing guide is at its size limit.","op":"add","section":"select","itemId":"i2e3d3b","after":"tests/test_upload_limit.py: create_app + QwenClient over FakeQwen with the refusal captured live on 2026-12-23 (JSON and streaming): text instead of uploads, prompt size (qwen3.5-omni-plus has the small cap), older and newest files, short rate limits, probe, two accounts, API keys, reused chats. tests/ui/upload_limit.test.mjs: Usage dialog and request details. Also run test_file_parts, test_usage_server, test_model_limit, test_fallback, test_request_timing, test_c_client. Filler for size tests must be prose (\"line \"): runs of 40+ letters, digits and non-ASCII count double (model_info.prompt_chars). Not shown by the fakes: whether Qwen takes prompts this long, how it words a refusal of one, and whether RateLimited ever means a short limit."}
-->
