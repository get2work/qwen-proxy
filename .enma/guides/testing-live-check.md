---
label: "testing-live-check"
kind: "testing"
title: "The live-test kit (python -m qwen_proxy.live_check)"
scope: ["src/qwen_proxy/live_check.py","docs/LIVE_TEST.md","tests/test_live_check.py"]
anchors: []
created: "2026-12-24T19:48:03.823Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- test_live_check.py: the kit as a real second process against create_app on a free port, one fake Qwen per account; `Person` answers its questions. Every run also checks that each line to send is a sentence of the source with harmless values. Not covered: a real Qwen, Chrome, captcha or Mac. <!-- {"id":"i2db566","origin":"ai","by":"coder","at":"2026-12-24T19:48:03.823Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r5f5b7c","at":"2026-12-24T19:48:03.823Z","origin":"ai","by":"coder","reason":"came with d621e8e; the guide `testing` has no room left","op":"create","after":"The live-test kit (python -m qwen_proxy.live_check)"}
{"id":"rd1e9ab","at":"2026-12-24T19:48:03.823Z","origin":"ai","by":"coder","reason":"came with d621e8e; the guide `testing` has no room left","op":"add","section":"select","itemId":"i2db566","after":"test_live_check.py: the kit as a real second process against create_app on a free port, one fake Qwen per account; `Person` answers its questions. Every run also checks that each line to send is a sentence of the source with harmless values. Not covered: a real Qwen, Chrome, captcha or Mac."}
-->
