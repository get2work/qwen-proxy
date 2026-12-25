# Code map: src/qwen_proxy/code

Written through codemap_write. One entry per --- block; values are JSON. Freshness is computed when read, never stored here.

---
file: "src/qwen_proxy/code/auth.py"
symbol: "_alone"
ordinal: 0
kind: "trap"
text: "Never write or delete the credentials file with asyncio.to_thread inside `async with lock` in the caller's own task: a cancelled to_thread returns at once, the lock is free while the thread still writes, and an older pair then replaces a newer one (proven 2026-12-23, logged out at the next refresh). Every change goes _owned(coroutine) -> _alone() (asyncio lock, then the OS lock file) -> _in_thread(work). _owned runs it in a task of its own, so a cancelled request only stops waiting and the rotated pair is still saved, also when the cancel comes while the server answers. _in_thread waits for its thread even when the loop is torn down. close() cancels the tasks that still wait for a lock (_waiting; their callers get AuthUnavailable \"stopping\"), waits for the others (at most one HTTP call of 30 s), and waits _CLOSE_WAIT 5 s for another process before it gives an unsaved pair up with a WARNING. Tests: test_code_auth.py from \"a request that is cancelled\" on; the second process there is a second CodeAuth or a held lock file, not a real process."
evidence: "`assert task in self._tasks`"
hash: "span2:8020ee6732182a62"
quote: "quote:c1164110fdd1dab5"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "_alone"
ordinal: 0
kind: "trap"
text: "Never write or delete the credentials file with asyncio.to_thread inside `async with lock` in the caller's own task: a cancelled to_thread returns at once, the lock is free while the thread still writes, and an older pair then replaces a newer one (proven 2026-12-23, logged out at the next refresh). Every change goes _owned(coroutine) -> _alone() (asyncio lock, then the OS lock file) -> _in_thread(work). _owned runs it in a task of its own, so a cancelled request only stops waiting and the rotated pair is still saved; a failure nobody waits for any more is logged by _unheard (type and OAuth code only). _in_thread waits for its thread even when the loop is torn down; account_runtime's login checks use it too. HTTP inside such a task goes through _ask, which close() can give up: close() cancels tasks that still wait for a lock (AuthUnavailable \"stopping\"), waits _CLOSE_SECONDS (4 s) for the others, cancels their unanswered requests, never a write, and tries an unsaved pair once more. Tests: test_code_auth.py from \"a request that is cancelled\" on."
evidence: "`assert task in self._tasks`"
hash: "span2:8020ee6732182a62"
quote: "quote:c1164110fdd1dab5"
written: "2026-12-23"
commit: "c598d28"
by: "coder"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "access_token"
ordinal: 0
kind: "trap"
text: "Refresh rotates the token. access_token skips _flush while a save holds the per-loop lock, tests staleness (expiry <=30 s or rejected token), then re-reads under both asyncio and OS file locks and tests again before refreshing. _refresh clears on invalid_grant and saves the rotated pair in a thread before returning. load() prefers _unsaved when replace failed. Tests: tests/test_code_auth.py (concurrent refresh, rotated pair held in memory)."
evidence: "`credentials = self.load(fresh=True)  # whoever held the locks before us may have refreshed already`"
hash: "span2:04ea53433da06044"
quote: "quote:eda098259466a4ed"
written: "2026-12-19"
commit: "afe2c42"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "access_token"
ordinal: 0
kind: "trap"
text: "Refresh rotates the token. access_token skips _flush while a save holds the per-loop lock, tests staleness (expiry <=30 s or rejected token), then re-reads under both asyncio and OS file locks and tests again before refreshing. _refresh clears on invalid_grant and saves the rotated pair in a thread before returning. load() prefers _unsaved when replace failed, and returns None for a file whose auth_base is not this CodeAuth's base (a test must pass base= to read a fake's file). Two accounts must never share a credentials file. Tests: tests/test_code_auth.py (concurrent refresh, rotated pair held in memory)."
evidence: "`credentials = self.load(fresh=True)  # whoever held the locks before us may have refreshed already`"
hash: "span2:1187b4e37d009a44"
quote: "quote:eda098259466a4ed"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "access_token"
ordinal: 0
kind: "trap"
text: "Every write of the credentials file must be off the event loop: _write fsyncs, which took 3.0 s on a busy disk (measured; loop CPU 0, another thread ran on). access_token's _flush of an unsaved pair ran on the loop until 2026-12-23 and stalled every request while another program held the file; only login leaves such a pair right before a token use, so only test_a_held_file_never_blocks_the_loop[login] failed now and then. That test makes fsync take 0.3 s. Also: refresh rotates the token. access_token skips _flush while a save holds the per-loop lock, tests staleness (expiry <=30 s or rejected token), then re-reads under both asyncio and OS file locks and tests again before refreshing. _refresh clears on invalid_grant and saves the rotated pair in a thread before returning. load() prefers _unsaved when replace failed, and returns None for a file whose auth_base is not this CodeAuth's base (a test must pass base= to read a fake's file). Two accounts must never share a credentials file."
evidence: "`await asyncio.to_thread(self._flush)`"
hash: "span2:3991695c6c574a2e"
quote: "quote:e801c14ee9046103"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "access_token"
ordinal: 0
kind: "trap"
text: "Every write of the credentials file must be off the event loop: _write fsyncs, which took 3.0 s on a busy disk (measured). The refresh token rotates: access_token tests staleness (expiry <=30 s or rejected token), then _renewed re-reads under both locks and tests again. load() prefers _unsaved, a pair that could not be saved. An unsaved pair is tried again at each use without waiting for a lock somebody else has (_settle writes it, or drops it when another process saved a login whose refresh token is not in _older). load() returns None for a file whose auth_base is not this CodeAuth's base (a test must pass base= to read a fake's file). Two accounts must never share a credentials file. test_a_held_file_never_blocks_the_loop makes fsync take 0.3 s; only its [login] case has an unsaved pair right before a token use."
evidence: "`await self._owned(self._save_unsaved(0.0))`"
hash: "span2:1dffde0d84648131"
quote: "quote:f22de54228b1f3b6"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "authorization_url"
ordinal: 0
kind: "trap"
text: "Show the person Device.authorization_url (chat.qwen.ai/authorize?user_code=..&client=cli&entry=qwen_code&paywallScene=cli, built like Qwen Code's getQwenSubscriptionAuthorizationUrl), never the server's verification_uri_complete: live, auth.qwen.ai returned chat.qwen.ai/device?user_code=.., which only redirects to the chat with nothing to approve. tests/code_fakes.py returns the /device form so tests/test_code_auth.py catches a regression."
evidence: "`return f\"{WEB_ORIGIN}/authorize?{query}\"`"
hash: "span2:7bd44323f1fb644b"
quote: "quote:66aae3882e2b48fe"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "clear"
ordinal: 0
kind: "how"
text: "clear() never raises OSError: drops _cache/_unsaved, retries the unlink on PermissionError per _REPLACE_WAITS (time.sleep, so every async caller runs it via asyncio.to_thread), then overwrites the file with a record whose \"tokens\" is null (_write(None, ())), else records self._held_file=(path, mtime_ns, size): load() returns None for a file with that exact key and tries the unlink again; a different key (a new login) or a successful _write lifts it. One WARNING \"could not delete ...\". logout() holds _lock()+_file_lock() for load(fresh=True)+clear, then revokes outside them. All async saves (poll, _store_plan for userinfo/login, close's _flush) run in a thread under _lock() (close: _lock only, no file lock); access_token skips its lock-free _flush() while _lock() is held so it cannot race a threaded save. Tests: tests/test_code_auth.py hold_file / test_a_held_file_never_blocks_the_loop[close|userinfo|login|logout|refused] (max tick gap < 0.15 s while retries take 0.3 s)."
evidence: "`written = self._write(None, ())`"
hash: "span2:aa727a38d11f4751"
quote: "quote:4c2af8f0016c7858"
written: "2026-12-17"
commit: "58deec6"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/auth.py"
symbol: "clear"
ordinal: 0
kind: "how"
text: "clear() never raises OSError: drops _cache/_unsaved, retries the unlink on PermissionError per _REPLACE_WAITS (time.sleep, so async callers run it through _in_thread, under both locks: see _alone), then overwrites the file with a record whose \"tokens\" is null (_write(None, ())), else records self._held_file=(path, mtime_ns, size): load() returns None for a file with that exact key and deletes it once it can (_delete_held: only with the OS lock free and the key unchanged, as another process may be saving a login there); a different key (a new login) or a successful _write lifts it. One WARNING \"could not delete ...\". _logout revokes after the locks are released, in the same owned task, so a caller that leaves does not stop the revoke. Tests: tests/test_code_auth.py hold_file."
evidence: "`written = self._write(None, ())`"
hash: "span2:aa727a38d11f4751"
quote: "quote:4c2af8f0016c7858"
written: "2026-12-23"
commit: "c07ca78"
by: "coder"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "CodeStream"
ordinal: 0
kind: "how"
text: "One CodeStream per gateway attempt. _events / _payload / _replace_data are shared with router; each SSE event's data fields form one payload. _process filters per choice before _release observes (_Watch, CodeAnswer), drops reasoning if requested, and emits original bytes unless changed. _held keeps undecided prefix frames in order (16-frame bound if another choice keeps streaming). prime can yield an empty first when held so _attempt starts beats. _flush resolves literals before terminal events or EOF. On a transport break read returns any flush first and raises _broken next read. Tests: test_code_keep.py, test_code_backend.py, test_code_empty.py."
hash: "span2:099a9a14ac009998"
written: "2026-12-20"
commit: "29392b1"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "CodeStream"
ordinal: 0
kind: "how"
text: "One CodeStream per gateway attempt. _events / _payload / _replace_data are shared with router; each SSE event's data fields form one payload. _process filters per choice before _release observes (_Watch, CodeAnswer), drops reasoning if requested, and emits original bytes unless changed. _held keeps undecided prefix frames in order (16-frame bound if another choice keeps streaming). prime can yield an empty first when held so _attempt starts beats. _flush resolves literals before terminal events or EOF. On a transport break read returns any flush first and raises _broken next read. finish() ends its row in the record of sends (first call counts); close() works out how when nobody said: the error event, a cut stream, [DONE], else cancelled. Tests: test_code_keep.py, test_code_backend.py, test_code_empty.py, test_send_log.py."
hash: "span2:2282d78298c16b6f"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "_send"
ordinal: 0
kind: "how"
text: "Prompt-cache markers are added at send time (_send -> cache_markers COPY). A CodeBadRequest whose message _about_markers() accepts (names cache_control/ephemeral, or the content's string/array shape and none of image/video/audio/multimodal/download/url/file/inappropriate/policy/safety) is resent ONCE unmarked; CACHE goes False (one WARNING) only when that resend succeeds. A resend that fails raises its own error and leaves CACHE on. Tests: tests/test_code_cache.py (tiff/download not resent; resend 400/503 keeps markers); mutants _scratch/fix_batch4/mutants.py."
evidence: "`response = await self._post(body, stream=stream)`"
hash: "span2:d9319256e4ea4d93"
quote: "quote:d0c5e926e161655d"
written: "2026-12-18"
commit: "d970c62"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "_send"
ordinal: 0
kind: "how"
text: "Prompt-cache markers are added at send time (_send -> cache_markers COPY). A CodeBadRequest whose message _about_markers() accepts (names cache_control/ephemeral, or the content's string/array shape and none of image/video/audio/multimodal/download/url/file/inappropriate/policy/safety) is resent ONCE unmarked; CACHE goes False (one WARNING) only when that resend succeeds. A resend that fails raises its own error and leaves CACHE on. Each post is a row in the record of sends (_post begins it; the refused one is ended here). Tests: tests/test_code_cache.py (tiff/download not resent; resend 400/503 keeps markers), test_send_log.py; mutants _scratch/fix_batch4/mutants.py."
evidence: "`response = await self._post(body, stream=stream, send=send)`"
hash: "span2:eb162d82a2e47579"
quote: "quote:8435593a4f9cb5b8"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "_send"
ordinal: 0
kind: "how"
text: "Prompt-cache markers are added at send time (_send -> cache_markers COPY). A CodeBadRequest whose message _about_markers() accepts (names cache_control/ephemeral, or the content's string/array shape and none of image/video/audio/multimodal/download/url/file/inappropriate/policy/safety) is resent ONCE unmarked; CodeBackend.markers (one per Qwen Code account; there is no process-wide CACHE any more) goes False (one WARNING) only when that resend succeeds. A resend that fails raises its own error and leaves the markers on. Each post is a row in the record of sends (_post begins it; the refused one is ended here). `posting` is called in _post after access_token() and right before the POST, not again for the unmarked resend: code_moving books a move there. Tests: test_code_cache.py (tiff/download not resent; resend 400/503 keeps markers), test_send_log.py, test_code_moving.py."
evidence: "`self.markers = False`"
hash: "span2:215693f6e0a0431a"
quote: "quote:ea6ab61d17cac66c"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/code/backend.py"
symbol: "dedupe_tool_results"
ordinal: 0
kind: "how"
text: "QWEN_CODE_DEDUPE (default off). One pass: `first` maps a tool result's text (str, or tuple of plain-text-part texts; None = untouched: non-text parts, extra part keys, message-level cache_control) -> (index, tool_call_id) of its FIRST copy, id or not. Later copies of >= DEDUPE_MIN (2000) chars count as duplicate; with apply, _pointer() replaces one only when, over the messages BEFORE it: the first copy's id is on exactly one message (results), exactly one tool call anywhere has that id, it is an assistant's and before the first copy (calls: count, index, name), and id and name fullmatch _NAMEABLE [A-Za-z0-9_.:-]{1,120}. Else left whole (still in duplicate). A message's own ids are added after its decision, so the output is prefix-stable even when an id is reused later. Scan tolerates any shape (_calls_of). router.CodeRoute._dedupe wraps it in try/except Exception (one WARNING per CodeRoute, payload untouched, counts None); _count adds counts after the gateway's first event and takes them back (served=False, note(history=None)) when the turn moves to the web route. Tests: tests/test_code_compact.py; mutants _scratch/code_compact/mutants.py (36/36)."
evidence: "`pointer = _pointer(seen, size, results, calls) if apply else None`"
hash: "span2:41ea7fde40676490"
quote: "quote:f066623eeb7b6c69"
written: "2026-12-18"
commit: "8258931"
by: "coder"
---

