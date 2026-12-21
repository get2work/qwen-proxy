---
label: "testing-tray-update"
kind: "testing"
title: "Offline Mac tray update checks"
scope: ["src/qwen_proxy/tray_update.py","tests/test_tray_update.py"]
anchors: []
created: "2026-12-20T06:16:19.310Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- Run `.venv\Scripts\python.exe -m pytest -q tests/test_tray_update.py` with PYTEST_ADDOPTS='-p no:cacheprovider --basetemp=_scratch/<fresh-name>'. Mac fakes GitHub fetch, distribution metadata, subprocesses (including pip and the -c imports), and tray_process._available. test_lost_external_health_does_not_mean_free_port supplies stale stopped status and an occupied port directly to exercise the installer recheck, not the external watcher. No network, GUI or actual package installation. <!-- {"id":"i2e973b","origin":"ai","by":"coder","at":"2026-12-20T06:19:00.757Z"} -->
- On Windows add tests/test_windows_update.py tests/test_mac_window.py to the Mac updater command with the same scratch --basetemp. Windows uses real scratch pythonw venv launchers and Job Objects with fake pip, Git markers in redirected Program Files / LocalAppData, fake GitHub, server and port availability. -k "nonstandard_git or git_removed" exercises check-only and removal across preflight and stop. Mac window uses fake AppKit and tray_update.sys set to darwin. <!-- {"id":"i737eff","origin":"ai","by":"coder","at":"2026-12-20T06:43:30.732Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"r48bd92","at":"2026-12-20T06:16:19.310Z","origin":"ai","by":"coder","reason":"Record coverage and isolation of the updater, distinct from tray launcher and real loopback lifecycle tests.","op":"create","after":"Offline Mac tray update checks"}
{"id":"r87b005","at":"2026-12-20T06:16:19.310Z","origin":"ai","by":"coder","reason":"Record coverage and isolation of the updater, distinct from tray launcher and real loopback lifecycle tests.","op":"add","section":"select","itemId":"i2e973b","after":"Run `.venv\\Scripts\\python.exe -m pytest -q tests/test_tray_update.py` with PYTEST_ADDOPTS='-p no:cacheprovider --basetemp=_scratch/\u003cfresh-name\u003e'. Mac fakes GitHub fetch, distribution metadata, subprocesses (including pip and the -c imports), and tray_process._available. test_lost_external_health_does_not_mean_free_port drives real _External.watch and ProxyProcess.status with mocked health replies; no network, GUI or actual package installation."}
{"id":"r30b5a6","at":"2026-12-20T06:19:00.757Z","origin":"ai","by":"coder","reason":"The watcher retries while occupied, so the updater test now supplies stale status directly.","op":"edit","section":"select","itemId":"i2e973b","before":"Run `.venv\\Scripts\\python.exe -m pytest -q tests/test_tray_update.py` with PYTEST_ADDOPTS='-p no:cacheprovider --basetemp=_scratch/\u003cfresh-name\u003e'. Mac fakes GitHub fetch, distribution metadata, subprocesses (including pip and the -c imports), and tray_process._available. test_lost_external_health_does_not_mean_free_port drives real _External.watch and ProxyProcess.status with mocked health replies; no network, GUI or actual package installation.","after":"Run `.venv\\Scripts\\python.exe -m pytest -q tests/test_tray_update.py` with PYTEST_ADDOPTS='-p no:cacheprovider --basetemp=_scratch/\u003cfresh-name\u003e'. Mac fakes GitHub fetch, distribution metadata, subprocesses (including pip and the -c imports), and tray_process._available. test_lost_external_health_does_not_mean_free_port supplies stale stopped status and an occupied port directly to exercise the installer recheck, not the external watcher. No network, GUI or actual package installation.","was":{"origin":"ai","by":"coder","at":"2026-12-20T06:16:19.310Z"}}
{"id":"rfa2fb6","at":"2026-12-20T06:43:30.732Z","origin":"ai","by":"coder","reason":"Record the offline Windows Git-location regression command and which parts actually run.","op":"add","section":"select","itemId":"i737eff","after":"On Windows add tests/test_windows_update.py tests/test_mac_window.py to the Mac updater command with the same scratch --basetemp. Windows uses real scratch pythonw venv launchers and Job Objects with fake pip, Git markers in redirected Program Files / LocalAppData, fake GitHub, server and port availability. -k \"nonstandard_git or git_removed\" exercises check-only and removal across preflight and stop. Mac window uses fake AppKit and tray_update.sys set to darwin."}
-->
