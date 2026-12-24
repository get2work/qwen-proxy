# Several Qwen accounts

qwen-proxy always has one login per route: the Chrome of [`warmup`](../README.md#chrome-login-default) (or an API key) and, if you use it, one Qwen Code login. That is the **default account**. You can add more, and choose one per request.

> **Using several accounts may be against Qwen's terms, and Qwen could restrict or close any of them, the default one included.** qwen-proxy cannot tell you whether it is allowed for you. Nothing here hides that the accounts are used from the same computer.

A request runs on the account it names, else on the first account of its project's [group](#groups), else on the default one. When that account is at a limit, the request fails as it does with one account, unless you turn on [moving at a limit](#moving-at-a-limit). Without added accounts nothing changes.

## Adding an account

```sh
qwen-proxy accounts add browser work     # opens a new Chrome window: sign in to chat.qwen.ai there
qwen-proxy accounts add code work-code --link work
qwen-proxy accounts login work-code      # Qwen Code's device login, approved in the Chrome of "work"
qwen-proxy accounts list
```

Each account needs a Qwen login of its own. The first login the proxy sees in an account's Chrome stays that account's; another login there, or one that another account already has, is refused with an error. `--link` names the browser account that has the same Qwen login as the Qwen Code account; its weekly limit and projects are then used for both. If the two turn out to be different logins, the one seen second is refused: remove the wrong one and add it again.

| Command | What it does |
|---|---|
| `accounts list` | Every account, its id, and where its login is kept |
| `accounts add browser LABEL` | A free DevTools port and a new profile folder, then Chrome to sign in. `--profile PATH`, `--port N`, `--no-open` |
| `accounts add code LABEL` | A Qwen Code account. `--link ACCOUNT`, `--credentials PATH` |
| `accounts login ID` | Opens the account's Chrome, or runs the device login. `--no-browser` only prints the link |
| `accounts rename ID LABEL` | The id stays the same |
| `accounts enable ID`, `accounts disable ID` | A disabled account refuses requests |
| `accounts group ...` | Which accounts a project uses: see [Groups](#groups) |
| `accounts remove ID` | Forgets the account, takes it out of its group and says what it leaves. `--delete-profile`, `--delete-credentials` (also revokes the login) and `--forget-chats` delete more. Only the folder or file that qwen-proxy made for this account is ever deleted; with a path of your own nothing is removed, and you are told why |

`ID` is the id or the label. Two commands at once wait for each other, up to 10 seconds. A running server sees added, renamed, disabled and removed accounts at the next request, but:

- **A changed port or profile needs a restart** (these can only be changed by editing the file), as does a changed credentials path. `accounts login` makes no new credentials file at a relative path other than the account's own; use `--credentials PATH` for one of your own.
- **The Chrome of a removed or disabled account stays open until the proxy stops**, if the proxy started it. It gets no more requests; you can close its window yourself.

A Qwen Code login is **unverified** until Qwen said whose it is: `accounts list` and `/health` show it. The login command checks it, and the server checks it again at its first use. While it is unverified, `code/<model>` works, but the linked browser account's weekly limit and project instructions are not used.

## Choosing one

Send its id or label in a header:

```sh
curl http://127.0.0.1:8090/v1/chat/completions -H "X-Qwen-Account: work" \
  -H "Content-Type: application/json" -d '{"messages": [{"role": "user", "content": "hi"}]}'
```

- Only a client on this computer or a [trusted WireGuard peer](../README.md#wireguard) may send it (else 403).
- An unknown account is a 400, a disabled one a 403, a wrong login a 409, a signed-out one a 401. The default account never answers instead.
- A request with a Qwen API key of its own cannot name an account (409). `QWEN_API_KEY` belongs to the default account.
- A `conversation_id` stays on the account its chat was made on, with or without the header.
- `code/<model>` uses the Qwen Code account, or the one linked to the browser account you name.

## Groups

A group is a list of accounts that may stand in for each other, and the projects that use them. What a project sends goes only to accounts of its group.

```sh
qwen-proxy accounts group add office
qwen-proxy accounts group use office work home work-code   # the first one is used first
qwen-proxy accounts group projects office app site
qwen-proxy accounts group add private
qwen-proxy accounts group use private default
qwen-proxy accounts group rest private                     # everything else
```

| Command | What it does |
|---|---|
| `accounts group list` | Every group with its accounts, in order, and its projects |
| `accounts group add NAME`, `accounts group remove NAME` | Accounts and chats stay; the projects of a removed group go to the `rest` group or the default account |
| `accounts group use NAME ACCOUNT...` | Sets the accounts and their order. `default` is both default logins, browser and Qwen Code |
| `accounts group drop ACCOUNT` | Takes an account out of its group |
| `accounts group projects NAME PROJECT...` | Sets the projects; none given clears them |
| `accounts group rest NAME` | The group also takes every project that is in no group, and requests without a project. `--off` ends that |

An account and a project are in one group at most, and a browser account and its linked Qwen Code account in the same one (so are the two default logins). A running server uses a change at the next request.

**Which account answers.** The request's project is found as [always](../README.md#qwen-projects) (`X-Qwen-Project`, `model@project`, the prompt, `QWEN_PROJECT`), and the first enabled account of its group answers. On every endpoint: web requests by the first browser account, `code/<model>` and Qwen Code turns by the first Qwen Code account.

- A **disabled or removed** first account gives the next one. If all are disabled the answer is a 403, and with none left a 400.
- A first account that is **not signed in** is an error (401) that says so. The next one does not take over yet.
- An account outside the group, the default one included, never answers instead of one in it. For the same reason requests get a 503 when `accounts.json` [may have groups that cannot be read](#if-accountsjson-is-damaged).
- **Two explicit choices win over the group:** `X-Qwen-Account`, and the `conversation_id` of a chat on another account. That request then goes to that account, with what it sends, even when its project belongs to a group without it. Leave both out to stay in the group.
- A request with a Qwen API key of its own is in no group.
- `X-Qwen-Group: NAME` picks a group for a request whose project is in none; for a project of another group it is a 409.
- A client that may not choose an account gets the default account if the project's group has it. Else, and for any `X-Qwen-Group`, it gets a 403 that does not say which groups there are.

**A project that already has chats** on an account outside its new group keeps them there: nothing is moved, copied or deleted. The command and the server's log say how many. The next turn of such a conversation starts a new chat in the group, with the history the client sends, so that history then also goes to the group's account. A request with the old `conversation_id` still goes on in the old chat.

An older qwen-proxy refuses an `accounts.json` with groups and turns the added accounts off.

### Moving at a limit

**Off by default.** With `QWEN_PROXY_ROTATE=1` a web chat turn that meets a limit goes to the next account of its group, with the same model and the whole history the client sent.

| Limit | What happens |
|---|---|
| Chat limit | The turn moves |
| One model's limit | The turn moves. When every account is out of the model, a [backup model](../README.md#backup-models-and-refusals) answers once, in the conversation's old chat |
| Upload limit | The turn moves only when it would fail: a new PDF, Office file or image. Text goes into the prompt, as without a group |

- **Only to an account whose Chrome already runs and is signed in.** None is started or signed in for it; one that is not running is looked for again after a minute.
- **Only before anything of the reply went out**, reasoning and tool calls included. A stream that so far sent nothing but `: keep-alive` can still move, so such a stream gets its first chunk (the role) only together with the reply. A limit in the middle of a reply is an error as before, and the next turn moves.
- **The conversation stays on its new account** while the proxy runs and for 2 hours without a turn; then it starts at the group's first account again. After a restart a moved conversation also starts on the first account, in a new chat with its whole history, so nothing is lost. Its old chat is kept in the old account.
- **Files the client sent are uploaded again.** If one cannot be, or everything that would be sent (system prompt, tools, history and the project's instruction) is too long for the other account's model, the turn does not go there.
- **Projects** are found by name on the other account, or created there with the same instruction. If the one there has no instruction, it gets the first one's. If it has another, that one stays as you set it up, and the conversation brings its first project's instruction along as system text, once per chat; Qwen then sees both. `moves` says what was done.
- **Project files** are not copied. Every file must be in the other account's project too, with the same name and size, or the turn does not go there and the log says so once: Qwen would answer without them. The same goes when the files cannot be read. `QWEN_PROJECT_ID` belongs to one login, so with it nothing moves.
- **These never move:** requests that name an account, a `conversation_id` or a `parent_id`, that bring their own API key or Qwen `files`, that are in no group, or come from a client that may not choose an account; images, video, speech, `/v1/completions`, and chat types other than `t2t` and `search`.
- **An account that fails before the message is sent** (a new chat cannot be made, say) is passed over, and the next one, the backup model or the limit error follows.
- **At most 8 messages are sent to Qwen per request**, over all accounts. When all are at a limit, the answer is one 429 with the time the first of them is back in `Retry-After`. When the other account got the message and fails with something that is no limit, you get that error: asking again can work.

What you see: `X-Qwen-Account` and `qwen_account` in the reply name the account by id (in a stream the header is the account at its start, the last chunk the one that answered), the dashboard's request row has `moves`, the log one line per move, `/health` has `rotation`, and `usage history` records the send as `move`.

**Not yet:** moves at a captcha (off by default even then: `QWEN_PROXY_ROTATE_CAPTCHA=never`) or a block, starting a Chrome, Qwen Code turns, conversations that only fit as a summary, and the settings `QWEN_PROXY_ROTATE_CAPTCHA`, `_ORDER`, `_RETURN` and `_RESERVE`. When many turns meet a limit at once, each tries the next account by itself.

`/health` lists the accounts under `accounts` (this and `rotation` only for callers on this computer and trusted WireGuard peers), and the dashboard's request log and the timing line show which one a request used, by id and label. Emails and tokens are never shown.

## Where things are

Everything is in the config folder (`~/.qwen-proxy`, or the folder of `QWEN_PROXY_CONFIG`):

| Path | Content |
|---|---|
| `accounts.json` | Ids, labels, ports, paths and groups. No password, token or email |
| `accounts/<id>/browser-profile` | The Chrome profile, **signed in to Qwen** |
| `accounts/<id>/credentials.json` | A Qwen Code login |
| `accounts/<id>/login.json` | A fingerprint of which login the account is |
| `chats.json` | The chats of all accounts, each with its account's id |
| `sends.db` | [What was sent and which limits were met](../README.md#what-qwen-proxy-sent), each row with its account's id |

Each path must be the account's own: one that is, holds or lies in another account's folder is refused, and so is anything else in `accounts/` (a removed account's folder too: move it out to use it again).

### If `accounts.json` is damaged

The added accounts are refused with the reason. The default account goes on only when the file surely has no [groups](#groups), for example when just one account in it is wrong. Otherwise requests that name no account get a 503 (`accounts_unreadable`) that names the file and the problem, **also when you never made a group**: the file does not parse or is empty, is not an object with `"version": 1`, has a field twice, has a field that looks like a misspelt one (`Groups`, `group`), or has groups with a mistake in them.

- Fix the file, or delete it to go on without added accounts. No file means no accounts.
- While a command is just replacing the file, Windows can refuse to open it for a moment: a request then waits up to 0.7 s before it gets the 503.
- While the server runs it remembers that the file had groups: if it disappears, requests get the 503 until it is back or you restart. After a restart a missing file counts as no accounts.
- Other fields qwen-proxy does not know are kept as they are.

## What stays separate

Each account has its own Chrome (started at its first request, closed by the proxy only if the proxy started it), limits, captchas and blocks, automatic log-in, model list, projects, chat reuse and sending pace. A captcha or limit on one does not stop another.

`QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MIN_INTERVAL`, `QWEN_PROXY_NEWCHAT_JITTER` and `QWEN_PROXY_MAX_PER_MINUTE` count per account. `QWEN_PROXY_ACCOUNT_GAP` (0.5 s) is the least time between web chats of two different accounts.

### On a Mac

- macOS may ask whether qwen-proxy or your terminal may control **System Events**. Allow or refuse it: it is only the second way to bring an account's Chrome to the front, for when macOS ignored the first. You can change it in **System Settings > Privacy & Security > Automation**.
- **Qwen Code login:** the approval page opens only in the Chrome of the linked browser account, or for the default login in the default one. If that Chrome is not running, or the account has no link, nothing opens: macOS would hand the link to any running Chrome, and the login signed in there would approve it. Open the printed link where you are signed in as that account, or in a private window.
- macOS can slow down a Chrome whose window is covered (App Nap), and qwen-proxy does not switch that off. If replies stall, keep that window partly visible.
- Bringing the right Chrome to the front has so far been tested only against stand-ins for macOS.

## Not per account yet

- The dashboard (except its captcha banner and verification page), `qwen-proxy usage` (except `usage history`, which lists every account), `doctor` and `chats` (with its prune and delete) work on the default account only.
- `QWEN_PROXY_AUTO_LOGIN=password` is for the default account; `google` works for all.
- `QWEN_PROJECT_ID` names a project of one login; use project names instead. In a group whose first account is another login it is a 400.
- `QWEN_CODE_MODE=fallback` looks at the captcha of the browser account linked to the Qwen Code account, not at the group's first browser account.
- Qwen file objects that a client sends itself (`files`) are not traced to the account they were uploaded with.
- The refusal and backup-model counters are shared.
- A Qwen Code login is compared with the other added accounts, not with the default Qwen Code login.