---
file: "src/qwen_proxy/code/login_flow.py"
symbol: "LoginFlow"
ordinal: 0
kind: "how"
text: "LOGIN (one per process) runs CodeAuth.login(show) in a task on router.CODE.auth (read at start, so tests that replace router.CODE are honoured); show() stores the Device and opens tab.open_in_chrome, then sets an Event start() waits on (start returns once the code is shown or the task ended). Idempotent: no await between the task check and the task creation. auth.load() not None -> \"ok\" with no request. Ends: ok (auth.login logs the plan line), expired (DeviceExpired), failed (any QwenError incl. PlanRequired, which auth.login already revoked+cleared) with one WARNING carrying LOGIN_HINT; cancel -> idle. snapshot() gives user_code/authorization_url/expires_at only while pending. conftest calls LOGIN.clear(). Tests: tests/test_code_login_flow.py (Gate = FakeTime whose sleep waits for an Event so pending is deterministic); mutants _scratch/code_login_ui/mutants.py."
hash: "span2:d9e7ab4bb4444485"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/login_flow.py"
symbol: "LoginFlow"
ordinal: 0
kind: "how"
text: "LOGIN is the default account's flow and runs CodeAuth.login(show) in a task on router.CODE.auth (read at start, so tests that replace router.CODE are honoured); an added account's (CodeRuntime.flow) gets auth= and port= (its linked browser's Chrome, 0 = the default browser, never the proxy's 9222). No endpoint starts an added account's flow yet, and the flow does NOT check whose login it was (only cli._accounts_code_login does). show() stores the Device and opens tab.open_in_chrome, then sets an Event start() waits on. Idempotent: no await between the task check and the task creation. auth.load() not None -> \"ok\" with no request. Ends: ok, expired (DeviceExpired), failed (any QwenError incl. PlanRequired) with one WARNING carrying auth.hint; cancel -> idle. snapshot() gives user_code/authorization_url/expires_at only while pending. conftest calls LOGIN.clear(). Tests: tests/test_code_login_flow.py (Gate); mutants _scratch/code_login_ui/mutants.py."
hash: "span2:279dbc063edb8689"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by agent-20, 2026-12-25"
retired_by: "agent-20"
retired_at: "2026-12-25"
---

