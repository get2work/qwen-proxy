# Code map: src/qwen_proxy

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/account_changes.py"
kind: "where"
text: "Every edit of groups, labels and on/off, for cli._accounts* and server/accounts_api.py: change(edit) loads, edits and saves inside accounts.changing(); notes() says what a change does that its line does not show. The rules themselves stay in accounts._check and _check_groups. Tests: test_accounts_cli.py, test_accounts_api.py."
hash: "shape2:10b76acfc66154f5"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/account_changes.py"
kind: "where"
text: "Every change of accounts.json for cli._accounts* and server/accounts_api.py: adding (add_browser, add_code: port and folder chosen here), taking_over, removed, deleting a removed account's profile (delete_profile, keep_reason, foreign_file), groups, labels, on/off. change(edit) loads, edits and saves inside accounts.changing(); notes() says what a change does that its line does not show. The rules of the file stay in accounts._check and _check_groups. Tests that add accounts patch account_changes.port_free. Tests: test_accounts_cli.py, test_accounts_api.py, test_accounts_signin.py."
hash: "shape2:7c4ebef18cfbd858"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/account_changes.py"
symbol: "_left_behind"
ordinal: 0
kind: "trap"
text: "Not CHATS.records(): that reads the file (30 ms with 5000 chats, on the server's loop) and replaces the dict of records, so calling it in a thread can lose a chat that is recorded meanwhile. _ensure() gives what was read last."
evidence: "`for record in CHATS._ensure().values():  # as last read: records() reads the file, and this runs on the server's loop`"
hash: "span2:d2ae512bbf14d5c8"
quote: "quote:dc68e59c1b9243b1"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/account_changes.py"
symbol: "_left_behind"
ordinal: 0
kind: "trap"
text: "Account change warnings count the last known records, not a disk refresh. Keep CHATS.records() off the server loop; use ready() or records_apart() before relying on current()."
evidence: "`for record in CHATS.current():`"
hash: "span2:261b91eb2296b56c"
quote: "quote:ce88a16db399b6ba"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/account_changes.py"
symbol: "taking_over"
ordinal: 0
kind: "how"
text: "take_over of POST/PATCH /ui/api/accounts: the account joins, last, the group of the account with the same Qwen login (linked pair), else the default account's, else the one for other projects; without any a group \"main\" is made with BOTH default logins for every project in no group (a group lacking one refuses what needs it). Nothing changes for an account already in a group. Until its sign-in is confirmed the account sends nothing. Tests: test_accounts_signin.py."
hash: "span2:23baf8eebb4bd154"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai userinfo whose login it is, once per access token (about every 15 min in use), before a turn that CodeRoute.may_take says could go to Qwen Code (app._code_turn). Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is the NoWeb object (no weekly %, no projects; its captcha is the linked account's, for QWEN_CODE_MODE=fallback) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web. Health field \"verified\". Tests: test_accounts_server.py (fixture code: who, asked, gate)."
hash: "span2:4624135c6f90cdff"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai userinfo whose login it is, once per access token (about every 15 min in use), before a turn that CodeRoute.may_take says could go to Qwen Code (app._code_turn). accounts.check_login then runs in a thread (it can wait 2 s for another process) and its returned version goes into _checked. Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is the NoWeb object (no weekly %, no projects; its captcha is the linked account's, for QWEN_CODE_MODE=fallback) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web. Health field \"verified\". Tests: test_accounts_server.py (fixture code: who, asked, gate)."
hash: "span2:e04668fa45f80637"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai userinfo whose login it is, once per access token (about every 15 min in use), before a turn that CodeRoute.may_take says could go to Qwen Code (app._code_turn). accounts.check_login then runs in a thread (it can wait 2 s for another process) and its returned version goes into _checked. Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is the NoWeb object (no weekly %, no projects; its captcha is the linked account's, for QWEN_CODE_MODE=fallback) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web. Health field \"verified\". The route gets account=config.id for send_log. Tests: test_accounts_server.py (fixture code: who, asked, gate)."
hash: "span2:06b0a806bd38653f"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai userinfo whose login it is, once per access token (about every 15 min in use), before a turn that CodeRoute.may_take says could go to Qwen Code (app._code_turn). accounts.check_login then runs in a thread through code.auth._in_thread (it can wait 2 s for another process; a cancelled request keeps _confirming until the thread has ended, or a later check could be written first) and its returned version goes into _checked. Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is the NoWeb object (no weekly %, no projects; its captcha is the linked account's, for QWEN_CODE_MODE=fallback) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web. Health field \"verified\". The route gets account=config.id for send_log. Tests: test_accounts_server.py (fixture code: who, asked, gate)."
hash: "span2:a3a8ac320d4e5709"
written: "2026-12-23"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai userinfo whose login it is, once per access token (about every 15 min in use), before a turn that could go to Qwen Code (app._code_turn after CodeRoute.may_take; code_moving._trouble for each account of a group). accounts.check_login then runs in a thread through code.auth._in_thread (it can wait 2 s for another process; a cancelled request keeps _confirming until the thread has ended, or a later check could be written first) and its returned version goes into _checked. `confirmed`: Qwen said so at the last confirm. Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is the NoWeb object (no weekly %, no projects; its captcha is the linked account's, for QWEN_CODE_MODE=fallback) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web, and a group goes on to its next Code account. Health field \"verified\". The route gets account=config.id for send_log. Tests: test_accounts_server.py (fixture code: who, asked, gate), test_code_moving.py."
hash: "span2:ee0eaef657fc51c1"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "CodeRuntime"
ordinal: 0
kind: "how"
text: "confirm() asks auth.qwen.ai whose login it is, once per access token, before a turn that could go to Qwen Code (app._code_turn after CodeRoute.may_take; code_moving._trouble) and in signin._code. accounts.check_login then runs in a thread through code.auth._in_thread (it can wait 2 s for another process; a cancelled request keeps _confirming until the thread has ended) and its returned version goes into _checked. `confirmed`: Qwen said so at the last confirm. Passed: route.web becomes the linked browser account. Until then, and for CONFIRM_AGAIN 60 s after a failed question, route.web is NoWeb (no weekly %, no projects; its captcha is the linked account's) and app passes transport=None. Both are needed: NoWeb with the linked transport would read the linked account's data. A wrong login is a 409, except that an automatic turn of the linked BROWSER account goes to the web, and a group goes on to its next Code account. Health field \"verified\". The route gets account=config.id for send_log. Tests: test_accounts_server.py (fixture code), test_code_moving.py."
hash: "span2:40e8134f758aebd9"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner; web or code is None when there is no (enabled) partner and the callers raise no_web()/no_code(), never use the default's. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose adds the header, trust, API-key and conversation-owner rules. A changed port or path in accounts.json is not picked up by a runtime that exists (restart). Tests: test_accounts_state.py, test_accounts_server.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:3cc5b8f16b585815"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner; web or code is None when there is no (enabled) partner and the callers raise no_web()/no_code(), never use the default's. choose links the Code runtime to its browser account, but the route sees that only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose adds the header, trust, API-key and conversation-owner rules. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:47fddce64de30153"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner. of_group(known, group, only_default=) returns the first ENABLED account of each list of a group (rotation.first), which can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; the callers raise no_web()/no_code(), never use the default's. The Code runtime is linked to its own browser account, seen by the route only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose / _grouped add the header, trust, API-key, conversation-owner and project rules. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:5581224c52c7f476"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner. of_group(known, group, only_default=) returns the first ENABLED account of each list of a group (rotation.first), which can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; the callers raise no_web()/no_code(), never use the default's; with only_default (an untrusted caller) both are not_for_this_caller(), which names no group. The Code runtime is linked to its own browser account, seen by the route only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose / _grouped add the header, trust, API-key, conversation-owner and project rules. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:03fb8e618ba04a8f"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner. of_group(known, group, only_default=) returns the first ENABLED account of each list of a group (rotation.first), which can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; the callers raise no_web()/no_code(), never use the default's; with only_default (an untrusted caller) both are not_for_this_caller(), which names no group. The Code runtime is linked to its own browser account, seen by the route only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose / _grouped add the header, trust, API-key, conversation-owner and project rules. close() closes all at once. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:95a4aae17fd6c3ac"
written: "2026-12-23"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner. of_group(known, group, only_default=) returns the first ENABLED account of each list of a group (rotation.first) and the file they are from (Chosen.known, which server/moving.py takes the other members from); the two can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; the callers raise no_web()/no_code(), never use the default's; with only_default (an untrusted caller) both are not_for_this_caller(), which names no group. The Code runtime is linked to its own browser account, seen by the route only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. app._choose / _grouped add the header, trust, API-key, conversation-owner and project rules. close() closes all at once. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:c49b93c888bc05ff"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code): the default pair without a name, else the named account and its linked partner. of_group(known, group, only_default=) returns the first ENABLED account of each list of a group (rotation.first) and the file they are from (Chosen.known, which server/moving.py and code_moving.py take the other members from); the two can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; the callers raise no_web()/no_code(), never use the default's; with only_default (an untrusted caller) both are not_for_this_caller(), which names no group. The Code runtime is linked to its own browser account, seen by the route only after CodeRuntime.confirm. DefaultWeb/DefaultCode are properties reading the module singletons (usage.USAGE, captcha.CAPTCHA, router.CODE, ...) at use, so tests that monkeypatch those names still work. close() closes all at once. A changed port or path in accounts.json is not picked up by a runtime that exists, and a removed or disabled account's Chrome stays open until close() (restart). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:d783a585ba3f863b"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "Runtimes"
ordinal: 0
kind: "how"
text: "RUNTIMES holds one WebAccount / CodeRuntime per ADDED account, made at first use. choose(name, owner=) returns Chosen(web, code). of_group(known, group, only_default=) returns the first ENABLED account of each list; the two can be two logins: ask Chosen.code_sees_web before giving the Code route anything of the web account. web or code is None when there is none; callers raise no_web()/no_code(), never use the default's; with only_default both are not_for_this_caller(). DefaultWeb/DefaultCode read the module singletons at use, so tests that monkeypatch those names work. A changed browser port or path in accounts.json is not picked up by a runtime that exists; a changed Code credentials path replaces the CodeRuntime (running_code; the old one closes at shutdown). drop() forgets an account that server/removing.py removed; one removed by the CLI or disabled keeps its Chrome until close(). Tests: test_accounts_state.py, test_accounts_server.py, test_account_groups.py, test_accounts_signin.py; conftest clears RUNTIMES and replaces account_runtime.new_limiter."
hash: "span2:7bd99ad667146e54"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/account_runtime.py"
symbol: "check_usable"
ordinal: 1
kind: "how"
text: "WebAccount.check_usable is the one gate for \"nothing may use this account's Chrome\": BrowserTransport._ensure calls it first. It raises while the account is being removed (`leaving`) and while somebody signs in, unless switches.logged_in is True. DefaultWeb's never raises. signin.py goes around it with BrowserTransport.open_window. Tests: test_accounts_signin.py."
hash: "span2:edef62e64c70b996"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "_check_groups"
ordinal: 0
kind: "how"
text: "What keeps two groups apart: each account id (per list) and each project (casefolded) in one group at most, one group with other_projects, and a linked Code/browser pair in one group; the default Qwen Code login and the default browser account count as such a pair. \"default\" is a member id in both lists. It runs on load and on save, so the CLI relies on it for its error messages. The \"groups\" key is written only when there are groups: an older version refuses a file with it. Tests: test_accounts.py -k group."
hash: "span2:937d9dcf7958b74a"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "changing"
ordinal: 0
kind: "how"
text: "Cross-process lock (accounts.json.lock, code.auth._try_lock: the OS drops it when the holder dies) around load + change + save. Every new writer of accounts.json must load INSIDE it. Not reentrant: a nested command in the same process times out after _LOCK_WAIT 10 s. Never hold it while a person signs in (warmup, device flow run after it). Tests: test_accounts_cli.py starts real processes (_PROCESS, _HOLDER)."
hash: "span2:16a1561c0bce23a0"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "check_login"
ordinal: 0
kind: "how"
text: "Which Qwen login an added account is: the first email seen is kept as sha256(id NUL email) in accounts/<id>/login.json; another one, or one another account of the same kind (or, for browsers, the default) has, raises WrongLogin. A Code account must match its linked browser account when that login is known. Callers: WebAccount.check_login from BrowserTransport._check_who (each new tab token, and again after logins_version() changes), and cli._accounts_code_login (Code: ONLY there, a LoginFlow started in the server does not check). The default account is only noted (note_default_login), never refused. Tests: test_accounts.py, test_accounts_state.py."
hash: "span2:c800d90401c766c6"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "check_login"
ordinal: 0
kind: "how"
text: "Which Qwen login an added account is: the first email seen is kept as sha256(id NUL email) in accounts/<id>/login.json; another one, or one another account of the same kind (or, for browsers, the default) has, raises WrongLogin. A linked Code/browser pair is compared in BOTH directions, so the one seen second is refused. The work is in _check_login, under accounts/logins.lock (_LOGINS_WAIT 2 s, blocks the caller's event loop: held for file reads only), because the server and the CLI both write login.json. login.json's \"unverified\": true (mark_unverified, set by the CLI before a device flow) is cleared only by a passed check; verified() reads it. Callers: WebAccount.check_login from BrowserTransport._check_who, CodeRuntime.confirm, cli._accounts_code_login. The default account is only noted, never refused; the default Qwen Code login is never compared. Tests: test_accounts.py, test_accounts_server.py."
hash: "span2:f5fb46bc986ed165"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "check_login"
ordinal: 0
kind: "how"
text: "Which Qwen login an added account is: the first email seen is kept as sha256(id NUL email) in accounts/<id>/login.json; another one, or one another account of the same kind (or, for browsers, the default) has, raises WrongLogin. A linked Code/browser pair is compared in BOTH directions, so the one seen second is refused. The work is in _check_login, under accounts/logins.lock (_LOGINS_WAIT 2 s, time.sleep), because the server and the CLI both write login.json; the server therefore calls it (and note_default_login) with asyncio.to_thread. It returns the logins_version read INSIDE the lock: callers keep that one, since a version read after the await may count a login this check did not see. login.json's \"unverified\": true (mark_unverified, set by the CLI before a device flow) is cleared only by a passed check; verified() reads it. Callers: WebAccount.check_login (async) from BrowserTransport._compare_login, CodeRuntime.confirm, cli._accounts_code_login (sync). The default account is only noted, never refused; the default Qwen Code login is never compared. Tests: test_accounts.py, test_accounts_server.py, test_accounts_state.py."
hash: "span2:1754f51f766b9c47"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "check_login"
ordinal: 0
kind: "how"
text: "Which Qwen login an added account is: the first email seen is kept as sha256(id NUL email) in accounts/<id>/login.json; another one, or one another account of the same kind (or, for browsers, the default) has, raises WrongLogin. A linked Code/browser pair is compared in BOTH directions, so the one seen second is refused. The work is in _check_login, under accounts/logins.lock (_LOGINS_WAIT 2 s, time.sleep), because the server and the CLI both write login.json; the server therefore calls it (and note_default_login) in a thread through code.auth._in_thread, never asyncio.to_thread: a cancelled request must wait for the thread, or an older login is noted after a newer one. It returns the logins_version read INSIDE the lock: callers keep that one, since a version read after the await may count a login this check did not see. login.json's \"unverified\": true (mark_unverified, set by the CLI before a device flow) is cleared only by a passed check; verified() reads it. Callers: WebAccount.check_login (async) from BrowserTransport._compare_login, CodeRuntime.confirm, cli._accounts_code_login (sync). The default account is only noted, never refused; the default Qwen Code login is never compared. Tests: test_accounts.py, test_accounts_server.py, test_accounts_state.py."
hash: "span2:1754f51f766b9c47"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "check_login"
ordinal: 0
kind: "how"
text: "Which Qwen login an added account is: the first email seen is kept as sha256(id NUL email) in accounts/<id>/login.json; another one raises WrongLogin, one that another account of the same kind (or, for browsers, the default) has raises SameLogin (`other` = that label). A linked Code/browser pair is compared in BOTH directions. The work is in _check_login, under accounts/logins.lock, because server and CLI both write login.json; the server calls it in a thread through code.auth._in_thread, never asyncio.to_thread. It returns the logins_version read INSIDE the lock. login.json's \"unverified\": true (mark_unverified, before a device flow) is cleared only by a passed check. Callers: WebAccount.check_login (BrowserTransport._compare_login, signin._keep), CodeRuntime.confirm, cli._accounts_wait and cli._accounts_code_login (sync). The default account is only noted, never refused. Tests: test_accounts.py, test_accounts_server.py, test_accounts_state.py."
hash: "span2:1754f51f766b9c47"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "ever"
ordinal: 0
kind: "how"
text: "Whether there is an accounts.json or this process has seen one: what it logged may name an account even after the file is gone. dashboard.told_of_accounts closes the log and strips the request list by it for callers who may not use the accounts; without added accounts nothing changes for them. Tests: test_rotation_together.py -k log."
hash: "span2:add637bf256c17a8"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "load"
ordinal: 0
kind: "trap"
text: "On Windows accounts.json cannot be opened for a moment while a CLI command replaces it (PermissionError, 2 of 44,267 loads). load() tries again for BUSY_WAITS (0.7 s) only where no event loop runs; on the loop it raises _Busy at once. A request must go through app._once_readable / app._chosen, which sleeps on the loop and calls again while AccountsUnreadable.busy: a new caller of load_groups() or RUNTIMES.choose() on the request path needs that too. configured() answers as it did a moment ago. Tests: test_accounts.py refuse_opening, test_account_groups.py -k replaced."
evidence: "`if _on_a_loop():`"
hash: "span2:41529d8c57da81ff"
quote: "quote:3923205af0bec48a"
written: "2026-12-23"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "load"
ordinal: 0
kind: "trap"
text: "On Windows accounts.json cannot be opened for a moment while a CLI command or the dashboard replaces it (PermissionError, 2 of 44,267 loads). load() tries again for BUSY_WAITS (0.7 s) only where no event loop runs; on the loop it raises _Busy at once. A request must go through server/shared.once_readable (app._chosen, moving.in_group), which sleeps on the loop and calls again while AccountsUnreadable.busy: a new caller of load_groups() or RUNTIMES.choose() on the request path needs that too. configured() answers as it did a moment ago. Tests: test_accounts.py refuse_opening, test_account_groups.py -k replaced."
evidence: "`if _on_a_loop():`"
hash: "span2:41529d8c57da81ff"
quote: "quote:3923205af0bec48a"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "load_groups"
ordinal: 0
kind: "how"
text: "Which accounts.json problems stop requests that name no account (503 accounts_unreadable) and which let the default account go on. load() raises _GroupsUnknown, a ConfigError, for everything but an orderly file without groups: unreadable, empty, bad JSON, wrong top level or version, a field twice at any level (_once), an unknown top-level field that looks like a known one (_meant: name close to one, or a value that holds \"projects\"), any mistake while \"groups\" is there and not [], and a file that went away after this process read groups from it (_had_groups; memory only, so a restart forgets it). A plain ConfigError (a bad account, no groups) counts as no accounts. A new check in load() must decide which of the two it raises. Unknown fields that look like nothing known load, are kept in Accounts.extra and written back by save(). Tests: test_accounts.py -k \"groups or newer or goes_away\", test_account_groups.py -k hand_edit."
hash: "span2:7537dfc060155166"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "load_groups"
ordinal: 0
kind: "how"
text: "Which accounts.json problems stop requests that name no account (503 accounts_unreadable) and which let the default account go on. load() raises _GroupsUnknown, a ConfigError, for everything but an orderly file without groups: unreadable, empty, bad JSON, wrong top level or version, a field twice at any level (_once), an unknown top-level field that looks like a known one (_meant: name close to one, or a value that holds \"projects\"), any mistake while \"groups\" is there and not [], and a file that went away after this process read groups from it (_had_groups; memory only, so a restart forgets it). A file another program is just replacing gives AccountsUnreadable.busy = True: see the trap on load. A plain ConfigError (a bad account, no groups) counts as no accounts. A new check in load() must decide which of the two it raises. Unknown fields that look like nothing known load, are kept in Accounts.extra and written back by save(). Tests: test_accounts.py -k \"groups or newer or goes_away\", test_account_groups.py -k hand_edit."
hash: "span2:957a45c0782e362c"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/accounts.py"
symbol: "made_for"
ordinal: 0
kind: "trap"
text: "Never delete or overwrite account.path / a path from accounts.json because load() accepted it: the file is edited by hand, and a relative path elsewhere in the config folder is valid. Only made_for(account) (built from the id, compared after resolving links and junctions) may be deleted; None = keep it and say so. load()'s _check_place refuses paths that hold, are or lie in another account's folder, the accounts root, or the account's own records; _check refuses any overlap between two paths. Paths are compared casefolded on every OS. Tests: test_accounts.py bad-file table, test_accounts_cli.py -k \"only_the_folder or link or elsewhere\"."
evidence: "`return own if not account.custom_path and _same(account.path) == _same(own) == real else None`"
hash: "span2:3541f5bf9f9489f4"
quote: "quote:e1c949954e836297"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/apikey.py"
symbol: "access_token"
ordinal: 0
kind: "how"
text: "Within EARLY_REFRESH (2 x REFRESH_MARGIN = 240 s) of the JWT exp, a request gets the current pair at once and _refresh_later starts one background task per key (_Entry.ahead; set KeyStore._background) running the same locked _refresh; a failure is logged (type + status, key's last 6 chars only) and recorded in _Entry.ahead_failed so that access token is not tried in the background again. Within REFRESH_MARGIN (or force_refresh) the request refreshes itself under the key's lock, as before, and so waits for a background refresh already holding it. KeyStore.close() cancels the tasks (called from QwenClient.close)."
see_also: "tests/test_background_checks.py; tests/test_e_apikey.py"
hash: "span2:ed6918b786ff212d"
written: "2026-12-18"
commit: "8258931"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/apikey.py"
symbol: "access_token"
ordinal: 0
kind: "how"
text: "EARLY_REFRESH may schedule one background refresh per key while returning the current pair. chats.original_login passes ahead=False for a protected change. This skips early scheduling only: force_refresh or expiry within REFRESH_MARGIN still waits under the key lock. See test_background_checks.py and test_chat_owner.py."
hash: "span2:4d9520ba4992a53c"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/attachments.py"
symbol: "file_part"
ordinal: 0
kind: "how"
text: "file/input_file parts -> FilePart (cleaned filename, data repr=False, content_type for Qwen, kind document|text|image); the decoding is in _decode, which first runs check_encodable (lone surrogate in any string or key of the part -> 400 naming the field; check_messages does the same for image_url/input_image parts). Names: clean_name = last path component (/ and \\), Cc/Cf/Zl/Zp/Cs removed, Zs made plain; 1-255 chars after cleaning else 400. Kind by extension, then declared type, then bytes; kind \"text\" ONLY if _decoded: UTF-8 or BOM UTF-16 decodes cleanly AND no C0 control but \\t \\n \\f \\r (_CONTROLS) in either branch; text-named/declared bytes that are not = (\"document\", text/plain), with a NUL = 400. BMP is not in IMAGE_TYPES (file part refused; image_url BMP still uploaded). Decoded ONCE per request: check_messages sets the ContextVar _DECODED (id(part) -> (part, FilePart)); file_part reads it; client._attach_parts calls forget() after upload/inline. Base64 via binascii.a2b_base64(strict_mode=True) over a memoryview of url.encode(). Tests: tests/test_file_parts.py; mutants _scratch/file_parts/mutants.py (54/54 on 2026-12-18)."
evidence: "`found = memo.get(id(part)) if memo is not None else None`"
hash: "span2:7188a23c6a3af9fa"
quote: "quote:72e78125fc0cf10d"
written: "2026-12-18"
commit: "b84227a"
by: "coder"
---

---
file: "src/qwen_proxy/breaker.py"
symbol: "Breaker"
ordinal: 0
kind: "how"
text: "Two accounts that meet a captcha or a block within 10 minutes stop moves because of one for 10 minutes, for EVERY group: the one thing groups have in common, on purpose. Moves at limits go on. solved() takes a captcha back, but what it already stopped stays stopped. In tests one BREAKER is shared by the process; moving.clear() clears it. Tests: test_moving_captcha.py."
hash: "span2:d594eb9aaaa70f9a"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/breaker.py"
symbol: "Breaker"
ordinal: 0
kind: "how"
text: "Two accounts that meet a captcha or a block within 10 minutes stop moves because of one for 10 minutes, for EVERY group: the one thing groups have in common, on purpose. Moves at limits go on. It is in use only when the rules leave at a captcha or block and some group can move (_in_use, rotation.moving_groups). solved() takes a captcha back, but what it already stopped stays stopped. In tests one BREAKER is shared by the process; moving.clear() clears it. Tests: test_moving_captcha.py."
hash: "span2:d594eb9aaaa70f9a"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_captcha_up"
ordinal: 0
kind: "trap"
text: "The activity tick also stays idle while an auto-login runs: it checks RELOGIN.running (the shared shielded task), not a _humans counter, because a request that gives up mid-login leaves the login running. browser.py imports RELOGIN by NAME (like CAPTCHA), so a test that monkeypatches relogin.RELOGIN (test_relogin.py's `fast` fixture does) is not seen by the tick; test_relogin_wiring.py uses the module object that conftest clears."
evidence: "`return bool(self._humans or CAPTCHA.pending or CAPTCHA.solving or RELOGIN.running)`"
see_also: "tests/test_relogin_wiring.py test_the_tick_waits_while_the_tab_logs_in_even_after_the_caller_gave_up"
hash: "span2:6ea2440bad5c376e"
quote: "quote:ad6878a656c2c2d8"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_captcha_up"
ordinal: 0
kind: "trap"
text: "The activity tick also stays idle while an auto-login runs: it checks the account's relogin.running (the shared shielded task), not a _humans counter, because a request that gives up mid-login leaves the login running. State comes from self.account: for the default account that reads captcha.CAPTCHA and relogin.RELOGIN at use, so monkeypatching those module names IS seen here (before the accounts change browser.py imported them by name)."
evidence: "`return bool(self._humans or state.pending or state.solving or self.account.relogin.running)`"
see_also: "tests/test_relogin_wiring.py test_the_tick_waits_while_the_tab_logs_in_even_after_the_caller_gave_up"
hash: "span2:c7ac5412770129d8"
quote: "quote:1151c379bb0fd5b8"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_captcha_up"
ordinal: 0
kind: "trap"
text: "The activity tick also stays idle while an auto-login runs (the account's relogin.running, not a _humans counter, as a request that gives up mid-login leaves the login running) and while somebody signs in (account.signing_in). State comes from self.account: for the default account that reads captcha.CAPTCHA and relogin.RELOGIN at use, so monkeypatching those module names IS seen here."
evidence: "`return bool(self._humans or state.pending or state.solving or self.account.relogin.running or self.account.signing_in)`"
hash: "span2:e4f83fea618430df"
quote: "quote:65899ac3046f8af6"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_headers"
ordinal: 0
kind: "how"
text: "Per-send headers (rebuilt on every fetch_json loop and stream start, so a re-send gets a new X-Request-Id): content-type, source: web, version, Accept: application/json, Accept-Language `<locale>,<lang>;q=0.9`, X-Request-Id uuid4, Timezone (Python-formatted `new Date().toString()` minus the zone name, from the page's UTC offset), X-Accel-Buffering: no on /api/vN/chat/completions only, + Authorization. Locale/offset come from PAGE_ENV_JS, read in _await_baxia once per page load (performance.timeOrigin) or after _ENV_EVERY. Never bx-ua: baxia (2.5.38, loaded by the SPA) replaces window.fetch and signs our in-page fetch itself, and its isAppend() SKIPS signing when bx-ua is already present. fetch_entitlement and the refresh path build their own headers. Every qwen.ai _start first awaits _await_baxia (BAXIA_READY_JS = the site's Pm(): AWSC.configFYEx, baxiaCommon, __baxia__.baxiaPromptInit, baxiaInitialized, getFYModule.getUidToken()); a load that never gets ready warns once and is not waited on again. These evaluates are outside __qpxCall, so _HELPER_VERSION was not bumped."
evidence: "`\"X-Request-Id\": str(uuid.uuid4()), \"Timezone\": _date_string(offset, time.time()),`"
see_also: "tests/test_fewer_challenges.py; docs/SPEC.md §2.7 Fewer challenges; _scratch/waf_research/alicdn/baxia-2.5.38.js"
hash: "span2:bc2220f1bfa8e3d5"
quote: "quote:846709087188d796"
written: "2026-12-17"
commit: "de30113"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_headers"
ordinal: 0
kind: "how"
text: "Per-send headers (rebuilt on every fetch_json loop and stream start, so a re-send gets a new X-Request-Id): content-type, source: web, version, Accept, Accept-Language, X-Request-Id uuid4, Timezone, X-Accel-Buffering: no on chat completions only, x-request-origin on AUTHS_URL only, + Authorization. Locale/offset come from PAGE_ENV_JS. Never bx-ua: baxia (loaded by the SPA) replaces window.fetch and signs our in-page fetch itself, and skips signing when bx-ua is already present. fetch_entitlement and the refresh path build their own headers. Every qwen.ai _start first awaits _await_baxia; a load that never gets ready warns once and is not waited on again."
hash: "span2:56ff453736cf455a"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_keep_active"
ordinal: 0
kind: "trap"
text: "The activity tick (QWEN_PROXY_ACTIVITY mouseMoved paths a minute + FOCUS_JS every rate-th tick) runs from the first _ensure until close(). It must stay idle during any captcha: a stray mouse move during the auto-solver's drag (captcha.CAPTCHA.solving) or a person's breaks the drag. _captcha_up() checks _humans, CAPTCHA.pending and CAPTCHA.solving; it is re-checked before each step of _move. Also waits while _busy. Since 2026-12-17 each tick also reads tab_state.read (TAB_JS + Browser.getWindowForTarget) and skips when tab_state.is_hidden (document hidden OR window minimized; focus emulation does not change document.hidden). A movement already begun when the tab turns hidden finishes (up to 8 inputs). NOTE: browser.py imports CAPTCHA by name, so tests that monkeypatch captcha.CAPTCHA do not reach _captcha_up."
evidence: "`while self._busy or self._captcha_up():`"
see_also: "tests/test_fewer_challenges.py; tests/test_hidden_tab.py test_the_tick_sends_nothing_into_a_hidden_or_minimised_tab"
hash: "span2:7e80ee85d6b08df7"
quote: "quote:29c7859826dcf70c"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_keep_active"
ordinal: 0
kind: "trap"
text: "The activity tick (QWEN_PROXY_ACTIVITY mouseMoved paths a minute + FOCUS_JS every rate-th tick) runs from the first _ensure until close(). It must stay idle during any captcha of its own account: a stray mouse move during the auto-solver's drag or a person's breaks the drag. _captcha_up() checks _humans and the account's captcha pending/solving; it is re-checked before each step of _move. Also waits while _busy. Each tick also reads tab_state.read and skips when tab_state.is_hidden (document hidden OR window minimized; focus emulation does not change document.hidden). A movement already begun when the tab turns hidden finishes (up to 8 inputs). Tests that monkeypatch captcha.CAPTCHA reach it (DEFAULT_WEB reads it at use)."
evidence: "`while self._busy or self._captcha_up():`"
see_also: "tests/test_fewer_challenges.py; tests/test_hidden_tab.py"
hash: "span2:7e80ee85d6b08df7"
quote: "quote:29c7859826dcf70c"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "_start"
ordinal: 0
kind: "how"
text: "After waits, the scoped deleting context requires a matching owner. Run before_send (possibly async), recheck account usability and require the login tag at the page fetch. Creation records CREATOR best effort; no proof leaves the turn usable but unverified for cleanup. See test_chat_owner.py."
hash: "span2:9d94d319330228a6"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "fetch_entitlement"
ordinal: 0
kind: "trap"
text: "locale() (la/tz via LOCALE_JS) and fetch_entitlement (X-DeviceId via DEVICE_JS for the member host) call page.evaluate directly, not the __qpxCall helper. Entitlement sends use _run_request with redirect='error' to avoid replaying a reset or forwarding a bearer to another host. Tests: test_usage.py, test_review_lows.py."
evidence: "`device = await page.evaluate(DEVICE_JS, await_promise=False, timeout=10)`"
hash: "span2:deb7aadcc1fa892d"
quote: "quote:beebf87dc3c85496"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "recheck_captcha"
ordinal: 0
kind: "how"
text: "One Runtime.evaluate without a user gesture returns current origin, ready, performance.timeOrigin and existing verification visibility together. CDPPage.url is only the attach URL. No _ensure, page helper, readiness gate or fetch. The gate's cached load can predate a reload onto a block page (_recover); the dashboard also requires a load later than the actual local block start in milliseconds. No await between revalidating backend, attachment, generation and waiters and the synchronous _check_block_load shared with sends. Tests: tests/test_recheck_tab.py (ASGI + FakeChrome; JS simulated)."
hash: "span2:b583e3ba9d1cd4a8"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/browser.py"
symbol: "recheck_captcha"
ordinal: 0
kind: "how"
text: "One Runtime.evaluate without a user gesture returns current origin, ready, performance.timeOrigin and existing verification visibility together. CDPPage.url is only the attach URL. No _ensure, page helper, readiness gate or fetch. The gate's cached load can predate a reload onto a block page (_recover); the dashboard also requires a load later than the actual local block start in milliseconds. No await between revalidating backend, attachment, generation and waiters and the synchronous _check_block_load shared with sends. Captcha and relogin state are self.account's; the dashboard only calls it for the default account. Tests: tests/test_recheck_tab.py (ASGI + FakeChrome; JS simulated)."
hash: "span2:c6a5dcbbc25d356c"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_Way"
ordinal: 0
kind: "how"
text: "Two per account (CaptchaState._window, _phone), each on its own: when the person was last told of which captcha (tab id and kind). due(): a new captcha at once; never while one is on its way; the same one after _TELL_EVERY (3 minutes) when it got through, after _TELL_AGAIN (15 s) when it failed; a request that just begins to wait (came) tries a failed one at once, and tells once more when the captcha's time ran out since. Only a task that ends in exactly True counts as got through; start(None) means there is nothing to send (no topic) and counts too. The window's task never returns True: FRONT.came sets reached. The sound has no such limit. CaptchaState.gone() starts afresh: solved, blocked, browser closed, or look_again. Tests: test_captcha_told.py."
hash: "span2:dee25b78c102e302"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_Way"
ordinal: 0
kind: "how"
text: "Two per account (CaptchaState._window, _phone), each on its own: when the person was last told of which captcha (tab id and kind). due(): a new captcha at once; never while one is on its way; the same one after _TELL_EVERY (3 minutes) when it got through, after _TELL_AGAIN (15 s) when it failed; a request that just begins to wait (came) tries a failed one at once, and tells once more when the captcha's time ran out since. Only a task that ends in exactly True counts as got through; start(None) means there is nothing to send (no topic) and counts too. For the window FRONT.came sets reached, as _tell's own task (_raise) returns nothing. The sound has no such limit. CaptchaState.gone() starts afresh: solved, blocked, browser closed, or look_again. Tests: test_captcha_told.py."
hash: "span2:dee25b78c102e302"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_hard_block"
ordinal: 0
kind: "how"
text: "wait_for_human uses _hard_block to begin the local cooldown. block_seconds reads get_settings(), not transport settings. CaptchaState.block records the detecting CDPPage separately from the public snapshot, increments blocks only on a new cooldown, and block_started_on(page) gives the active generation's local start in seconds only on that exact attachment. BrowserTransport._human records the last gate load and generation on QwenBlocked. _check_block checks the active generation again after the DevTools await; _check_block_load obtains a fresh block_error for the decision. Tests: test_recheck_tab.py, test_hidden_tab.py, test_block_cooldown.py."
hash: "span2:5efb04b3583be87d"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_hard_block"
ordinal: 0
kind: "how"
text: "wait_for_human uses _hard_block to begin the local cooldown on _state(page): the captcha state of the account whose tab it is (page.account, None = module CAPTCHA). block_seconds reads get_settings(), not transport settings. CaptchaState.block records the detecting CDPPage separately from the public snapshot, increments blocks only on a new cooldown, and block_started_on(page) gives the active generation's local start in seconds only on that exact attachment. BrowserTransport._human records the last gate load and generation on QwenBlocked. _check_block checks the active generation again after the DevTools await; _check_block_load obtains a fresh block_error for the decision. Tests: test_recheck_tab.py, test_hidden_tab.py, test_block_cooldown.py, test_accounts_state.py."
hash: "span2:b2a321a2793e3a73"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_hard_block"
ordinal: 0
kind: "how"
text: "wait_for_human (and the keeper, _keep) uses _hard_block to begin the local cooldown on _state(page): the captcha state of the account whose tab it is (page.account, None = module CAPTCHA). A new block is noted at BREAKER (two accounts within 10 minutes stop moves at captchas and blocks). block_seconds reads get_settings(), not transport settings. CaptchaState.block records the detecting CDPPage separately from the public snapshot, increments blocks only on a new cooldown, and block_started_on(page) gives the active generation's local start in seconds only on that exact attachment. BrowserTransport._human records the last gate load and generation on QwenBlocked. _check_block checks the active generation again after the DevTools await; _check_block_load obtains a fresh block_error for the decision. Tests: test_recheck_tab.py, test_hidden_tab.py, test_block_cooldown.py, test_accounts_state.py, test_moving_captcha.py."
hash: "span2:732bed0a546cbacb"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_solve"
ordinal: 0
kind: "how"
text: "This existing task belongs to the wait_for_human flow, not dashboard status reads. _auto_solve assigns the running task to CAPTCHA._solve; CaptchaState.solving checks that task, independently of pending (the waiter count). BrowserTransport.recheck_captcha checks both flags and does not call wait_for_human. Tests: test_recheck_tab.py for the busy states; test_captcha_solver.py is a separate Chrome suite."
hash: "span2:1b7dabe7463b0a2e"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_solve"
ordinal: 0
kind: "how"
text: "This existing task belongs to the wait_for_human flow, not dashboard status reads. _auto_solve assigns the running task to _state(page)._solve, so waiters join it only within one account; CaptchaState.solving checks that task, independently of pending (the waiter count). BrowserTransport.recheck_captcha checks both flags and does not call wait_for_human. Tests: test_recheck_tab.py for the busy states; test_accounts_state.py for two accounts; test_captcha_solver.py is a separate Chrome suite."
hash: "span2:22491ea717bdb7bf"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_solve"
ordinal: 0
kind: "how"
text: "This task belongs to the wait_for_human flow, not dashboard status reads. _auto_solve assigns the running task to _state(page)._solve, so waiters join it only within one account; CaptchaState.solving checks that task, independently of pending (the waiter count). It brings its tab forward only when no other account's window has the person (FRONT.free). BrowserTransport.recheck_captcha checks both flags and does not call wait_for_human. Tests: test_recheck_tab.py for the busy states; test_accounts_state.py for two accounts; test_front_window.py; test_captcha_solver.py is a separate suite with a real headless Chrome."
hash: "span2:08a1bf5296c87d5b"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_tell"
ordinal: 0
kind: "how"
text: "The one place that raises the window and alerts the phone for a captcha; called by a request that begins to wait (came=True), then again and again by the keeper, or by the waiting request itself when there is none. Both go out in tasks of their own in an empty context, so a client that leaves at once cuts nothing off. The tab is known by target_id: a new connection to it is no new captcha. A window that another account's covered since (FRONT.covered) is raised for a new request although it is not due; one that is not due still claims its place in FRONT. No phone alert for a block. A login has its own path (relogin.py). Tests: test_captcha_told.py, test_captcha_chain.py."
hash: "span2:051245ec09a1f6f4"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "_verdict"
ordinal: 0
kind: "trap"
text: "Every non-zero nc.js analyze code escalates; none is a plain retry (nc_pc.js onScaleReadyCallback). _NC_JS now reports `escalation`: 100 = #nc_<i>_clickCaptcha shown, 200 = #nc_<i>_imgCaptcha shown (both exist HIDDEN in nc's template, so visibility must be checked), 260 = #nc_<i>_cc .nc-cc-body. After a failed drag _escalation waits up to _ESCALATION_WAIT (3 s) for one; results escalated:100|200|260, blocked:300 (.errloading \"(error:\" = verdict 300/69634; the (error:XXXXXX) code is a hash of the token, NOT the verdict), else 'failed'. Only 'short'/'failed' allow a second drag."
evidence: "`return await _escalation(page, state)`"
see_also: "tests/test_captcha_solver.py test_an_escalation_is_named; tests/fixtures/captcha/nc_fake.js esc=; _scratch/waf_research/alicdn/nc_pc.js @165012 @174735 @138305 (T=\"nc-cc\")"
hash: "span2:6ce442a666a42802"
quote: "quote:0891d47e9c26917c"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "attend"
ordinal: 0
kind: "how"
text: "User's rule: show the captcha page of the account whose request needs it. A request that has only the person attends until leave(); one that goes on elsewhere (`now`, or `wait` with another account to go to) does not. The first to attend a left_over captcha (nobody solved it in its 3 minutes, nobody waits) has the keeper raise the window and sound again, and wait_for_human sends one more phone alert, once for all that wait together. After the wait it is only kept again and gives the window free. Tests: test_captcha_again.py, for every way in and out."
evidence: "`again = self.left_over`"
hash: "span2:b6ce30dd631b1e6b"
quote: "quote:244f51524ec90b05"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "attend"
ordinal: 0
kind: "how"
text: "A request that has only the person attends until leave(); one that goes on elsewhere (`now`, or `wait` with another account to go to) does not. For a left_over captcha (its 3 minutes are over and nobody waits) it wakes the keeper, whose sound starts again. The window and the phone are not its work: wait_for_human calls _tell(came=True) right after it. After the wait the captcha is only kept again and gives the front free. Tests: test_captcha_again.py, for every way in and out."
evidence: "`if self.left_over and self._calls is not None:`"
hash: "span2:70b64ab642260491"
quote: "quote:1b1de6723046d073"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "block_error"
ordinal: 0
kind: "how"
text: "Carries the captured local expiry and CaptchaState clock into QwenBlocked. errors.classify computes the public HTTP/SSE error from this deadline, not the rounded snapshot or the original wait. server.errors.error_response uses the body's seconds for Retry-After. BrowserTransport._check_block can observe a changed page at send time; an earlier queue veto using only block_error() would miss that recovery. Tests: test_block_cooldown.py, test_hidden_tab.py."
hash: "span2:468550ce3918381d"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "block_error"
ordinal: 0
kind: "how"
text: "Carries the captured local expiry and CaptchaState clock into QwenBlocked. Without an argument it reads the default account's CAPTCHA; BrowserTransport passes self.account.captcha. errors.classify computes the public HTTP/SSE error from this deadline, not the rounded snapshot or the original wait. server.errors.error_response uses the body's seconds for Retry-After. BrowserTransport._check_block can observe a changed page at send time; an earlier queue veto using only block_error() would miss that recovery. Tests: test_block_cooldown.py, test_hidden_tab.py."
hash: "span2:0ec9d564eddee9a1"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "hand_to_human"
ordinal: 0
kind: "how"
text: "begin resets _handed only at zero waiters; hand_to_human returns True and increments handed_to_human once per episode. wait_for_human uses the return to schedule the phone alert, not the first waiter's arrival or the repeated beep loop. The block kind still reaches handoff when block_backoff is 0 but the phone alert is skipped. See tests/test_phone_alert.py."
hash: "span2:247b9201801b4468"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "hand_to_human"
ordinal: 0
kind: "how"
text: "begin resets _handed only at zero waiters; hand_to_human returns True and increments handed_to_human once per episode. wait_for_human uses the return to note the captcha at BREAKER and to schedule the phone alert, not the first waiter's arrival or the repeated beep loop. A second alert for the same captcha comes only from attend(). The block kind still reaches handoff when block_backoff is 0 but the phone alert is skipped. See tests/test_phone_alert.py, tests/test_captcha_again.py."
hash: "span2:247b9201801b4468"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "hand_to_human"
ordinal: 0
kind: "how"
text: "begin resets _handed only at zero waiters; hand_to_human returns True and increments handed_to_human once per episode. wait_for_human uses the return to note the captcha at BREAKER, and to tell the person also for a turn that leaves for another account (_tell for `handed or how is None`). How often the window and the phone are used is not decided here but by _Way.due: clients that give up and ask again begin a new episode each time, of the same captcha. Tests: test_phone_alert.py, test_captcha_told.py."
hash: "span2:247b9201801b4468"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "keep"
ordinal: 0
kind: "how"
text: "Only with QWEN_PROXY_ROTATE on and QWEN_PROXY_ROTATE_CAPTCHA not `never` (_kept()): a task (_keep) counts as a waiter until the captcha is gone, so CaptchaState.pending stays True after the requests left (also seen by QWEN_CODE_MODE=fallback and the stall guard). While there is one, it alone raises the window and sounds, for everybody. A keeper whose tab is gone is replaced. BrowserTransport.close ends it (forget()). With `never` there is no task and each request raises and sounds itself. Tests: test_moving_captcha.py, test_captcha_again.py."
hash: "span2:dc9eb29e4a5f12f4"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "keep"
ordinal: 0
kind: "how"
text: "Only with QWEN_PROXY_ROTATE on and QWEN_PROXY_ROTATE_CAPTCHA not `never` (_kept()): a task (_keep) counts as a waiter until the captcha is gone, so CaptchaState.pending stays True after the requests left (also seen by QWEN_CODE_MODE=fallback and the stall guard). While there is one, it alone sounds, and tells the person again when it is due (_tell), until the time is over and nobody waits. A keeper whose tab is gone is replaced (_dismiss, which keeps what the person was told). BrowserTransport.close ends it through forget(), which forgets that too. With `never` there is no task: each request sounds and calls _tell itself, over the same per-account _Way. Tests: test_moving_captcha.py, test_captcha_again.py, test_captcha_told.py."
hash: "span2:579a0420fff055aa"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/captcha.py"
symbol: "look_again"
ordinal: 0
kind: "how"
text: "Called by BrowserTransport._start right before each request to Qwen. When clients gave up, nobody watches the captcha they left; without this look a new captcha of the same kind in the same tab would count as the one already told, and stay silent for up to 3 minutes. Only when something was told and nobody watches (not pending, or left_over), so an ordinary send costs no evaluate. It only reads the page, and a look that fails neither stops the request nor forgets anything. Tests: test_captcha_told.py -k \"nobody_saw or look_that_fails\"."
hash: "span2:1241489318767216"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/cdp.py"
symbol: "_has_profile"
ordinal: 0
kind: "trap"
text: "close_browser ends a browser only if SystemInfo.getInfo's commandLine names the account's profile. Chrome on Windows reports --user-data-dir=\"path with space\" with the quote after the \"=\", elsewhere unquoted; comparing without both forms never closes a Chrome there, and a longer path must not match. tests/signin_fakes.py answers in the Windows form; test_accounts_signin.py test_which_profile_a_chrome_has lists the forms."
evidence: "`return re.search(rf'--user-data-dir=(?:\"{path}\"|{path}(?=\"|\\s+--|\\s*$))', command_line, re.IGNORECASE) is not None`"
hash: "span2:88e3a23d6966605c"
quote: "quote:d1aea323a75a3b71"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/cdp.py"
symbol: "profile_path"
ordinal: 0
kind: "how"
text: "BrowserTransport._ensure passes cfg.browser_profile straight to launch_chrome. Launch calls profile_path; warmup also calls it before launch to print the same path. Relative paths use settings.config_dir() (~/.qwen-proxy), not cwd or the parent of QWEN_PROXY_CONFIG. Warmup's attach branch skips resolution and creation. _prepare_profile requests 0700 on the new leaf, not a chmod on reuse."
see_also: "src/qwen_proxy/warmup.py; tests/test_profile_start.py"
hash: "span2:05bb7dbbdcbd9813"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_chars"
ordinal: 0
kind: "trap"
text: "The reuse size count strips base64 data: URLs (attachments.without_data). The conversation KEY (_content_key) must still tell files apart: since 2026-12-18 it replaces each data: URL by its header + sha256 (_digested, hashed in 1 MB slices) instead of the full base64 (which copied a 27 MB string ~4 times). So _content_key(content) alone is already small; the old mutant \"count without without_data\" became equivalent and was replaced by \"count _canonical(content)\". Proven by tests/test_file_parts.py::test_a_later_turn_reuses_the_chat_without_uploading_the_old_turns_file_again and ::test_the_reuse_key_holds_a_digest_of_a_file_not_its_base64."
evidence: "`size = len(_content_key(without_data(message.get(\"content\"))))`"
hash: "span2:cb418fca80e5cb64"
quote: "quote:e58ab7b211a8592b"
written: "2026-12-18"
commit: "b84227a"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_mismatch"
ordinal: 0
kind: "trap"
text: "Size is checked BEFORE busy: a busy outgrown chat still gets 'too large' (ask() in _roll_over refuses it -> full). On success only, _mismatch sets plan.chars to the exact checked size (record.chars + suffix); _plan counts full history for every miss including busy and too large. Full rollover keeps counting the whole history; summary uses a reduced count without shortening the key."
evidence: "`if size > limit:`"
see_also: "tests/test_cache_speed.py, tests/test_rollover_wiring.py, tests/test_backup_models.py::test_reuse_is_capped_by_the_models_context_window"
hash: "span2:820c4d58e9dd9987"
quote: "quote:180b9eed7dd1d3e1"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_mismatch"
ordinal: 0
kind: "trap"
text: "Size is checked BEFORE busy: a busy outgrown chat still gets 'too large' (ask() in _roll_over refuses it -> full). The limit comes from _reuse_limit with the cache's own model list (self._live, None = model_info.LIVE). On success only, _mismatch sets plan.chars to the exact checked size (record.chars + suffix); _plan counts full history for every miss including busy and too large. Full rollover keeps counting the whole history; summary uses a reduced count without shortening the key."
evidence: "`if size > limit:`"
see_also: "tests/test_cache_speed.py, tests/test_rollover_wiring.py, tests/test_backup_models.py::test_reuse_is_capped_by_the_models_context_window"
hash: "span2:b6900ce7da2f32dd"
quote: "quote:180b9eed7dd1d3e1"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_open_with"
ordinal: 0
kind: "how"
text: "What a handoff writes into the plan (chars, handoff, tail, task), so that _store makes a record that later turns reuse, and that rollover.rebuild can move. _remember also keeps the summary by project and chain (_openings, bounded by max_chats): a reply that is asked for again finds no record, as its chat has gone on, and handoff_of finds it there."
hash: "span2:9e6beb47f70df5fd"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "how"
text: "Entered from chat()'s new-chat path when _plan saw \"too large\". Mode = QWEN_PROXY_ROLLOVER (unknown -> full). The request's fallback.SendBudget (request.sends, or a new one) is shared: ask() runs the summary turn in the OLD chat (tools=None, fallback=True, history=None, sends=_Share(budget) = half of budget.left rounded down, drawn from the same budget), so summary + turn + their backups never exceed MAX_SENDS (8) per client request; the turn gets the rest. A RateLimited (not QuotaExhausted) raised once the share is used up becomes SummaryFailed -> full history, not a 429. Own timing.Timing (only captcha time added to the turn); old.busy while it runs; reply cached in old.asked keyed by old.parent_id (a re-run never asks twice). rollover.decide re-raises AuthError/CaptchaRequired/RateLimited; start(): summary -> reduced messages + _title_text; the old record is deleted at the new chat's reusable DoneEvent, before the yield. The size limit uses the cache's own model list (self._live)."
evidence: "`share = _Share(budget)`"
see_also: "tests/test_forwarding.py test_a_rollover_request_sends_at_most_the_budget..., test_a_summary_turn_out_of_its_share...; tests/test_rollover_wiring.py"
hash: "span2:1c170c32b0ff23ff"
quote: "quote:4981fb0b31f90a3b"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "how"
text: "Entered from chat()'s new-chat path when _plan saw \"too large\". Mode = QWEN_PROXY_ROLLOVER (unknown -> full). The request's fallback.SendBudget (request.sends, or a new one) is shared: ask() runs the summary turn in the OLD chat (tools=None, fallback=True, history=None, hold=None so that any model may summarize also while the turn itself may move to another account, sends=_Share(budget) = half of budget.left rounded down, drawn from the same budget), so summary + turn + their backups never exceed MAX_SENDS (8) per client request; the turn gets the rest. A RateLimited (not QuotaExhausted) raised once the share is used up becomes SummaryFailed -> full history, not a 429. Own timing.Timing (only captcha time added to the turn); old.busy while it runs; reply cached in old.asked keyed by old.parent_id (a re-run never asks twice). rollover.decide re-raises AuthError/CaptchaRequired/RateLimited; start(): summary -> reduced messages + _title_text; the old record is deleted at the new chat's reusable DoneEvent, before the yield. The size limit uses the cache's own model list (self._live)."
evidence: "`share = _Share(budget)`"
see_also: "tests/test_forwarding.py test_a_rollover_request_sends_at_most_the_budget..., test_a_summary_turn_out_of_its_share...; tests/test_rollover_wiring.py; tests/test_moving.py -k rolled_over"
hash: "span2:5d4dbc83adfc4c49"
quote: "quote:4981fb0b31f90a3b"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "how"
text: "Entered from chat()'s new-chat path when _plan saw \"too large\" (unless the turn came with a summary: ChatRequest.carry). Mode = QWEN_PROXY_ROLLOVER (unknown -> full). The request's fallback.SendBudget (request.sends, or a new one) is shared: ChatCache.ask runs the summary turn in the OLD chat (tools=None, fallback=True, history=None, hold=None and smaller=None so that any model may summarize also while the turn itself may move, sends = the request's one share for summaries, budget.summaries, else _Share(budget) = half of budget.left rounded down), so summary + turn + their backups never exceed MAX_SENDS (8) per client request. handoff.answer sends it and turns a 429 at the end of the share into SummaryFailed -> full history, not a 429. old.busy while it runs; reply cached in old.asked keyed by old.parent_id (a re-run never asks twice). rollover.decide re-raises AuthError/CaptchaRequired/RateLimited; start(): summary -> reduced messages + _title_text, and _remember keeps the opening for a reply asked for again; the old record is deleted at the new chat's reusable DoneEvent, before the yield. The size limit uses the cache's own model list (self._live)."
evidence: "`return await self.ask(old, turn, backend, prompt, budget.summaries or _Share(budget))`"
see_also: "tests/test_forwarding.py test_a_rollover_request_sends_at_most_the_budget..., test_a_summary_turn_out_of_its_share...; tests/test_rollover_wiring.py; tests/test_moving.py -k rolled_over"
hash: "span2:09e7a4e615cda496"
quote: "quote:27879297a7671a26"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_roll_over"
ordinal: 0
kind: "trap"
text: "Whether the outgrown chat's record is dropped depends on the SETTING (QWEN_PROXY_ROLLOVER), not decision.mode: summary drops it on a reusable done even if the summary failed and the turn fell back to full; full keeps it. turn_plan resets summarized if a summary was asked, else carries old.summarized."
evidence: "`if (mode == \"summary\" and isinstance(event, DoneEvent) and event.reusable`"
hash: "span2:09e7a4e615cda496"
quote: "quote:e904d43394d4b893"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_store"
ordinal: 0
kind: "how"
text: "Record key = _link(plan.end, message_key(reply)), plan.end = chain over the REQUEST's non-system messages (style-seeded); record.chars = plan.chars + _chars(reply). A reused turn counts what the chat holds, not the client's whole history after a summary rollover. New records copy plan.handoff/plan.tail so a rejected follow-up can be moved with rollover.rebuild. A non-None summarized counter advances with each stored reply."
see_also: "tests/test_rollover_wiring.py; _scratch/rollover/mutants.py reuse_counts_whole_history"
hash: "span2:4f4ce6b9a9429fc0"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_store"
ordinal: 0
kind: "how"
text: "Record key = _link(plan.end, message_key(reply)), plan.end = chain over the REQUEST's non-system messages (style-seeded); record.chars = plan.chars + _chars(reply). A reused turn counts what the chat holds, not the client's whole history after a summary. New records copy plan.handoff/plan.tail/plan.task (task: rollover.Reduced.task, only of a chat that a handoff opened) so a rejected follow-up can be moved with rollover.rebuild. A non-None summarized counter advances with each stored reply."
see_also: "tests/test_rollover_wiring.py; tests/test_handoff.py; _scratch/rollover/mutants.py reuse_counts_whole_history"
hash: "span2:b0ac38e6d867fb2b"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "_store"
ordinal: 0
kind: "how"
text: "forget removes matching records and marks them forgotten so late replies cannot restore them here. Otherwise link plan.end with message_key(reply), count plan.chars plus reply, and carry handoff/tail/task for rollover.rebuild. See test_chat_forget.py and test_handoff.py."
hash: "span2:51df95fb460ad27f"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "ask"
ordinal: 0
kind: "trap"
text: "For a smaller backup model on the same account the old chat is busy with the very turn that asks for the summary: `mine` lets it ask, and the record must stay busy after, so the end is `= mine`, not False. Asked once per reply of the old chat (old.asked). Tests: test_handoff.py, test_rollover_wiring.py."
evidence: "`old.busy = mine`"
hash: "span2:1667ebcf041d1e48"
quote: "quote:46ed8ec9f1cf3726"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_cache.py"
symbol: "left"
ordinal: 0
kind: "how"
text: "ChatRequest.on_leave(chat_id, why): why is \"rejected\" or \"stalled\" (client.create_chat). left() forgets the chat and sets last_reason from the module's _LEFT map (\"follow-up rejected\" / \"follow-up stalled\"); _run's moved branch and chat()'s \"reused\" update never overwrite a _LEFT_REASONS value. Tests: test_e_chat_cache::test_a_chat_the_backend_leaves_is_forgotten_with_its_own_reason, test_stall_guard reused-chat stall test."
hash: "span2:3176689fd24b700f"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/chat_estimate.py"
symbol: "_outdated"
ordinal: 0
kind: "how"
text: "More was sent surely together (_first: from the last refusal until the shortest period after its end) without a refusal than every measure the periods agree in allows: then the periods before it are dropped, for the running period and for each earlier one. A measure passed alone is left out instead: it is not what Qwen counts. A limit that Qwen raised is only seen once more was sent than before. Tests: test_chat_estimate.py."
hash: "span2:69beb7839a2a104a"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_estimate.py"
symbol: "_period"
ordinal: 0
kind: "how"
text: "Between which bounds the limit was in one period. The shortest time Qwen can count is the longest wait it announced (recovers_at - t, at least 1 h), the longest a day. A period that fits into the shortest counts whole; of a longer one the least is what was sent since recovers_at - shortest, the most the last day. None (left out) when the last send is over an hour before the limit, with fewer than 10 sure sends, a chat limit inside, or bounds more than a factor of 2 apart; also with an hour or more without any send (Hole, from send_log._holes, over all accounts) or a clock set back in the part that counted. Assumes the count starts at zero after a limit; a sliding window is not modelled. Tests: test_chat_estimate.py, whose last test plays a 5 h meter."
hash: "span2:e3bfc1a97952e1ae"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_estimate.py"
symbol: "estimate"
ordinal: 0
kind: "trap"
text: "An `at_least` share needs more than that the last pause was short. A message on Qwen's website in ANY pause since the last limit (the night before) begins a period nobody sees, and every later one starts at another time than the record says. Only until the shortest period has passed since the limit ended can none have begun and ended unseen. The meters that showed it: _scratch/swarm/data/meters2.py. Confidence is never more than `low`."
evidence: "`elif now - last.free > shortest:`"
hash: "span2:9738fc8689d8d595"
quote: "quote:72ee146fd091d252"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/chat_log.py"
symbol: "ChatLog"
ordinal: 0
kind: "how"
text: "app starts loading without blocking startup. ready waits for initial history; records_apart refreshes; current never refreshes. _disk merges changes under chats.json.lock across processes. _finish ignores superseded jobs, clears only saved revisions and reapplies pending changes. remove_apart drops in memory first. See test_chat_history.py."
hash: "span2:6b77f39b6a863617"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/chat_log.py"
symbol: "flush_apart"
ordinal: 0
kind: "how"
text: "The shutdown's write of chats.json: copies of what changed go to one daemon thread, which reads the file, merges and replaces it (_write_atomic: temp file + os.replace, so never cut in half). One write at a time: a second call waits for the one that hangs, so an older state cannot replace a newer one; changes made meanwhile stay dirty (_written) and are written by the next round. From the first call until flush_here() _changed() writes nothing on the event loop, and _at_exit skips while _writing is set. Everywhere else (serving, the CLI) writes are still synchronous on the caller's thread. Tests: test_shutdown.py, real processes in test_the_process_ends_in_time_whatever_is_stuck."
hash: "span2:3532c1e1460cc497"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/chat_log.py"
symbol: "flush_apart"
ordinal: 0
kind: "how"
text: "Shutdown bounds the save_apart drain; a timed-out job can finish later, never beside another. Server writes (including the debounce timer) and refreshes share the daemon worker. CLI flush joins prior work. See test_shutdown.py and test_chat_history.py."
hash: "span2:57d6c198d9f859a4"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/chats.py"
symbol: "delete_chats"
ordinal: 0
kind: "how"
text: "`unused(ids)` (given by POST /ui/api/chats/prune with older_than) says which may still go; it is asked through fetch_json(before_send=) right before each request that deletes, also a re-send after a captcha; the rest are report.kept. A chat with a turn running counts as used (ChatLog.running, set by client.create_chat); a request that names a chat but still waits for its login or project is not seen. BrowserTransport takes a challenged request out of the page before waiting when before_send is given. Tests: test_prune_used_since.py."
hash: "span2:6cf8c13cb612a87b"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/chats.py"
symbol: "delete_chats"
ordinal: 0
kind: "how"
text: "delete_recorded supplies an async guard through _look → fetch_json(before_send=) for batches, gone checks and singles, including resends. _Used keeps newly active ids. app holds named chats before account/project waits; client.create_chat also marks newly created ones. See test_prune_used_since.py and test_chat_owner.py."
hash: "span2:7ad7c3c082b8bc6c"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/chats.py"
symbol: "delete_recorded"
ordinal: 0
kind: "how"
text: "CLI and dashboard require a single recorded creation login; no owner means Forget only. original_login scopes RUNNING_ONLY and checks the exact bearer or sets the transport's deleting context. Each check refreshes history, checks account selection, applies unused and compares the remaining owners. See test_chat_owner.py."
hash: "span2:4e66028ea6ddacf3"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_port_free"
ordinal: 0
kind: "trap"
text: "Deliberately has no SO_REUSEADDR. _reserve_sockets sets it on macOS only (sys.platform == \"darwin\"); tray_process._available sets it on all POSIX. On macOS (XNU in_pcblookup_local, wild_okay=0) the option makes bind ignore another program's wildcard listener, so *:8090 would look free for 127.0.0.1:8090. On Linux two sockets with the option can both bind one address and port until one listens, and uvicorn listens only after lifespan startup, so _reserve_sockets must not set it there. Cost: on POSIX a default (non-explicit) port moves up during TIME_WAIT, and on Linux a WireGuard restart on a fixed port can still fail during TIME_WAIT. Only pick_port with the default port uses _port_free; the tray pins QWEN_PORT for its child, so never reaches it. macOS and Linux behaviour from source and documentation, not run there."
evidence: "`sock.bind((host, port))`"
hash: "span2:3d9303570267efcc"
quote: "quote:a84897e58d48b419"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_port_free"
ordinal: 0
kind: "trap"
text: "It only calls account_changes.port_free, which deliberately has no SO_REUSEADDR (tests of account adding patch that one, not this). _reserve_sockets sets the option on macOS only; tray_process._available on all POSIX. On macOS (XNU) the option makes bind ignore another program's wildcard listener, so *:8090 would look free for 127.0.0.1:8090. On Linux two sockets with the option can both bind until one listens. Cost: on POSIX a default port moves up during TIME_WAIT. macOS and Linux behaviour from source and documentation, not run there."
evidence: "`return port_free(host, port)`"
hash: "span2:5082616fcdb09a6d"
quote: "quote:bbdb7c2628e39d65"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "Port 0 or WireGuard pre-binds with _reserve_sockets in ExitStack; set_settings gets the actual port before MCP/guards. One uvicorn.Server for both sockets, proxy_headers=False with a tunnel. Plain CLI nonzero single-host uses uvicorn.run. Passing server_type (tray_worker) replaces the banner and uses a single Server instance even on that path, sockets=None for uvicorn to bind. Tests: test_wireguard_serve (mock sockets), test_quiet_serve and test_tray_worker (real loopback)."
hash: "span2:4f403fa46a3b03d9"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "Port 0 or WireGuard pre-binds with _reserve_sockets in ExitStack; set_settings gets the actual port before MCP/guards. One uvicorn.Server for both sockets, proxy_headers=False with a tunnel. Plain CLI nonzero single-host uses uvicorn.run. Passing server_type (tray_worker) replaces the banner and uses a single Server instance even on that path, sockets=None for uvicorn to bind; only then timeout_graceful_shutdown is STOP_REPLIES_SECONDS, as the tray ends the process 15 s after a stop. Tests: test_wireguard_serve (mock sockets), test_quiet_serve and test_tray_worker (real loopback), test_shutdown."
hash: "span2:bdb3da9f928acc67"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "Port 0 or WireGuard pre-binds with _reserve_sockets in ExitStack; set_settings gets the actual port before MCP/guards. One uvicorn.Server for both sockets, proxy_headers=False with a tunnel. Plain CLI nonzero single-host uses uvicorn.run. Passing server_type (tray_worker) replaces the banner and uses a single Server instance even on that path, sockets=None for uvicorn to bind; only then timeout_graceful_shutdown is STOP_REPLIES_SECONDS, as the tray ends the process 15 s after a stop: Ctrl+C in a terminal waits for open replies without that limit. ending.arm(True) for as long as it serves lets app.shutdown end a process that still waits for a thread. Tests: test_wireguard_serve (mock sockets), test_quiet_serve and test_tray_worker (real loopback), test_shutdown."
hash: "span2:e3bdb3261d6048a1"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "_reserve_sockets sets the actual port before set_settings. WireGuard uses watched(kind), proxy_headers=False and TUNNEL.clear on exit, even if the extra address is still missing. Plain CLI without sockets uses uvicorn.run; only the tray's server_type gets STOP_REPLIES_SECONDS. See test_tunnel.py, test_wireguard_serve.py and test_tray_worker.py."
hash: "span2:3f45bfbf71dbade8"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/cli.py"
symbol: "_serve_logging"
ordinal: 0
kind: "how"
text: "serve uses log_config=None and a scoped root console handler. allow_transport_log runs before the level filter even when verbose. Quiet mode admits MCP HTTP startup warnings and the first qwen_proxy.mlx _prepare status or start/_configure_external warning per serve (not retries). The app logger stays at least INFO for the dashboard; replay the last two suppressed uvicorn errors only on failed SystemExit. Verbose uvicorn.access bypasses root (propagate=False); _AccessHandler copies the record and strips the query from args[2] before AccessFormatter builds request_line for stdout. Restore levels and access logging on exit. test_quiet_serve.py: real loopback uvicorn; MLX records synthetic."
hash: "span2:62b51ff4f8675ed8"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_attach_parts"
ordinal: 0
kind: "how"
text: "The upload pass of a turn (_prepare calls it). 1) Scans request.messages for image_url parts (kind image) and file parts (FilePart.kind), deduped, checking every part before any upload. 2) Calls _offload_large_results (HEAD b84227a's code, verbatim): every tool result > LARGE_RESULT_CHARS uploaded first, preview inline; they are NOT in attachments.fit and never give way. 3) attachments.fit over the parts' kinds with room = MAX_DOCUMENTS/MAX_IMAGES minus the request's OWN files (`own`, taken before the offload) by file_class: text gives way first (inline_text part), then oldest PDFs/Office and images -> left_out text part. One WARNING; timing.not_attached += left. Files order: own, offloaded results, parts in message order. A request without file/image parts sends HEAD's exact completion payload (_scratch/file_parts/run_compare.cmd). Tests: tests/test_file_parts.py test_large_tool_results_*."
evidence: "`own = request.files`"
hash: "span2:9b9a0a5912077bee"
quote: "quote:1840e2108ac474a2"
written: "2026-12-18"
commit: "b84227a"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_attach_parts"
ordinal: 0
kind: "how"
text: "The upload pass of a turn (_prepare calls it, before create_chat's attempt loop, so what it raises gets no resend and no backup model). 1) Scans request.messages for image_url and file parts, deduped, checking every part before any upload. 2) _offload_large_results: every tool result > LARGE_RESULT_CHARS uploaded first, preview inline; not in attachments.fit. 3) attachments.fit with room minus the request's OWN files: text gives way first (inline_text), then oldest PDFs/Office and images -> left_out. 4) The first RateLimited from an upload stops asking: later large results stay whole, text files become _FileText parts (which _fitted/_shorten recognise), a binary of _newest_user raises, an older one becomes attachments.missing (daily limit only; a short RateLimited raises) with one WARNING. _checked raises only for a newest text file that does not fit. With uploads allowed the completion payload equals HEAD b3a529d's (_scratch/upload_limit/compare.py). Tests: test_file_parts.py, test_upload_limit.py."
evidence: "`own = request.files`"
hash: "span2:8a726274557ef4b2"
quote: "quote:1840e2108ac474a2"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_attach_parts"
ordinal: 0
kind: "how"
text: "The upload pass of a turn (_prepare calls it, before create_chat's attempt loop, so what it raises gets no resend and no backup model). 1) Scans request.messages for image_url and file parts, deduped, checking every part before any upload. 2) _offload_large_results: every tool result > LARGE_RESULT_CHARS uploaded first, preview inline; not in attachments.fit. 3) attachments.fit with room minus the request's OWN files: text gives way first (inline_text), then oldest PDFs/Office and images -> left_out. 4) The first RateLimited from an upload stops asking: later large results stay whole, text files become _FileText parts (which _fitted/_shorten recognise), a binary of _newest_user raises, an older one becomes attachments.missing (daily limit only; a short RateLimited raises) with one WARNING. With request.all_files (a turn that came from another account, whose old chat has every file) nothing is left out or only named: both cases raise. _checked raises only for a newest text file that does not fit. With uploads allowed the completion payload equals HEAD b3a529d's (_scratch/upload_limit/compare.py). Tests: test_file_parts.py, test_upload_limit.py, test_moving.py."
evidence: "`own = request.files`"
hash: "span2:33ccb17e2ba0c03a"
quote: "quote:1840e2108ac474a2"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_send_turn"
ordinal: 0
kind: "trap"
text: "The attempt loop (create_chat only wraps it in CHATS.running). A remembered model limit (usage.model_limit, raised without a send) must NOT go through _undo: that would make the backup an edit-style branch of a message never sent (reused chat) or return None, i.e. no forward and a 429. It uses undo \"again\". A stall uses \"new_chat\" or nothing. `limits` is what the account's limits were as THIS send begins; only that object is ended by its DoneEvent, so take it per attempt. An account in request.sends.stopped raises that error at once. request.may_send is awaited before each attempt. request.hold (server/moving.py) is asked right before reason_for, only for the requested model with nothing shown: True raises, so another account takes the same model before a backup does. A caller's own API key neither reads nor writes the account's limits. Uploads happen in _prepare, before model_limit is looked at. A limit met by chats/new is recorded here. Tests: test_forwarding, test_limits_read, test_accounts_state, test_send_log, test_moving, test_rotation_together."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:c3ac076563dc9250"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_send_turn"
ordinal: 0
kind: "trap"
text: "A remembered limit sent nothing. Using _undo could branch from a nonexistent message or prevent forwarding. Keep limits per attempt; request.hold can move the requested model before backups. For new chats capture CREATOR around create_chat and call created before awaiting _record_chat so cleanup sees a running turn. See test_forwarding.py and test_chat_accounts.py."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:4e36c50c6fd4bf5b"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_shorten"
ordinal: 0
kind: "how"
text: "Makes a prompt fit once an upload limit left tool results and text files in it. Called per attempt by _fitted (a smaller backup model gets its own cut from the unshortened _Target.request) and by _checked as a dry run. `over` comes from _over: model_info.prompt_chars of the built prompt, plus what a reused chat holds (history up to the last reply), minus model_info.reuse_limit. Order: large results before the last reply (oldest first), older _FileText parts, newest results; each down to LARGE_RESULT_PREVIEW with a note. Typed text and newest text files are never cut, so the result can still be over: it is then sent. Mutants: _scratch/upload_limit/mutants.py. Tests: test_upload_limit.py."
hash: "span2:792518647235d29b"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_smaller"
ordinal: 0
kind: "how"
text: "A backup model that is sent less than the one asked for gets the conversation with a summary (ChatRequest.smaller = ChatCache._smaller). It gives the turn's slot back while the summary is written and takes it again after: the summary's turns need a slot of the same account, and with QWEN_PROXY_MAX_CONCURRENT=1 it would wait for itself. goes() is called only once the files are prepared, so a failure leaves the plan as it was. Tests: test_handoff.py."
evidence: "`slot.release()  # its turns need one`"
hash: "span2:6f6ba9e7fff40e99"
quote: "quote:0f99d80d67a07497"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_title_once"
ordinal: 0
kind: "how"
text: "Each chat create_chat creates goes into the local `untitled` dict with its title source (computed and stored in chats.json by _record_chat). It is titled (background _set_title) once: on its DoneEvent, or in create_chat's finally for chats left behind (refusal in a new chat, rejected-turn move, failures, chat limit). Before 2026-12-17 only the DoneEvent path titled, and tool-result first turns were skipped: the cause of 'Untitled chat'. _set_title logs WARNING with exc.status; chats.rename_chat treats data.status false as failure."
evidence: "`request, source = untitled.pop(chat_id)`"
hash: "span2:11e26b3822793348"
quote: "quote:66f074f838519aef"
written: "2026-12-17"
commit: "4947217"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_title_once"
ordinal: 0
kind: "how"
text: "Each chat create_chat creates goes into the local `untitled` dict with its title source (computed and stored in chats.json by _record_chat, with the chat's account). It is titled (background _set_title) once: on its DoneEvent, or in create_chat's finally for chats left behind (refusal in a new chat, rejected-turn move, failures, chat limit). The project name comes from the account's own registry (self._project_name). _set_title logs WARNING with exc.status; chats.rename_chat treats data.status false as failure."
evidence: "`request, source = untitled.pop(chat_id)`"
hash: "span2:ca4a5239c8c3d493"
quote: "quote:66f074f838519aef"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_turn"
ordinal: 0
kind: "how"
text: "One split_tool_calls for the buffered answer. _skip_assist watches raw choices even with MLX off (including nameless deltas and truncation); can_repair also needs decoder.answer_finished and no output, native activity or media. Only the new missing arguments opener and MLX repair need that gate. Native calls are merged with ordinary text calls afterwards. Tests: test_brace_delivery.py, test_cross_channel_calls.py, test_mlx_repair.py."
hash: "span2:7c095c8389348402"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_turn"
ordinal: 0
kind: "how"
text: "One split_tool_calls for the buffered answer. _skip_assist watches raw choices even with MLX off (including nameless deltas and truncation); can_repair also needs decoder.answer_finished and no output, native activity or media. Only the new missing arguments opener and MLX repair need that gate. Native calls are merged with ordinary text calls afterwards. A limit met here is noted on self.account.usage, and the StallWatch gets self.account. Tests: test_brace_delivery.py, test_cross_channel_calls.py, test_mlx_repair.py."
hash: "span2:48e92daa4d4e9416"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_turn"
ordinal: 0
kind: "how"
text: "One split_tool_calls for the buffered answer. _skip_assist watches raw choices even with MLX off (including nameless deltas and truncation); can_repair also needs decoder.answer_finished and no output, native activity or media. Only the new missing arguments opener and MLX repair need that gate. Native calls are merged with ordinary text calls afterwards. A limit met here is noted on self.account.usage, and the StallWatch gets self.account. The one place a web turn goes out: info.send (send_log.Send) begins right before transport.stream and is ended by _recorded, which wraps this generator. Tests: test_brace_delivery.py, test_cross_channel_calls.py, test_mlx_repair.py, test_send_log.py."
hash: "span2:3b2b1583f616a370"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "_turn"
ordinal: 0
kind: "how"
text: "One split_tool_calls for the buffered answer. _skip_assist watches raw choices even with MLX off (including nameless deltas and truncation); can_repair also needs decoder.answer_finished and no output, native activity or media. Only the new missing arguments opener and MLX repair need that gate. Native calls are merged with ordinary text calls afterwards. A limit met after output is noted here on self.account.usage (not for a caller's own API key), before output by create_chat; the StallWatch gets self.account. The one place a web turn goes out: info.send (send_log.Send) begins right before transport.stream and is ended by _recorded, which wraps this generator. Tests: test_brace_delivery.py, test_cross_channel_calls.py, test_mlx_repair.py, test_send_log.py, test_limits_read.py."
hash: "span2:c8f1f9a0373c8c61"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = _model_limit(model), raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. The live 17:09:56 'remembered limit -> 429 in 50 ms, no switch' was NOT this loop but the rollover summary turn (chat_cache._roll_over ask had fallback=False; rollover._PASS_ON re-raises RateLimited); repro _scratch/forwarding/test_repro.py. Tests: tests/test_forwarding.py; mutants _scratch/forwarding/mutants.py (22/22)."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:f8b1b9dde11edfd5"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model) of the client's account, raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. For an added account request.account is overwritten with its id first, so no caller can record its chat as the default login's. The live 'remembered limit -> 429 in 50 ms, no switch' was the rollover summary turn (chat_cache._roll_over), not this loop. Tests: tests/test_forwarding.py, tests/test_accounts_state.py. _scratch/forwarding/mutants.py's anchor `known = _model_limit(model)` predates the accounts change."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:1cc4f5cd20c47e92"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model) of the client's account, raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. For an added account request.account is overwritten with its id first, so no caller can record its chat as the default login's. Uploads happen in _prepare, before the loop and before model_limit is looked at, so a turn that ends as the model's 429 has spent its uploads. Tests: tests/test_forwarding.py, tests/test_accounts_state.py."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:4603f8951db8e326"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model) of the client's account, raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. For an added account request.account is overwritten with its id first, so no caller can record its chat as the default login's. Uploads happen in _prepare, before the loop and before model_limit is looked at, so a turn that ends as the model's 429 has spent its uploads. In the record of sends a limit met by chats/new is written here (not streamed, not known); a remembered one is not written again. Tests: tests/test_forwarding.py, tests/test_accounts_state.py, tests/test_send_log.py."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:830f082e1261ed34"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model) of the client's account, raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. `limits` is what the account's chat and model limit were as THIS send begins; only that object is ended by its DoneEvent, so take it per attempt, not per request. A caller's own API key (own False) neither reads nor writes the account's limits. For an added account request.account is overwritten with its id first, so no caller can record its chat as the default login's. Uploads happen in _prepare, before the loop and before model_limit is looked at, so a turn that ends as the model's 429 has spent its uploads. In the record of sends a limit met by chats/new is written here (not streamed, not known); a remembered one is not written again. Tests: test_forwarding.py, test_limits_read.py, test_accounts_state.py, test_send_log.py."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:356c72fd1eea291c"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model) of the client's account, raised without a send) must NOT go through _undo: _undo would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. `limits` is what the account's chat and model limit were as THIS send begins; only that object is ended by its DoneEvent, so take it per attempt, not per request. request.hold (server/moving.py) is asked right before reason_for, after the limit is noted, and only for the requested model with nothing shown: True raises, so another account takes the same model before a backup does. A caller's own API key (own False) neither reads nor writes the account's limits. For an added account request.account is overwritten with its id first, so no caller can record its chat as the default login's. Uploads happen in _prepare, before the loop and before model_limit is looked at, so a turn that ends as the model's 429 has spent its uploads. In the record of sends a limit met by chats/new is written here (not streamed, not known); a remembered one is not written again. Tests: test_forwarding.py, test_limits_read.py, test_accounts_state.py, test_send_log.py, test_moving.py."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:f58a6ace5ebbf7ac"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/client.py"
symbol: "create_chat"
ordinal: 0
kind: "trap"
text: "A remembered model limit (known = usage.model_limit(model), raised without a send) must NOT go through _undo: that would make the backup an edit-style branch of a message never sent (reused chat) or return None (client-chosen chat with QWEN_PROXY_REFUSAL_UNDO=0), i.e. no forward and a 429. It uses undo \"again\" (same target). A stall uses \"new_chat\" (Qwen may still write in the stalled chat) or nothing. `limits` is what the account's limits were as THIS send begins; only that object is ended by its DoneEvent, so take it per attempt. An account in request.sends.stopped raises that error at once (a captcha or block a summary met). request.may_send is awaited before each attempt (the account may be switched off by now). request.hold (server/moving.py) is asked right before reason_for, after the limit is noted, only for the requested model with nothing shown: True raises, so another account takes the same model before a backup does. A caller's own API key (own False) neither reads nor writes the account's limits. For an added account request.account is overwritten with its id first. Uploads happen in _prepare, before model_limit is looked at. A limit met by chats/new is recorded here (SENDS.limit), a remembered one not again. Tests: test_forwarding, test_limits_read, test_accounts_state, test_send_log, test_moving, test_rotation_together."
evidence: "`undo = \"again\"  # nothing was sent: the next model goes where this one would have`"
hash: "span2:d3b071a00ded52e1"
quote: "quote:401dfe37ade3de1c"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "moved to src/qwen_proxy/client.py :: _send_turn (trap)"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/concurrency.py"
symbol: "pace"
ordinal: 1
kind: "trap"
text: "Send pacing applies before EVERY send, re-sends included: QWEN_PROXY_MIN_INTERVAL (default 1.0 s), QWEN_PROXY_MAX_PER_MINUTE, and for a new-chat send (pace(new_chat=True)) an extra random 0.2-1.5 x QWEN_PROXY_NEWCHAT_JITTER. QwenClient.create_chat calls it. The wait is counted from the LAST START of any send, so a lone sequential agent never waits. The test suite turns pacing off with conftest's autouse no_turn_pacing (TURNS._fixed_interval = 0.0, _fixed_jitter = 0); without it the suite takes ~190 s instead of ~50 s. Pacing tests use their own TurnLimiter with a fake clock (tests/test_concurrency_pacing.py). FIFO order comes from the per-loop asyncio.Lock; the while-recheck alone would let a late arrival jump ahead."
evidence: "`async with self._lock():`"
hash: "span2:9ee5968302ab4103"
quote: "quote:508676f348019649"
written: "2026-12-17"
commit: "de30113"
by: "researcher"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/concurrency.py"
symbol: "pace"
ordinal: 1
kind: "trap"
text: "Send pacing applies before EVERY send, re-sends included: QWEN_PROXY_MIN_INTERVAL (default 1.0 s), QWEN_PROXY_MAX_PER_MINUTE, and for a new-chat send (pace(new_chat=True)) an extra random 0.2-1.5 x QWEN_PROXY_NEWCHAT_JITTER, all per account (one TurnLimiter each; TURNS = default). ACROSS adds QWEN_PROXY_ACCOUNT_GAP only when the last send was another limiter's. There must be no await between the last _wait_for check and ACROSS.started, or two accounts could start together. The wait counts from the LAST START, so a lone sequential agent never waits. conftest's autouse no_turn_pacing turns pacing off (TURNS fields, ACROSS._fixed, account_runtime.new_limiter); without it the suite takes ~190 s instead of ~50 s. test_concurrency_pacing.Clock.sleep parks until clock.run(): awaiting pace() directly on it hangs for ever (test_accounts_state.Ticking moves time itself). FIFO order comes from the per-loop asyncio.Lock."
evidence: "`async with self._lock():`"
hash: "span2:149879898e0d5781"
quote: "quote:508676f348019649"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/concurrency.py"
symbol: "pace"
ordinal: 1
kind: "trap"
text: "Send pacing applies before EVERY send, re-sends included: QWEN_PROXY_MIN_INTERVAL (default 1.0 s), QWEN_PROXY_MAX_PER_MINUTE, and for a new-chat send (pace(new_chat=True)) an extra random 0.2-1.5 x QWEN_PROXY_NEWCHAT_JITTER, all per account (one TurnLimiter each; TURNS = default). Then the send takes ACROSS.turn, one FIFO lock for all accounts, and holds it while it waits QWEN_PROXY_ACCOUNT_GAP after another account's last send: without that lock an account faster than the gap starves the others. The gap is only waited for when the last send was another limiter's. The wait counts from the LAST START, so a lone sequential agent never waits. conftest's autouse no_turn_pacing turns pacing off (TURNS fields, ACROSS._fixed, account_runtime.new_limiter); without it the suite takes ~190 s instead of ~50 s. test_concurrency_pacing.Clock.sleep parks until clock.run(): awaiting pace() directly on it hangs for ever (test_accounts_state.Ticking moves time itself)."
evidence: "`async with ACROSS.turn():`"
hash: "span2:1ca6a6a058ee1297"
quote: "quote:0326f59aa9b83593"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/context_blocks.py"
symbol: "split_text"
ordinal: 0
kind: "how"
text: "Splits one user message into the person's request and harness Blocks. _units tokenizes into header lines ([...] at line start, not a link), fences, multi-line XML elements, paragraphs. A machine header (MACHINE_HEADERS prefix match, >=3 words, a bare [tag] line, or a QWEN_PROXY_TITLE_SKIP hit) takes its line rest (chained [..] [..] headers stripped), the next unit, then every block-shaped unit (fence/xml/heading/list/table/indented/metadata); the first plain paragraph ends it. USER_HEADERS ([Mid-run message from the user]) drop only the header. Outside blocks, context XML tags (CONTEXT_TAGS or a name with -/_) and METADATA_LINES go to background. Only header lines are ever dropped. Used by chat_log.title_source (titles) and user_style.render_user (QWEN_PROXY_PROMPT_STYLE=user)."
evidence: "`if current is not None and (take_next or _block_shaped(unit, skip)):`"
hash: "span2:78b6e3cf84816374"
quote: "quote:8b677f90b9509121"
written: "2026-12-17"
commit: "4947217"
by: "coder"
---

---
file: "src/qwen_proxy/contracts.py"
symbol: "entitlement_url"
ordinal: 0
kind: "how"
text: "The allowlist for Qwen's usage service: both transports' fetch_entitlement call it first. A URL passes only if (method, hostname, path) is exactly in ENTITLEMENT_CALLS (sg-entitlement.qwen.com / sg-member.qwen.com, 5 reads + reset_card/use), https, no port/userinfo/fragment, netloc == lowercase host, only the FE's query keys, each once; non-ASCII/%u/backslash refused. Tests: tests/test_usage.py test_anything_else_is_refused + the browser/http refusal tests."
evidence: "`or not set(keys) <= _ENTITLEMENT_QUERY or (method, parts.hostname, parts.path) not in ENTITLEMENT_CALLS):`"
hash: "span2:947bd9f8da3381e2"
quote: "quote:e7a1313c88b984e2"
written: "2026-12-17"
commit: "4bd6e9b"
by: "coder"
---

---
file: "src/qwen_proxy/contracts.py"
symbol: "read_login"
ordinal: 0
kind: "how"
text: "Whose login a token is, is asked at AUTHS_URL (auth.qwen.ai/api/v2/auths/) only; chat.qwen.ai's /api/v1/auths/ refused good logins and /api/v2/auths/ named nobody (seen 2026-12-24). A refused token is HTTP 200 with success false and a code. States in/none/over/unknown: \"unknown\" must not be told as signed out (errors.LoginUnchecked, 503). The page asks through relogin.whose_login (_AUTH_JS), an API key through client.logged_in; neither follows a redirect. tests/fakes.py auths() plays the three addresses."
hash: "span2:d02961b2b5845dff"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/fallback.py"
symbol: "reason_for"
ordinal: 0
kind: "how"
text: "Which errors forward to the next backup (2026-12-18 forwarding round): 'upstream' for UpstreamStalled with output False, EmptyReply, UpstreamRejected (a content verdict too unless _INPUT matches: input/输入), a plain QwenError 5xx; 'rate_limit' for RateLimited/ModelQuotaExhausted; 'unavailable' for ModelUnavailable. None for AuthError/401/403, CaptchaRequired/WafBlocked (QwenBlocked too), InvalidRequest, ProjectError, QuotaExhausted (account), plain UpstreamTimeout/TransportError, uploads (_NOT_THE_MODEL), non-QwenErrors, anything after output. Removing a type from the exclusion tuple alone is usually an equivalent mutant (no later branch returns a reason for it): _scratch/forwarding/mutants.py forwards them outright instead. Tests: tests/test_fallback.py test_reason_for, tests/test_forwarding.py."
evidence: "`if _SECURITY.search(said) and (_INPUT.search(said) or not isinstance(exc, UpstreamRejected)):`"
hash: "span2:4bb29314c6eedbf9"
quote: "quote:2c272b9d990fb999"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/fallback.py"
symbol: "reason_for"
ordinal: 0
kind: "how"
text: "Which errors forward to the next backup: 'upstream' for UpstreamStalled with output False, EmptyReply, UpstreamRejected (a content verdict too unless _INPUT matches: input/输入; an over-long prompt Qwen refuses too), a plain QwenError 5xx; 'rate_limit' for RateLimited/ModelQuotaExhausted; 'unavailable' for ModelUnavailable. None for AuthError/401/403, CaptchaRequired/WafBlocked (QwenBlocked too), InvalidRequest, ProjectError, QuotaExhausted and UploadQuotaExhausted (the account's), plain UpstreamTimeout/TransportError, uploads (_NOT_THE_MODEL), non-QwenErrors, anything after output. Removing a type from the exclusion tuple alone is usually an equivalent mutant, but not for the RateLimited subclasses. Tests: tests/test_fallback.py test_reason_for, tests/test_forwarding.py."
evidence: "`if _SECURITY.search(said) and (_INPUT.search(said) or not isinstance(exc, UpstreamRejected)):`"
hash: "span2:7d75b6422f73c8dc"
quote: "quote:2c272b9d990fb999"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
---

---
file: "src/qwen_proxy/front_window.py"
symbol: "Front"
ordinal: 0
kind: "how"
text: "notify.focus_chrome asks claim(); when it is not that account's turn, _follow raises it later (notify.bring_forward). _need ranks: 2 a captcha or login the person can solve, 1 a hard block or a captcha that is only kept any more (CaptchaState.left_over: its time is over and nobody waits), 0 nothing. The one in front stays until it is over or another ranks higher. asked=True (Show the browser) always wins. What only brings a tab forward without needing the person asks free(). conftest clears FRONT. Tests: test_front_window.py, test_captcha_again.py."
hash: "span2:4505e5eee9f8e5a8"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/front_window.py"
symbol: "Front"
ordinal: 0
kind: "how"
text: "notify.focus_chrome asks claim(); when it is not that account's turn, _follow raises it later (_raised, notify.bring_forward; it registers its task at the captcha's _Way, so a request that comes meanwhile starts no second one). _need ranks: 2 a captcha or login the person can solve, 1 a hard block or a captcha that is only kept any more (CaptchaState.left_over), 0 nothing. The one in front stays until it is over or another ranks higher. asked=True (Show the browser) always wins. came(): bring_forward says the window is really there, which starts the captcha's 3-minute pause, for a click too; covered(): another account's came since. What only brings a tab forward without needing the person asks free(). conftest clears FRONT. Tests: test_front_window.py, test_captcha_again.py, test_captcha_told.py."
hash: "span2:02ec156341a42712"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/handoff.py"
symbol: "_in_the_old_chat"
ordinal: 0
kind: "how"
text: "The question for a summary runs in a task of its own, with captcha.AGAIN set to request.may_send, the check of the account that WRITES; the turn's own AGAIN is about the account it goes to. Without that, an account switched off during a captcha would still get the post again. Nothing is asked when its Chrome does not run or _kept_from says that anything known keeps the model away there (a limit does until its time is over: a summary is never the probe). Tests: test_rotation_together.py -k \"switched_off or check_after_a_captcha\"."
evidence: "`AGAIN.set(request.may_send)  # about this account, not the one the turn goes to`"
hash: "span2:3e5e77a9195e8b69"
quote: "quote:f6328d43cca3a48d"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/handoff.py"
symbol: "enabled"
ordinal: 0
kind: "how"
text: "QWEN_PROXY_HANDOFF `auto` counts only with moves=True: always in server/moving.py; in ChatCache._run when ChatRequest.hold is set, which only Moving._address does. So a single account gets no summary for a smaller backup model unless the setting says `summarize`. None without chat reuse. Tests: test_rotate_default.py, test_handoff.py."
hash: "span2:92a781e818f760ef"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/handoff.py"
symbol: "hand_off"
ordinal: 0
kind: "how"
text: "From a Leaving (the conversation of one request: its known summary, writers, sends, deadline) and a Target (size function, cap, limit, writer) to the messages that open the new chat. Raises ConversationTooLong when there is no usable summary; a limit, captcha, block or refused login of the target's own writer passes. A captcha, block, chat limit or refused login of the old account stops every model there (Leaving.stopped), and a captcha handed to a person is left at once: the target writes the summary instead. All of it counts in the request's clock (waits.waiting) and in one share of its sends (Leaving.share). Leaving.planned says without a send whether it can work. Used by moving._carry, ChatCache._smaller; Qwen Code writes none. Tests: test_handoff.py."
hash: "span2:efd1a0e3a55880c3"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/keep.py"
symbol: "KeepFilter"
ordinal: 0
kind: "how"
text: "One filter per visible answer (client.py after tool parsing; code/backend.py per choice before CodeAnswer). _pending holds at most a close, _MAX_GAP spaces/tabs and a possible opener for mention lookahead. In indented code only a possible outer close followed by up to _MAX_GAP whitespace (including CR/LF) waits for finish(), which returns the whitespace at EOF. Longer ambiguous gaps stay literal. _delimiter counts already emitted ticks/tildes; _closing stays tentative through horizontal whitespace until newline or outer </keep>. _can_indent distinguishes code from paragraph continuations. _PLAIN skips ordinary runs only after handling their first character."
see_also: "tests/test_keep.py (test_every_split, test_split_wrapper_whitespace_in_chat, test_ambiguous_close_has_bounded_whitespace_lookahead), tests/test_code_keep.py"
hash: "span2:dc4c006249087688"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
---

---
file: "src/qwen_proxy/live_check.py"
kind: "where"
text: "The live-test kit for a person with two real accounts: `python3 -m qwen_proxy.live_check CHECK`, guide docs/LIVE_TEST.md. CHECKS maps each command to its Kit method; `all` does PLAN. A client of the running proxy over HTTP that nothing in the server imports. Kit.send asks Qwen through the proxy and stops everything at the first limit or captcha; allow() asks the person before each step that sends; every message begins with MARK, by which `undo` finds the chats again (our_chats). It changes no setting itself: click() says what to click on the dashboard and looks whether it is so. Whose login answered is never taken from the proxy alone: the person looks in each Chrome (in_chrome), and a check with eyes=True cannot pass without that. Tests: test_live_check.py."
hash: "shape2:78f9d9db603b63eb"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/live_check.py"
kind: "where"
text: "The live-test kit for a person with two real accounts: `qwen-proxy live-check CHECK` (cli hands every argument over; `python -m qwen_proxy.live_check` still works), guide docs/LIVE_TEST.md. CHECKS maps each command to its Kit method. A client of the running proxy over HTTP; the server never imports it. Kit.send stops everything at the first limit or captcha; allow() asks the person before each step that sends; every message begins with MARK, by which `undo` finds the chats again. click() says what to click on the dashboard and looks whether it is so. Whose login answered is never taken from the proxy alone (in_chrome); a check with eyes=True cannot pass without that. Tests: test_live_check.py."
hash: "shape2:6c8f0e10d93cf06e"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/live_check.py"
kind: "where"
text: "Overview → Live check uses server/live_api.Live → from_page. CLI live-check shares Kit and CHECKS. undo lists only addresses from recorded test replies for manual review; MARK in a title is never proof. See docs/LIVE_TEST.md and test_live{_api,_check}.py."
hash: "shape2:124d8bbcef6ae457"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/live_check.py"
symbol: "add"
ordinal: 0
kind: "trap"
text: "`text` goes into the file to send as it stands: only `values` pass harmless(). So text (also of good, bad, unsure, note, either, asked, and of Stop) must be a sentence written out in this file, never an f-string or anything read from the proxy, a page or the person. test_every_sentence_of_a_result_is_written_out_in_the_source looks at every call by its syntax tree; it knows the methods by name (TEXTS there), so a new method that makes a line must be added to it. What the person alone may see goes to mine() (Stop: mine=)."
evidence: "`shown = {name: harmless(value) for name, value in values.items()}`"
hash: "span2:ba553776d39790b2"
quote: "quote:20644fea99aacab9"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/live_check.py"
symbol: "harmless"
ordinal: 0
kind: "how"
text: "The only gate for a value into the text that the person sends: numbers under 10 million (a longer one could be a phone number or an id), datetime objects, yes/no, lists of these, and exactly the words of HARMLESS (error codes, setting names, model ids, events). Everything else is shown as OTHER. An allow list, so nothing is cleaned or cut out. A time from the proxy goes through moment() first, as its text would be refused. A new word that a result needs goes into HARMLESS, never around it. Tests: test_live_check.py -k \"harmless or nothing_private\"."
evidence: "`return value if isinstance(value, str) and value in HARMLESS else OTHER`"
hash: "span2:86de204108ee1b5c"
quote: "quote:815b54c140ce77c3"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/live_check.py"
symbol: "save"
ordinal: 0
kind: "how"
text: "Writes two files after every step: send-this-*.txt from text() (the head, each check's result and its lines), and only-for-you-*.txt from Check.own, which also has names, addresses and error texts. only-for-you-state.json beside them keeps the chats that were made, the old values of changed settings and whose account is whose between two starts. text() must never read Check.own."
evidence: "`_write_atomic(self.to_send, self.text() + \"\\n\")`"
hash: "span2:6f6b1a579d630053"
quote: "quote:965b0346f8b9ddc0"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/live_check.py"
symbol: "save"
ordinal: 0
kind: "how"
text: "With checks recorded, both paths write send-this-*.txt from text() (results and Check.lines). Only CLI writes only-for-you-*.txt from Check.own. Keep private details out of text(); only-for-you-state.json is separate continuation and undo state."
hash: "span2:b0d0a082e3bc617b"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/mlx_managed.py"
symbol: "ManagedMLX"
ordinal: 0
kind: "how"
text: "One lifetime flock per config parent / mlx-vlm. Bootstrap or a due opt-in update builds the inactive private venv; checked mtime counts attempted upgrades. current switches only after the isolated mlx_worker.py has run a warm generation and returned its version. With an active slot, _start times out _install at the caller's upgrade_deadline; exceptions reap the candidate and retry the active slot, cancellation propagates to _operation for cleanup instead. Failed/cancelled complete() discards the pipe and releases the lease; start() can warm again, close() is terminal. tests/test_mlx_managed.py substitutes venv/pip and mlx_vlm but drives the worker over real child pipes."
hash: "span2:180a7b22a1906af1"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/mlx_managed.py"
symbol: "ManagedMLX"
ordinal: 0
kind: "how"
text: "Holds the private environment lease. Builds the inactive slot and switches only after warmup; an upgrade failure can fall back to the active slot. installed() shares _active checks, not just the slot marker. step records environment/packages/model with a timestamp; downloaded includes unfinished cache files."
hash: "span2:58aced07772134c2"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/mlx_support.py"
symbol: "_Runtime"
ordinal: 0
kind: "how"
text: "MLX.start takes a settings snapshot inside the MCP lifespan. External is ready to try without a probe; managed schedules warmup. _prepare bounds all of start with _START_TIMEOUT and passes a loop-time upgrade_deadline at 75% for candidate setup + warmup only. suggest uses one shared slot for repair and opt-in review, asyncio.wait for a wall-time bound, and a done callback to consume late errors. On generation failure/cancel, the first request after 30 s retries external or starts background managed rewarm (ManagedMLX._operation tears down the pipe on cancellation); GETs only read snapshot(). close drains tasks and resets per-lifespan counters. Startup logger qwen_proxy.mlx."
see_also: "tests/test_mlx_support.py; tests/test_mlx_managed.py; src/qwen_proxy/server/app.py; mlx_managed.py"
hash: "span2:08155b14b2402fc0"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/mlx_support.py"
symbol: "_Runtime"
ordinal: 0
kind: "how"
text: "start opens a serving lifetime. follow serializes live changes: timeout-only does not restart, managed setup needs start_managed; close clears _serving before draining so pending changes cannot restart it. answers uses suggest(asked=True) to test during backoff without counting a repair. See test_mlx_support.py and test_setup_api.py."
hash: "span2:2639e2c7a37c27e6"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/mlx_support.py"
symbol: "_external"
ordinal: 0
kind: "how"
text: "Explicit mlx_url uses the standard OpenAI fields only; no URL uses the local MLX-VLM port and top-level enable_thinking=False. _configure_external validates with completion_url and settings.port, and _external pins localhost to IPv4 loopback preserving Host/TLS hostname, refuses redirects and environment proxies. The MLX_HEADER marker is rejected at app.chat_completions before any backend lookup in case ASGI was launched on another port."
see_also: "https://github.com/Neywa-Labs/mlx-vlm#thinking-budget; tests/test_mlx_support.py"
hash: "span2:9a7d6d477c9676b5"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/model_info.py"
symbol: "prompt_chars"
ordinal: 0
kind: "how"
text: "The project's only token estimate for text: characters at REUSE_CHARS_PER_TOKEN (2) to a token, with _DENSE text (non-ASCII, words with digits, runs of 40+ base64 characters) counted double, comparable with reuse_limit. Used for prompts under Qwen's upload limit only; chat_cache._chars (which decides when a chat is left) still counts plain characters with whitespace runs as one. Tests: test_upload_limit.py -k \"dense or prompt_chars\"."
hash: "span2:30805f205f8b628d"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
---

---
file: "src/qwen_proxy/notify.py"
symbol: "_focus_os_window"
ordinal: 0
kind: "how"
text: "Raises only the process that chrome_process.process_of names for the page's DevTools port; unknown means none is raised, as it could be another account's. Page.bringToFront comes first (bring_forward). All steps share _FOCUS_OS_TIMEOUT through one `until`. A fake of it takes (title, page). Tests: test_chrome_process.py, test_b_notify.py; no test raises a real window."
hash: "span2:939c775cf320a311"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/notify.py"
symbol: "bring_forward"
ordinal: 0
kind: "how"
text: "Three answers: True, the window was raised (FRONT.came, which starts the pause before the person is told again); False, the system is known not to have done it (tried again after 15 s, or by the next request); None, another window took the front meanwhile, so nothing was tried and nothing failed (Front._follow does not repeat it). focus_chrome drops the answer: a caller that needs to know calls this one. In _focus_in_order only an exact False of _focus_os_window counts as failed, so a fake that returns None is a success. Tests: test_front_window.py, test_captcha_told.py, test_b_notify.py."
hash: "span2:f24845e4d031f07f"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/payload.py"
symbol: "_tool_clarification"
ordinal: 0
kind: "how"
text: "client.create_chat calls build_prompt on the current web attempt (including backup models), after the server resolves the model suffix. build_prompt appends _tool_clarification to the shared reminder in both styles, including followups. tools._schemas uses the first schema per offered function name (wrapped or bare), so the spawn_agent field list matches tool_prompt. Native Code uses code.backend.gateway_body instead. Tests: test_c_payload.py (catalog), test_agent_prompt.py (schemas and cached FakeQwen), test_direct_object_response.py (fallback)."
hash: "span2:c075f1f01f3065b5"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---

---
file: "src/qwen_proxy/payload.py"
symbol: "feature_config"
ordinal: 0
kind: "how"
text: "None effort defaults to medium. 'none' returns thinking_enabled=False and output_schema=phase only. For other efforts mode is thinking_mode override or _MODES[effort], thinking_enabled and thinking_format=summary only for Thinking and Auto (not Fast). auto_search=True for these non-'none' configs before completion_payload adjusts it."
hash: "span2:cc8ee0645396b11b"
written: "2026-12-19"
commit: "afe2c42"
by: "core"
---

---
file: "src/qwen_proxy/phone_alert.py"
symbol: "schedule"
ordinal: 0
kind: "how"
text: "Starts send() in a task of its own and returns it: True once the ntfy server took the alert (2xx), False otherwise, never an exception; None when there is no topic (or no task could be made). captcha._tell waits for that result to know whether to try again; relogin.py ignores it. No retry here. app.shutdown cancels what is still out (close). Tests: test_phone_alert.py, test_captcha_told.py."
hash: "span2:b402cb37bbdf0844"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/phone_alert.py"
symbol: "send"
ordinal: 0
kind: "how"
text: "The alert goes through somebody else's server: title and body are fixed sentences, and the link (_click, only with a WireGuard tunnel and the dashboard on) names an added account by its opaque id, never by label or email. Neither an exception nor the server's answer is logged. No redirects, cookies or proxy settings of the system; 4 s in all. Tests: test_phone_alert.py, test_captcha_chain.py."
hash: "span2:e19649731a6db045"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/phone_alert.py"
symbol: "send"
ordinal: 0
kind: "how"
text: "send returns a boolean; setup's send_test returns a safe sentence too. Both use _publish with fixed text, no redirects, cookies or system proxy. Never log its exception or response body: either may contain the topic. See test_phone_alert.py and test_setup_api.py."
hash: "span2:7ec34c76affe18f7"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/projects.py"
symbol: "_lookup"
ordinal: 0
kind: "how"
text: "Only a lookup with no cached id is synchronous (under the per-loop lock). A cached id past `recheck` (60 s) is returned at once and _recheck_later starts ONE background task per key (self._rechecks, ignored if from another loop) running _still_exists; Not_Found deletes the entry so the NEXT request resolves again (this one goes to the deleted project's id, which Qwen accepts); errors are logged and keep the id without updating `checked`. ProjectRegistry.close() cancels them; QwenClient.close() calls PROJECTS.close() and apikey KEYS.close() before closing the transport."
see_also: "tests/test_background_checks.py; tests/test_e_projects.py"
hash: "span2:6e3721eec465d5de"
written: "2026-12-18"
commit: "8258931"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/projects.py"
symbol: "_lookup"
ordinal: 0
kind: "how"
text: "Only a lookup with no cached id is synchronous (under the per-loop lock). A cached id past `recheck` (60 s) is returned at once and _recheck_later starts ONE background task per key (self._rechecks, ignored if from another loop) running _still_exists; Not_Found deletes the entry so the NEXT request resolves again (this one goes to the deleted project's id, which Qwen accepts); errors are logged and keep the id without updating `checked`. `instruction` only counts when the project is created here (a turn that comes from another account: moving.carry_project). ProjectRegistry.close() cancels them; QwenClient.close() calls PROJECTS.close() and apikey KEYS.close() before closing the transport."
see_also: "tests/test_background_checks.py; tests/test_e_projects.py"
hash: "span2:86a8ae1a686f92f3"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "ReloginState"
ordinal: 0
kind: "trap"
text: "The cooldown and refused passwords are persisted in relogin_state.json next to the config file and re-read on every cooldown()/refused() call; clear() resets only memory. A test (or code) that wants a truly fresh state must also unlink ReloginState.path(). cooldown() is max(in-memory monotonic, file wall-clock last_attempt), clamped to _COOLDOWN."
evidence: "`self.__init__(self._clock, self._wall)`"
hash: "span2:9812ee9c4844e73b"
quote: "quote:d0657e7e90edc7c5"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "ReloginState"
ordinal: 0
kind: "trap"
text: "The cooldown and refused passwords are persisted in relogin_state.json next to the config file (an added account: accounts/<id>/relogin_state.json, the path= argument) and re-read on every cooldown()/refused() call; clear() resets only memory and keeps the path. A test (or code) that wants a truly fresh state must also unlink the file. The static ReloginState.path() is the default account's file; _file() is the instance's. cooldown() is max(in-memory monotonic, file wall-clock last_attempt), clamped to _COOLDOWN."
evidence: "`self.__init__(self._clock, self._wall, path=self._path)`"
hash: "span2:cc424e1ca8db0a10"
quote: "quote:1d3f0a89c7cb4bb7"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "ReloginState"
ordinal: 0
kind: "trap"
text: "The cooldown and refused passwords are persisted in relogin_state.json next to the config file (an added account: accounts/<id>/relogin_state.json, the path= argument) and re-read on every cooldown()/refused() call; clear() resets only memory and keeps the path. A test (or code) that wants a truly fresh state must also unlink the file. The static ReloginState.path() is the default account's file; _file() is the instance's. cooldown() is max(in-memory age clock (clocks.age_clock), file wall-clock last_attempt), clamped to _COOLDOWN. `waiting` (wall time) is set while a person is asked to log in: front_window ranks that window like a captcha, and the status shows it as login.waiting."
evidence: "`self.__init__(self._clock, self._wall, path=self._path)`"
hash: "span2:b6ffdbfd6501c166"
quote: "quote:1d3f0a89c7cb4bb7"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "relogin"
ordinal: 0
kind: "how"
text: "With the setting on, joins RELOGIN._task if running; otherwise checks cooldown, setup, refused password and schedules _run, not _attempt directly. asyncio.shield lets the attempt finish even if a waiter leaves. Returns Outcome."
evidence: "`task = RELOGIN._task = asyncio.ensure_future(_run(page, method, base, headless, email, password))`"
see_also: "tests/test_relogin.py, tests/test_relogin_wiring.py"
hash: "span2:000c3031d0c48189"
quote: "quote:a7be93790997f903"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "relogin"
ordinal: 0
kind: "how"
text: "With the setting on, joins the running attempt of the page's account (_state(page)._task); otherwise refuses \"password\" for an added account (the credentials are the default's), checks cooldown, setup, refused password and schedules _run, not _attempt directly. asyncio.shield lets the attempt finish even if a waiter leaves. Returns Outcome."
evidence: "`task = state._task = asyncio.ensure_future(_run(page, method, base, headless, email, password))`"
see_also: "tests/test_relogin.py, tests/test_relogin_wiring.py, tests/test_accounts_state.py"
hash: "span2:aff6146ec6bbb92d"
quote: "quote:1c352ef230fb1dc2"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/relogin.py"
symbol: "relogin"
ordinal: 0
kind: "how"
text: "With the setting on, joins the running attempt of the page's account (_state(page)._task); otherwise answers \"off\" while somebody signs in there (signin.py), refuses \"password\" for an added account (the credentials are the default's), checks cooldown, setup, refused password and schedules _run, not _attempt directly. asyncio.shield lets the attempt finish even if a waiter leaves. Returns Outcome. Tests: tests/test_relogin.py, tests/test_relogin_wiring.py, tests/test_accounts_state.py."
hash: "span2:356fd18ab8b04de3"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/restarting.py"
symbol: "App"
ordinal: 0
kind: "how"
text: "Server side of dashboard restart. Only with --app does tray_worker.main_loop give APP a duplicate of the ready report pipe. tray_process._read_ready keeps reading after the first line until EOF. The tray replies over worker stdin: watch_parent → hear → call_soon_threadsafe on the server loop. Concurrent requests share a shielded task and briefly reuse an accepted answer. Tests: tests/test_restarting.py."
hash: "span2:461ca2a048adb3bd"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/restarting.py"
symbol: "App"
ordinal: 0
kind: "how"
text: "tray_worker hands APP the ready pipe with --app; --desktop enables tagged commands on it. Restart callers share a shielded task; command rejects concurrent use and shields the exchange even on disconnect. stdin replies pass through hear to the server loop; stale tags are ignored. See test_desktop_api.py and test_restarting.py."
hash: "span2:afcd268c915c8d66"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "_has_tool_call"
ordinal: 0
kind: "how"
text: "summary_problem already rejects leading _ENVELOPE (includes missing arguments opener batches) and native markup. For offered tools, use tools._tagged_head/_tagged_batch for prefixed tagged recoveries and keep _find even when strict tagged recovery fails. A batch that _find rejected as _REPEATED (calls run together, with or without the wrapper) also counts as a call unless more than PROSE_LIMIT prose follows it (an example). split_tool_calls instead skips _find for tagged ones and may log reply excerpts via _warn_leftovers. tests/test_rollover.py covers the 714-character raw path via decide, fallback, excerpt suppression and repeated pairs."
evidence: "`if _tagged_batch(body, tools, head)[0]:`"
hash: "span2:5ea29441c4880413"
quote: "quote:5e83669d0f229a39"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "_has_tool_call"
ordinal: 0
kind: "how"
text: "summary_problem already rejects a leading _ENVELOPE and native markup. For offered tools, use tools._tagged_head/_tagged_batch for prefixed tagged recoveries, then _missing_args_batch (openers or closing braces missing, whatever prose precedes it), and keep _find even when these fail. A batch that _find rejected as _REPEATED (calls run together, with or without the wrapper) or _SHORT (too many calls without their own }) also counts as a call unless more than PROSE_LIMIT prose follows it (an example). split_tool_calls instead skips _find for tagged ones and may log reply excerpts via _warn_leftovers. Tests: test_rollover.py (714-character raw path via decide, fallback, excerpt suppression, repeated pairs), test_missing_args_open.py -k \"summary or rejected_batch\"."
evidence: "`if _missing_args_batch(body, tools)[0]:`"
hash: "span2:c5eac1126c465195"
quote: "quote:b102219cb4a44d26"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "_has_tool_call"
ordinal: 0
kind: "how"
text: "summary_problem already rejects a leading _ENVELOPE and native markup. For offered tools, use tools._tagged_head/_tagged_batch for prefixed tagged recoveries, then _missing_args_batch (an arguments { missing, whatever prose precedes it), and keep _find even when these fail. A batch that _find rejected as _REPEATED (calls run together, with or without the wrapper) or _SHORT (too many calls without their own }, where an envelope would run) also counts as a call unless more than PROSE_LIMIT prose follows its end (an example); one quoted inline is _MID_SENTENCE and accepted. split_tool_calls instead skips _find for tagged ones and may log reply excerpts via _warn_leftovers. Tests: test_rollover.py (714-character raw path via decide, fallback, excerpt suppression, repeated pairs), test_missing_args_open.py -k \"summary or rejected\"."
evidence: "`if _missing_args_batch(body, tools)[0]:`"
hash: "span2:c5eac1126c465195"
quote: "quote:b102219cb4a44d26"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "_has_tool_call"
ordinal: 0
kind: "how"
text: "summary_problem already rejects a leading _ENVELOPE and native markup. For offered tools, use tools._tagged_head/_tagged_batch for prefixed tagged recoveries, then _missing_args_batch (an arguments { missing, whatever prose precedes it), and keep _find even when these fail. A batch that _find rejected for a reason in tools._WHOLE also counts as a call unless more than PROSE_LIMIT prose follows its end (an example): _REPEATED (calls run together, with or without the wrapper), _SHORT (too many calls without their own }, where an envelope would run), _QUOTED (unescaped quotes, more or fewer than one good reading; only at the reply's end). One quoted inline is _MID_SENTENCE and accepted. split_tool_calls instead skips _find for tagged ones and may log reply excerpts via _warn_leftovers. Tests: test_rollover.py (714-character raw path via decide, fallback, excerpt suppression, repeated pairs), test_missing_args_open.py -k \"summary or rejected\", test_inner_quotes.py -k summary."
evidence: "`if _missing_args_batch(body, tools)[0]:`"
hash: "span2:9f253842a6640c1c"
quote: "quote:b102219cb4a44d26"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "_has_tool_call"
ordinal: 0
kind: "how"
text: "summary_problem already rejects a leading _ENVELOPE and native markup. For offered tools: tools._tagged_head/_tagged_batch for prefixed tagged recoveries, then _missing_args_batch (an arguments { missing, whatever prose precedes it), then _only_reading(quiet=True: no log line with tool names for a summary), then _find even when these fail. A batch that _find rejected for a reason in tools._WHOLE or for _TORN also counts as a call unless more than PROSE_LIMIT prose follows its end (an example). One quoted inline is _MID_SENTENCE and accepted. split_tool_calls instead skips _find for tagged ones and may log reply excerpts via _warn_leftovers. Tests: test_rollover.py (714-character raw path via decide, fallback, excerpt suppression, repeated pairs), test_missing_args_open.py -k \"summary or rejected\", test_inner_quotes.py -k summary, test_only_reading.py -k summary."
evidence: "`if _only_reading(body, tools, quiet=True)[0]:`"
hash: "span2:0b5642f848fb1b43"
quote: "quote:0fbdf70baa1ed977"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "decide"
ordinal: 0
kind: "how"
text: "Summary length is capped by summary_limit(cap) = min(10% of cap, 40_000): used for the reserve in the planned reduce, the prompt's length target, and summary_problem. `recent` (chat_cache _Record.summarized: turns since the conversation last ASKED, success or failure) < SUMMARY_GAP (3) -> full with a WARNING, no ask. Rollover.asked tells chat_cache to reset the counter to 0."
evidence: "`if recent is not None and recent < SUMMARY_GAP:`"
hash: "span2:b21500109f0e5728"
quote: "quote:1c5cf498e85daf0d"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "reduce"
ordinal: 0
kind: "how"
text: "ChatCache._roll_over -> roll_over -> decide calls reduce for the reserve and again for a usable summary. The group containing the first new non-system message (core) and everything later stay even if over cap. tail_budget reserves _size(messages[core:]) plus the summary pair naming ALL attachments before core; it adds whole earlier groups from the end up to the share and remaining cap, skipping an orphan result before core. _assemble keeps system/developer messages before tail, the user/assistant summary pair naming only the files actually summarized, then messages[tail:]. _size uses chat_cache._chars on non-system messages. Reduced.dropped counts non-system messages before tail; rebuild uses it to restore the same cut and file list on a move."
evidence: "`out = _assemble(messages, tail, summary_messages(summary, _summarized_files(messages, tail)))`"
see_also: "tests/test_rollover.py, tests/test_file_parts.py, tests/test_rollover_wiring.py"
hash: "span2:fd8f981c99f41893"
quote: "quote:22290a36d444e57e"
written: "2026-12-20"
commit: "7071170"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/rollover.py"
symbol: "reduce"
ordinal: 0
kind: "how"
text: "Called by decide (a chat that outgrew its limit: for the reserve, and again for a usable summary) and by handoff.Leaving.planned (task=True). The group containing the first new non-system message (core) and everything later stay even if over cap. tail_budget reserves _size(messages[core:]) plus the opening (_opening: with `task` the messages of task_turns word for word, then the summary pair naming the files) as if everything before core were summarized; it adds whole earlier groups from the end up to the share and remaining cap, skipping an orphan result before core. _assemble keeps system/developer messages before tail, the opening for the final tail, then messages[tail:]. _size uses chat_cache._chars on non-system messages. Reduced.dropped counts non-system messages before tail and Reduced.task the kept ones; rebuild uses both to restore the same cut and file list on a move."
evidence: "`out = _assemble(messages, tail, _opening(messages, tail, summary, kept))`"
see_also: "tests/test_rollover.py, tests/test_file_parts.py, tests/test_rollover_wiring.py, tests/test_handoff.py"
hash: "span2:60191744f24cf176"
quote: "quote:b56b504fc947e046"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "Turn"
ordinal: 0
kind: "how"
text: "Not called by the server yet (only first/members are, from Runtimes.of_group). How a caller must drive it: next() gives an account; on an error before output ask may_leave(exc, sent=), True -> next(), False -> raise final(exc); landed() at the first event, after which next() raises RuntimeError. next() raises verdict() when nobody is left. The turn's own first enabled account is also given out when it is known to be in trouble the rules do not move for, so it ends there as without a group. No account is handed out twice; with Ask.backup one passed over only for a known model limit is given at the end with backup=True. holds() is for ChatRequest.hold of design step 4. The verdict is a copy of the error of the account back first, with usable_at, which server/errors.retry_after reads. Tests: test_rotation.py (test_whatever_happens_the_rules_hold is randomised, 6000 seeds); mutants: _scratch/rotation_build/mutants.py."
hash: "span2:53ab4c4b150c2a1f"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "Turn"
ordinal: 0
kind: "how"
text: "Not called by the server yet (only first/members are, from Runtimes.of_group). How a caller must drive it: Turn(..., home=) with the same home as ordered(); next() gives an account; on an error before output ask may_leave(exc, sent=), True -> next(), False -> raise final(exc); landed() at the first event. next() raises RuntimeError unless may_leave let the last account go, and the verdict() when nobody is left. The turn's own account (home, else the first enabled) is also given out when it is known to be in trouble the rules do not move for, so it ends there as without a group. An account is never given twice for the same model. Backup model: once per turn, only on the own account and only when nothing but the asked model is the matter there: either next() gives it again with backup=True (run create_chat without a hold then), or holds() (for ChatRequest.hold of design step 4) answers False there, which counts as that attempt. holds() is True on every other account. Notes are per (account, model or None for the whole account); an account is back when the whole-account trouble and its soonest model are both over. verdict() is a function so that the Code step can pass it the troubles of both lists. Tests: test_rotation.py (test_whatever_happens_the_rules_hold: 20,000 seeds with books of its own); mutants: _scratch/rotation_build/mutants.py, mutants2.py."
hash: "span2:7b51cd3106ac1326"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "Turn"
ordinal: 0
kind: "how"
text: "Driven by server/moving.Moving for the web chat; Qwen Code does not use it yet. A caller: Turn(..., home=) with the same home as ordered(); next() gives an account; on an error before output ask may_leave(exc, sent=), True -> next(), False -> raise final(exc); landed() at the first event. next() raises RuntimeError unless may_leave let the last account go, and the verdict() when nobody is left. An account moved to is left for any failure before a send, and after one when it cannot be used; final() gives the verdict only for a limit, any other failure is told as it is. The turn's own account (Turn.own: home, else the first enabled) is also given out when it is in trouble the rules do not move for, so it ends there as without a group. No account twice for the same model. Backup model: once per turn, only on the own account and only when nothing but the asked model is the matter there: next() gives it again with backup=True, or holds() (ChatRequest.hold) answers False there, which counts as that attempt; holds() is True on every other account. Notes are per (account, model or None for the whole account). verdict() is a function so that the Code step can pass it the troubles of both lists. Tests: test_rotation.py (20,000 seeds with books of its own), test_moving.py; mutants: _scratch/rotation_build/mutants.py, 2, 3."
hash: "span2:9fa47ae3a47c2f0a"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "Turn"
ordinal: 0
kind: "how"
text: "Driven by server/moving.Moving for the web chat; Qwen Code does not use it yet. A caller: Turn(..., home=) with the same home as ordered(); next() gives an account; on an error before output ask may_leave(exc, sent=), True -> next(), False -> raise final(exc); landed() at the first event. next() raises RuntimeError unless may_leave let the last account go, and the verdict() when nobody is left. An account moved to is left for any failure before a send, and after one when it cannot be used. final() gives the verdict for a limit, and for a failure the turn may still leave when only its sends are used up; else the failure is told as it is. The turn's own account (Turn.own: home, else the first enabled) is also given out when it is in trouble the rules do not move for, so it ends there as without a group. No account twice for the same model. Backup model: once per turn, only on the own account and only when nothing but the asked model is the matter there: next() gives it again with backup=True, or holds() (ChatRequest.hold) answers False there, which counts as that attempt; holds() is True on every other account. verdict() is a function so that the Code step can pass it the troubles of both lists. By default captchas and blocks move nothing (Rules). Tests: test_rotation.py, test_moving.py; mutants: _scratch/rotation_build/mutants.py, 2, 3."
hash: "span2:689c36b1feadba26"
written: "2026-12-24"
commit: "c598d28"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "Turn"
ordinal: 0
kind: "how"
text: "Driven by server/moving.Moving for the web chat and, as code_moving._CodeTurn, for Qwen Code (where the turn's OWN account too is passed over when it cannot be used: no conversation lives there). A caller: Turn(..., home=) with the same home as ordered(); next() gives an account; on an error before output ask may_leave(exc, sent=), True -> next(), False -> raise final(exc); landed() at the first event. next() raises RuntimeError unless may_leave let the last account go, and the verdict() when nobody is left. An account moved to is left for any failure before a send, and after one when it cannot be used. final() gives the verdict for a limit, and for a failure the turn may still leave when only its sends are used up; for a block on the current account it looks at the others first (all out, one at a limit -> the verdict); else the failure is told as it is. The turn's own account (Turn.own: home, else the first enabled) is also given out when it is in trouble the rules do not move for, so it ends there as without a group. No account twice for the same model. Backup model: once per turn, only on the own account and only when nothing but the asked model is the matter there: next() gives it again with backup=True, or holds() (ChatRequest.hold) answers False there, which counts as that attempt; holds() is True on every other account. By default captchas and blocks move nothing (Rules). Tests: test_rotation.py, test_moving.py, test_code_moving.py."
hash: "span2:55d895ef0c5a3a65"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "_no_limit"
ordinal: 0
kind: "trap"
text: "why_not answers None when a probe is due although the limit still holds. A conversation that returns to the first account would be that probe, with its whole history, every 15 minutes: that is why returning() looks at usage.limits() here once more. Tests: test_rotation.py, test_account_order.py."
evidence: "`for kind, model, _, _ in member.runtime.usage.limits())`"
hash: "span2:980fe3db873c45a3"
quote: "quote:0d6673c5b2f904f0"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "by_use"
ordinal: 0
kind: "how"
text: "Sorts the queue but leaves Turn.own the group's first account. So the least used account is treated as one the turn goes TO (moving.usable, signed_in, place, size), and one nobody ever signed in to, always the least used, is passed over. Turn.why_left is None when a new conversation simply starts there, so neither loop records a move. Both loops call it before the first next(), with send_log.recent_sends. Tests: test_account_order.py, test_code_order.py."
hash: "span2:4c8d0df4763516d3"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "moving_groups"
ordinal: 0
kind: "how"
text: "The groups in which something can move a turn now: one of their two lists has a second enabled account and the rules leave one of that list's events. Used by /health.rotation (app._rotation_health, which also stays once MOVES counted some), the INFO line in app.lifespan, `accounts group use` and breaker._in_use. accounts.js canMove is a simpler copy that looks at no events. QWEN_PROXY_ROTATE is on by default and a bad value is off. Settings() in a test means rotation ON: a test that wants a group of two to stay says rotate=False. Tests: test_rotate_default.py."
hash: "span2:c25e25327cae25b1"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/rotation.py"
symbol: "verdict"
ordinal: 0
kind: "how"
text: "The error of the account that is back first, naming what keeps the others. A block that ends first is told as the limit of another account (429, with the block's time), as the group as a whole is not blocked; 503 only when no trouble is a RateLimited. code_moving._told does the same for a web block next to Qwen Code's limits, and Turn.final for a block on the turn's own account. Clients read the time from usable_at. Tests: test_rotation.py, test_rotation_together.py."
hash: "span2:203cf926ad35c247"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
kind: "where"
text: "The on-disk record of sends, limit episodes and uploads per account (sends.db, SQLite). SENDS.send/limit/upload record; totals/periods/report read (blocking; `qwen-proxy usage history`, GET /ui/api/usage/history). Send paths: web = client._turn (every turn, retry, backup, summary, speech), ended in client._recorded; TTS stream = tts.speech (kind voice); browser second post = browser._posting_again; Qwen Code = code/backend._post begins, CodeStream.finish/close ends, router makes the Send. Uploads: client.upload. Limits outside a send: client.create_chat (chats/new) and client._timed_upload (files/parse). Not sends: titles, warmup, activity, model/usage reads, video polling. Tests: tests/test_send_log.py; mutants _scratch/send_log/mutants.py."
hash: "shape2:dee4188b3735f8dd"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/send_log.py"
kind: "where"
text: "The on-disk record of sends, limit episodes and uploads per account (sends.db, SQLite). SENDS.send/limit/upload record; totals/periods/report read (blocking; `qwen-proxy usage history`, GET /ui/api/usage/history); estimates gives GET /ui/api/usage/estimate (chat_estimate.py does the arithmetic); recent / the async recent_sends give the order least_used its counts (USE_WAIT at most, None = not known). Send paths: web = client._turn (every turn, retry, backup, summary, speech), ended in client._recorded; TTS stream = tts.speech (kind voice); browser second post = browser._posting_again; Qwen Code = code/backend._post begins, CodeStream.finish/close ends, router makes the Send. Uploads: client.upload. Limits outside a send: client.create_chat (chats/new) and client._timed_upload (files/parse). Not sends: titles, warmup, activity, model/usage reads, video polling. Tests: tests/test_send_log.py, test_accounts_api.py, test_account_order.py."
hash: "shape2:b732e07faea6a2db"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_damaged"
ordinal: 0
kind: "trap"
text: "sqlite3.OperationalError (disk full, locked, read-only, cannot open) is a SUBCLASS of DatabaseError, so `except sqlite3.DatabaseError` alone would rename a healthy sends.db because the disk was full. Only the exact class means corruption (\"file is not a database\", \"malformed\"). Tests: test_send_log.py -k \"disk_that_takes_nothing or cannot_be_used\"."
evidence: "`return type(exc) is sqlite3.DatabaseError or isinstance(exc, _OldFormat)`"
hash: "span2:7d1543b8eccdf402"
quote: "quote:7d6571888e8979d6"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_holes"
ordinal: 0
kind: "trap"
text: "A row stamped later than rows written after it means that the clock was set back, and every period between the two times is left out of the estimate. A test that sends in real time first and then moves the clock back gets no estimate; one row stamped far ahead by a wrong clock keeps the share away until that time has passed. Tests: test_accounts_api.py (fixture clock)."
evidence: "`(chat_estimate.QUIET,)).fetchall()`"
hash: "span2:929e9aa7fbfc729d"
quote: "quote:cbe9215b3b2d2f32"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_open"
ordinal: 0
kind: "trap"
text: "On Windows this os.open is TEXT mode (no os.O_BINARY): the C runtime removes a final Ctrl+Z (0x1A) from a file opened read/write in text mode, so a sends.db whose last byte is 0x1A loses that byte at the next write. SQLite reads the short page zero-filled: quick_check says ok, integrity_check says \"row N missing from index\", and a later DELETE/prune fails with \"database disk image is malformed\" (seen once in test_over_its_size_a_limit_that_still_holds…). Shown 2026-12-23 with _scratch/moving_review (damaged_sends.db is the failed test's file, one byte short; appending 0x1A makes integrity_check ok; _open on that repaired copy cuts it again). True of HEAD c598d28 and the working tree."
evidence: "`os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))`"
hash: "span2:1d753de916a0e1bc"
quote: "quote:62aa19e590caae47"
written: "2026-12-24"
commit: "c598d28"
by: "reviewer"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_open"
ordinal: 0
kind: "trap"
text: "Two things this os.open must keep. 1) Only for a file that is not there: opening and closing an existing sends.db beside SQLite drops all of this process's locks on it on POSIX, a reading thread's too. 2) os.O_BINARY: in Windows text mode the C runtime cut a last byte of 0x1A off the file, and SQLite then read a short page zero-filled (quick_check ok, a later DELETE \"malformed\"; shown 2026-12-23 with _scratch/moving_review/damaged_sends.db). _whole now finds a file cut short, and _set_aside/_mended put the byte back when that is all it lacks. Tests: test_send_log.py."
evidence: "`if not path.exists():  # closing any handle on a file drops all of this process's locks on it (POSIX), a reader's too`"
hash: "span2:0a412e09854068ae"
quote: "quote:1b632e20c25e3d8e"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_over"
ordinal: 0
kind: "how"
text: "How a limit episode ends: the first accepted send (or upload) that STARTED at or after the episode's last refusal (`seen`). A turn already running when the limit came does not end it, and another model does not end a model's limit. State is only in the limits table, so a restart or a second process continues the same episode; the in-memory usage.USAGE plays no part. _do_limit decides whether a refusal continues the latest open row (up to 1 h after recovers_at, or 25 h after `seen` when Qwen gave no time) or is a new one. Only the latest row of each kind is ever ended: an older one that was never seen to end keeps ended = null."
hash: "span2:3bf6fbc04c3a72b2"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_over"
ordinal: 0
kind: "how"
text: "How a limit episode ends: the first accepted send (or upload) that STARTED at or after the episode's last refusal (`seen`). A turn already running when the limit came does not end it, another model does not end a model's limit, and a reply's audio (chat_type tts) ends only captcha and block. `seen` more than _CLOCK_BACK (60 s) ahead of now means the wall clock was set back: then any accepted send ends it, and _do_limit moves `seen` back at the next refusal. 60 s because another process's writer can be up to _BUSY_SECONDS late. State is only in the limits table, so a restart or a second process continues the same episode; usage.USAGE plays no part. _do_limit decides whether a refusal continues the latest open row (up to 1 h after recovers_at, or 25 h after `seen` when Qwen gave no time) or is a new one. Only the latest row of each kind is ever ended. account CALLER has no episodes (_put_limit). _prune keeps the latest open row over MAX_BYTES, not over KEEP_DAYS."
hash: "span2:8adace2f93f81c14"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_reading"
ordinal: 0
kind: "trap"
text: "Another process that is just making sends.db shows a file with a page, user_version 0 and no table (PRAGMA auto_vacuum writes it before the schema): that is an empty record, not \"written by another version\". Seen on 2026-12-24 when the disk stalled for seconds. flush() here waits 10 s at most, so on such a disk a reader can also miss the newest rows: a test calls SENDS.flush(60) first. Tests: test_send_log.py -k just_being_made."
evidence: "`yield None  # it is just being made: _open's first PRAGMA writes a page before there is a table`"
hash: "span2:8fd1eaff09189f34"
quote: "quote:0b5b94385fb19962"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/send_log.py"
symbol: "_write_all"
ordinal: 0
kind: "trap"
text: "Everything waiting goes into ONE transaction on purpose. With one transaction per row, two processes writing back to back lost rows (\"database is locked\" after the 5 s wait) in 10 of 25 rounds of _scratch/send_log/two.py: SQLite's lock is polled, not queued, so a busy process starves the other. With batching and _BUSY_SECONDS 30: 60 of 60 rounds clean, and 30 of 30 with a transaction per iteration (`two.py 30 flush`). BEGIN IMMEDIATE matters too: a deferred transaction that has read cannot wait for the write lock and fails at once."
evidence: "`while len(items) < _BATCH and not self._waiting.empty():  # only this thread takes from it`"
hash: "span2:de52b6b438ec3abb"
quote: "quote:16638c932d2e8ed1"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/settings.py"
symbol: "load_settings"
ordinal: 0
kind: "how"
text: "Only winning values are parsed. Only soft=True specs call check_value on load; invalid ones warn and take the default with source 'default', except ntfy uses spec.off (URL disabled, target none not verify). layer_has_value keeps explicit blank overrides for both ntfy keys. load_settings and startup check_settings both pass rejected attributes to _disable_invalid_mlx: external URL and model ID override port and preset independently, managed uses only the preset. CLI and dashboard writes go through settings_store._stored_form -> parse_value + check_value. Tests: test_ntfy_settings.py, test_mlx_settings.py, test_dashboard_settings_meta.py."
hash: "span2:1a2a31395ef82913"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/settings.py"
symbol: "load_settings"
ordinal: 0
kind: "how"
text: "Only winning values are parsed. Only soft=True specs call check_value on load; invalid ones warn and take the default with source 'default', except ntfy and QWEN_PROXY_ROTATE use spec.off (URL disabled, target none, moving off). layer_has_value keeps explicit blank overrides for both ntfy keys. load_settings and startup check_settings both pass rejected attributes to _disable_invalid_mlx. CLI and dashboard writes go through settings_store._stored_form -> parse_value + check_value. Tests: test_ntfy_settings.py, test_mlx_settings.py, test_dashboard_settings_meta.py, test_rotate_default.py."
hash: "span2:078958d23edd9cf1"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/settings.py"
symbol: "load_settings"
ordinal: 0
kind: "how"
text: "Parse winning layers only. Invalid soft settings fall back to default or spec.off. source_of can then say default, but winning_source retains rejected flag/env/.env overrides (including disabled MLX mode) so dashboard changes cannot claim to supersede them. See test_ntfy_settings.py and test_setup_api.py."
hash: "span2:da14f38223c39085"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/settings_store.py"
symbol: "mask"
ordinal: 0
kind: "how"
text: "CLI config set/list use mask, which fully hides QWEN_PROXY_NTFY_URL, including its last four characters. Dashboard._pending calls mask only for non-secrets (e.g. a URL pasted into NTFY_TARGET); secret values instead show only set/empty. eventlog.secret_values gets the running URL from the registry's secret kind. Tests: test_ntfy_settings.py."
hash: "span2:b0870073da009418"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
---

---
file: "src/qwen_proxy/signin.py"
symbol: "SignIns"
ordinal: 0
kind: "how"
text: "The sign-ins the server waits for, one task per account id (\"default\" too) in SIGNINS; no request waits for one. browser() opens the account's own Chrome through BrowserTransport.open_window (the lock of _ensure, so never two starts) and waits with warmup.wait_for_login; _keep asks the default account who it is first (only when its Chrome runs), then accounts.check_login. code() runs CodeRuntime.flow, then confirm(). Ended ones are readable for KEEP_SECONDS (10 min). Only a cancel, a removal or the shutdown ends one early. conftest calls SIGNINS.clear(). Tests: test_accounts_signin.py."
hash: "span2:9e4d6b8e6f3984c1"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/signin.py"
symbol: "SignIns"
ordinal: 0
kind: "how"
text: "One task per account id (default too) in SIGNINS; no request waits for one. browser() uses BrowserTransport.open_window and warmup.wait_for_login; _keep checks the default identity when its Chrome runs before checking an added login. code() runs CodeRuntime.flow then confirm(). Ended sign-ins stay readable KEEP_SECONDS (10 min), but labels() lists only open ones for control_api._signing_in. Shutdown cancels tasks() before closing browsers; cancel or removal can also end a sign-in early. conftest calls SIGNINS.clear(). Tests: test_accounts_signin.py, test_restarting.py."
hash: "span2:157d7e908483302c"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
---

---
file: "src/qwen_proxy/signin.py"
symbol: "_refused"
ordinal: 0
kind: "trap"
text: "The page's sentence for a refused login is chosen by the exception's class and `other` label, never taken from its message, which can hold a path (accounts._check_login puts ConfigError texts into WrongLogin). SameLogin is a subclass of WrongLogin, so it is tested first."
evidence: "`if isinstance(exc, SameLogin):`"
hash: "span2:b3c5c6dfd419bb72"
quote: "quote:dfb1299513af2752"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/sse.py"
symbol: "_decode"
ordinal: 0
kind: "how"
text: "ChunkDecoder tracks answer_finished only for the selected response and choice 0. A finished thinking_summary does not finish the answer. An empty answer delta with status finished suffices without [DONE], as does finish_reason stop without a prior typing status. client._turn passes mark_incomplete to iter_sse_json for skipped data. MLX repair and the missing arguments opener repair require answer_finished, not native or other deterministic calls, review or normal streaming. Tests: test_mlx_repair.py, test_brace_delivery.py."
hash: "span2:9b3ed7d483b72d45"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/sse.py"
symbol: "_decode"
ordinal: 0
kind: "how"
text: "ChunkDecoder tracks answer_finished only for the selected response and choice 0. A finished thinking_summary does not finish the answer. An empty answer delta with status finished suffices without [DONE], as does finish_reason stop without a prior typing status. client._turn passes mark_incomplete to iter_sse_json for skipped data. MLX repair and the missing arguments opener repair require answer_finished, not native or other deterministic calls, review or normal streaming. usage has only the three totals with 0 for a missing one (what clients get); reported is Qwen's own object with cached and reasoning tokens, for send_log. Tests: test_mlx_repair.py, test_brace_delivery.py, test_send_log.py."
hash: "span2:12bbe9b2ac2bb8e8"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/sse.py"
symbol: "_decode"
ordinal: 0
kind: "trap"
text: "The limit marker is ANY boolean extra.update_member on an answer delta (FE 0.3.65 main.js WF @1209886: typeof === \"boolean\"); a Pro account's per-model limit came with update_member FALSE (live capture 2026-12-18, tests/fixtures/model_limit/qwen4_max_limit.sse). Checking `is True` (7781ded..2280c41) let the sentence through as a 200 answer. Since the 2026-12-18 fix round it raises WHEREVER the chunk arrives (the old `not self.events` guard let a limit after reasoning/text through with literal {time}); the client decides the outcome: nothing sent yet -> raise (429 / backup), answer already streamed -> client._turn notes the model and yields ErrorEvent (SSE error frame). quota_error picks ModelQuotaExhausted (whole text matches MODEL_LIMIT) or QuotaExhausted. recovery_epoch makes bad/far (> RECOVERY_MAX_SECONDS, 10 days) times None. Mutants: _scratch/model_limit/mutants.py (39/39)."
evidence: "`if isinstance(extra.get(\"update_member\"), bool) and phase in (None, \"answer\"):`"
hash: "span2:12bbe9b2ac2bb8e8"
quote: "quote:7f3c285555b97fae"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/stall.py"
symbol: "StallWatch"
ordinal: 0
kind: "how"
text: "client._turn creates one StallWatch per attempt. guarded checks silence since the first byte or last decoder.useful event; received counts raw bytes, fed resets on useful chunks, close adds counts to timing. A captcha restarts silence. Only a limit above WARN_AFTER logs the 30 s warning; 0 disables both warning and timeout. With a limit, UpstreamTimeout after first byte also raises UpstreamStalled. client._turn calls _stop_later and sets error.output for emitted or buffered review_plain text; create_chat can move a stall before output to a backup or retry once on a new chat. Tests: test_stall_guard.py."
hash: "span2:02b89e53dd04eea3"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/stall.py"
symbol: "StallWatch"
ordinal: 0
kind: "how"
text: "client._turn creates one StallWatch per attempt, with the client's account. guarded checks silence since the first byte or last decoder.useful event; received counts raw bytes, fed resets on useful chunks, close adds counts to timing. A captcha of THAT account restarts silence. Only a limit above WARN_AFTER logs the 30 s warning; 0 disables both warning and timeout. With a limit, UpstreamTimeout after first byte also raises UpstreamStalled. client._turn calls _stop_later and sets error.output for emitted or buffered review_plain text; create_chat can move a stall before output to a backup or retry once on a new chat. Tests: test_stall_guard.py, test_accounts_state.py."
hash: "span2:f1f4e29255f5d862"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/stall.py"
symbol: "guarded"
ordinal: 0
kind: "trap"
text: "The transport's read runs in its own task (asyncio.ensure_future(_next(source))) so the guard can wake without bytes; cancelling that task is what closes the stream (BrowserTransport.stream's finally aborts the in-page fetch, possibly mid-CDP-call). Wall time is only polled every TICK (1 s, read at use); silence is measured on timing.clock. tests/test_stall_guard.py sets stall.TICK = 0 and moves a fake timing.clock from the fake stream (SILENT = +1 s then asyncio.sleep(0)), so with a fake clock nothing advances unless the fake stream does. With the guard on, an UpstreamTimeout the transport raises after the first byte (browser no-data limit) is re-raised as UpstreamStalled (so it is resent); before the first byte it stays a plain 504."
evidence: "`raise watch.stalled(timings.clock() - watch.last, f\", {exc.message}\") from exc`"
hash: "span2:b40aa46c3f072c11"
quote: "quote:b90e23c0f44c7b05"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/tab_state.py"
kind: "where"
text: "Tab visibility/focus/input reads. TAB_JS is embedded in browser.BAXIA_READY_JS (key `tab`), so _await_baxia stores it in BrowserTransport._tab on every send and _start's _note_tab puts it (+ tick_s) on eventlog.RequestSummary.tab. read() = TAB_JS + Browser.getWindowForTarget windowState (used at a captcha and before each tick). Input listener state lives under window[Symbol.for('input-seen')]. Test fakes: test_b_browser.FakeTab answers TAB_JS/BAXIA_READY_JS from tab.hidden/has_focus/input_s and getWindowForTarget from tab.window."
hash: "shape2:1ff1340b954fc705"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "how"
text: "RequestRecorder sets timing.CURRENT to the request summary's Timing. as_dict reports queued, retry, rollover, upload, setup, first_byte, waiting, thinking and answer in ms; not_attached, uploads, bytes and stall counters span attempts. attempt() charges an open attempt to retry via failed(), resets per-attempt stamps and counts; first_event = earliest reasoning or answer (else end). eventlog.timing_line logs totals and unaccounted 'other' for requests with attempts."
see_also: "tests/test_request_timing.py; tests/test_timing_code_route.py; tests/test_stall_guard.py"
hash: "span2:0ec710b0dac1d1c6"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "how"
text: "RequestRecorder sets timing.CURRENT to the request summary's Timing. as_dict reports queued, retry, rollover, upload, setup, first_byte, waiting, thinking and answer in ms; not_attached, uploads, bytes and stall counters span attempts. uploaded(started, files=0) adds the time of an upload Qwen refused for a limit without counting it. attempt() charges an open attempt to retry via failed(), resets per-attempt stamps and counts; first_event = earliest reasoning or answer (else end). eventlog.timing_line logs totals and unaccounted 'other' for requests with attempts. `sending` (the request's latest send_log.Send) is deliberately NOT annotated: as a dataclass field, RequestSummary.as_dict's asdict() would deep-copy the Send and its SendLog."
see_also: "tests/test_request_timing.py; tests/test_timing_code_route.py; tests/test_stall_guard.py; tests/test_send_log.py"
hash: "span2:221737a01b927f22"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/timing.py"
symbol: "Timing"
ordinal: 0
kind: "trap"
text: "failed() charges an open attempt to retry and clears its stamps (preventing double counting if a re-upload or fallback fails before another attempt), NOT counts or finish_reason: router._empty_reason reads finish_reason after failed(). attempt() resets per-attempt counts including tool_calls. Upload, not_attached, bytes/empty_chunks/alternative_chunks/stalls span attempts. waiting_ms goes from first_byte to the first thought or answer (else end): a late thinking summary can give thinking_ms 0 with reasoning_chars > 0. total_ms is wall time (RequestRecorder), phases use timing.clock: compare phase sums with fake-clock elapsed."
evidence: "`self.sent = self.first_byte = self.thought = self.answered = self.ended = None`"
see_also: "tests/test_request_timing.py test_random_call_orders_never_count_time_twice; tests/test_timing_code_route.py; tests/test_stall_guard.py; tests/test_tool_counts.py"
hash: "span2:221737a01b927f22"
quote: "quote:8b9353d34664561c"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Readings"
ordinal: 0
kind: "how"
text: "Uniform-cost search over the tokens of one damaged batch: each step takes a token as it is, leaves a mark ({ } [ ] , :) out, or puts one in; strings and plain values are never touched or reordered. Rank = 2 * edits, +1 once an edit is doubtful (_doubtful for a mark put in, _lossy for one left out, _suspect for a token that stands as written but can hide a loss). A state is (token index, stack of _Level, beside), and each step is checked against the offered schemas (_after, _opened), so a free-form object or a list without items gives no reading at all. only() goes up to _EDITS (6) edits, then _MARGIN (2) more past the first reading found: a second reading there, a doubtful first one, an undamaged batch (rank < 2) or more than _READING_STEPS gives None. seen keeps at most two beginnings per state: enough to know that there are two readings. _calls re-decodes the written text strictly and runs _checked_calls. None does not say which of these it was. Tests: tests/test_only_reading.py; fuzz and mutants in _scratch/only_reading (fuzz.py, mutants.py)."
evidence: "`stop = 2 * (rank // 2 + _MARGIN + 1)`"
hash: "span2:71a21738dc92c463"
quote: "quote:aca810a1d485e5cd"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed and guarded to _balanced. repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py (mention, cut and other-first-key cases)."
evidence: "`self._first_end = self._scan(start)`"
hash: "span2:465d969811868038"
quote: "quote:7d51c9bd7b068db5"
written: "2026-12-22"
commit: "5cf3cc9"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed, guarded and short to _balanced (short: guarded starts rejected because calls lack their own }). repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py (mention, cut and other-first-key cases)."
evidence: "`self._first_end = self._scan(start)`"
hash: "span2:342c629fa8a2ee09"
quote: "quote:7d51c9bd7b068db5"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed, guarded, short and repair to _balanced. repair (= _find's pairs) lets any number of calls lack their own }; short holds the starts that needed more than _REPAIRS brackets, a call's own } among them, whether repaired or not. repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py (mention, cut and other-first-key cases)."
evidence: "`self._first_end = self._scan(start)`"
hash: "span2:7e9510651b4b411d"
quote: "quote:7d51c9bd7b068db5"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed, guarded, short and repair to _balanced. repair (= _find's pairs) lets any number of calls lack their own }; short holds the starts that needed more than _REPAIRS brackets, a call's own } among them, repaired or not; they are not in guarded unless something else guards them. repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py (mention, cut and other-first-key cases)."
evidence: "`self._first_end = self._scan(start)`"
hash: "span2:0bbf17856de857e0"
quote: "quote:7d51c9bd7b068db5"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed, guarded, short and repair to _balanced. repair (= _find's pairs) lets any number of calls lack their own }; short holds the starts that needed more than _REPAIRS brackets, a call's own } among them, repaired or not; they are not in guarded unless something else guards them. repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. closing() lists once every unescaped quote before , } or ]; steps is the work left for _quote_readings, shared by all envelopes of the reply. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py (mention, cut and other-first-key cases), test_inner_quotes.py -k \"time or quick\"."
evidence: "`self._first_end = self._scan(start)`"
hash: "span2:ae481cc4bd9030ba"
quote: "quote:7d51c9bd7b068db5"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_Scanner"
ordinal: 0
kind: "how"
text: "One per _find, shared by _legacy_calls and _json_calls. object_end(start) runs _scan forward over _SCANNED once and caches (exclusive end, missing } count) or None (EOF in a string) for repeats of the first start. The second DISTINCT start triggers _build once over the whole reply's quote/backslash/brace positions x (OUT/IN/ESC); later queries use that table. envelope passes failed, guarded, short and repair to _balanced. repair (= _find's pairs) lets any number of calls lack their own }; short holds the starts that needed more than _REPAIRS brackets, a call's own } among them, repaired or not; they are not in guarded unless something else guards them. repaired is the text of the LAST envelope _read_object read, with the brackets put back: _json_calls takes it right after that read, for _misread. repeats(start) finds real repeated name/arguments pairs (_PAIR then _PAIR_AGAIN, also cut inside the second), listed once per reply; pairs inside a closed pair's arguments are skipped as data. closing() lists once every unescaped quote before , } or ]; steps is the work left for _quote_readings, shared by all envelopes of the reply. Tests: test_tool_envelopes.py -k \"scan_table or long_unclosed\", test_repeated_pairs.py, test_inner_quotes.py -k \"time or quick\"."
evidence: "`self.repaired = \"\"  # the last envelope read, with the brackets put back`"
hash: "span2:94282ddd5d7d5dd9"
quote: "quote:444536980e44ab30"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_as_call"
ordinal: 0
kind: "how"
text: "Name resolution + wrapper unwrapping for JSON calls. Each name goes through _resolve: exact declared name, else (only if the name has a \"_\" inside, so one-word \"file\"/\"script\" never resolve) the ONE declared tool ending \"_\"+name (INFO log \"tool name 'x' resolved to 'y'\"); 0 or 2+ matches = undeclared. An undeclared call is unwrapped (up to _UNWRAP=2 levels) only when its arguments hold a call per _nested_call: a name AND an \"arguments\" key that is a dict or a JSON string of a dict ({\"name\": \"read_file\"} alone is plain data, not a call; \"parameters\" does not count). A chain that reaches no tool goes to `dropped` -> ONE \"dropped N tool call(s) wrapped in a name that is not an offered tool: A -> B\" WARNING, spans excluded from _warn_leftovers. Empty slots/doubled commas repaired by _loads only when the object starts {\"tool_calls\": (_ENVELOPE). No-call replies: _strip_lone_openers removes only an unpaired <tool_call> line outside fences; _BARE_TAG is used only beside kept calls. Tests: tests/test_tool_envelopes.py."
evidence: "`inner = _nested_call(call[1])`"
hash: "span2:06feb7404f571619"
quote: "quote:48cbbb470d8eee65"
written: "2026-12-17"
commit: "de30113"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS brackets. With a closed list even a name-only call can lack the outer brace; with a cut inside the list the last call needs arguments/parameters on itself or in its function (propagated in pop). Separately tracks shallow call and function keys: misplaced/duplicate keys mark the batch guarded even if decoding fails. Only for wrappers whose FIRST key is \"tool_calls\": run on any other start it guards every valid wrapper, so repeated pairs there (and in cuts before the \":\") are found by _Scanner.repeats. Strict salvage reads original text. Tests: test_tool_envelopes.py cut cases, test_agent_envelopes.py, test_repeated_pairs.py."
hash: "span2:8d3f6467b0652a90"
written: "2026-12-22"
commit: "5cf3cc9"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS brackets. With a closed list even a name-only call can lack the outer brace; with a cut inside the list the last call needs arguments/parameters on itself or in its function (propagated in pop). Separately tracks shallow call and function keys: misplaced/duplicate keys mark the batch guarded even if decoding fails. When more than _REPAIRS brackets are needed and one was a call's own } before `, {`, too_many adds the start to guarded AND short, so _json_calls rejects the batch whole instead of running its intact siblings. Only for wrappers whose FIRST key is \"tool_calls\": run on any other start it guards every valid wrapper, so repeated pairs there (and in cuts before the \":\") are found by _Scanner.repeats. Strict salvage reads original text. Tests: test_tool_envelopes.py cut cases, test_agent_envelopes.py, test_repeated_pairs.py, test_missing_args_open.py -k rejected_batch."
evidence: "`call_open |= pop().call`"
hash: "span2:e37fe0f18abfa4cb"
quote: "quote:f4182128b0e3cf0a"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS brackets, and with repair=True any number when every added one is a call's own } (own == added) and at most the envelope's } is missing besides; such a start goes to short and _json_calls then demands that every item checks out. When more is needed and it is not that shape, too_many adds the start to guarded AND short, so the batch is rejected whole instead of running its intact siblings; exception: a reply cut inside the list with at most three short calls, whose whole calls still run as before. With a closed list even a name-only call can lack the outer brace; with a cut inside the list the last call needs arguments/parameters on itself or in its function (propagated in pop). Separately tracks shallow call and function keys: misplaced/duplicate keys mark the batch guarded even if decoding fails. Only for wrappers whose FIRST key is \"tool_calls\": run on any other start it guards every valid wrapper, so repeated pairs there (and in cuts before the \":\") are found by _Scanner.repeats. Strict salvage reads original text. Tests: test_tool_envelopes.py cut cases, test_agent_envelopes.py, test_repeated_pairs.py, test_missing_args_open.py -k \"short_calls or use_tool\"."
evidence: "`if added > _REPAIRS and not (repair and added == own):`"
hash: "span2:88822aca34c0d11c"
quote: "quote:99d1a59b35516a4c"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS brackets, and with repair=True any number when every added one is a call's own } (own == added) and at most the envelope's } is missing besides. short collects a start that needed more than _REPAIRS with a call's own } among them, repaired or not: _json_calls then runs all of it or nothing. Exception: a reply cut inside the list with at most three short calls, whose whole calls still run. On the loop exit, failed also takes the brackets outside the last three, or repeated `{\"tool_calls\": [` lines before a short batch are quadratic (_scratch/multi_open/openers.py). With a closed list even a name-only call can lack the outer brace; with a cut inside the list the last call needs arguments/parameters on itself or in its function (propagated in pop). Separately tracks shallow call and function keys: misplaced/duplicate keys mark the batch guarded even if decoding fails. Only for wrappers whose FIRST key is \"tool_calls\": run on any other start it guards every valid wrapper, so repeated pairs there (and in cuts before the \":\") are found by _Scanner.repeats. Tests: test_tool_envelopes.py cut cases, test_agent_envelopes.py, test_repeated_pairs.py, test_missing_args_open.py -k \"short or use_tool or openers\"."
evidence: "`failed.update(frame.pos for frame in stack[:-3] if added - frame.added > _REPAIRS)`"
hash: "span2:707c9c105418f559"
quote: "quote:7eb4d75ef9dd53e9"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_balanced"
ordinal: 0
kind: "how"
text: "Repairs up to _REPAIRS brackets, and with repair=True any number when every added one is a call's own } (own == added) and at most the envelope's } is missing besides. short collects a start that needed more than _REPAIRS with a call's own } among them, repaired or not (also when a stray closer ends the scan): _json_calls then runs all of it or nothing. Exception: a reply cut inside the list with at most three short calls, whose whole calls still run. On the loop exit, failed also takes the brackets outside the last three, or repeated `{\"tool_calls\": [` lines before a short batch are quadratic (_scratch/multi_open/openers.py). With a closed list even a name-only call can lack the outer brace; with a cut inside the list the last call needs arguments/parameters on itself or in its function (propagated in pop). Separately tracks shallow call and function keys: misplaced/duplicate keys mark the batch guarded even if decoding fails. Only for wrappers whose FIRST key is \"tool_calls\": run on any other start it guards every valid wrapper, so repeated pairs there are found by _Scanner.repeats. _batch_end also calls it on a slice. Tests: test_tool_envelopes.py cut cases, test_agent_envelopes.py, test_repeated_pairs.py, test_missing_args_open.py -k \"short or use_tool or openers or not_certain\"."
evidence: "`failed.update(frame.pos for frame in stack[:-3] if added - frame.added > _REPAIRS)`"
hash: "span2:0c07d4e635f66a00"
quote: "quote:7eb4d75ef9dd53e9"
written: "2026-12-23"
commit: "e792729"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_batch_end"
ordinal: 0
kind: "how"
text: "End of a rejected short batch: past its list's ] and the envelope's }, closing calls that lack their } on the way. scanner.object_end cannot give it: the missing braces make it run to EOF, which once swallowed a real call after the batch and refused summaries quoting one. Returns len(text) when the batch never closes, another item follows (`, {`, `, null`, `, ]`), a string is not followed by JSON or a quote/backslash follows directly (a lost quote may have put that ] inside a string), unless the whole batch stands in quotes. Tests: test_missing_args_open.py -k \"ends_where or visible_end or quoted_short\"."
evidence: "`return len(text) if more and not quoted else end`"
hash: "span2:f7204f490603ea3c"
quote: "quote:66d05ad18f975a10"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_batch_end"
ordinal: 0
kind: "how"
text: "End of a rejected short batch: past its list's ] and the envelope's }. _json_calls makes everything up to it data, which also blocks native markup in its strings. scanner.object_end cannot give it: the missing braces make it run to EOF. It returns len(text) unless the end is certain: the ] follows a finished item (_LAST_ITEM), the slice up to it is valid JSON once _balanced puts back only calls' own } (null items after a short call removed, empty slots allowed), and no more of the batch follows (_BATCH_MORE: a word, quote, backslash or bracket on the same line, a comma and JSON; without the final }, a next object followed by , ] } or {). A misplaced ] once ended it early and a <function=...> in a later argument string ran. A quote right after is fine when the batch itself stands in quotes. The price: a call after a structurally damaged batch is lost. Tests: test_missing_args_open.py -k \"ends_where or visible_end or not_certain or quoted_short\"; _scratch/multi_open/diff_head.py checks that no call comes from nowhere."
evidence: "`if ch == \"}\" or not stack or not _LAST_ITEM.match(text, last):`"
hash: "span2:f32825d1eed12981"
quote: "quote:0886ff9117cb7efa"
written: "2026-12-23"
commit: "e792729"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_cut_off"
ordinal: 0
kind: "how"
text: "Whether the reply simply ends inside the batch (token limit, cut stream), so that its whole calls run. It goes by the message of the strict decoder's error: an unterminated string, nothing left, or the rest of a number, word or escape (_CUT_VALUE). Prose after a damaged batch is no cut. A last string that lost its closing quote looks the same: the end of a batch inside it tells them apart, at the very end of the text only for a finished reply. Never when another envelope follows. Tests: test_wrong_calls.py -k \"cut_anywhere or no_cut or without_its_end\"."
evidence: "`if exc.msg.startswith(\"Unterminated string\"):`"
hash: "span2:e0634a4023f53684"
quote: "quote:85c2abb45fb6df85"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_damaged"
ordinal: 0
kind: "how"
text: "Looks at each mark of _repairs, only at the object or list it names: an empty slot in a list that has items, a list/object where the schema wants a plain value or the reverse (_misshapen; any other type mismatch says nothing, Qwen writes \"30\" for a number), a required argument missing in the damaged object, a key twice when a bracket was put back too, or a misshapen last value in an object that did not close. Price: a required argument that Qwen left out itself refuses the batch when a stray comma stands in that same object. Tests: test_wrong_calls.py."
hash: "span2:3cf3795ea9916d1d"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_find"
ordinal: 0
kind: "how"
text: "Build names + schemas once; native and legacy calls block JSON starts, then _json_calls fills data and between using the same schemas. Native/legacy starts inside data are removed. Closed fences followed by >PROSE_LIMIT prose reject their calls. Walk non-native call ends from the last: the first with >PROSE_LIMIT prose after (markup and between excluded) rejects all ending there or earlier. Sort by start, add _frames and _surplus markup, then de-duplicate by (name, sorted arguments JSON). Both split_tool_calls and rollover._has_tool_call use _find: split passes pairs=allow_missing_args_open, rollover keeps the default True so a recoverable batch is never accepted as a summary."
evidence: "`json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas, pairs)`"
hash: "span2:4bb3504c8aebbeb2"
quote: "quote:2a336d6048164de1"
written: "2026-12-22"
commit: "5cf3cc9"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_find"
ordinal: 0
kind: "how"
text: "Build names + schemas once; native and legacy calls block JSON starts, then _json_calls fills data and between using the same schemas. Native/legacy starts inside data are removed. Closed fences followed by >PROSE_LIMIT prose reject their calls (a fence with less after it runs). Walk non-native call ends from the last: the first with >PROSE_LIMIT prose after (markup and between excluded) rejects all ending there or earlier. Sort by start, add _frames and _surplus markup, then de-duplicate by (name, sorted arguments JSON). Both split_tool_calls and rollover._has_tool_call use _find: split passes pairs=allow_missing_args_open (also the scanner's repair flag), rollover keeps the default True so a recoverable batch is never accepted as a summary. Time grows faster than the text with thousands of separate batches in one reply, intact or not (0.4 s at 400 KB, 1.2 s at 800 KB; _scratch/multi_open/many.py)."
evidence: "`json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas, pairs)`"
hash: "span2:8213aa48e882a5e6"
quote: "quote:2a336d6048164de1"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_find"
ordinal: 0
kind: "how"
text: "Build names + schemas once; native and legacy calls block JSON starts, then _json_calls fills data and between using the same schemas. Native/legacy starts inside data are removed. Closed fences followed by >PROSE_LIMIT prose reject their calls (a fence with less after it runs). Walk non-native call ends from the last: the first with >PROSE_LIMIT prose after (markup and between excluded) rejects all ending there or earlier; both filters compare spans, not membership in a list (thousands of calls were quadratic there). Sort by start, add _frames and _surplus markup, then de-duplicate by (name, sorted arguments JSON). Both split_tool_calls and rollover._has_tool_call use _find: split passes pairs=allow_missing_args_open (also the scanner's repair flag), rollover keeps the default True so a recoverable batch is never accepted as a summary. It never calls _only_reading: both callers do. `rejected` can hold _TORN: calls that were read but taken back because one beside them is damaged (_torn_apart)."
evidence: "`json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas, pairs)`"
hash: "span2:06135209e3fd4c65"
quote: "quote:2a336d6048164de1"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_find"
ordinal: 0
kind: "how"
text: "Build names + schemas once; native and legacy calls block JSON starts, then _json_calls fills data and between using the same schemas. Native/legacy calls that start inside data are removed (a bisect over the sorted spans, as a reply can have thousands of both). Closed fences followed by >PROSE_LIMIT prose reject their calls (a fence with less after it runs). Walk non-native call ends from the last: the first with >PROSE_LIMIT prose after (markup and between excluded) rejects all ending there or earlier. Sort by start, add _frames and _surplus markup, then de-duplicate by (name, sorted arguments JSON). Both split_tool_calls and rollover._has_tool_call use _find: split passes pairs=allow_missing_args_open (also the scanner's repair flag and _torn_apart's `finished`), rollover keeps the default True so a recoverable batch is never accepted as a summary. It never calls _only_reading: both callers do. `rejected` can hold _TORN (calls that were read but taken back because one beside them is damaged) and _MISREAD (a repaired batch that can hold other calls than were written)."
evidence: "`json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas, pairs)`"
hash: "span2:21e06d78a9e26d8e"
quote: "quote:2a336d6048164de1"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_flat_arguments"
ordinal: 0
kind: "how"
text: "Bare (keyless) value -> parameter: candidates are ALL properties of its type (required or optional); exactly one, and it must be required. Only the first member right after `\"name\": \"X\":` (fused=True from _flat_call) excludes keyed params from the candidates; any other bare value (after a comma) competes with keyed params too, so write_file `\"content\": \"x\", \"y\"` leaks. \"Unfilled\" means not keyed: earlier bare values do not shrink the set (else `pair: 5, \"x\"` would fire). Tests: test_tool_leak_tag.py FLAT_OK/FLAT_BAD; mutants _scratch/tool_leak4/mutants.py."
evidence: "`fits = [p for p in props if (n or not fused or p not in keyed) and _fits(value, props[p])]`"
hash: "span2:a9602a8b66d65f47"
quote: "quote:9ec7279e78719ff3"
written: "2026-12-19"
commit: "e07a477"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_frames"
ordinal: 0
kind: "how"
text: "Called from _find after the example guards, on the spans of kept non-native calls: adds markup spans for a JSON list whose items are ALL kept calls (brackets + commas), a `<tool_calls>` tag (or a bare `tool_calls>` only at line start) right before, and `</tool_calls>` right after. Before it, `tool_calls>\\n[{call}x5]\\nprose` parsed 5 calls but left `tool_calls>\\n[, , , , ]`. A list with any non-call item keeps its brackets."
evidence: "`out.append((_tag_before(text, start), close.end() if close else end))`"
hash: "span2:6f9deb6da3e43a3d"
quote: "quote:02f82b72d1ad4ac6"
written: "2026-12-18"
commit: "2280c41"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_hidden_call"
ordinal: 0
kind: "how"
text: "For a batch whose end cannot be found by tokens because a string is damaged. It takes everything up to the last line that ends in a list's ] (or to the next envelope, or to a blank line after such a ]) and gives that span back when the bare word \"arguments\" stands outside the calls that were read: some call there was not. None, so the read calls run, when no list closes or none was read. Tests: test_wrong_calls.py."
hash: "span2:aabab451616f19f6"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings (decode(\"latin1\")). _json_calls calls it when nothing else read the envelope. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _Scanner.steps (_QUOTE_STEPS per reply) and _READINGS. Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. It is then refused if a string with stray quotes holds a key and its value (_KEY_INSIDE), a known key after a string end, or, in a list or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE): a second fault breaks the intended reading, and a string that swallowed the structure is then the only one left. Price: code with a dict literal ({\"a\": 1}) stays text. Spare commas inside arguments end a reading. Returns calls, [] (whole envelope is text, reason _QUOTED), or None (not such a batch: the older readers go on). _items_whole turns [] into None when every item reads on its own, so batches lacking only a comma or the outer } run as before. Runs only with pairs, unfenced, at the first call-shaped object. Tests: tests/test_inner_quotes.py (every single fault outside the values); _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`if (_KEY_INSIDE.search(inside) or swallowed.search(inside)`"
hash: "span2:b71259a3b957462e"
quote: "quote:81f424a4c8300fdd"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings. _json_calls calls it when nothing else read the envelope. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _Scanner.steps (_QUOTE_STEPS per reply) and _READINGS. Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. It is then refused if a string with stray quotes holds a key and its value or starts with a blank and a quote (_KEY_INSIDE), ends before a blank (_BLANK_END), holds a known key after a string end, or, in a list or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE): a second fault breaks the intended reading, and a string that swallowed the structure is then the only one left. Price: code with a dict literal ({\"a\": 1}) stays text. Spare commas inside arguments end a reading. Returns calls, [] (whole envelope is text, _QUOTED), or None (not such a batch: the older readers go on). _items_whole turns [] into None when every item reads on its own, so batches lacking only a comma or the outer } run as before. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`if (_BLANK_END.match(text, b) or _KEY_INSIDE.search(inside) or swallowed.search(inside)`"
hash: "span2:92dd16c4e103d66e"
quote: "quote:e07904fad02c9881"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings. _json_calls calls it when nothing else read the envelope. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _Scanner.steps (_QUOTE_STEPS per reply) and _READINGS. Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. It is then refused if a string with stray quotes could begin or end elsewhere (:\"\" without a blank, a blank and a quote first, _BLANK_END), holds a key and its value (_KEY_INSIDE) or a known key after a string end, or, in a list or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE): a second fault breaks the intended reading, and a string that swallowed the structure is then the only one left. Price: code with a dict literal ({\"a\": 1}) stays text. Spare commas inside arguments end a reading. Returns calls, [] (whole envelope is text, _QUOTED), or None (not such a batch: the older readers go on). _items_whole turns [] into None when every item reads on its own, so batches lacking only a comma or the outer } run as before. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`_BLANK_END.match(text, b) or _KEY_INSIDE.search(inside) or swallowed.search(inside)`"
hash: "span2:aab944096ce24cba"
quote: "quote:d83d42293c28c6ae"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings. _json_calls calls it when nothing else read the envelope. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _Scanner.steps (_QUOTE_STEPS per reply) and _READINGS. Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. It is then refused if a string with stray quotes could begin or end elsewhere (blanks before it unlike the batch's own, _SPACING; blanks after it, _BLANK_END: an outer quote was lost and an inner one took its place), holds a key and its value (_KEY_INSIDE) or a known key after a string end, or, in a list or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE): a second fault breaks the intended reading, and a string that swallowed the structure is then the only one left. Price: code with a dict literal ({\"a\": 1}) stays text. Spare commas inside arguments end a reading. Returns calls, [] (whole envelope is text, _QUOTED), or None (not such a batch: the older readers go on). _items_whole turns [] into None when every item reads on its own, so batches lacking only a comma or the outer } run as before. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`if (text[i:a - 1] != blanks.get(text[i - 1], text[i:a - 1]) or _BLANK_END`"
hash: "span2:bde3fcaf77adfa8b"
quote: "quote:5e69882b358e1501"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings; _json_calls calls it when nothing else read it. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _QUOTE_STEPS per reply and _READINGS. A reading without any stray quote: None (other damage). Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. Refused then: any argument string, damaged or not, with blanks before it unlike the batch's own (_SPACING) or after it (_BLANK_END), as an outer quote was lost and an inner one took its place; a damaged string holding a key and its value (_KEY_INSIDE) or a known key after a string end; in a list, or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE); in a list, two quotes with at most one character between (_ITEM_SEAM). Reason: a second fault breaks the intended reading, and a string that swallowed structure is the only one left. Price: {\"a\": 1} in code stays text. Spare commas inside arguments end a reading. Returns calls, [] (envelope is text, _QUOTED) or None (older readers go on). _items_whole turns [] into None when every item reads on its own. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N (FAULTS_ONLY=1: groups 3 and 5)."
evidence: "`or (listed or not known) and _ITEM_INSIDE.search(inside) or listed and _ITEM_SEAM.search(text, a, b)):`"
hash: "span2:4e0d67f8d307af52"
quote: "quote:3d8ceb863643806e"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings; _json_calls calls it when nothing else read it. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _QUOTE_STEPS per reply and _READINGS. A reading without any stray quote: None (other damage). Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. Refused then: any argument string with blanks before it unlike the batch's own (_SPACING) or after it (_BLANK_END), or that looks never escaped (_never_escaped); a damaged string holding only a comma between two quotes (the next key can be lost; `split(\",\")` passes when the batch puts a blank after commas), a key and its value (_KEY_INSIDE) or a known key after a string end; in a list, or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE, _ITEM_SEAM). Reason: a second fault breaks the intended reading, and a string that swallowed structure is the only one left. Price: {\"a\": 1} in code stays text. Returns calls, [] (envelope is text, _QUOTED; _with_separator may still read it) or None. _items_whole turns [] into None when every item reads on its own. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`or (listed or not known) and _ITEM_INSIDE.search(inside) or listed and _ITEM_SEAM.search(text, a, b)):`"
hash: "span2:eaa26cbb901df110"
quote: "quote:3d8ceb863643806e"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings; _json_calls calls it when nothing else read it. _quote_readings lists every reading (a string may close at any quote before , } ]), bounded by _QUOTE_STEPS per reply and _READINGS. A reading without any stray quote: None (other damage). Readings lacking a required argument or with a string outside its enum (_lacks) are dropped; exactly one may remain. Refused then: any argument string with blanks before it unlike the batch's own (_SPACING) or after it (_BLANK_END), or that looks never escaped (_never_escaped); a damaged string holding only a comma between two quotes (the next key can be lost; `split(\",\")` passes when the batch puts a blank after commas), a key and its value (_KEY_INSIDE), a known key after a string end, or one right between two quotes (`\"\"cwd\"\"`: lost comma and colon); in a list, or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE, _ITEM_SEAM). Reason: a second fault breaks the intended reading, and a string that swallowed structure is the only one left. Price: {\"a\": 1} in code stays text. Returns calls, [] (text, _QUOTED; _with_separator may still read it) or None. _items_whole turns [] into None when every item reads on its own. Tests: tests/test_inner_quotes.py; _scratch/inner_quotes/diff_head.py SEED N."
evidence: "`or (listed or not known) and _ITEM_INSIDE.search(inside) or listed and _ITEM_SEAM.search(text, a, b)):`"
hash: "span2:1967908e1eed3161"
quote: "quote:3d8ceb863643806e"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_inner_quotes"
ordinal: 0
kind: "how"
text: "Envelope that ends the reply and whose only damage is unescaped \" in argument strings; _json_calls calls it when nothing else read it. _quote_readings lists every reading, bounded by _QUOTE_STEPS per reply and _READINGS; one without a stray quote: None (other damage). Readings that _lacks refuses are dropped; exactly one may remain. Refused then: a string with blanks before it unlike the batch's own (_SPACING) or after it (_BLANK_END), or that looks never escaped (_never_escaped); a damaged string that holds only a comma between two quotes, a single stray quote at its start or end (it can be the string's own, twice), a colon whose key was lost (_KEY_LOST), a key and its value (_KEY_INSIDE), a known key after a string end (without its first quote only before a \" or :) or right between two quotes; in a list, or where some object has no declared properties (_declared), any quote where a string could start or end (_ITEM_INSIDE, _ITEM_SEAM). Reason: a second fault breaks the intended reading, and a string that swallowed structure is the only one left. Price: {\"a\": 1} in code stays text. Returns calls, [] (text, _QUOTED; _with_separator may still read it) or None. _items_whole turns [] into None when every item reads on its own. Tests: test_inner_quotes.py, test_wrong_calls.py."
evidence: "`or (listed or not known) and _ITEM_INSIDE.search(inside) or listed and _ITEM_SEAM.search(text, a, b)):`"
hash: "span2:502e6ff224d73b02"
quote: "quote:3d8ceb863643806e"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_invented_turn"
ordinal: 0
kind: "how"
text: "Called first in split_tool_calls. Finds the FIRST line-start result heading (`[User]\\n[Tool response: NAME (id=..)]` taking its whole line, or user style `Result of NAME (id=..):`) outside fences whose NAME resolves to an offered tool. If a call parsed from text[:heading] ends right before it (only whitespace/}/] between) and NAME is among those calls -> split_tool_calls cuts the text there (WARNING \"dropped the last N chars of the reply ...\"). Otherwise its position becomes _find(until=...): every call starting after it is rejected (\"it follows a tool result the model wrote itself\"). Only the first heading counts. Live cause of the 2026-12-18 qwen3.8-max leaks (model invented the result and kept writing; >1000 chars prose rule dropped the call). Tests: tests/test_tool_leak_tag.py LIVE_INVENTED/NOT_INVENTED; mutants _scratch/tool_leak3/mutants.py."
evidence: "`return cut, named, bool(last and named in {c.name for c in calls} and _CLOSERS.fullmatch(text, last.end, cut))`"
hash: "span2:a407c6f5586c2903"
quote: "quote:3531fc67d370332e"
written: "2026-12-18"
commit: "adeca54"
by: "coder"
retired: true
reason: "Removed 2026-12-18 fix round: a call + result heading + prose is textually identical to a quoted transcript (review case D ran a quoted rm -rf), and `until` dropped real calls after a quoted heading (C/C2). Such calls stay text as at HEAD."
retired_by: "coder"
retired_at: "2026-12-18"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped before _read_object. A _DIRECT marker inside scanner.object_end selects direct salvage. A parsed wrapper with a guarded start, a misplaced key or an item with calls run together (twice: _run_together on each object directly in its list) tries keyed salvage, then (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left) \"pairs\" salvage; if twice and still unread it is rejected as _REPEATED (so rollover refuses it as a summary). scanner.repeats also guards an unreadable envelope and a wrapper with another key before \"tool_calls\". Only failed ordinary salvage with a guarded start, no earlier calls/markup and remaining budget retries mixed mode. A comma after a rejected keyed or guarded span extends the rejection to EOF. An object WITHOUT the wrapper for which _run_together is true (parsed or not) goes to runs and is never run on its own; after the loop _bare_batches widens runs to their outermost list, calls already found in it are dropped, and _bare_run recovers the FIRST batch (pairs=True, no other call, guarded envelope or earlier markup), else all are rejected as _REPEATED. Tests: test_tool_close_tag.py, test_missing_args_open.py, test_agent_envelopes.py, test_tool_leak_tag.py, test_repeated_pairs.py."
evidence: "`twice = any(not key and _run_together(text, i, scanner) for key, i in items)`"
hash: "span2:270500aae4bbe847"
quote: "quote:0ad250ed5e5bd65b"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped before _read_object. A _DIRECT marker inside scanner.object_end selects direct salvage. A parsed wrapper with a guarded start, a misplaced key or an item with calls run together (twice: _run_together on each object directly in its list) tries keyed salvage, then (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left) \"pairs\" salvage; if twice and still unread it is rejected as _REPEATED, and a start in scanner.short (too many calls without their own }) as _SHORT: rollover refuses both as a summary. scanner.repeats also guards an unreadable envelope and a wrapper with another key before \"tool_calls\". Only failed ordinary salvage with a guarded start, no earlier calls/markup and remaining budget retries mixed mode. A guarded rejection runs to the object's end, or to EOF when it never closes. A comma after a rejected keyed or guarded span extends the rejection to EOF. An object WITHOUT the wrapper for which _run_together is true (parsed or not) goes to runs and is never run on its own; after the loop _bare_batches widens runs to their outermost list, calls already found in it are dropped, and _bare_run recovers the FIRST batch (pairs=True, no other call, guarded envelope or earlier markup), else all are rejected as _REPEATED. Tests: test_tool_close_tag.py, test_missing_args_open.py, test_agent_envelopes.py, test_tool_leak_tag.py, test_repeated_pairs.py."
evidence: "`rejected.append((pos, direct_end, _REPEATED if twice else _SHORT))`"
hash: "span2:8a74d5bcc29f289f"
quote: "quote:25e9bea38fab24d4"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts as read only when decoded strictly and _all_offered passes; it then follows the placement rules of any envelope (no lead-in guard), else it is guarded. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item (twice: _run_together) tries keyed salvage, then \"pairs\" salvage (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left). Still unread: rejected as _REPEATED (twice) or _SHORT; rollover refuses both as a summary. scanner.repeats also guards an unreadable envelope and a wrapper with another key before \"tool_calls\". Only failed ordinary salvage with a guarded start, no earlier calls/markup and budget left retries mixed mode. A guarded rejection runs to the object's end (EOF when it never closes, or when a comma follows). An object WITHOUT the wrapper for which _run_together is true goes to runs, never runs alone; after the loop _bare_batches widens runs to their outermost list, calls found in it are dropped, _bare_run recovers the FIRST batch (pairs=True, no other call, guarded envelope or earlier markup), else all are _REPEATED. Tests: test_tool_close_tag, test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs."
evidence: "`if pos in scanner.short and not (read and _all_offered(read[1], schemas)):`"
hash: "span2:6b2f812ccb022b5c"
quote: "quote:1a42c4e74dc58c34"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts as read only when decoded strictly and _all_offered passes; it then follows the placement rules of any envelope (no lead-in guard). Else, unless ordinary salvage reads it, it is data up to _batch_end and rejected as _SHORT, or _MID_SENTENCE where an envelope would not run; what follows is read normally. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item (twice: _run_together) tries keyed, then \"pairs\" salvage (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left); still unread and twice: _REPEATED. scanner.repeats also guards an unreadable envelope and a wrapper with another key before \"tool_calls\". Failed ordinary salvage with a guarded start, no earlier calls/markup and budget left retries mixed mode. A guarded rejection runs to the object's end (EOF when it never closes, or when a comma follows). An object WITHOUT the wrapper for which _run_together is true goes to runs, never runs alone; afterwards _bare_batches widens runs to their outermost list, calls found in it are dropped, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_tool_close_tag, test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:ddf7ef66284de484"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts only when decoded strictly and _all_offered passes; it then follows an envelope's placement rules (no lead-in guard). Else, unless ordinary salvage reads it, it is data up to _batch_end, rejected as _SHORT, or _MID_SENTENCE where an envelope would not run. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item (_run_together) tries keyed, then \"pairs\" salvage (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left); still unread and run together: _REPEATED. Failed ordinary salvage with a guarded start, no earlier calls/markup and budget left retries mixed mode. An envelope still unread goes to _inner_quotes, unless _later_batch finds a whole batch after it that ends the reply: its calls run only with pairs, unfenced and at the first call-shaped object, else the rest of the reply is data, rejected as _QUOTED. A guarded rejection runs to the object's end (EOF when it never closes, or a comma follows). An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens runs to their outermost list, calls in it are dropped, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs, test_inner_quotes."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:216c5825b32a4cc6"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts only when decoded strictly and _all_offered passes. Else, unless ordinary salvage reads it, it is data up to _batch_end, rejected as _SHORT, or _MID_SENTENCE where an envelope would not run. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item tries keyed, then \"pairs\" salvage (pairs=True, scanner.repeats, no earlier guarded batch, nothing found or blocked before it, budget left); still unread and run together: _REPEATED. Failed ordinary salvage with a guarded start and nothing earlier retries mixed mode. An envelope still unread goes to _inner_quotes (unless _later_batch finds a whole batch that ends the reply), then _with_separator. A read envelope that lost a } inside its list is rejected as _SHORT when _two_places finds a second place for it. torn is set by any call-shaped object left unread: no separator is put back after it. A guarded rejection runs to the object's end (EOF when it never closes, or a comma follows). An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens runs to their outermost list, calls in it are dropped, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs, test_inner_quotes, test_missing_comma."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:79079d3db740c331"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts only when decoded strictly and _all_offered passes. Else, unless ordinary salvage reads it, it is data up to _batch_end, rejected as _SHORT, or _MID_SENTENCE where an envelope would not run. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item tries keyed, then \"pairs\" salvage; still unread and run together: _REPEATED. Failed ordinary salvage with a guarded start and nothing earlier retries mixed mode. An envelope still unread goes to _inner_quotes (unless _later_batch finds a whole batch that ends the reply), then _with_separator, also when it has no clear end. One missing a separator is rejected up to a later whole batch or EOF; a guarded one falls through to the guarded rejection (object's end, EOF when it never closes or a comma follows). A read envelope that lost a } inside its list is rejected as _SHORT when _two_places finds a second place for it. torn is set by any call-shaped object left unread: no separator is put back after it. An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens runs to their outermost list, calls in it are dropped, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs, test_inner_quotes, test_missing_comma."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:eadcf4683aef8e86"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "_ENCODED_BATCH at a brace is skipped. A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts only when decoded strictly and _all_offered passes. Else, unless ordinary salvage reads it, it is data up to _batch_end, rejected as _SHORT, or _MID_SENTENCE where an envelope would not run. A parsed wrapper with a guarded start, a misplaced key or calls run together in an item tries keyed, then \"pairs\" salvage; still unread and run together: _REPEATED. Failed ordinary salvage with a guarded start and nothing earlier retries mixed mode. An envelope still unread goes to _inner_quotes (unless _later_batch finds a whole batch that ends the reply), then _with_separator, which needs an announcing lead-in (_shown) where _inner_quotes needs none. One missing a separator is rejected up to a later whole batch or EOF; a guarded one falls through to the guarded rejection. A read envelope that lost a } inside its list is rejected as _SHORT when _two_places finds a second place for it. torn is set by any call-shaped object left unread: no separator is put back after it. An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens runs to their outermost list, calls in it are dropped, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs, test_inner_quotes, test_missing_comma."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:c2a2f9a7c1d9acc7"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "A _DIRECT marker inside scanner.object_end selects direct salvage. A start in scanner.short counts only when decoded strictly and _all_offered passes; else, unless ordinary salvage reads it, it is data up to _batch_end (_SHORT or _MID_SENTENCE). A parsed wrapper with a guarded start, a misplaced key or calls run together in an item tries keyed, then \"pairs\" salvage; else _REPEATED. Failed ordinary salvage with a guarded start and nothing earlier retries mixed mode. An envelope still unread goes to _inner_quotes (unless _later_batch finds a whole batch that ends the reply), then _with_separator, which needs an announcing lead-in (_shown) where _inner_quotes needs none. A guarded one falls through to the guarded rejection. A read envelope that lost a } inside its list is _SHORT when _two_places finds a second place. torn is set by any call-shaped object left unread: no separator is put back after it. An envelope nobody read (with pairs) goes to unwhole; its items may still be read one by one, and at the end _torn_apart takes them back (_TORN) when another call of the batch stayed unread. An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens runs to their outermost list, _bare_run recovers the FIRST batch, else all are _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_tool_leak_tag, test_repeated_pairs, test_inner_quotes, test_missing_comma, test_only_reading."
evidence: "`rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))`"
hash: "span2:f29e1f1e21843c5c"
quote: "quote:4400fc28f6d554e9"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_json_calls"
ordinal: 0
kind: "how"
text: "Order for an envelope. A _DIRECT marker inside object_end selects direct salvage. A start in scanner.short counts only when _all_offered passes; else, unless salvage reads it, it is data up to _batch_end. A parsed wrapper with a guarded start, a misplaced key or calls run together tries keyed, then \"pairs\" salvage; else _REPEATED. Unread: _inner_quotes (unless _later_batch finds a whole one at the end), then _with_separator, which needs an announcing lead-in (_shown). Read: _SHORT when _two_places finds a second place for a lost }; then, when brackets or commas were repaired (mended), _misread, and `early`: more of the batch after its end (_GOES_ON) means a bracket too many closed it, and only _whole_calls after it may run beside it. Either rejects the batch as _MISREAD, up to the next envelope when early. torn: after any unread call-shaped object no separator is put back. An envelope nobody read goes to unwhole: its items may still be read one by one, native markup on its line becomes data, and at the end _torn_apart takes the calls back (_TORN). An object WITHOUT the wrapper with _run_together goes to runs; _bare_batches widens them, _bare_run recovers the FIRST batch, else _REPEATED. Tests: test_missing_args_open, test_agent_envelopes, test_repeated_pairs, test_inner_quotes, test_missing_comma, test_only_reading, test_wrong_calls."
evidence: "`rejected.append((pos, end, _MISREAD))`"
hash: "span2:69bcaec182141a5b"
quote: "quote:6bac6a840abc3c4a"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_misread"
ordinal: 0
kind: "how"
text: "Whether a repaired batch can hold other calls than were written. It judges what the repair changed, not the values: only an item whose own text _repairs reports as changed is looked at (_damaged, and _moved when a bracket was put back), against the schema from _call_schema (also through a wrapped call). Sloppy values, unknown arguments and arguments left out elsewhere count as in an intact batch. An item that is no call at all (a rest, or a call in a list of its own), or keys beside tool_calls after a repair, refuse the batch. Rejected as _MISREAD it gives no call, so _only_reading is asked next and can still find the one right reading. Tests: test_wrong_calls.py."
evidence: "`return touched and value.keys() != {\"tool_calls\"}  # what it closed too early left the rest beside it`"
hash: "span2:24d1997fee0a215d"
quote: "quote:f0e744349abee128"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_missing_args_batch"
ordinal: 0
kind: "how"
text: "Reads the final {\"tool_calls\": [...]} strictly when at least one item lacks the { of its arguments (then they must be flat: _FLAT_ARGS stops at the first } outside a string, no call keys) and/or its own } after complete arguments. Returns ([], \"\") when nothing was missing, so intact batches go the ordinary way. The envelope must be the first _CALL_START of the reply and start its line; only `]`, an optional } and whitespace may follow; empty slots only for a single item short of just the {. Checks run after the whole list was read: _offered_call = _checked_call, except UseTool around a call, which stays UseTool when offered and is taken out (one level, exact names) when not. Exact duplicates collapse. The caller applies _shown to the returned prose; rollover._has_tool_call ignores it. Tests: test_missing_args_open.py; _scratch/multi_open/diff_head.py SEED N, timings.py, red.py."
evidence: "`repaired = repaired or not (opened and closed)`"
hash: "span2:e9b3f355f4aa9721"
quote: "quote:0dc6bdb3a2dea080"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_missing_args_batch"
ordinal: 0
kind: "how"
text: "Reads the final {\"tool_calls\": [...]} strictly when at least one item lacks the { of its arguments (then they must be flat: _FLAT_ARGS stops at the first } outside a string, no call keys); any item may also lack its own } after complete arguments. Returns ([], \"\") when no { was missing: batches lacking only calls' own } are repaired by _balanced in _find, without the lead-in guard. The envelope must be the first _CALL_START of the reply and start its line; only `]`, an optional } and whitespace may follow; empty slots only for a single item short of just the {. Checks run after the whole list was read: _offered_call = _checked_call, except UseTool around a call, which stays UseTool when offered and is taken out (one level, exact names) when not. Exact duplicates collapse. The caller applies _shown to the returned prose; rollover._has_tool_call ignores it. Tests: test_missing_args_open.py; _scratch/multi_open/diff_head.py SEED N, timings.py, red.py."
evidence: "`repaired = repaired or not opened`"
hash: "span2:338216c7a30a7d06"
quote: "quote:be7dc13db8d0865f"
written: "2026-12-23"
commit: "e792729"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_moved"
ordinal: 0
kind: "how"
text: "Asked only when a bracket was put back: does a nested object hold the next call (name and arguments together), or an argument of an object around it? missing = what the outer objects declare and lack, needed = what they require and lack. An object with declared properties is refused for a key it does not know that is in missing; a free-form one only for a key in needed, as it may hold anything. Tests: test_wrong_calls.py."
hash: "span2:2085edcd2ad4f642"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_never_escaped"
ordinal: 0
kind: "how"
text: "Asked by _inner_quotes for EVERY argument string of a batch whose quotes are being repaired (valid JSON never gets here, so \"C:\\temp\" in it is still a tab). True keeps the batch text: a drive path or \\\\server\\ with single backslashes, a tab or carriage return between two word characters (src\\tests), \\b, \\f or \\/ anywhere, or a \\n, \\t, \\r, \\\" or control \\u escape inside what two bare quotes enclose within _SHORT_LITERAL characters (\"\"\"...\"\"\" is taken out first). `x:\\n    y` stays a line break. Not seen: src\\new outside quotes, the same bytes as a line break. Tests: tests/test_inner_quotes.py RAW and ONE_READING; diff_head.py group 7."
evidence: "`m[1] and len(m[1]) <= _SHORT_LITERAL and _CONTROL.search(m[1])`"
hash: "span2:3db6bdd6cdf4b157"
quote: "quote:fe53886c4026d2c0"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_only_reading"
ordinal: 0
kind: "how"
text: "Guards around _Readings: the batch is the reply's first call and ends it (a </tool> may follow), its line is not indented, no prose or an announced action before it (_shown, on the same line too, then without </tool>), no bracket left open in that prose, every string whole (_tokens must reach the end within _READING_TOKENS), none that looks never escaped, no call twice. Asked only when every older reader kept no call, so it never corrects a wrong call of an older rule. Logs one INFO line with the marks and tool names, unless quiet."
evidence: "`if stop != end or any(raw[0] == '\"' and \"\\\\\" in raw and _NOT_ESCAPED.search(raw[1:-1]) for raw, *_ in tokens):`"
hash: "span2:f4b7737133f0e5f9"
quote: "quote:8103cd74204fabc3"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_only_reading"
ordinal: 0
kind: "trap"
text: "The local model's repair (mlx_repair.repair, called by client.py) is asked only when split_tool_calls returned no call, so nearly every batch it was written for (one or two missing separators) is now read here first and never reaches it. Left for it: a colon missing before a value that is itself an argument name (\"query\" \"limit\"), and two missing separators plus a string that looks never escaped. A test that sends test_mlx_repair.BAD and expects a model request sees 0 attempts: use test_mlx_repair.UNSURE, as test_tool_counts.py does; the `local` fixture of test_mlx_repair.py switches _only_reading off instead."
evidence: "`only = _Readings(tokens, _schemas(tools, unique=True)).only()`"
hash: "span2:f4b7737133f0e5f9"
quote: "quote:13e4dc9711a8ec6d"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_repairs"
ordinal: 0
kind: "how"
text: "Walks the written envelope and _balanced's repaired one side by side (shift = brackets put back so far) and yields per list item the marks of what differs: (path of the object or list, \"}\" not closed | \",\" empty slot | \"twice\" same key again). An item that decodes and stands in both as it is yields []. A comma before a closer is a slot in an object only: [1, ] is harmless. _damaged and _moved read the marks."
hash: "span2:f4aeee80b8c88041"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_repairs"
ordinal: 0
kind: "trap"
text: "Quadratic on a long line: this strict decode fails for every item that needs a repair, and each JSONDecodeError counts lines and columns from the start of the text. Four rare shapes grow like that since 740e377, here, in _whole_calls and in _hidden_call: every call short of its } with an empty slot (0.1 s at 100 KB, 4.5 s at 1 MB, 14.6 s at 2 MB; before: 1.2 s), many unclosed envelopes with calls between (12.7 s at 2 MB), many repaired batches each followed by \", {\" (8.7 s), many cut batches on lines (5.6 s). Older and slower: many repaired batches on lines (38 s before and after). Measured with _scratch/repair_review/time3.py on this very tools.py; ordinary batches stay linear. No test covers it."
evidence: "`end = _DECODER.raw_decode(repaired, i)[1]`"
hash: "span2:f4aeee80b8c88041"
quote: "quote:0a52cef5925b8eb3"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_run_together"
ordinal: 0
kind: "how"
text: "Reads one object's own keys through _members (nested objects are jumped with scanner.object_end, keys inside a list are ignored), so it also works on cut or unparsable text. On the call object itself, and in its \"function\" object, True when name, tool, arguments, parameters or function comes twice and there is a name key and an arguments key (function counts as either). It then follows function, else arguments, else parameters, up to 2*_UNWRAP+2 levels; once inside arguments a repeat counts only when they hold two whole calls (\"nana\": name, object arguments, name, object arguments). Any other repeat there is data, so the call runs. A tool_calls wrapper is not handled here: _json_calls calls this for each object directly in its list. Only name/arguments runs are ever recovered (_call_run); the other keys stay text. Tests: test_repeated_pairs.py; _scratch/bare_pairs/diff_head.py SEED N."
evidence: "`own, start = own and key == \"function\", at[key]`"
hash: "span2:60c778c93ff63f68"
quote: "quote:1e92a5e16fdc3a64"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_salvage"
ordinal: 0
kind: "how"
text: "Keyed mode re-decodes the complete original wrapper. \"pairs\" mode re-decodes only the list, with _call_run turning an object of repeated name/arguments pairs into a tuple of calls; it needs at least one such run, every run an item of the list itself, only an optional } after the list, no fence, and _shown false: no prose, or a last paragraph passing _tagged_action (which covers _ACTION) with no earlier paragraph introducing quoted material. \"bare\" mode (from _bare_run) is the same for a list or a single object without the wrapper, with nothing at all after it; _bare_run blanks one <tool_call> pair around it first. Direct and mixed modes check intact siblings with _checked_call and malformed ones with _flat_call. Mixed requires saw_keyed. Both require the outer brace if saw_keyed. Ordinary salvage uses _salvage_call or _flat_call. Missing arguments opener batches are handled before _find by split_tool_calls, not in salvage. Tests: test_agent_envelopes.py, test_tool_leak_tag.py, test_repeated_pairs.py."
hash: "span2:242bfcd0cc71189b"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_tagged_action"
ordinal: 0
kind: "how"
text: "The lead-in gate, shared by _shown (merged calls: last paragraph only) and _tagged_batch/_tag_in_prose (`] </tool>`). Max PROSE_LIMIT chars, so its cost per call is bounded. Any tool_call/function_call mention refuses. _TAG_NAME turns code without {}<>\" (brackets only as an index after a name: rows[-1]) and words with a short extension into \"x\"; then a — or – becomes a comma. The rest must be one line of plain characters ending in . or : and must not hit _TAG_EXAMPLE, which _shown also applies to earlier paragraphs. _TAG_EXAMPLE includes _TAG_CAPTURED: a _DAMAGED word up to two words before an _OUTPUT noun, or after it (\"reply that leaked\"), unless a code noun follows (handler, file, code). Intent = let me / I'll / I will after a sentence start, comma or connectives, plus up to two _TAG_ADVERB; \"I need to\" only when a verb follows. Any intent matching _TAG_MADE (write/list/get/document... with reply, call, below; output, message only with a final \":\") refuses. Then the last sentence may be a _TAG_STATUS (Reading..., Running...), or every intent in the sentence of the LAST intent needs a _TAG_VERB and no n't after it; earlier sentences may be thoughts. A sentence after the last action is only checked by _TAG_EXAMPLE, so \"Let me read the file. The output was:\" runs. Tests: test_repeated_pairs.py ANNOUNCED/INTRODUCED, test_tool_close_tag.py; _scratch/lead_in/last_probe.py (growth, undone guards)."
evidence: "`sentence = line.rfind(\". \", 0, intents[-1].end()) + 1`"
hash: "span2:569112b83de87e9e"
quote: "quote:32f186c5bd85a8dd"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_tagged_action"
ordinal: 0
kind: "how"
text: "Lead-in gate of _shown (merged calls and batches missing an arguments {; last paragraph) and _tagged_batch/_tag_in_prose (`] </tool>`). Batches lacking only calls' own } skip it. Max PROSE_LIMIT chars. Any tool_call/function_call mention refuses. _TAG_NAME turns code without {}<>\" (brackets only as an index: rows[-1]) and words with a short extension into \"x\"; — or – becomes a comma. The rest must be one line of plain characters ending in . or : and miss _TAG_EXAMPLE, which _shown also applies to earlier paragraphs. It includes _TAG_CAPTURED: a _DAMAGED word up to two words before an _OUTPUT noun, or after it, unless a code noun follows (handler, file). Intent = let me / I'll / I will after a sentence start, comma or connectives, plus up to two _TAG_ADVERB; \"I need to\" only before a verb. An intent matching _TAG_MADE (write/list/get/batch/query/decompile... with reply, call, below; output, message only with a final \":\") refuses. Then the last sentence may be a _TAG_STATUS (Reading..., Batching...; also checked with _TAG_MADE), or every intent in the sentence of the LAST intent needs a _TAG_VERB and no n't after it; earlier sentences may be thoughts. After the last action only _TAG_EXAMPLE checks: \"Let me read the file. The output was:\" runs. Tests: test_repeated_pairs.py ANNOUNCED/INTRODUCED, test_tool_close_tag.py; _scratch/lead_in/last_probe.py."
evidence: "`return \"n't\" not in last and not _TAG_MADE.match(last)`"
hash: "span2:df4edc09ac2c06d2"
quote: "quote:a69eda6933e208a7"
written: "2026-12-23"
commit: "e792729"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_torn_apart"
ordinal: 0
kind: "how"
text: "All calls of a batch or none, for a batch that did not parse as a whole but whose items were read one by one. Returns the batch's span (then _json_calls drops every call in it, reason _TORN) when, outside the calls that were read, a name of an offered tool or an \"arguments\" key without a name is left. None, so the read calls still run: no call was read, the list has no ] (cut, or a mention), a damaged string hides the rest, or only a call to a tool that is not offered is left (an intact batch drops that one too). A blank line after a bracket ends the batch. The name and keys of a UseTool whose inner call was read do not count, also when its \"name\" is gone. Only runs with pairs (finished replies). Tests: test_only_reading.py -k \"beside_an_unreadable or holds_no_call_back\", test_tool_leak_tag.py -k \"only_lost_its_brace\"."
evidence: "`return (start, end) if known or left.count('\"arguments\"') > len(called) else None`"
hash: "span2:66432ec315ef72ca"
quote: "quote:4adb22592b36a726"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_torn_apart"
ordinal: 0
kind: "how"
text: "All calls of a batch or none, for a batch that did not parse as a whole but whose items were read one by one; also for unfinished replies. Returns the batch's span (then _json_calls drops every call in it, reason _TORN) when, outside the calls that were read, a name of an offered tool, a \"name\" without a string after it, or an \"arguments\" key without a name (or a name without one) is left. When a damaged string hides the rest, _hidden_call decides. None, so the read calls still run: the reply was only cut (_cut_off), no call was read, the list has no ] (cut, or a mention), or only a call to a tool that is not offered is left (an intact batch drops that one too). A blank line after a bracket ends the batch. The name and keys of a UseTool whose inner call was read do not count, also when its \"name\" is gone. Tests: test_only_reading.py -k \"beside_an_unreadable or holds_no_call_back\", test_tool_leak_tag.py -k only_lost_its_brace, test_wrong_calls.py."
evidence: "`return (start, end) if known or left.count('\"arguments\"') != len(called) or \"\" in left else None`"
hash: "span2:fe4451058e06a973"
quote: "quote:9e0c9cd31d91d82d"
written: "2026-12-24"
commit: "d621e8e"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_warn_leftovers"
ordinal: 0
kind: "how"
text: "One WARNING per reply at most. _call_signs finds full offered names anywhere outside removed spans. Only when it finds none, _last_call looks for a call or batch left at the END of the reply, unfenced: a short name that _resolve maps to an offered tool gives the usual \"tool call left in the reply text\" with the redacted excerpt; a batch whose first name is not offered at all gives \"the model called a tool this request did not offer: NAME\" (name only, _IDENTIFIER, 64 characters). Tests: tests/test_inner_quotes.py -k \"logged\", tests/test_tool_leak_tag.py."
evidence: "`last = _last_call(text, removed, rejected)`"
hash: "span2:69d4ed355a8fd3d1"
quote: "quote:b5809fc5431d943d"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_warn_leftovers"
ordinal: 0
kind: "how"
text: "One WARNING per reply at most. _call_signs finds full offered names anywhere outside removed spans: count, reason and a redacted 160-character excerpt. Only when it finds none, _last_call looks for a call or batch left at the END of the reply, unfenced: a short name that _resolve maps to an offered tool gives \"tool call left in the reply text, not returned as tool_calls: REASON. Tool: NAME\" without an excerpt (it could hold a password from the arguments); a batch whose first name is not offered at all gives \"the model called a tool this request did not offer: NAME\" (_IDENTIFIER, 64 characters). Tests: tests/test_inner_quotes.py -k \"logged\", tests/test_tool_leak_tag.py."
evidence: "`last = _last_call(text, removed, rejected)`"
hash: "span2:fd732b33f8f62f67"
quote: "quote:b5809fc5431d943d"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_with_separator"
ordinal: 0
kind: "how"
text: "Puts back ONE missing separator of a {\"tool_calls\": [...]} envelope: each list item is decoded strictly; an \"Expecting ',' delimiter\" exactly at a quoted key, or any \"Expecting ':' delimiter\" (CPython's messages), gets that character once and the item must then decode whole. Missing commas between whole calls: any number. None = another damage came first (the older readers go on, and they can still release an intact sibling); no items = damaged further, the whole envelope is text (_SEPARATOR). _json_calls runs the result only when finished (pairs), the batch ends the reply, nothing before it was rejected or unread (torn), _shown(plain=True) is false for the prose since the last call, and _checked_calls passes for all; so not in a quote, diff, list, fence or after \"Example:\". A colon whose value is itself a known key is refused (_known_keys: a value was lost). Exception: whole calls that each start their line run wherever an intact batch does, finished or not, as each ran before. A missing comma in a list ([1 2]) is not put back. Tests: tests/test_missing_comma.py; _scratch/inner_quotes/diff_head.py group 6; _scratch/missing_comma/corpus.py."
evidence: "`if inside or not colon and not (exc.msg.startswith(\"Expecting ','\") and _KEY.match(raw, exc.pos)):`"
hash: "span2:9608f42cbd66b379"
quote: "quote:6aac3bf4c57ebfb8"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_with_separator"
ordinal: 0
kind: "how"
text: "Puts back ONE missing separator of a {\"tool_calls\": [...]} envelope: items are decoded strictly; \"Expecting ',' delimiter\" at a quoted key, or any \"Expecting ':' delimiter\" (CPython's messages), gets that character once, then the item must decode whole. Commas between whole calls: any number. None = another damage came first (older readers go on and can still release an intact sibling); no items = the whole envelope is text (_SEPARATOR): a second damage, a comma missing in a list, or comma and colon of one key both missing. _json_calls runs the result only when finished (pairs), the batch ends the reply, nothing before it was rejected or unread (torn), _shown(plain=True) is false and _checked_calls passes for all; so not in a quote, diff, list, fence or after \"Example:\". A colon whose value is itself a known key is refused (_known_keys). Exception: whole calls that each start their line run wherever an intact batch does. A batch without a clear end (cut, or running into the next one) is judged by its items whose braces close and never runs; with none closed it is a mention. Tests: tests/test_missing_comma.py; _scratch/inner_quotes/diff_head.py group 6 (six.py SEED N alone); _scratch/missing_comma/corpus.py."
evidence: "`if inside or not colon and not (exc.msg.startswith(\"Expecting ','\") and _VALUE.match(raw, exc.pos)):`"
hash: "span2:942ac0dbde0ebbab"
quote: "quote:5db72f5f2ff30cac"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "_with_separator"
ordinal: 0
kind: "how"
text: "Puts back ONE missing separator of a {\"tool_calls\": [...]} envelope: items are decoded strictly; \"Expecting ',' delimiter\" at a quoted key, or any \"Expecting ':' delimiter\" (CPython's messages), gets that character once, then the item must decode whole. Commas between whole calls: any number. None = another damage came first (older readers go on and can still release an intact sibling); no items = the whole envelope is text (_SEPARATOR): a second damage, a comma missing in a list, or comma and colon of one key both missing. _json_calls runs the result only when finished (pairs), nothing follows the batch, nothing before it was rejected or unread (torn), _checked_calls passes for all, and _shown is false for ALL prose of the reply outside earlier calls: none, or a last paragraph that announces an action, the rule of _missing_args_batch. \"It was missing a comma.\" keeps it text. A colon whose value is itself a known key is refused (_known_keys). Exception: whole calls that each start their line run wherever an intact batch does. A batch without a clear end is judged by its items whose braces close and never runs; with none closed it is a mention. Tests: tests/test_missing_comma.py (REPORTS: the 21 report leads); _scratch/missing_comma/leads.py; _scratch/inner_quotes/diff_head.py group 6."
evidence: "`if inside or not colon and not (exc.msg.startswith(\"Expecting ','\") and _VALUE.match(raw, exc.pos)):`"
hash: "span2:942ac0dbde0ebbab"
quote: "quote:5db72f5f2ff30cac"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "split_tool_calls"
ordinal: 0
kind: "how"
text: "Before _find, _tagged_head detects candidate </tool> ends (including cut tags); only _tag_in_prose sends an intact, schema-checked, unique batch with intervening text and no further call syntax back to ordinary parsing. _tagged_batch and _missing_args_batch handle two all-or-none repairs only when allow_missing_args_open is true; the same flag is passed to _find as pairs (calls run together in one object, with or without the wrapper, recovered in _salvage). On rejection by the first two the entire reply stays text, even native markup. With no call kept, a lone <tool_call> line is stripped unless _find rejected something as _REPEATED: that reply stays byte for byte. Tests: test_tool_close_tag.py, test_tool_close_delivery.py, test_missing_args_open.py, test_brace_delivery.py, test_repeated_pairs.py."
hash: "span2:b3f1ac730cd33754"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "split_tool_calls"
ordinal: 0
kind: "how"
text: "Before _find, _tagged_head detects candidate </tool> ends (including cut tags); only _tag_in_prose sends an intact, schema-checked, unique batch with intervening text and no further call syntax back to ordinary parsing. _tagged_batch and _missing_args_batch handle two all-or-none repairs only when allow_missing_args_open is true; the same flag is passed to _find as pairs (calls run together in one object, with or without the wrapper, recovered in _salvage). _missing_args_batch is tried on every reply that gets this far; its result is used only when _shown is false for the prose before it. If it is not used, a reply matching _MISSING_ARGS_OPEN stays text whole, any other goes to _find. On rejection of a tagged or missing-opener batch the entire reply stays text, even native markup. With no call kept, a lone <tool_call> line is stripped unless _find rejected something as _REPEATED or _SHORT: that reply stays byte for byte. Tests: test_tool_close_tag.py, test_tool_close_delivery.py, test_missing_args_open.py, test_brace_delivery.py, test_repeated_pairs.py."
evidence: "`if batch and not _shown(prose):`"
hash: "span2:beddde31c7e96544"
quote: "quote:092d22c961046dcd"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "split_tool_calls"
ordinal: 0
kind: "how"
text: "Before _find, _tagged_head detects candidate </tool> ends (including cut tags); only _tag_in_prose sends an intact, schema-checked, unique batch with intervening text and no further call syntax back to ordinary parsing. _tagged_batch and _missing_args_batch handle two all-or-none repairs only when allow_missing_args_open is true; the same flag is passed to _find as pairs (calls run together in one object, recovered in _salvage; any number of calls without their own }, repaired in _balanced). _missing_args_batch returns something only when an arguments { is missing, and is used only when _shown is false for the prose before it. If it is not used, a reply matching _MISSING_ARGS_OPEN stays text whole, any other goes to _find. On rejection of a tagged or missing-opener batch the entire reply stays text, even native markup. With no call kept, a lone <tool_call> line is stripped unless _find rejected something as _REPEATED or _SHORT: that reply stays byte for byte. Tests: test_tool_close_tag.py, test_tool_close_delivery.py, test_missing_args_open.py, test_brace_delivery.py, test_repeated_pairs.py."
evidence: "`if batch and not _shown(prose):`"
hash: "span2:8c7cb4860ec18dea"
quote: "quote:092d22c961046dcd"
written: "2026-12-23"
commit: "e792729"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "split_tool_calls"
ordinal: 0
kind: "how"
text: "Before _find, _tagged_head detects candidate </tool> ends (including cut tags); only _tag_in_prose sends an intact, schema-checked, unique batch with intervening text and no further call syntax back to ordinary parsing. _tagged_batch and _missing_args_batch handle two all-or-none repairs only when allow_missing_args_open is true; the same flag is passed to _find as pairs (calls run together in one object, recovered in _salvage; any number of calls without their own }, repaired in _balanced; unescaped quotes in argument strings, recovered in _inner_quotes). _missing_args_batch returns something only when an arguments { is missing, and is used only when _shown is false for the prose before it. If it is not used, a reply matching _MISSING_ARGS_OPEN stays text whole, any other goes to _find. On rejection of a tagged or missing-opener batch the entire reply stays text, even native markup. With no call kept, a lone <tool_call> line is stripped unless _find rejected something for a reason in _WHOLE (_REPEATED, _SHORT, _QUOTED): that reply stays byte for byte. Tests: test_tool_close_tag.py, test_tool_close_delivery.py, test_missing_args_open.py, test_brace_delivery.py, test_repeated_pairs.py, test_inner_quotes.py."
evidence: "`if batch and not _shown(prose):`"
hash: "span2:022706433dac4d58"
quote: "quote:092d22c961046dcd"
written: "2026-12-23"
commit: "ce96ca2"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tools.py"
symbol: "split_tool_calls"
ordinal: 0
kind: "how"
text: "Before _find, _tagged_head detects candidate </tool> ends (including cut tags); only _tag_in_prose sends an intact, schema-checked, unique batch with intervening text and no further call syntax back to ordinary parsing. _tagged_batch and _missing_args_batch handle two all-or-none repairs only when allow_missing_args_open is true; the same flag is passed to _find as pairs (calls run together in one object, recovered in _salvage; any number of calls without their own }, repaired in _balanced; unescaped quotes in argument strings, recovered in _inner_quotes). _missing_args_batch counts only when _shown is false for the prose before it. _only_reading is asked last on each of the three paths: after _tagged_batch gave nothing, for a reply matching _MISSING_ARGS_OPEN that stays text otherwise (it never reaches _find), and after _find when it kept no call and there is no native markup. When it gives nothing either, a tagged or missing-opener reply stays text whole, even native markup. With no call kept, a lone <tool_call> line is stripped unless _find rejected something for a reason in _WHOLE: that reply stays byte for byte. Tests: test_tool_close_tag.py, test_tool_close_delivery.py, test_missing_args_open.py, test_brace_delivery.py, test_repeated_pairs.py, test_inner_quotes.py, test_only_reading.py."
evidence: "`if batch and not _shown(prose):`"
hash: "span2:4b045261a8260670"
quote: "quote:092d22c961046dcd"
written: "2026-12-24"
commit: "fab794a"
by: "coder"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_Tray"
ordinal: 0
kind: "how"
text: "pystray setup only signals ready. The GUI thread starts the worker, ignores stale polls and skips equal idle views. Pystray rebuilds the menu after callbacks, so submit refreshes that menu only for window actions. Windows tick clears ready before icon.stop() so Tk never pumps after pystray posts WM_STOP. Install requires the confirmed _View by identity; _install rechecks the complete ProxyStatus, including wireguard. Opening the app again (request file or macOS reopen event) is answered in tick by _reopen; during Quit it sets reopening, so main() relaunches after unlock. self.stopped remembers a user Stop even if the server later reports error. _cancel_start is the only call into the worker's ProxyProcess from the GUI thread: before queueing Start, after queueing Stop, and every tick while quitting."
see_also: "tests/test_windows_tray.py, tests/test_mac_window.py, tests/test_tray_menu.py, tests/test_tray_show.py"
hash: "span2:e88e63d5b51ed86e"
written: "2026-12-22"
commit: "b3e709b"
by: "frontend"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_Tray"
ordinal: 0
kind: "how"
text: "pystray setup only signals ready. The GUI thread starts the worker, ignores stale polls and skips equal idle views. Pystray rebuilds the menu after callbacks, so submit refreshes that menu only for window actions. Windows tick clears ready before icon.stop() so Tk never pumps after pystray posts WM_STOP. Install requires the confirmed _View by identity; _install rechecks the complete ProxyStatus, including wireguard. Opening the app again (request file or macOS reopen event) is answered in tick by _reopen; during Quit it sets reopening, so main() relaunches after unlock. self.stopped remembers a user Stop even if the server later reports error. _cancel_start is the only call into the worker's ProxyProcess from the GUI thread: before queueing Start and after queueing Stop (both while an automatic retry is on), every tick while quitting, and once before the join at the end. tick raises when the worker thread is gone, as Quit would wait for it for ever."
see_also: "tests/test_windows_tray.py, tests/test_mac_window.py, tests/test_tray_menu.py, tests/test_tray_show.py"
hash: "span2:072790d3b82a3626"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_Tray"
ordinal: 0
kind: "how"
text: "pystray setup signals ready. GUI tick starts the worker, ignores stale polls and skips equal idle views. Only cancel(), asked() and answer() cross into ProxyProcess from the GUI. _answer_dashboard refuses during install, stop, quit or after _ASK_SECONDS; when enabled it answers before submitting the normal restart, clearing debounce. _cancel_start runs before Start and after Stop during retries, each quitting tick and before join. tick raises on a dead worker. On Windows clear ready before icon.stop() to avoid pumping Tk after WM_STOP. Install requires the confirmed _View by identity and _install rechecks full ProxyStatus. _reopen handles a second launch; during Quit sets reopening for relaunch after unlock. self.stopped remembers user Stop even on later error."
see_also: "tests/test_windows_tray.py, tests/test_mac_window.py, tests/test_tray_menu.py, tests/test_tray_show.py, tests/test_restarting.py"
hash: "span2:ba31f7002c50ad4d"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_Tray"
ordinal: 0
kind: "how"
text: "GUI tick starts the worker and handles dashboard restart via _answer_dashboard before dispatching fresh desktop questions only when idle, running and not closing. Setting busy before enqueue also protects Quit during install. _cancel_start interrupts startup retries; tick detects worker death. See test_tray_menu.py, test_restarting.py, test_desktop_api.py."
hash: "span2:99ae58c243c61b59"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_timer"
ordinal: 0
kind: "how"
text: "Windows SetTimer runs the controller and Tk on the pystray thread. GetGUIThreadInfo skips menu tracking (pystray replaces the HMENU on updates); PeekMessageW leaves WM_QUIT for pystray; active blocks reentry from Tk update. tests/test_windows_tray.py uses a fake user32/pystray/Tk loop, not a desktop."
hash: "span2:1c0ffa2a8210dbf2"
written: "2026-12-20"
commit: "7071170"
by: "frontend"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_worker"
ordinal: 0
kind: "how"
text: "With either native window, full snapshot changes and server actions reset links. Worker probes running/external snapshots immediately and schedules another attempt after _LINK_RETRY only while MCP is absent. _has_mcp returns False on both timeout and unavailable endpoint. No main-thread probes. Without a window the worker uses _check instead of _offer and does not install. Start retry: only auto/start/restart open a _START_RETRY_FOR window, and only while the snapshot is error with retry=True; the queue wait shortens to retry_at and a timeout becomes action \"retry\". start/stop/restart/install/quit reset it, check/login do not. \"show\" only returns a fresh snapshot; the GUI thread decides whether to start."
see_also: "tests/test_tray_menu.py (clock fixture), tests/test_mac_window.py test_missing_mcp_retries_on_worker_until_confirmed; src/qwen_proxy/tray_links.py"
hash: "span2:4fc7a304a1182cc9"
written: "2026-12-22"
commit: "b3e709b"
by: "frontend"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_worker"
ordinal: 0
kind: "how"
text: "With a native window, snapshot changes and server actions reset links. Worker probes running/external immediately and repeats after _LINK_RETRY while MCP is absent (timeout also counts). Without a window uses _check instead of _offer and does not install. Only auto/start/restart open _START_RETRY_FOR while error with retry=True; queue timeout at retry_at becomes retry. start/stop/restart/install/quit reset it, check/login do not. Start and restart report process.notice for settings put back; retry keeps the previous notice if none. show returns a snapshot; GUI decides whether to start."
see_also: "tests/test_tray_menu.py (clock fixture), tests/test_mac_window.py test_missing_mcp_retries_on_worker_until_confirmed; src/qwen_proxy/tray_links.py"
hash: "span2:ccc7d69b6acbc11d"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray.py"
symbol: "_worker"
ordinal: 0
kind: "how"
text: "Serializes native actions and tray_desktop.Question. Native check/install revoke the page offer, page check/install clear the native target. Desktop.run true signals relaunch; errors can populate _View.crash from tray_diagnostics.latest. Windowed link probes retry while MCP is missing, separately from startup retries."
hash: "span2:b8306303669f678a"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_desktop.py"
symbol: "Desktop"
ordinal: 0
kind: "how"
text: "server/desktop_api → restarting.APP.command → tray_process → GUI tick → serial tray worker. Desktop scopes offers and login revisions to the child. _install checks offer, SHA, freshness and running owner, revokes and answers before stopping the server. Acceptance is not installation success. See test_desktop_api.py."
hash: "span2:b6e8cc1e4459c2f6"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_install.py"
symbol: "_check_launcher"
ordinal: 0
kind: "how"
text: "install() probes the launcher target using -I -B before calling the backend. The executable is the unresolved venv Python (sibling pythonw.exe on Windows). find_spec on pystray avoids GUI initialization; dotted specs import only the parent packages. Uninstall and login state do not probe. tests/test_tray_install.py uses pip-free scratch venvs and mocks the desktop backends."
hash: "span2:985932b68bb11b46"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
---

---
file: "src/qwen_proxy/tray_links.py"
symbol: "links_for"
ordinal: 0
kind: "how"
text: "Sync worker call, not part of ProxyProcess.status(). Builds fixed paths on the numeric loopback status.origin, gates dashboard and verification on status.url, and checks the actual /mcp middleware via a single HEAD (405, Allow: POST). Only owned running snapshots can mirror paths to a validated WireGuard address; that address is never probed."
see_also: "src/qwen_proxy/mcp/http.py McpEndpoint.middleware; tests/test_tray_links.py"
hash: "span2:fe17c552bc1dc066"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "ProxyProcess"
ordinal: 0
kind: "how"
text: "Pins numeric loopback QWEN_HOST and QWEN_PORT. _ready accepts one JSON line from the child: port/ui/wireguard after all binds, or an error kind from _FAILURES with exactly its fields, checked by _field and put into our own sentence (_StartFailed: message, retry). Anything else gives _FALLBACK. Only self._proc gets EOF/terminate/kill; stop_failed retains it. Each start() has its own _Attempt; cancel() (any thread) sets its flag and wakes _ready, _shutdown cuts the graceful wait short, and _lock decides ready versus cancelled. cancel() during restart()'s stop phase does nothing. Initial _health identifies external servers; _External.check serializes later Start and daemon probes and sets done on loss only if _available succeeds on the original host and port. status() reads snapshots without waiting on HTTP."
see_also: "tests/test_tray_process.py; tests/test_tray_lifecycle.py; tests/test_tray_links.py; src/qwen_proxy/tray_worker.py _failure"
hash: "span2:90738f16fc35e6a7"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "ProxyProcess"
ordinal: 0
kind: "how"
text: "Pins numeric loopback host and port. _ready validates the first JSON line (port/ui/wireguard or a _FAILURES error checked by _field); subsequent lines reach _hear. asked() ignores requests not from the current child. Only self._proc gets EOF/terminate/kill; stop_failed retains it. start() shares cancellation across put-back retries but replaces the result queue for each child. cancel() wakes _ready; _lock decides ready versus cancelled. During restart’s stop phase there is no start to cancel. _health identifies external servers; _External.check serializes later Start and daemon probes and sets done on loss only when _available succeeds at the original address. status() reads snapshots without waiting on HTTP."
see_also: "tests/test_tray_process.py; tests/test_tray_lifecycle.py; tests/test_tray_links.py; tests/test_restarting.py; tray_worker._failure"
hash: "span2:b8632438802f03fb"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "ProxyProcess"
ordinal: 0
kind: "how"
text: "_ready consumes the first worker line; _hear handles later requests, take_desktop checks child identity again. Each attempt owns its pipes; unsuccessful starts run _stop in finally. _cut_off triggers put-back when the old WireGuard IP is available but the replacement is not. Otherwise the server can wait for an address. See test_tray_process.py and test_restarting.py."
hash: "span2:e88ea754cf055f15"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "_hand_back"
ordinal: 0
kind: "how"
text: "If startup still fails after put-backs and was not cancelled, walk them backwards. restarting.explained compares each failure with the next. For unproven causes hand_back restores the user’s settings except intervening changes, restores prior notes and rolls the reported error back to match. Remaining put-backs supply process.notice."
hash: "span2:891f0318b2d87dfb"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "_put_back"
ordinal: 0
kind: "how"
text: "Prefer _waiting pairs from the accepted dashboard restart, even for an external server on the new port. With no pairs, only error (not external) compares config.env at the last working and attempted starts via restarting.changed; unknown cause considers only AT_START since live changes are unknown to the app. Skip keys already undone, retry after each successful put_back. Saved.lines preserves original spelling where the working value matches."
hash: "span2:9dc9c90bdc83414d"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "_start"
ordinal: 0
kind: "trap"
text: "The app pins QWEN_HOST and QWEN_PORT in the child environment. Without --app KEY=SOURCE they look like env overrides and disappear from pending restart changes. tray_worker restores non-env sources and drops those pins after binding. Port 0 and a differently written host deliberately stay pinned. Tests: test_restarting.py::test_what_the_app_writes_another_way_does_not_wait and test_a_port_of_the_apps_environment_stays_one."
evidence: "`((\"QWEN_HOST\", host == config.host), (\"QWEN_PORT\", port != 0)) if same]`"
hash: "span2:d0c84b20db5be047"
quote: "quote:4c0067188c4529a7"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray_process.py"
symbol: "_start"
ordinal: 0
kind: "trap"
text: "Pass KEY=SOURCE after --app --desktop for the preflight pins, or they look like environment overrides and disappear from pending settings. Port 0 and a differently written host deliberately stay pinned. See test_restarting.py."
evidence: "`((\"QWEN_HOST\", host == config.host), (\"QWEN_PORT\", port != 0)) if same]`"
hash: "span2:0a42718c2b1125b1"
quote: "quote:4c0067188c4529a7"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tray_show.py"
symbol: "_terminal"
ordinal: 0
kind: "trap"
text: "Do not replace with stderr.isatty(): on Windows it is True for NUL, which pythonw gets from the relaunch after an update, so the launch failure dialog would be hidden (measured: pythonw + DEVNULL has GetConsoleCP 0, isatty True; python.exe with CREATE_NO_WINDOW has a code page but GetConsoleWindow 0). macOS opens /dev/tty; that a Finder launch has none is not confirmed on a Mac. Covered by tests/test_tray_show.py test_real_windows_launch_without_pystray (real pythonw, _alert replaced); _scratch/tray_reopen/real_dialog.py opens and closes the real MessageBox."
evidence: "`return bool(ctypes.windll.kernel32.GetConsoleCP())`"
hash: "span2:6e01cf6cbb29ee35"
quote: "quote:8c7c4d3e22449f99"
written: "2026-12-22"
commit: "b3e709b"
by: "frontend"
---

---
file: "src/qwen_proxy/tray_show.py"
symbol: "ask"
ordinal: 0
kind: "how"
text: "Second launch: creates config_dir()/tray-show-<time_ns>-<hex>; the running tray answers by deleting it (Requests.take, from _Tray.tick). While waiting it also tries tray.lock: None means the first tray exited, and tray.main() then calls itself to become the app. Requests(started) drops files older than the time taken before single_instance(), only once at startup, so later clock changes do not matter. tray.pid is only for the text in not_responding()."
see_also: "tests/test_tray_show.py; macOS can send a reopen event instead of a second process: mac_window._target_class"
hash: "span2:825b0e87c1c7d364"
written: "2026-12-22"
commit: "b3e709b"
by: "frontend"
---

---
file: "src/qwen_proxy/tray_update.py"
symbol: "install"
ordinal: 0
kind: "how"
text: "Consumes _pending once. Compares the full frozen ProxyStatus around preflight _verify before stopping an owned child. Windows checks _windows_git_dir in _offer and again after _verify; _restore uses _local rather than _offer so losing Git during stop doesn't block a verified restart. After confirmed stop, reloads settings for both _offer and _port_available. An occupied port blocks both pip and _restore, even for a stopped snapshot."
see_also: "tests/test_windows_update.py and tests/test_tray_update.py"
hash: "span2:708d47cc3a96f948"
written: "2026-12-20"
commit: "7071170"
by: "coder"
---

---
file: "src/qwen_proxy/tray_windows.py"
symbol: "_create"
ordinal: 0
kind: "how"
text: "Programs and opt-in Startup use native IShellLinkW links to pythonw.exe beside sys.executable with the System known folder as cwd. _create returns the launcher metadata so install can pass it to _publish with the owned Startup snapshot. _publish checks temporary IPersistFile readback and rechecks ownership before replacing. Windows Script Host can transliterate non-ANSI paths. Redirect _folder for all four known folders in tests; HOME/APPDATA alone do not sandbox the Start menu."
hash: "span2:575631b442555343"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
---

---
file: "src/qwen_proxy/tray_worker.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "Runs Uvicorn on the main thread so eventlog.install finds server.should_exit through SIGINT. TrayServer.startup starts the stdin watcher before lifespan, wraps loaded_app to keep the real lifespan exception (uvicorn passes on only text) and turns uvicorn's SystemExit after a failed bind into BindError via __context__. EOF or stop sets `stopping`; on_tick turns it into should_exit only in main_loop, because should_exit during startup would skip main_loop and the report. After EOF the watcher waits _ORPHAN_TIMEOUT and calls os._exit(1), so a hung startup or shutdown cannot outlive a killed tray. main_loop reports port/ui/wireguard from get_settings; _report closes the reply pipe, which prevents a second report."
see_also: "tests/test_tray_worker.py; tests/test_tray_lifecycle.py; parent side: tray_process._FAILURES"
hash: "span2:a4c875357d0bce53"
written: "2026-12-22"
commit: "b3e709b"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray_worker.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "Uvicorn runs on the main thread so eventlog.install finds server.should_exit through SIGINT. TrayServer.startup starts watch_parent before lifespan, captures lifespan exceptions and converts failed bind SystemExit via __context__. stdin commands go to APP.hear; EOF or stop sets stopping, then on_tick sets should_exit (not during startup, which would skip reporting). The watcher exits the process after _ORPHAN_TIMEOUT. After all binds main_loop restores --app sources and duplicates the pipe for APP.listen only with --app. _report sends port/ui/wireguard and closes the original, not the duplicate."
see_also: "tests/test_tray_worker.py; tests/test_tray_lifecycle.py; tests/test_restarting.py; tray_process._FAILURES"
hash: "span2:2299d4683f9343f7"
written: "2026-12-26"
commit: "0153d13"
by: "agent-20"
retired: true
reason: "replaced by agent-20, 2026-12-26"
retired_by: "agent-20"
retired_at: "2026-12-26"
---

---
file: "src/qwen_proxy/tray_worker.py"
symbol: "_serve"
ordinal: 0
kind: "how"
text: "TrayServer starts watch_parent before lifespan. main_loop restores non-env pin sources, sets APP.desktop from --desktop and duplicates the ready pipe for APP.listen in app mode. _report gives the initial port/ui/wireguard, not proof the tunnel is listening. on_tick handles stop after startup. See test_tray_worker.py and test_tray_lifecycle.py."
hash: "span2:b008ee0acccea415"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/tunnel.py"
symbol: "Tunnel"
ordinal: 0
kind: "how"
text: "cli._reserve_sockets can begin without a tunnel socket. watched wraps the uvicorn main loop; watch retries and _listen appends the late listener to server.servers for normal shutdown. Distinguish waiting (never bound), away, port taken and listening. See test_tunnel.py."
hash: "span2:92361070726f90e2"
written: "2026-12-26"
commit: "baae342"
by: "agent-20"
---

---
file: "src/qwen_proxy/updates.py"
symbol: "UpdateState"
ordinal: 0
kind: "how"
text: "UPDATES: installed() = pip direct_url.json vcs_info.commit_id (git install), else file:// URL + git_head, else package checkout, else unknown. check(): off -> no request; cached CHECK_EVERY 12 h unless force. GET /repos/{repo}/commits/main; validate the full lowercase 40-hex SHA before storing latest. For a known, differing install use /compare/{installed}...{latest_sha} (not the branch), behind = compare's ahead_by. A failed fetch or invalid SHA can retain previous behind: inspect status['error'] before behind. conftest replaces UPDATES._fetch with an offline fake."
hash: "span2:01d431f2a58339c6"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/updates.py"
symbol: "UpdateState"
ordinal: 0
kind: "how"
text: "UPDATES: installed() = pip direct_url.json vcs_info.commit_id (git install), else file:// URL + git_head, else package checkout, else unknown. check(): off -> no request; cached CHECK_EVERY 12 h unless force, by clocks.age_clock (goes on while the computer sleeps). GET /repos/{repo}/commits/main; validate the full lowercase 40-hex SHA before storing latest. For a known, differing install use /compare/{installed}...{latest_sha} (not the branch), behind = compare's ahead_by. A failed fetch or invalid SHA can retain previous behind: inspect status['error'] before behind. conftest replaces UPDATES._fetch with an offline fake."
hash: "span2:001c2564e147249e"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/updates.py"
symbol: "UpdateState"
ordinal: 0
kind: "how"
text: "UPDATES: installed() = pip direct_url.json vcs_info.commit_id (git install), else file:// URL + git_head, else package checkout, else unknown. watch() reads it at once, as an update can replace the files under the running code. check(): off -> no request; cached CHECK_EVERY 12 h unless force, by clocks.age_clock. GET /repos/{repo}/commits/main; the SHA is validated before storing latest. For a known, differing install use /compare/{installed}...{latest_sha}, behind = ahead_by. A failed fetch can retain previous behind: inspect status['error'] first. status['command'] says plain \"python\" (it is shown in /health and the dashboard); only `qwen-proxy update` prints the full path (python_here), for the terminal. conftest replaces UPDATES._fetch with an offline fake."
hash: "span2:1e1da3504174ca41"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/upload.py"
symbol: "_limit_error"
ordinal: 0
kind: "how"
text: "Tells a RateLimited refusal of getstsToken or files/parse apart: UploadQuotaExhausted (remembered, Retry-After) needs a wait in hours (num over 0 to 24, and a template that says hours if there is one) or \"daily\"/\"today\" in details or template; else a plain RateLimited. Only the daily body was seen live (2026-12-23); the log of it shows just the data object, so success is not checked. A non-200 answer carries the body as text in `raw`. Tests: test_upload_limit.py."
hash: "span2:190bc58b79e4211d"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "how"
text: "USAGE: read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the {success, httpCode, data, errMsg} envelope, keeps each part's last good value when a later read fails (errors[part]), caches CACHE_SECONDS (180). 'unavailable' without fetch_entitlement, http transport without a key, or a logged-out browser. use_reset_card re-reads, POSTs once, 409 read like the FE. Chat limit: note_chat_limit/note_chat_ok from client.py; chat() clears after recovers_at. Per-model limits: model_limits keyed by model_key (parse_model_id base, lower); note_model_limit (WARNING for a new limit or a changed reset time, INFO for a refused probe of the same one) / note_model_ok (any answered turn on the model, client._note_chat_ok) / model_limit(model) -> a fresh ModelQuotaExhausted while it holds (client.create_chat raises it without a send, so fallback.reason_for 'rate_limit' moves it to a backup), None after recovers_at, and once per MODEL_PROBE_SECONDS (900) whatever the reset time (probe; next_probe set at note time). server/errors.retry_after caps a model limit's Retry-After at MODEL_PROBE_SECONDS. summary()['models'] = models(). GET /ui/api/usage returns summary() only (no Qwen call). Wall clock = self._wall (tests monkeypatch it)."
hash: "span2:2ebd967c7d902e07"
written: "2026-12-18"
commit: "2280c41"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "how"
text: "One per web account (USAGE: the default's). read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the envelope, keeps each part's last good value when a later read fails, caches CACHE_SECONDS (180). use_reset_card re-reads, POSTs once, 409 read like the FE. Chat limit: note_chat_limit/note_chat_ok; chat() clears after recovers_at. Per-model limits: model_limits keyed by model_key; note_model_limit / note_model_ok / model_limit(model) -> a fresh ModelQuotaExhausted while it holds, None after recovers_at and once per MODEL_PROBE_SECONDS (900, the probe). Upload limit: `upload`, one entry or None; note_upload_limit (one WARNING per episode; a refusal within an hour after its time is the same one, as Qwen gives whole hours), upload_limit() like model_limit, uploads() for the usage block. client.QwenClient.upload uses it, not for an API key a caller brought. summary() has models and uploads. GET /ui/api/usage returns summary() only. Wall clock = self._wall (tests monkeypatch it)."
hash: "span2:880a0e69631a3325"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "how"
text: "One per web account (USAGE: the default's). read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the envelope, keeps each part's last good value when a later read fails, caches CACHE_SECONDS (180). use_reset_card re-reads, POSTs once, 409 read like the FE. Limits met by turns: chat_limited (one dict or None), model_limits (by model_key), upload (one dict or None). Each note_*_limit stores a NEW dict; note_*_ok(before) ends the limit only if it is still the object seen when that send began (client.create_chat takes `limits` right before each send). No reset time: chat and upload are over after _NO_RESET_SECONDS (a day). Two kinds of question: model_limit()/upload_limit() use up the probe (one send per MODEL_PROBE_SECONDS, 900) and are only for the code about to send; limit_of()/chat_limit()/limit_of_uploads() only look, and answer None too once a probe is due. chat()/models()/uploads() are the display. A caller's own API key (client._own_login) neither reads nor writes any of them. Wall clock = self._wall (tests monkeypatch it). Tests: test_limits_read.py, test_usage.py, test_model_limit.py, test_upload_limit.py."
hash: "span2:42603ea0833cb914"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "how"
text: "One per web account (USAGE: the default's). read() gathers the 5 parts (_READS) in parallel through transport.fetch_entitlement, unwrap()s the envelope, keeps each part's last good value when a later read fails, caches CACHE_SECONDS (180). use_reset_card re-reads, POSTs once, 409 read like the FE. Limits met by turns: chat_limited (one dict or None), model_limits (by model_key), upload (one dict or None). Each note_*_limit stores a NEW dict; note_*_ok(before) ends the limit only if it is still the object seen when that send began (client.create_chat takes `limits` right before each send). `since` (upload: seen_at) stays from the first refusal while the limit holds. No reset time: chat and upload are over after _NO_RESET_SECONDS (a day). Three kinds of question: model_limit()/upload_limit() use up the probe (one send per MODEL_PROBE_SECONDS, 900) and are only for the code about to send; limit_of()/chat_limit()/limit_of_uploads() only look, and answer None too once a probe is due; limits() lists every limit that holds, also with a probe due (rotation._no_limit, the Accounts page). chat()/models()/uploads() are the display. A caller's own API key (client._own_login) neither reads nor writes any of them. Wall clock = self._wall (tests monkeypatch it). Tests: test_limits_read.py, test_usage.py, test_model_limit.py, test_upload_limit.py."
hash: "span2:414ef80216895366"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "UsageState"
ordinal: 0
kind: "trap"
text: "read_at and parts_at are self._clock() (clocks.age_clock, which goes on while the computer sleeps), not time.monotonic(): on macOS and Linux the two differ. A test that sets them must use USAGE._clock(); with time.monotonic() it passes on Windows only. Tests: test_clocks.py."
evidence: "`clock: Callable[[], float] = age_clock`"
hash: "span2:414ef80216895366"
quote: "quote:6989d929711ec2c2"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/usage.py"
symbol: "note_upload_ok"
ordinal: 0
kind: "trap"
text: "A good upload ends the limit only if `upload` is still the very object seen when that upload began: one that started before a refusal finishes after it and would wipe a limit just learnt. note_upload_limit therefore always stores a NEW dict; do not update the old one in place. Tests: test_upload_limit.py test_an_upload_that_began_before_the_refusal_does_not_end_the_limit."
evidence: "`if self.upload is not None and self.upload is before:`"
hash: "span2:6198245f748f0438"
quote: "quote:3cb0064fbf641566"
written: "2026-12-23"
commit: "b3a529d"
by: "coder"
---

---
file: "src/qwen_proxy/waits.py"
symbol: "left"
ordinal: 1
kind: "how"
text: "The clock of the client's request (a ContextVar set in chat_completions; the event pump's task sees the same object). It stands still until app.web_turn calls go_on(): Qwen Code may have the request first. A new wait takes min(its own limit, waits.left()), and `with waits.waiting():` when it is inside the turn's events, where Moving._attempts stops the clock (waits.answering). The wait for a person uses person_left(), which keeps MOVE (60 s) for the next account; PERSON + MOVE = WHOLE, so raise WHOLE with either. Outside a request left() is inf; Chrome starts run in an empty context: no clock. Tests patch waits.WHOLE/STREAM/PERSON/MOVE (begin() reads them per request): test_moving_captcha.numbers, test_rotation_at_once.py -k one_clock."
hash: "span2:83f417e228355bed"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/wireguard.py"
symbol: "trusted"
ordinal: 0
kind: "how"
text: "RequestGuard, McpEndpoint and dashboard share this HTTP socket/peer and header check. Port 80 permits independent bare or :80 forms of the configured IP in Host and Origin. The server socket still needs the actual port. tests/test_wireguard_guard.py port80 supplies the bound port because HTTPX ASGITransport uses URL.port (None for HTTP port 80)."
hash: "span2:11d197175f2515a1"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
---
