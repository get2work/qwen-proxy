# Several Qwen accounts

qwen-proxy can use more than one Qwen account. Then you can:

- send one project's work to one account and another project's work to another;
- choose the account for a single request;
- go on when one account is at a limit: another account of the same group takes the turn. That is [on by default](#moving-at-a-limit) and does nothing until a group has a second account;
- do all of it on the dashboard's **Accounts** page: add accounts, sign in, make groups, see limits, remove. Nothing needs a terminal or a restart. The commands stay as the second way.

Without added accounts nothing changes.

> **Using several accounts to get past limits may break Qwen's terms. Qwen could restrict or close any of them, the one you already use included.** qwen-proxy cannot tell you whether it is allowed for you. Nothing here hides that the accounts are used from the same computer. Try it first with an account you can afford to lose.

> **Not seen for real yet: a move at a limit, a move at a captcha, and Qwen Code with two logins.** On 24 December 2026 two real accounts were tried on a Mac. Both answered, also at the same time, and nothing was shared. A conversation moved from one account to the other with its file, picture, project instruction and history; its reason was `return` (going back to the first account), not a limit. The second account's closed Chrome was opened and was still signed in. Everything else is only tested against simulated accounts. Nobody has checked that two real accounts have separate limits, that a captcha or block on one leaves the other alone, or how Qwen reacts to the moves. [Live test with two real accounts](LIVE_TEST.md) leads you through trying it, step by step.

Words used here: the **default account** is the login qwen-proxy always had: the [Chrome it opens at its first start](../README.md#chrome-login-default) (or an API key) and, if you use it, one Qwen Code login. A **browser account** is a chat.qwen.ai login with its own Chrome. A **Qwen Code account** is a Qwen Code login. A **group** is a list of accounts that may stand in for each other.

## Set-up

You need qwen-proxy ([how to install it](#installing-and-the-same-in-a-terminal)), Chrome (or Chromium, Edge, Brave) and one Qwen login per account.

### On the dashboard

1. Open the dashboard (*Open dashboard* in the menu bar app, or <http://127.0.0.1:8090/ui>) and its **Accounts** page. If the default account is not signed in, click **Sign in** there first: its Chrome opens.
2. Click **Add account** and give it a name, for example `spare`. A new Chrome window opens, always on the computer that qwen-proxy runs on, also when you use the page from your phone.
3. Sign in there with the **other** Qwen login. The page says when Qwen confirmed it. Leave that window open, like the first one.
4. Let the account take over when the other one meets a limit. That puts both into one [group](#groups), the default account first, for every project that is in no group. If you do not want turns to move, [switch it off](#moving-at-a-limit) or make groups without it.

That is all: the next request can use it. Nothing is lost when you close the page while it waits. It waits for 10 minutes; after that, or after **Cancel**, the account stays added and is not used until somebody signs in: click **Sign in** on it. When you quit qwen-proxy it closes the Chromes that it opened. The sign-ins stay in them, and it opens a Chrome again when a request needs it.

If the page says that it is the same login as another account, you signed in with the wrong one: sign out in that window, sign in with the other login, and click **Sign in** again.

### Installing, and the same in a terminal

#### Mac

1. Install qwen-proxy, in a virtual environment you keep:

   ```sh
   python3 -m venv ~/qwen-proxy-venv
   source ~/qwen-proxy-venv/bin/activate
   pip install "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
   ```

2. Sign in the default account, then leave that Chrome window open:

   ```sh
   qwen-proxy warmup
   ```

3. Add a second account. A new Chrome window opens. Sign in there with the **other** Qwen login, and leave that window open too:

   ```sh
   qwen-proxy accounts add browser spare
   qwen-proxy accounts list
   ```

4. Put both in a group. The first one is used first. `rest` makes the group take every project that is in no group, and requests without a project:

   ```sh
   qwen-proxy accounts group add main
   qwen-proxy accounts group use main default spare
   qwen-proxy accounts group rest main
   ```

5. Start the server (restart it if it runs):

   ```sh
   qwen-proxy
   ```

   When one account is at a limit, the other one now takes the turn. If you do not want that, [switch it off](#moving-at-a-limit).

If you use the menu bar app, install it from the same environment ([how](../README.md#menu-bar-and-notification-area)) and restart it after a `config set`.

In a new Terminal window, type the `source` line again first, or `qwen-proxy` is not found. To update later, see [Updates](../README.md#updates).

#### Windows

The same steps, in PowerShell:

1. Install:

   ```powershell
   py -m venv $HOME\qwen-proxy-venv
   & $HOME\qwen-proxy-venv\Scripts\Activate.ps1
   pip install "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
   ```

2. `qwen-proxy warmup`, sign in, leave the window open.
3. `qwen-proxy accounts add browser spare`, sign in with the other login, leave the window open, then `qwen-proxy accounts list`.
4. Make the group:

   ```powershell
   qwen-proxy accounts group add main
   qwen-proxy accounts group use main default spare
   qwen-proxy accounts group rest main
   ```

5. Start `qwen-proxy` (restart it if it runs). When one account is at a limit, the other one now takes the turn. If you do not want that, [switch it off](#moving-at-a-limit).

In a new PowerShell window, type the `Activate.ps1` line again first.

### Qwen Code accounts

Only if you use the [Qwen Code route](../README.md#qwen-code-route). On the page: **Add account**, *Also use Qwen Code with it*, or **Sign in** on a Qwen Code account. The approval page opens in the Chrome of the browser account it belongs to, and the page shows the link and the code as well. The login needs a Plus or Pro plan.

In a terminal:

```sh
qwen-proxy accounts add code spare-code --link spare
qwen-proxy accounts login spare-code      # Qwen Code's device login, approved in the Chrome of "spare"
```

The linked browser account (`--link`) has the same Qwen login. Its weekly limit and projects are then used for both. The Qwen Code account belongs into the same group; in a terminal: `qwen-proxy accounts group use main default spare spare-code`.

### What the page does, and the commands

| On the Accounts page | Command | What it does |
|---|---|---|
| The cards | `accounts list` | Every account with its state. The command also says where its login is kept |
| **Add account** | `accounts add browser LABEL` | A free DevTools port and a new profile folder, then Chrome to sign in. In a terminal it waits, at most 10 minutes, until Qwen confirms the sign-in; Ctrl+C stops the waiting and keeps the account. `--profile PATH`, `--port N`, `--no-open` |
| **Add account**, with Qwen Code | `accounts add code LABEL` | A Qwen Code account. `--link ACCOUNT`, `--credentials PATH` |
| **Sign in** | `accounts login ID` | Opens the account's Chrome and waits in the same way, or runs the device login. `--no-browser` only prints the link |
| **Rename** | `accounts rename ID LABEL` | The id stays the same |
| The switch | `accounts enable ID`, `accounts disable ID` | A disabled account refuses requests |
| **New group**, **Edit**, the arrows | `accounts group ...` | Which accounts a project uses: see [Groups](#groups) |
| **Remove** | `accounts remove ID` | See [Undoing it](#undoing-it) |

`ID` is the id or the label. Both ways follow the same rules, and a running server uses every change at the next request.

Only the commands have `--profile`, `--port` and `--credentials`. Without a wish of your own you never need them: a new folder and a free port are always right, Chrome does not let another program drive the profile you use every day, and a folder of your own is never deleted by qwen-proxy.

While somebody signs in in an account's Chrome, requests for that account get a 401 that says so, and nothing is sent. The default account goes on, as it always does.

Each account needs a Qwen login of its own. The first login the proxy sees in an account's Chrome stays that account's. Another login there, or one that another account already has, is refused with an error. So is every request while Qwen does not say whose login it is.

## Groups

A group is a list of accounts, and the projects that use them. What a project sends goes only to accounts of its group, except when you [name an account yourself](#choosing-an-account).

On the Accounts page, **New group** and **Edit** set the accounts, their order and the projects. Letting an account take over puts it at the end of the default account's group, and makes that group when there is none.

In a terminal:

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
| `accounts group add NAME`, `accounts group remove NAME` | Accounts and chats stay. The projects of a removed group go to the `rest` group or the default account |
| `accounts group use NAME ACCOUNT...` | Sets the accounts and their order. `default` is both default logins, browser and Qwen Code |
| `accounts group drop ACCOUNT` | Takes an account out of its group |
| `accounts group projects NAME PROJECT...` | Sets the projects; none given clears them |
| `accounts group rest NAME` | The group also takes every project that is in no group, and requests without a project. `--off` ends that |

Rules:

- An account is in one group at most. So is a project.
- A browser account and its linked Qwen Code account are in the same group. So are the two default logins.
- A running server uses a change at the next request.

The Chrome of an account you switch off stays open until qwen-proxy stops.

**Which account answers.** The request's project is found as [always](../README.md#qwen-projects) (`X-Qwen-Project`, `model@project`, the prompt, `QWEN_PROJECT`). The first enabled account of its group answers, on every endpoint: web requests by the first browser account, `code/<model>` and Qwen Code turns by the first Qwen Code account.

- A **disabled or removed** first account gives the next one. If all are disabled the answer is a 403, and with none left a 400.
- A first account that is **not signed in** is an error (401) that says so. The next one does not take over. With moving on, a Qwen Code account that is not logged in is passed over instead ([more](#qwen-code)).
- An account outside the group, the default one included, never answers instead of one in it. For the same reason requests get a 503 when `accounts.json` [may have groups that cannot be read](#if-accountsjson-is-damaged).
- A request with a Qwen API key of its own is in no group.
- `X-Qwen-Group: NAME` picks a group for a request whose project is in none. For a project of another group it is a 409.
- A client that may not choose an account gets the default account if the project's group has it. Else, and for any `X-Qwen-Group`, it gets a 403 that does not say which groups there are.

**A project that already has chats** on an account outside its new group keeps them there: nothing is moved, copied or deleted. The command and the server's log say how many. The next turn of such a conversation starts a new chat in the group, with the history your client sends, so that history then also goes to the group's account. A request with the old `conversation_id` still goes on in the old chat.

## Choosing an account

Send its id or label in a header:

```sh
curl http://127.0.0.1:8090/v1/chat/completions -H "X-Qwen-Account: work" \
  -H "Content-Type: application/json" -d '{"messages": [{"role": "user", "content": "hi"}]}'
```

- Only a client on this computer or a [trusted WireGuard peer](../README.md#wireguard) may send it (else 403).
- **Two explicit choices win over the group:** `X-Qwen-Account`, and the `conversation_id` of a chat on another account. That request goes to that account, with what it sends, even when its project belongs to a group without it. Leave both out to stay in the group. With both `X-Qwen-Account` and `X-Qwen-Group`, the account must be in that group (else 409).
- An unknown account is a 400, a disabled one a 403, a wrong login a 409, a signed-out one a 401, one whose login Qwen does not say a 503. The default account never answers instead.
- A request with a Qwen API key of its own cannot name an account (409). `QWEN_API_KEY` belongs to the default account.
- A `conversation_id` stays on the account its chat was made on, with or without the header.
- `code/<model>` uses the Qwen Code account, or the one linked to the browser account you name.

## Moving at a limit

**On by default** for a group with a second enabled account. The next account takes the turn with the same model and the whole history your client sent. Without such a group nothing changes.

**To switch it off:** *Move at a limit* in the dashboard's Settings, or `qwen-proxy config set QWEN_PROXY_ROTATE 0`, then a restart. `qwen-proxy config unset QWEN_PROXY_ROTATE` brings the default back.

| Event | What the proxy does, with moving on | Setting | Default |
|---|---|---|---|
| Chat limit of the account | Moves the turn | `chat_limit` in `QWEN_PROXY_ROTATE_ON` | moves |
| One model's limit | Moves the turn, same model. When every account is out of it, a [backup model](../README.md#backup-models-and-refusals), if you set one, answers once, in the conversation's old chat | `model_limit` in `QWEN_PROXY_ROTATE_ON` | moves |
| Daily upload limit | Moves only when the turn would fail: a new PDF, Office file or image. Text goes into the prompt, as without a group | `upload_limit` in `QWEN_PROXY_ROTATE_ON` | moves |
| Qwen Code weekly limit used up (402) | Moves to the next Qwen Code account | `code_quota` in `QWEN_PROXY_ROTATE_ON` | moves |
| Qwen Code rate limit (429) | Error, or the web route, as without a group. Moves only if you add it | `code_rate` in `QWEN_PROXY_ROTATE_ON` | stays |
| Qwen Code's reserve reached, or weekly % not known | Turns that you did not ask for with a `code/` id move. A `code/` id may use the reserve | `QWEN_PROXY_ROTATE_RESERVE`, `QWEN_CODE_RESERVE` | `1`, `20` |
| Conversation too long for where it would go | Goes on there with a summary. [More](#what-is-kept) | `QWEN_PROXY_HANDOFF` | `auto`: on for a turn that can move |
| Every account of the group is out | One error with the time the first account is back (`Retry-After`): a 429 when at least one of them is at a limit, also when the others are blocked; a 503 when none is. A captcha that nobody solved on the conversation's own web account is told as a captcha (503) while Qwen Code is not at a limit too | | |
| Captcha that needs you | The request waits for you, as without a group. It moves only if you choose that. [More](#captchas-and-blocks) | `QWEN_PROXY_ROTATE_CAPTCHA` | `never` |
| Hard block (Qwen refuses this Chrome for a while) | Error, as without a group. Moves only if you add it. [More](#captchas-and-blocks) | `block` in `QWEN_PROXY_ROTATE_ON` | stays |
| Plain rate limit, stall, other Qwen error | No move. Retries and backup models work as without a group | | |

- **The next account's Chrome is started when it does not run**, once for all turns that need it, and never for a turn that could not go there anyway (limited, disabled, too long, a project it cannot carry) or for an account that is known to be signed out. A turn waits for it 60 seconds at most. A slower start goes on, and a later turn uses it. A start that failed is tried again after a minute.
- **Nobody is signed in there:** the turn does not go there, not even as a guest. **Sign in** on the Accounts page (or `qwen-proxy accounts login ID`) opens its Chrome: sign in and leave it open. With `QWEN_PROXY_AUTO_LOGIN=google` the proxy tries that first.
- **Many turns at once:** one of them goes to the next account first. The others wait for its first word (60 seconds at most), so an account that is limited too costs one message, not ten.
- **All waits of a request share one limit:** 240 seconds for an answer in one piece, 420 for a stream, of which at most 180 for you at a captcha; 60 are always kept for the move that may follow. The time Qwen takes to answer is not counted. When it is over, only an account that needs no waiting can still take the request; else it ends with the limit it met, and the message says for each account what kept it.
- **Only before anything of the reply reached your client**, reasoning and tool calls included. A limit in the middle of a reply is an error as before, and the next turn moves. A stream that so far sent only `: keep-alive` can still move, so its first chunk (the role) comes together with the reply.
- **The conversation stays on its new account** while the proxy runs, until 2 hours pass without a turn. Then it starts at the group's first account again. After a restart too: it starts on the first account, in a new chat with its whole history. The old chat stays in the old account.
- **An account that fails before the message is sent** (a new chat cannot be made, say) is passed over.
- **Least used first** (`QWEN_PROXY_ROTATE_ORDER=least_used`): a new conversation starts on the account that took the fewest messages for the same model in the last 24 hours, or since its last limit when that is over; on Qwen Code, for any model in 7 days. Refused ones do not count. Equal accounts stay in your order. The account must be ready: its Chrome runs, it is signed in, the project has the same files, the text fits. Else the next one is tried, and the group's first account is the last resort. None is started for the order alone. A conversation that exists ignores the order.
- **Going back** (`QWEN_PROXY_ROTATE_RETURN=1`): a conversation that moved returns to the group's first account with your next message, once no limit of that account is known any more and its Chrome runs. A limit without a reset time counts until another turn was answered there. Order and return work only while turns may move at all.
- **Changing a group counts at once:** an account you take out of the group or switch off while a request is under way is sent nothing more of it: no message, no question about its project, no request for a summary. When it is the account the request is on, the request ends with 403 `account_disabled`, which says what changed; asking again goes to the next account. When the request had left it already, it goes on with what was read of the project before; if nothing was, it stays with its limit error.
- **At most 8 messages are sent to the web chat per request**, over all accounts and with the summaries. When the next account got the message and fails with something that is no limit, you get that error: asking again can work.

### Qwen Code

- A limit that is already known costs no request: the account is passed over until the limit should be over.
- **An account that cannot be used is passed over**, the first one too: not logged in, signed in with another Qwen login than its own, or **not verified**, because Qwen did not say whose login it is. The log says so once.
- Once the first event of a stream went out, nothing moves. A reply that is not streamed can still move when it breaks off at a limit.
- **The conversation stays on its new account** as on the web, which also keeps its prompt cache. With `QWEN_PROXY_ROTATE_RETURN=1` it goes back to the group's first Qwen Code account with your next message once that one's limit is over, but never between a tool call and its result.
- **When every Qwen Code account is out**, `code/<model>` gets one 429 with the time the first is back. With `QWEN_CODE_MODE=prefer` or `fallback` other turns go on to the web accounts of the group, which move by themselves. When those are at a limit too, `Retry-After` is the earliest time of both.
- **`QWEN_CODE_MODE=fallback`** uses Qwen Code only while the conversation's own web account has a captcha or a block. With several web accounts that means: the other ones cannot take the turn either, because the settings do not let it move at a captcha or block, or because each has something in the way too.
- **The project's instruction** is read once, from the group's first web account, and every Qwen Code account gets the same one, also one without a linked browser account. While that web account has a captcha or a block, or was switched off, the instruction it was read with last is used. Without one the turn goes without it, and the log and the dashboard's row say so. Project files are not carried, as always.
- A failure that is no limit (a 5xx, a refused request) does not move: `code/` gets the error, other turns go to the web.
- Qwen Code turns are not paced and are not among the 8 messages. A request asks each account once at most.
- A request that has waited 4 minutes (streamed: 7) asks no further account. Neither the time Qwen Code takes to answer nor what it had the request for is taken from the web accounts' time.
- An account that is taken out of the group or disabled while a turn waits gets nothing any more.
- A conversation that was on Qwen Code so far goes to the web with its whole history, or [with a summary](#what-is-kept) when that is too long for the first web account. When there can be none, nothing is sent there: the answer is the limit of the account that is back first, or, when no time is known, a 400 that says it is too long.

**A group with one usable Qwen Code account** has nowhere to move a Qwen Code turn: it runs as without a group, login problems included. These still follow the group:

- With two or more web accounts, `fallback` looks at those, not at the linked one.
- With two or more web accounts, a conversation that Qwen Code cannot take now is measured, with its project's instruction, before it goes to the first of them, as in the last point above. Without a summary (`QWEN_PROXY_HANDOFF=off`) one that is too long gets the 429, where without a group it would be sent all the same. When all web accounts are at their limits, `Retry-After` counts the Qwen Code account too.
- In a group without any browser account, a `prefer` turn gets the 429 with the time Qwen Code is back, also with `QWEN_PROXY_ROTATE=0`.

### Captchas and blocks

**Off by default:** with `QWEN_PROXY_ROTATE_CAPTCHA=never` a request waits for you at a captcha, as it always did.

- **`wait`** (the one to pick): requests behind the same captcha share one wait, at most 3 minutes from when it appeared. If you solve it in time they go on in their chats. If not they move, and later requests move at once until it is solved.
- **`now`**: requests move at once.
- **The captcha is always yours to solve.** It stays open in its account's Chrome, and `/health` and the dashboard show it until it is solved, also after the 3 minutes. The alert on your phone opens that account's page. For the same captcha it goes out once in 3 minutes, however often clients ask again; one that did not get through is sent again. The sound stops after the 3 minutes.
- **Nobody else can take a later request** (the other account is at its limit, say): it waits for you at that captcha, and you are led there again: its window comes forward, the sound goes on while somebody waits, and one more alert goes to your phone, for all requests that wait together. When clients give up and come back, the sound goes on again; the window and the alert come again after another 3 minutes, and the window also when another account's came forward meanwhile.
- If two accounts need you, the second window comes to the front once the first is done or its 3 minutes are over; a click on the dashboard brings either one at once.
- With no other account to go to, a request waits for you in both settings. So does one that may not move (`X-Qwen-Account`, a group with one account, no group); its captcha is no longer shown once it gave up.
- **A message that Qwen may already have does not move**, or it could be answered twice. That is so when a captcha comes up while Qwen has the message but has not begun to answer. The request waits for you as before; when it fails and your client asks again, that one moves.
- **`block`** in `QWEN_PROXY_ROTATE_ON` moves requests away from an account that Qwen has blocked for a while.
- **Two accounts within 10 minutes:** if a second account meets a captcha or a block too, it is probably your computer or its network. Then no request moves because of one for 10 minutes, on any account. The log, `/health` (`rotation.breaker`) and the error say so. Limits still move. A captcha that you solved does not count. Each running proxy counts for itself and only until it stops.
- A project goes along only if the proxy has read its instruction and file list before the captcha. With these settings on it does so at the project's first request and every 10 minutes.

## What never moves

- A request that names an account (`X-Qwen-Account`).
- A request with a `conversation_id` or `parent_id`, or Qwen `files` ids. They belong to one login.
- A request with its own Qwen API key.
- A request in no group, or from a client that may not choose an account.
- Images, video, speech and `/v1/completions`.
- Chat types other than plain chat and search.
- A reply that has already started.
- With `QWEN_PROJECT_ID` set, nothing moves: the id belongs to one login. Use project names.

## What is kept

**When a conversation moves**, the next account gets a new Qwen chat with:

- the whole history your client sent, with the same model, tools and thinking mode;
- the files you sent, uploaded again. If one cannot be, the turn does not go there;
- the project, found by name or created with the same instruction. A project there with no instruction gets yours. One with another instruction stays as you set it up, and your instruction goes along as system text, once per chat.

Not kept: the old Qwen chat itself (it stays in the old account), that account's memory and settings, and Qwen Code's prompt cache.

**Project files are not copied.** Every file must already be in the other account's project, with the same name and size. If one is missing, or the files cannot be read, the turn does not go there: Qwen would answer without them. The log says so once.

**A conversation that is too long** for where it would go is carried on there with a summary (`QWEN_PROXY_HANDOFF`: `auto`, the default, does it for turns that have another account to go to). The new chat gets the system text, your first task and your open question as you wrote them, a summary of the earlier part, and the latest messages word for word with their tool calls and results. Files of the summarized part are attached again.

- The whole history goes whenever a chat there can hold it.
- When only the model is limited, another model of the old account writes the summary in the old chat, which still holds everything: with qwen4-max used up, qwen3.8-max summarizes and qwen4-max of the next account goes on. Only the model you asked for, your backup models and qwen3.8-max are asked.
- When the whole old account is limited, or the conversation comes from Qwen Code, the next account writes it itself, from pieces that each fit it. Each piece is a chat of its own there, titled "Handoff summary 1 of 2"; **these chats stay in that account's history**.
- A conversation that has a summary already takes that one along, and nothing is asked. The next turns go on in the new chat without another one.
- Summaries take at most half of the messages the request has left, and at most 3 minutes. A reply in which the model refuses to write one is not used. One that lists five or more files, numbers or settings, spread over at least three lines, still passes for a summary. A real summary that opens with something its writer "cannot" do and has its facts on fewer lines is taken for a refusal.
- Without a usable summary the turn does not move: you get the limit error.
- When a captcha appears while a summary is written, that account is asked nothing more for this request: the next account writes it, or you get the captcha error (503) if no other can.
- Kept summaries are in memory. After a restart, or 2 hours without a turn, the conversation starts at the group's first account again, with a new summary if that one cannot take the whole.

`QWEN_PROXY_HANDOFF=off` turns this off. Set to `summarize` it also works without a second account, for a [backup model](../README.md#backup-models-and-refusals) with a smaller context window. It needs [chat reuse](../README.md#chat-reuse).

## How to see it

- **Dashboard** (`/ui`): the *Accounts* page shows every account with its state and limits, the groups and the latest moves. The details of a request name its account, and *Moved* says from which account to which, and why. Filter for "moved".
- **`/health`**: `accounts`, and `rotation` when moving is on and a group has a second enabled account. `rotation` also says what goes on now: Chromes being started, captchas that wait, the 10 minutes after two of them. Only for this computer and trusted WireGuard peers. For anybody else the dashboard leaves the added accounts out everywhere, shows of an error only its code, and does not show the log once accounts were added: a line can name one.
- **The reply**: the `X-Qwen-Account` header and the `qwen_account` field name the account by id when a group was used. In a stream the header names the account at the start, the last chunk the one that answered. A reply of Qwen Code has the header only.
- **Log**: one line at the start that names the groups in which turns move, and one line per move.
- **Terminal**: `qwen-proxy accounts list`; `qwen-proxy usage history`, where the send that moved is a `move` and one that asked for a summary a `summary`.

A move is listed when the turn goes out to the other account. One that was only looked at is none; one whose Qwen Code login the gateway then refuses is. Emails and tokens are never shown.

## Problems and fixes

| What you see | Fix |
|---|---|
| Nothing moves | Check: `QWEN_PROXY_ROTATE` is not `0` (`qwen-proxy config list`). If you did not set that yourself, the first version of the [live test](LIVE_TEST.md) left it so: `qwen-proxy config unset QWEN_PROXY_ROTATE`, then restart. The group has a second enabled account; the request's project is in that group (or the group is `rest`); the request is not in [What never moves](#what-never-moves); the other account is signed in; its project has the same files |
| 401 `account_not_signed_in` | Nobody is signed in there, or Qwen says that the sign-in is no longer valid. **Sign in** on the Accounts page, or `qwen-proxy accounts login ID`; leave the window open. It also says so while somebody is signing in there |
| 503 `account_login_unchecked` | Qwen could not be asked whose login it is, or gave no usable answer; the message has the HTTP status. Your sign-in may be fine: try again. If the log says the same of the default account, the check itself fails: update qwen-proxy |
| 409 `account_wrong_login` | The Chrome or Code login is another Qwen login than the account's. Sign in with the right one, or remove the account and add it again |
| A `--link`ed pair is refused | The two logins differ. The one seen second is refused: remove the wrong one and add it again |
| 403 `account_disabled` | Switch it on on the Accounts page, or `qwen-proxy accounts enable ID` |
| 400 `unknown_account`, `unknown_group` | Look at the names on the Accounts page, or `accounts list` and `accounts group list` |
| 400 `account_error` | The message says what does not fit, for example a conversation that is too long for every account |
| 409 `account_conflict` | The request mixes things of two accounts or groups (a chat, project, API key). Drop one |
| 403 `account_forbidden` | Only this computer and trusted WireGuard peers may choose an account or group |
| 503 `accounts_unreadable` | See [If `accounts.json` is damaged](#if-accountsjson-is-damaged) |
| Qwen Code account is "unverified" | **Sign in** on it, or `qwen-proxy accounts login ID`. Until Qwen says whose login it is, `code/<model>` works, but the linked account's weekly limit and project instructions are not used, and turns that can move pass the account over |
| "project ... lacks its files on account ..." in the log | Add the same files to that project on the other account |
| A disabled account's Chrome is still open, or that of one removed with the command | It gets no more requests. Quit that Chrome yourself. **Remove** on the page closes it |
| "Another program uses port ..." when you sign in | Something else on that computer took the account's port. Close it, or remove the account and add it again: it gets a free port |
| "Chrome closed again at once" when you sign in | Another Chrome has the account's profile open, without the door that qwen-proxy uses. Quit it and click **Sign in** again |
| Chrome opened behind other windows | Click **Sign in** again: it only brings the window to the front |

## Undoing it

On the dashboard:

1. Stop moving: switch off *Move at a limit* in Settings. Groups still decide which account answers.
2. Drop the groups: **Delete** on each, on the Accounts page.
3. Remove an added account: **Remove** on it. You choose whether its Chrome profile (or its Qwen Code login, which is then also ended at Qwen) is deleted and its chats leave the list here. Its Chrome is closed first. With the last added account its groups go too, except when one of them still does something: a group without the default account keeps its projects off it, and a group without a project is there for requests that name it. While the account answers a request it is not removed: wait, or stop the program that asks.

In a terminal:

1. `qwen-proxy config set QWEN_PROXY_ROTATE 0`, then restart.
2. `qwen-proxy accounts group remove NAME` for each group.
3. Close the account's Chrome, then:

   ```sh
   qwen-proxy accounts remove spare --delete-profile --forget-chats
   qwen-proxy accounts remove spare-code --delete-credentials
   ```

   `remove` forgets the account, takes it out of its group and says what it leaves. `--delete-profile`, `--delete-credentials` (also revokes the login) and `--forget-chats` delete more. Only the folder or file that qwen-proxy made for this account is ever deleted. With a path of your own nothing is removed, and you are told why.

Removing does not delete anything at Qwen. Chats, and projects that a move created, stay in that account. To delete its chats there, do it before you remove it (dashboard, **Qwen chats**, choose the account); after that only on chat.qwen.ai. The same applies if qwen-proxy didn't confirm the original login when it created a chat. **Forget** removes the record here, not the chat at Qwen. The record of sends (`sends.db`) keeps its rows for that account.

## Technical details

### Per account

Each account has its own Chrome (started at its sign-in or first request; when the proxy ends, it closes the ones it started), limits, captchas and blocks, automatic log-in, model list, projects, chat reuse, sending pace, and its own record of refused Qwen Code cache markers. A captcha or limit on one does not stop another.

`QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MIN_INTERVAL`, `QWEN_PROXY_NEWCHAT_JITTER` and `QWEN_PROXY_MAX_PER_MINUTE` count per account. `QWEN_PROXY_ACCOUNT_GAP` (0.5 s) is the least time between web chats of two different accounts.

### On a Mac

- macOS may ask whether qwen-proxy or your terminal may control **System Events**. Allow or refuse it: it is only the second way to bring an account's Chrome to the front, for when macOS ignored the first. You can change it in **System Settings > Privacy & Security > Automation**.
- **Qwen Code login:** the approval page opens only in the Chrome of the linked browser account, or for the default login in the default one. If that Chrome is not running, or the account has no link, nothing opens: macOS would hand the link to any running Chrome, and the login signed in there would approve it. Open the printed link where you are signed in as that account, or in a private window.
- macOS can slow down a Chrome whose window is covered (App Nap), and qwen-proxy does not switch that off. If replies stall, keep that window partly visible.
- Bringing the right Chrome to the front has so far been tested only against stand-ins for macOS.

### Not per account yet

- The dashboard's Accounts page, the estimate in its Usage dialog, the captcha banner, the verification page, the request details and the Qwen chats tab cover every account. The rest of the dashboard, `qwen-proxy usage` (except `usage history`), `doctor` and the command `qwen-proxy chats` work on the default account only.
- `QWEN_PROXY_AUTO_LOGIN=password` is for the default account. `google` works for all.
- `QWEN_PROJECT_ID` names a project of one login. In a group whose first account is another login it is a 400.
- With `QWEN_PROXY_ROTATE=0`, or with one browser account in the group, `QWEN_CODE_MODE=fallback` looks at the captcha of the browser account linked to the Qwen Code account, not at the group's first browser account.
- Qwen file objects that a client sends itself (`files`) are not traced to the account they were uploaded with.
- The refusal and backup-model counters are shared.
- A Qwen Code login is compared with the other added accounts, not with the default Qwen Code login.

### Changes by hand

- A changed port or profile needs a restart (these can only be changed by editing the file), as does a changed credentials path.
- `accounts login` makes no new credentials file at a relative path other than the account's own. Use `--credentials PATH` for one of your own.
- Two changes at once, by commands or the page, wait for each other, up to 10 seconds.
- A Qwen Code login is checked at the login, and again at the server's first use.
- `QWEN_BROWSER_HEADLESS=1`: a sign-in needs a window, so the Chrome is opened with one, or closed and opened again when it runs without. It keeps the window until the next restart.
- An older qwen-proxy refuses an `accounts.json` with groups and turns the added accounts off.

### Where things are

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
