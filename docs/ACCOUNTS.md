# Several Qwen accounts

qwen-proxy always has one login per route: the Chrome of [`warmup`](../README.md#chrome-login-default) (or an API key) and, if you use it, one Qwen Code login. That is the **default account**. You can add more, and choose one per request.

> **Using several accounts may be against Qwen's terms, and Qwen could restrict or close any of them, the default one included.** qwen-proxy cannot tell you whether it is allowed for you. Nothing here hides that the accounts are used from the same computer.

There is no automatic rotation and no hand-over between accounts: a request runs on the account it names, or on the default one. Without added accounts nothing changes.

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
| `accounts remove ID` | Forgets the account and says what it leaves. `--delete-profile`, `--delete-credentials` (also revokes the login) and `--forget-chats` delete more. Only the folder or file that qwen-proxy made for this account is ever deleted; with a path of your own nothing is removed, and you are told why |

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

`/health` lists the accounts under `accounts`, and the dashboard's request log and the timing line show which one a request used, by id and label. Emails and tokens are never shown.

## Where things are

Everything is in the config folder (`~/.qwen-proxy`, or the folder of `QWEN_PROXY_CONFIG`):

| Path | Content |
|---|---|
| `accounts.json` | Ids, labels, ports and paths. No password, token or email |
| `accounts/<id>/browser-profile` | The Chrome profile, **signed in to Qwen** |
| `accounts/<id>/credentials.json` | A Qwen Code login |
| `accounts/<id>/login.json` | A fingerprint of which login the account is |
| `chats.json` | The chats of all accounts, each with its account's id |
| `sends.db` | [What was sent and which limits were met](../README.md#what-qwen-proxy-sent), each row with its account's id |

Each path must be the account's own: one that is, holds or lies in another account's folder is refused, and so is anything else in `accounts/` (a removed account's folder too: move it out to use it again).

If `accounts.json` is damaged, the added accounts are refused with the reason and the default account goes on.

## What stays separate

Each account has its own Chrome (started at its first request, closed by the proxy only if the proxy started it), limits, captchas and blocks, automatic log-in, model list, projects, chat reuse and sending pace. A captcha or limit on one does not stop another.

`QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MIN_INTERVAL`, `QWEN_PROXY_NEWCHAT_JITTER` and `QWEN_PROXY_MAX_PER_MINUTE` count per account. `QWEN_PROXY_ACCOUNT_GAP` (0.5 s) is the least time between web chats of two different accounts.

## Not per account yet

- The dashboard, `qwen-proxy usage` (except `usage history`, which lists every account), `doctor` and `chats` (with its prune and delete) work on the default account only.
- `QWEN_PROXY_AUTO_LOGIN=password` is for the default account; `google` works for all.
- `QWEN_PROJECT_ID` names a project of one login; use project names instead.
- Qwen file objects that a client sends itself (`files`) are not traced to the account they were uploaded with.
- The refusal and backup-model counters are shared.
- A Qwen Code login is compared with the other added accounts, not with the default Qwen Code login.
