# Several Qwen accounts

qwen-proxy always has one login per route: the Chrome of [`warmup`](../README.md#chrome-login-default) (or an API key) and, if you use it, one Qwen Code login. That is the **default account**. You can add more, and choose one per request.

> **Using several accounts may be against Qwen's terms, and Qwen could restrict or close any of them, the default one included.** qwen-proxy cannot tell you whether it is allowed for you. Nothing here hides that the accounts are used from the same computer.

A request runs on the account it names, else on the first account of its project's [group](#groups), else on the default one. **Requests do not move between accounts by themselves yet:** when that account is at a limit, the request fails as it does with one account. Without added accounts nothing changes.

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

**For later.** The `QWEN_PROXY_ROTATE` settings say how a turn will go to the next account of the group at a limit: which limits count, what happens at a captcha that needs you (move at once, wait first, or never), and in which order. Each account is asked once for the model; when all are out of it, a [backup model](../README.md#backup-models-and-refusals) may answer on the conversation's own account. They can be set, but **automatic moves are not active yet and they change nothing.**

`/health` lists the accounts under `accounts`, and the dashboard's request log and the timing line show which one a request used, by id and label. Emails and tokens are never shown.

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

## Not per account yet

- The dashboard, `qwen-proxy usage` (except `usage history`, which lists every account), `doctor` and `chats` (with its prune and delete) work on the default account only.
- `QWEN_PROXY_AUTO_LOGIN=password` is for the default account; `google` works for all.
- `QWEN_PROJECT_ID` names a project of one login; use project names instead. In a group whose first account is another login it is a 400.
- `QWEN_CODE_MODE=fallback` looks at the captcha of the browser account linked to the Qwen Code account, not at the group's first browser account.
- Qwen file objects that a client sends itself (`files`) are not traced to the account they were uploaded with.
- The refusal and backup-model counters are shared.
- A Qwen Code login is compared with the other added accounts, not with the default Qwen Code login.
