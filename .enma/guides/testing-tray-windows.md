---
label: "testing-tray-windows"
kind: "testing"
title: "Isolating Windows shortcuts"
scope: ["src/qwen_proxy/tray_windows.py","tests/test_tray_windows.py"]
anchors: []
created: "2026-12-20T00:28:29.235Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- Windows: .venv\Scripts\python.exe -m pytest -q tests/test_tray_windows.py redirects tray_windows._folder to _scratch/tray_windows (real IShellLinkW, stub artwork). HOME/APPDATA alone do not isolate Windows known folders; never exercise launcher installation or login settings against the real profile. <!-- {"id":"i2a6141","origin":"ai","by":"coder","at":"2026-12-20T00:28:29.235Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

- Run tests/test_tray_windows.py -k reinstall for real scratch Shell links across simulated venvs. Removing the Startup refresh in install fails [enabled] on the old target after deleting the interpreter; [disabled] and [foreign] check absence and byte preservation. <!-- {"id":"i474297","origin":"ai","by":"coder","at":"2026-12-20T00:48:27.007Z"} -->

## Known failures and traps

<!-- history
{"id":"r80cefe","at":"2026-12-20T00:28:29.235Z","origin":"ai","by":"coder","reason":"The project testing guide reached its size cap. Record the Windows-specific isolation requirement without removing other items.","op":"create","after":"Isolating Windows shortcuts"}
{"id":"r52a346","at":"2026-12-20T00:28:29.235Z","origin":"ai","by":"coder","reason":"The project testing guide reached its size cap. Record the Windows-specific isolation requirement without removing other items.","op":"add","section":"select","itemId":"i2a6141","after":"Windows: .venv\\Scripts\\python.exe -m pytest -q tests/test_tray_windows.py redirects tray_windows._folder to _scratch/tray_windows (real IShellLinkW, stub artwork). HOME/APPDATA alone do not isolate Windows known folders; never exercise launcher installation or login settings against the real profile."}
{"id":"rdfb42c","at":"2026-12-20T00:48:27.007Z","origin":"ai","by":"coder","reason":"Record the red/green proof for reinstall without touching real Startup or launching the tray.","op":"add","section":"prove","itemId":"i474297","after":"Run tests/test_tray_windows.py -k reinstall for real scratch Shell links across simulated venvs. Removing the Startup refresh in install fails [enabled] on the old target after deleting the interpreter; [disabled] and [foreign] check absence and byte preservation."}
-->
