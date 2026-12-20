---
label: "testing-tray-install"
kind: "testing"
title: "Tray launcher preflight"
scope: ["src/qwen_proxy/tray_install.py","tests/test_tray_install.py","tests/test_tray_cli.py"]
anchors: []
created: "2026-12-20T00:49:39.692Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- With TEMP/TMP under _scratch run `.venv\Scripts\python.exe -m pytest -q tests/test_tray_install.py tests/test_tray_cli.py`. test_launcher_sees_only_its_venv uses real -I interpreters in pip-free temporary venvs (pythonw.exe when available), fake modules that raise if imported and mocked launcher backends. test_tray_mac.py stubs _check_launcher to test the bundle independently. <!-- {"id":"i638f92","origin":"ai","by":"coder","at":"2026-12-20T00:49:39.692Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r16928b","at":"2026-12-20T00:49:39.692Z","origin":"ai","by":"coder","reason":"The main guide is at capacity; record how to exercise the new isolated preflight without touching a desktop.","op":"create","after":"Tray launcher preflight"}
{"id":"r2f0e0f","at":"2026-12-20T00:49:39.692Z","origin":"ai","by":"coder","reason":"The main guide is at capacity; record how to exercise the new isolated preflight without touching a desktop.","op":"add","section":"select","itemId":"i638f92","after":"With TEMP/TMP under _scratch run `.venv\\Scripts\\python.exe -m pytest -q tests/test_tray_install.py tests/test_tray_cli.py`. test_launcher_sees_only_its_venv uses real -I interpreters in pip-free temporary venvs (pythonw.exe when available), fake modules that raise if imported and mocked launcher backends. test_tray_mac.py stubs _check_launcher to test the bundle independently."}
-->
