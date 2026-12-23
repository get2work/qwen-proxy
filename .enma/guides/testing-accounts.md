---
label: "testing-accounts"
kind: "testing"
title: "Several Qwen accounts"
scope: ["src/qwen_proxy/accounts.py","src/qwen_proxy/account_runtime.py","tests/account_fakes.py","tests/test_accounts*.py"]
anchors: []
created: "2026-12-23T17:23:44.860Z"
origin: "ai"
by: "coder"
---

## Which tests, and how to pick them

- test_accounts.py (accounts.json, whose login), test_accounts_state.py (limits, projects, chats, pacing, captcha, relogin, Chrome start/close: real client, transport, captcha and relogin code over fake Chromes), test_accounts_server.py (X-Qwen-Account, /health, log, two Qwen Code accounts through create_app), test_accounts_cli.py. account_fakes.LoginChrome is test_b_browser's FakeChrome that also answers relogin._AUTH_JS. Use account_fakes.local(app), not TestClient: its client address "testclient" is not loopback, so the header is refused. _scratch/accounts/mutants.py undoes each separation in a copy of src. Not covered by any test: a real second Chrome, Qwen's real auth answer, two live logins. <!-- {"id":"id13044","origin":"ai","by":"coder","at":"2026-12-23T17:23:44.860Z"} -->
- Event-loop stalls: account_fakes.logins_lock_held() holds the logins lock in a real second process and longest_stall(work) measures how long the loop stood still (test_accounts_server.py, test_accounts_state.py -k "another_process or cannot_be_noted"). A lock taken in the same process would not show it. <!-- {"id":"i53f981","origin":"ai","by":"coder","at":"2026-12-23T19:58:09.550Z"} -->
- Groups: test_account_groups.py (create_app: first account per project, pins, X-Qwen-Group, trust, hand edits), test_accounts.py and test_accounts_cli.py -k group. A new problem load() can find needs a row in test_accounts.py test_a_file_that_may_have_groups_never_counts_as_one_without, or in the test after it. rotation.py: test_rotation.py, pure; the server does not call Turn yet, so no test there shows a request moving. Rules are broken one at a time by _scratch/rotation_build/mutants.py and mutants2.py (also code/auth.py). In an async server test, cli.main(["accounts", ...]) replaces the process Settings: set them again after it. <!-- {"id":"i2e4697","origin":"ai","by":"coder","at":"2026-12-23T22:50:06.645Z"} -->

## Commands

## Where the tests live

## Locks and load

## Checks that cannot pass here

## How to prove a fix

## Known failures and traps

<!-- history
{"id":"rc46b98","at":"2026-12-23T17:23:44.860Z","origin":"ai","by":"coder","reason":"New area; the main testing guide is full (16000 of 16000 characters)","op":"create","after":"Several Qwen accounts"}
{"id":"reef799","at":"2026-12-23T17:23:44.860Z","origin":"ai","by":"coder","reason":"New area; the main testing guide is full (16000 of 16000 characters)","op":"add","section":"select","itemId":"id13044","after":"test_accounts.py (accounts.json, whose login), test_accounts_state.py (limits, projects, chats, pacing, captcha, relogin, Chrome start/close: real client, transport, captcha and relogin code over fake Chromes), test_accounts_server.py (X-Qwen-Account, /health, log, two Qwen Code accounts through create_app), test_accounts_cli.py. account_fakes.LoginChrome is test_b_browser's FakeChrome that also answers relogin._AUTH_JS. Use account_fakes.local(app), not TestClient: its client address \"testclient\" is not loopback, so the header is refused. _scratch/accounts/mutants.py undoes each separation in a copy of src. Not covered by any test: a real second Chrome, Qwen's real auth answer, two live logins."}
{"id":"r580a5d","at":"2026-12-23T19:58:09.550Z","origin":"ai","by":"coder","reason":"New helpers that the next lock or stall test should reuse.","op":"add","section":"select","itemId":"i53f981","after":"Event-loop stalls: account_fakes.logins_lock_held() holds the logins lock in a real second process and longest_stall(work) measures how long the loop stood still (test_accounts_server.py, test_accounts_state.py -k \"another_process or cannot_be_noted\"). A lock taken in the same process would not show it."}
{"id":"rd1eec7","at":"2026-12-23T21:12:23.098Z","origin":"ai","by":"coder","reason":"Order dependence found on 2026-12-23","op":"add","section":"known","itemId":"i35102a","after":"tests/test_accounts_state.py test_a_captcha_is_waited_for_and_counted_on_its_own_account needs captcha.CAPTCHA.count 0: it fails when tests/test_b_browser.py runs before it in one process (also at 9b007ca), since that file leaves the global count raised. In name order it passes."}
{"id":"r084af1","at":"2026-12-23T21:48:23.635Z","origin":"ai","by":"coder","reason":"Fixed: conftest._reset_process_state resets captcha.CAPTCHA.count (test_limits_read.py checks it); both orders pass.","op":"remove","section":"known","itemId":"i35102a","before":"tests/test_accounts_state.py test_a_captcha_is_waited_for_and_counted_on_its_own_account needs captcha.CAPTCHA.count 0: it fails when tests/test_b_browser.py runs before it in one process (also at 9b007ca), since that file leaves the global count raised. In name order it passes.","was":{"origin":"ai","by":"coder","at":"2026-12-23T21:12:23.098Z"}}
{"id":"r0eaa5a","at":"2026-12-23T22:05:11.156Z","origin":"ai","by":"coder","reason":"New test files for groups and rotation logic, and a trap met while writing them.","op":"add","section":"select","itemId":"i2e4697","after":"Groups: test_account_groups.py (create_app: first account per project, pins, X-Qwen-Group, trust, broken file), test_accounts.py and test_accounts_cli.py -k group. rotation.py: test_rotation.py, pure; the server does not call Turn yet, so no test there shows a request moving. Rules are broken one at a time by _scratch/rotation_build/mutants.py. In an async server test, cli.main([\"accounts\", ...]) replaces the process Settings: set them again after it."}
{"id":"r457b7d","at":"2026-12-23T22:50:06.645Z","origin":"ai","by":"coder","reason":"Second round after the review: fail-closed file, second mutant table.","op":"edit","section":"select","itemId":"i2e4697","before":"Groups: test_account_groups.py (create_app: first account per project, pins, X-Qwen-Group, trust, broken file), test_accounts.py and test_accounts_cli.py -k group. rotation.py: test_rotation.py, pure; the server does not call Turn yet, so no test there shows a request moving. Rules are broken one at a time by _scratch/rotation_build/mutants.py. In an async server test, cli.main([\"accounts\", ...]) replaces the process Settings: set them again after it.","after":"Groups: test_account_groups.py (create_app: first account per project, pins, X-Qwen-Group, trust, hand edits), test_accounts.py and test_accounts_cli.py -k group. A new problem load() can find needs a row in test_accounts.py test_a_file_that_may_have_groups_never_counts_as_one_without, or in the test after it. rotation.py: test_rotation.py, pure; the server does not call Turn yet, so no test there shows a request moving. Rules are broken one at a time by _scratch/rotation_build/mutants.py and mutants2.py (also code/auth.py). In an async server test, cli.main([\"accounts\", ...]) replaces the process Settings: set them again after it.","was":{"origin":"ai","by":"coder","at":"2026-12-23T22:05:11.156Z"}}
-->