---
file: "src/qwen_proxy/code/login_flow.py"
symbol: "LoginFlow"
ordinal: 0
kind: "how"
text: "LOGIN is the default account's flow and runs CodeAuth.login(show) in a task on router.CODE.auth (read at start, so tests that replace router.CODE are honoured); an added account's (CodeRuntime.flow) gets auth= and port= (its linked browser's Chrome; 0 = the default browser, never the proxy's 9222). An added account's flow is started by the dashboard through signin.py (_code: flow.start, finished, cancel). The flow itself does NOT check whose login it was: signin._code does with CodeRuntime.confirm, the CLI in cli._accounts_code_login. finished() waits without ending the login; `failure` keeps the exception a login ended with. show() stores the Device and opens tab.open_in_chrome, then sets an Event start() waits on. Idempotent: no await between the task check and the task creation. auth.load() not None -> \"ok\" with no request. Ends: ok, expired (DeviceExpired), failed (any QwenError) with one WARNING carrying auth.hint; cancel -> idle. conftest calls LOGIN.clear(). Tests: tests/test_code_login_flow.py (Gate), tests/test_accounts_signin.py."
hash: "span2:563d75fe9d10541f"
written: "2026-12-25"
commit: "92656d4"
by: "agent-20"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "app._code_turn calls CODE.serve before the web route. decide checks code/ prefix, mode, login, _off_route, configured models, exhaustion and cooldown. Fallback requires web_down() or stalled; unknown weekly quota sends prefer to web, fallback to Code with one warning per stale period. serve returns None on web or UseWeb (counts fallbacks); stalled=True records why a web stall stands if Code cannot take it. continues=(head, role) continues in the web response via _stream. _attempt marks a relayed stream error on the request summary before sending it."
hash: "span2:60bf98ba14d147c6"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "One per Qwen Code login; CODE is the default's, account_runtime.CodeRuntime.route an added one's. self.web is the web account whose weekly %, projects and captcha/block it uses (DEFAULT_WEB, the linked browser account, or NoWeb). app._code_turn calls serve before the web route. decide checks code/ prefix, mode, login, _off_route, configured models, exhaustion and cooldown. Fallback requires _web_down() or stalled; unknown weekly quota sends prefer to web, fallback to Code with one warning per stale period. serve returns None on web or UseWeb (counts fallbacks); stalled=True records why a web stall stands if Code cannot take it. continues=(head, role) continues in the web response via _stream. _attempt marks a relayed stream error on the request summary before sending it. backend.CACHE (prompt-cache markers refused) is still one per process."
hash: "span2:9c6f27b2cf17b4a4"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "One per Qwen Code login; CODE is the default's, account_runtime.CodeRuntime.route an added one's. self.web is the web account whose weekly %, projects and captcha/block it uses (DEFAULT_WEB, the linked browser account once CodeRuntime.confirm found the same login on both, or NoWeb). app._code_turn calls serve before the web route; may_take tells it whether the mode lets this turn go to Qwen Code at all. decide checks code/ prefix, mode, login, _off_route, configured models, exhaustion and cooldown. Fallback requires _web_down() or stalled; unknown weekly quota sends prefer to web, fallback to Code with one warning per stale period. serve returns None on web or UseWeb (counts fallbacks); stalled=True records why a web stall stands if Code cannot take it. continues=(head, role) continues in the web response via _stream. _attempt marks a relayed stream error on the request summary before sending it. backend.CACHE (prompt-cache markers refused) is still one per process."
hash: "span2:95138d75711dd8c9"
written: "2026-12-23"
commit: "c4b5c00"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "One per Qwen Code login; CODE is the default's, account_runtime.CodeRuntime.route an added one's; self.account names whose rows its turns are in send_log (\"default\" or the Code account's own id, also when a linked browser account chose it). self.web is the web account whose weekly %, projects and captcha/block it uses (DEFAULT_WEB, the linked browser account once CodeRuntime.confirm found the same login on both, or NoWeb). app._code_turn calls serve before the web route; may_take tells it whether the mode lets this turn go to Qwen Code at all. decide checks code/ prefix, mode, login, _off_route, configured models, exhaustion and cooldown. Fallback requires _web_down() or stalled; unknown weekly quota sends prefer to web, fallback to Code with one warning per stale period. serve returns None on web or UseWeb (counts fallbacks); stalled=True records why a web stall stands if Code cannot take it. continues=(head, role) continues in the web response via _stream. _attempt marks a relayed stream error on the request summary before sending it. backend.CACHE (prompt-cache markers refused) is still one per process."
hash: "span2:1c28cb859287806d"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "CodeRoute"
ordinal: 0
kind: "how"
text: "One per Qwen Code login; CODE is the default's, account_runtime.CodeRuntime.route an added one's; self.account names whose rows its turns are in send_log (\"default\" or the Code account's own id, also when a linked browser account chose it). self.web is the web account whose weekly %, projects and captcha/block it uses (DEFAULT_WEB, the linked browser account once CodeRuntime.confirm found the same login on both, or NoWeb). Two callers: app._code_turn uses serve (one account), server/code_moving.CodeMoving uses attempt (the accounts of a group). may_take says whether the mode lets this turn go to Qwen Code at all. decide = wanted(body) (the request and the settings alone) plus this account's login, limits, web state and reserve. Fallback requires web_down (given by a group, else _web_down()) or stalled; an unknown weekly % sends prefer to the web, fallback to Code with one warning per stale period. serve returns None when the turn goes to the web; stalled=True records why a web stall stands if Code cannot take it. continues=(head, role) continues in the web response via _stream. _attempt marks a relayed stream error on the request summary. Whether the gateway takes cache markers is CodeBackend.markers, per account."
hash: "span2:7ec91b3ef5c807e8"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "attempt"
ordinal: 0
kind: "how"
text: "serve() without the swallowing: a response, or Unserved(reason, event, error). error None: nothing was sent; event is set only for this account's own limits (code_quota, code_rate, reserve). A code/ id's errors are raised. leave_to_web counts `fallbacks` and writes the reason; serve calls it, and code_moving once it knows that no other account takes the turn. Tests: test_code_router.py, test_code_moving.py."
hash: "span2:43e787d4abf5bc3e"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "run"
ordinal: 0
kind: "how"
text: "CodeRoute.run inlines text files before carrying project instructions, building the gateway payload and deduping. Streamed: first relay then _stream via _attempt, retry/move to web on _empty, continuations rewrite to the same _Sent head and role. _Watch counts calls per choice and attempt. Non-streamed: include_usage, history=False, _drain under _while_connected, close in finally, retry empty once or raise UseWeb, drop_reasoning when disabled. Just before _json_response overwrite timing.tool_calls from all CodeAnswer.result() messages: it assembles only deltas and creates a new slot for each unindexed id. Tests: test_tool_counts.py, test_code_empty.py, test_stall_guard.py, test_file_parts.py."
hash: "span2:9de77def551e86b9"
written: "2026-12-20"
commit: "0156b3d"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-23"
retired_by: "coder"
retired_at: "2026-12-23"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "run"
ordinal: 0
kind: "how"
text: "CodeRoute.run inlines text files before carrying project instructions, building the gateway payload and deduping, then makes the turn's send_log.Send; the empty-reply retry (here and in _stream) is send.repeat(). Streamed: first relay then _stream via _attempt, retry/move to web on _empty, continuations rewrite to the same _Sent head and role. _Watch counts calls per choice and attempt. Non-streamed: include_usage, history=False, _drain under _while_connected, close in finally, retry empty once or raise UseWeb, drop_reasoning when disabled. Just before _json_response overwrite timing.tool_calls from all CodeAnswer.result() messages: it assembles only deltas and creates a new slot for each unindexed id. Tests: test_tool_counts.py, test_code_empty.py, test_stall_guard.py, test_file_parts.py, test_send_log.py."
hash: "span2:9309218b09e0fcc1"
written: "2026-12-23"
commit: "9b007ca"
by: "coder"
retired: true
reason: "replaced by coder, 2026-12-24"
retired_by: "coder"
retired_at: "2026-12-24"
---

