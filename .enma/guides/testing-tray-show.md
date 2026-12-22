---
label: "testing-tray-show"
kind: "testing"
title: "Opening the tray again, start retry and failure text"
scope: ["src/qwen_proxy/tray_show.py","src/qwen_proxy/tray.py","tests/test_tray_show.py","tests/test_tray_menu.py"]
anchors: []
created: "2026-12-22T03:33:48.028Z"
origin: "ai"
by: "frontend"
---

## Which tests, and how to pick them

- _scratch/tray_reopen/run.cmd NAME runs the five tray UI files with a local basetemp and pystray's dummy backend. test_tray_show.py uses real processes, tray.lock and request files; window, icon and timer are fakes. Its children run with -I and import the real src, not a PYTHONPATH copy. Retry tests (test_tray_menu.py) use a fake tray.time clock and a fake ProxyProcess, including cancel(). _scratch/tray_reopen/mutants.py undoes each guard in a copy of src. Errors raised in a fake start() are caught by the worker: assert in the test instead. <!-- {"id":"i56fe4a","origin":"ai","by":"frontend","at":"2026-12-22T03:33:48.028Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r3d314c","at":"2026-12-22T03:33:48.028Z","origin":"ai","by":"frontend","reason":"New request-file mechanism and automatic start retry needed their own instructions.","op":"create","after":"Opening the tray again, start retry and failure text"}
{"id":"rdd06f1","at":"2026-12-22T03:33:48.028Z","origin":"ai","by":"frontend","reason":"New request-file mechanism and automatic start retry needed their own instructions.","op":"add","section":"select","itemId":"i56fe4a","after":"_scratch/tray_reopen/run.cmd NAME runs the five tray UI files with a local basetemp and pystray's dummy backend. test_tray_show.py uses real processes, tray.lock and request files; window, icon and timer are fakes. Its children run with -I and import the real src, not a PYTHONPATH copy. Retry tests (test_tray_menu.py) use a fake tray.time clock and a fake ProxyProcess, including cancel(). _scratch/tray_reopen/mutants.py undoes each guard in a copy of src. Errors raised in a fake start() are caught by the worker: assert in the test instead."}
-->