---
file: "src/qwen_proxy/code/router.py"
symbol: "run"
ordinal: 0
kind: "how"
text: "CodeRoute.run inlines text files before carrying project instructions (instruction=: read once by code_moving for all accounts of a group; else project=, else project_id), building the gateway payload and deduping, then makes the turn's send_log.Send; the empty-reply retry (here and in _stream) is send.repeat(). `posting` goes through to CodeBackend._post. Streamed: first relay then _stream via _attempt, retry/move to web on _empty, continuations rewrite to the same _Sent head and role. _Watch counts calls per choice and attempt. Non-streamed: include_usage, history=False, _drain under _while_connected, close in finally, retry empty once or raise UseWeb, drop_reasoning when disabled. Just before _json_response overwrite timing.tool_calls from all CodeAnswer.result() messages: it assembles only deltas and creates a new slot for each unindexed id. Tests: test_tool_counts.py, test_code_empty.py, test_stall_guard.py, test_file_parts.py, test_send_log.py, test_code_moving.py."
hash: "span2:404b887476e3fd83"
written: "2026-12-24"
commit: "389bc71"
by: "coder"
---

---
file: "src/qwen_proxy/code/tab.py"
symbol: "devtools_port"
ordinal: 0
kind: "trap"
text: "Every test runs with conftest's autouse no_real_tabs, which replaces tab.devtools_port with `lambda: None` and webbrowser.open with a recorder returning False, so open_in_chrome normally returns \"none\" in tests and never touches 9222 or a real browser. tests/test_code_tab.py imports the real devtools_port before the fixture patches it and passes a FakeDevTools port explicitly. open_in_chrome uses Target.createTarget {newWindow: true} on the browser websocket from /json/version (never /json/new, which would hide the Qwen tab behind a new tab of its window) and skips a headless Chrome."
evidence: "`return cdp.DEFAULT_PORT if get_settings().browser else None`"
hash: "span2:46a947932b2e7376"
quote: "quote:001166df93ab2226"
written: "2026-12-17"
commit: "d970c62"
by: "coder"
---
