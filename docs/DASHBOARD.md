# Dashboard API

The page at `/ui` (files in `src/qwen_proxy/server/ui/`) talks only to the routes below, all served by
`src/qwen_proxy/server/dashboard.py`. This file describes what the server actually does; where that differs
from the first contract (`_scratch/dashboard/CONTRACT.md`), the difference is marked **(deviation)**.

## The page

Plain HTML, CSS and ES modules in `ui/` (no build step, no CDN, nothing fetched from outside): `index.html`,
`assets/tokens.css` (type, spacing and the light and dark palettes), `assets/app.css`, `assets/app.js` (navigation,
heartbeat, banners, shortcuts) and one module per tab. Every value from the server or from a model goes into the
page as text (`textContent` or text nodes); nothing sets `innerHTML`.

- **Navigation.** A rail on the left groups the tabs: *Monitor* (Overview, Chat, Requests, Logs) and *Configure*
  (Accounts, Projects, Qwen chats, MCP, Models, Settings). The open tab is in the URL hash (`/ui#requests`), so a reload or a
  bookmark comes back to it. Below 900 px the rail becomes a bar across the top whose tabs scroll sideways (below 820 px
  only the open tab keeps its name beside its icon). The top bar shows the usage strip (Agent limit, chat limit, reset cards) and the
  update notice on every tab; the captcha and "not responding" banners sit under it.
- **[Verification from a phone](../README.md#verification-from-a-phone).** The banner's **Verification page** link
  opens `/ui#verify`. This status-only view shares the dashboard's access, status polling and browser controls.
  It shows **Recheck proxy tab** only during a local cooldown. Refreshing status never resends a request.
  `/ui#verify/<account id>` is the page of one added account. It stays with that account while others get a captcha, says
  when it is solved, and then offers the next one that waits. `/ui#verify` is the default account's page; while that one
  needs nothing it shows whichever account does. So it is for an unknown id and for a viewer that is not shown the
  added accounts. *Get an alert on your phone next time* opens **Settings → Phone & WireGuard**. The verification page itself
  never asks for the topic.
- **Accounts.** The browser and [Qwen Code accounts](ACCOUNTS.md) with their state, group and current limits; the groups with their
  accounts in order of use and their projects; what moves a turn at a limit, or that no group has a second account that is on; and the
  latest moves. *New group*, *Edit* and *Delete* change the groups, the
  arrow buttons the order, *Rename* and the switch an added account. The switch *Moving at a limit* is `QWEN_PROXY_ROTATE`, and works at once.
  - *Add account* (with one account the form is on the page itself) has a name filled in and *Let it take over when ... meets a limit* ticked;
    with several groups it asks which one instead. It adds the account, puts it in the group and opens its Chrome. The steps that follow (Chrome opens, sign in
    there, Qwen confirms it) come from `signin`, so they are the same in the dialog, on the account's card, after a reload and on another device.
    Closing the dialog or the page ends nothing, *Cancel* does. *Also use Qwen Code with it* starts that login by itself once somebody
    is signed in, also after a *Try again*, as long as the page is open; *Use Qwen Code with ...* does it later.
  - *Sign in*, *Open Chrome* and *Try again* are on each card that needs them, the default accounts' too. Each `reason` of a failed sign-in has its
    words in `signin.js`; the server's `message` is shown where it knows more.
  - *Remove* says what stays at Qwen and whether a Chrome window closes, deletes the Chrome profile, the list of its chats and its Qwen Code account unless that is unticked, and
    wants the name typed. The server's `notice`, for example what could not be deleted, shows at the top of the page and gets the focus.

  A server without these routes (its accounts have no `signin`) gets the commands instead. The page reads `GET /ui/api/accounts` every 15 s
  while it is open, every 2 s while a sign-in is waited for. A save first reads the group again and is refused when it was changed somewhere else, because it replaces the
  whole group. The default accounts have no switch. With a damaged `accounts.json` the page shows what is wrong and changes nothing.
- **Estimated chat usage.** The Usage dialog has a block *Chat usage, estimated*: for each model the messages and tokens
  qwen-proxy sent since the last limit and, once enough full periods are recorded, how much of the limit that is. This is
  always a range ("Estimate: 41% to 73% of the limit used"), drawn solid up to its lower end and hatched up to its upper one, with
  its confidence and what it rests on; or "at least 36%", with the server's reason, when only the lower end is known. Before that it says
  what is missing. The percentage of the *Agent limit* above it is Qwen's own.
- **Usage history.** *History* beside *Details* on the Overview (also in the Usage dialog and in the command palette) shows what qwen-proxy
  itself sent, per account and model, for the last 1, 7, 30, 90 or 180 days, and every limit it met: how often, when last, and when it was
  over (seen by a message that got through, else as Qwen had said). *How much went out before each limit* unfolds the amounts between
  one limit and the next. On a phone each row becomes a block, so nothing scrolls sideways (`history.js`, class `table-stack`). In a
  terminal: `qwen-proxy usage history`.
- **Qwen chats.** *Delete chats unused for 7 days* (the days can be changed; the project chosen above narrows it) says how many there are,
  names the account and lists them, and asks once: you type `DELETE <n>`. It then sends exactly these ids in batches of 200 and shows how
  far it is in the page itself, not in a dialog, so a captcha banner can be used meanwhile. Before each batch it reads the list again: a chat that
  was used or removed since stays out, and none is added; the server looks once more right before it asks Qwen (`older_than`, below). It stops at the first error, captcha, lost answer or after *Stop*, says how
  many are left, and the button goes on with those (`chats_clean.js`). In a terminal: `qwen-proxy chats prune`.
  **With several accounts** the tab shows the chats of all of them, whose each one is, and a choice of one account or all (`chat_owners.js`).
  The button takes one account after the other, with one confirmation that counts the chats of each. An account whose Chrome is not open, or
  whose sign-in is missing or not confirmed, keeps its chats: the page names it, says why and links to *Accounts*; no Chrome is started for a
  deletion. A captcha, a limit or an error stops that account only, and the result says per account what went and what is left. Chats of an
  account that was removed can only be forgotten. *Delete at Qwen* for selected chats works the same way, and keeps a chat that is answering right now.
  Even the default Chrome must have the login that made the chat. With no confirmation from then, as for older records, only *Forget* is available here.
  To delete the chat itself, use chat.qwen.ai. *Forget* drops the local record and stops automatic reuse in this server, as does a successful deletion.
  A client can still explicitly request a forgotten chat by `conversation_id`.
  To fix empty titles, `Untitled chat` or titles starting with `[`, tick the chats and choose *Preview titles*. Compare the recorded and
  proposed titles by account and check which chats are excluded. The preview uses the saved request, not a live read of Qwen: *Rename*
  can overwrite a title you edited there. Confirm once for all the changes shown. Keep the page open; it reports progress between batches
  of up to 200 per account. *Stop* leaves the current batch to finish. If a rename is unconfirmed, check the title on chat.qwen.ai
  before trying again (`chats_retitle.js`). Without a saved request there is no title to preview.
  For the default browser or configured API key: `qwen-proxy chats retitle --dry-run` to preview, `qwen-proxy chats retitle` to rename.
  Unlike the dashboard, this command does not check the recorded owner.
- **Projects.** *Routing* has the two switches that let a request choose its project (`QWEN_PROJECT_HEADER` as *By model id*,
  `QWEN_PROJECT_FROM_PROMPT` as *By the agent's folder*); they apply at once. Each row has *Make default*, and *Folder* to add a folder, which
  also turns the folder switch on unless you untick that. Taking a folder away is a change of `QWEN_PROJECT_MAP` in Settings.
- **Logs.** *Copy* and *Download* take the lines on the screen, with the filter and level chosen, as the same text: time, level, logger and
  message as shown. The server masked secrets before it kept a line; names of projects, accounts and folders are in it. Over plain HTTP
  (WireGuard) browsers offer no clipboard API, so *Copy* falls back to the older `execCommand`.
- **Not responding.** From another device, check WireGuard and whether the computer running qwen-proxy is awake. On that computer choose
  *Show Window* from the Qwen Proxy icon to read the current reason and *Start* to try again. During an update, leave the app open and wait instead.
  *Last app error* in Logs and in that window is a dated summary of the last recorded unexpected error, not necessarily the current problem.
  It is separate from the live log and not part of *Copy* or *Download*. No traceback is sent to the page.
- **Launch at Login.** Under *Qwen Proxy app* on Overview, use the switch for your next login on the computer running qwen-proxy.
  *Refresh app status* reads it again, for instance after a change from the icon’s menu.
- **Update.** On Overview under *Update*, or from the update notice on any tab, choose *Check for updates*. The app checks GitHub.
  Checking never installs anything. If offered, choose *Review update…*, compare the installed and proposed commits from `get2work/qwen-proxy`,
  then choose *Install update*. Finish running requests, sign-ins, chat cleanup, renaming and live checks first.
  The page only knows about cleanup, renaming and live checks it has seen itself. The offer lasts at most five minutes.
  The app stops the server, replaces the package in its virtual environment and relaunches with saved settings. Leave it open. The page waits
  for the requested commit, not just a server that answers. If it can confirm that version it reloads the same tab, unless that could lose
  your work; then it offers *Reload*. If the connection breaks, the page checks again, never sends another install. Check *Show Window*
  if it cannot tell what happened. When the app cannot control this server, the page keeps the older instructions and separate *Check now*.
- **With several accounts** the usage strip, the Overview's *Weekly Agent limit* and the Usage dialog say that they are about the default account.
- **Settings.** The page arranges the rows of `GET /ui/api/settings` into cards on six sub-tabs (`settings.js` `SETTINGS_TABS`), one open at a time:

  | sub-tab | address | cards |
  |---|---|---|
  | Accounts & login | `#settings` or `#settings/accounts` | Login, Accounts, Qwen Code |
  | Captchas & pacing | `#settings/captchas` | Captchas, Pacing |
  | Phone & WireGuard | `#settings/phone` | Phone alerts, WireGuard |
  | Chats & projects | `#settings/chats` | Chats, Projects |
  | Models & answers | `#settings/models` | Models, Refusals, Local assistance |
  | System | `#settings/system` | Browser, Server, MCP, Updates and usage, Only for experts |

  A group the page does not know (a newer server) shows on *Other* (`#settings/other`).
  `#settings/QWEN_PROXY_ROTATE` opens the sub-tab of that setting, scrolls to it and marks it for a moment. Reload and Back work with
  all of them, and the command palette lists the sub-tabs.
  *Search all settings* looks through every sub-tab for all the words typed, in the label, the `QWEN_...` name, the description,
  the choices, the card's name and the current value (never of a secret, nor what is typed but not saved). Each card found says which sub-tab it is in, as a link to it there; clearing the field brings back
  the sub-tab that was open. *Changed only* shows what differs from its default, also from all sub-tabs. Such a setting has a line at its
  edge and the word "changed", and each sub-tab counts its own; while a search or *Changed only* is on, that number is instead how many it found there. A saved value that waits for a restart counts, and its row says "waits for a restart".
  What is typed but not saved stays while the sub-tab or the search changes (not over a reload): its sub-tab has a dot,
  and *Not saved yet* links to each such setting that is not on the screen.
  The limits that move a turn (`QWEN_PROXY_ROTATE_ON`) also have a checkbox each; they write the list into the text field, and *Save* stores it.
  The browser is a choice of four names or *Automatic*. A program path set outside the page can be shown but not set here.
  *Only for experts* folds the 11 read-only settings into one line. Searching or opening a setting by its address unfolds the rows that match.
  When the server asks for confirmation, the page shows its question, with *Cancel* focused. Only a yes repeats that change with `confirm: true`.
- **Phone alerts.** *Turn on alerts* makes a random topic on ntfy.sh and shows how to subscribe. On Android the link opens the ntfy app;
  on iPhone tap **+** in ntfy and paste the topic. There is also a web link. Allow notifications, then press *Send a test alert*.
  The answer tells you whether the service accepted it, not whether your phone showed it. Choose where a tap leads: the verification page
  over WireGuard, Jump Desktop, or no link. *Subscribe a phone* shows the topic again; *New topic* means subscribing again on every device.
  Anyone with the topic can read and send alerts. The page does not put it in the dashboard address or browser storage. *Turn off* forgets it.
  To use your own server, unfold the settings below the choices and save the full HTTPS topic address.
- **WireGuard.** Enter this computer's private address and network prefix, for example `10.77.0.5/24`, then *Save* and *Restart now*.
  Every device in that network can do everything on the dashboard, including adding MCP servers that run programs on this computer.
  This does not set up the tunnel. The card shows the current phone address with *Copy* and whether qwen-proxy is listening there.
  If not, the Overview also says why. The server checks again by itself.
- **Local assistance.** On the Overview, *Set up a local model* opens the card in **Settings → Models & answers**. For a server already
  running on this computer, enter the address and model ID and choose *Save and test*. On a Mac with Apple silicon the page can instead
  install and start a model, with optional automatic package updates. During setup the card shows the current step and how much has downloaded,
  updated every two seconds while visible. *Stop* leaves the download on disk. After a failure, use *Try again*. *Test* asks one short question.
  Reply review is separate: *All web replies* sends an excerpt of every web text answer to the local model and holds the answer back until review.
  Changes apply without restarting. Unfold the rows below for individual settings, including the port and time limit.
- **Restart.** While saved settings wait for a restart, a bar on every tab names them and has *Restart now*; so does the row of each in Settings. Without any,
  *Restart now* is on the Overview beside *Health*, and *Restart qwen-proxy* in the command palette (`restart.js`). It works while the Qwen Proxy app runs the server
  ([desktop.md](desktop.md#use-the-window-and-menu)); otherwise the server's reason stands there instead. The page asks first only when it costs something: replies that run,
  a sign-in, cleanup, rename or live check under way, another address afterwards, a live check report or what is typed and not saved, also when it could not check that. Then it waits, usually 5 to 15 seconds, and
  loads the same tab again; after two minutes it says where to look. If something was typed since, it offers *Reload* instead. Settings that kept the server from
  starting and were put back are listed on every tab, each with *Open the setting*, until *OK*.
- **Per-model limits.** Qwen can stop one model (say Qwen4-Max) while the account's chat limit and the other models
  are fine; the usage object lists those in `models` (see `GET /ui/api/usage`). While one is listed the strip says so in
  the warning colour beside "Chat available" ("Qwen4-Max limit reached · back in 11h 10m", "reset time unknown", or
  "2 model limits reached · next back in ..." for several), and its label and the Usage dialog (*Model limits* row) give
  each model, Qwen's message and the exact time. When the top bar has no room the strip drops that time, then the
  Agent limit's reset time (`usage.js` `fit()`). Every countdown ticks each second (`limits.js` `liveText`, one timer
  for the page, none while it is hidden) and stops at "now"; the page then reads the usage once more, and the mark goes
  when the read no longer lists the model. A limit covers every id of that model: `-thinking`, `-fast`, `-nothink` and
  `@project` ids, not `code/` ones (Qwen Code has its own limit).
- **Overview.** The limits hero (with a *Model limits* row across it only while some model is limited), the recent
  chat requests (median total and first byte, errors, a sparkline of the last turns from `/ui/api/requests`), the doctor checks with *Re-read the account*, twelve health tiles (the last,
  *Typical chat turn*, reads `/health.timing`), the Qwen Code card (login, and *When to use it*, which saves `QWEN_CODE_MODE` and applies from the next turn on), the update card, reset cards and credits, and the
  server's version, base URL and start time. The status is polled every 5 s on this tab and while a chat reply
  streams, else every 10 s, and never while the page is hidden.
- **Requests.** The ring buffer as a sortable table with *All / Errors / Running / Web chat / Qwen Code* filters (and
  *Model limit* while some kept request was refused for one) and a text filter ("model limit" finds those too). A
  request refused with `model_quota_exhausted` shows "model limit" in its status cell and Qwen's message, not a bare 429.
  Each row's timing bar is split into the `timing` segments above; the details add the request's
  *Web stream* (`bytes`, `empty_chunks`, `alternative_chunks`), *Stall guard* (`stalls`, whose time is in retry) and
  a *stalled* badge on the row. The summary line counts stalled requests too. Once accounts were added, *Account* says which
  one the request used (the last one, if it moved), and *Moved* from which account to which, and why. The text filter finds
  these with "moved".
- **Models.** Each id of a limited model has a "limit reached · back in ..." badge with the message and reset time.
- **Modes and appearance.** Light, dark, or the system's setting, and an accent colour: six named accents (the old
  rt_ui theme names, Tundra by default) or a custom colour that is moved in lightness until its text and fills reach
  4.5:1 (3:1 for fills) in the current mode. `theme-boot.js` applies the saved choice before the first paint;
  `theme.js` is the *Appearance* dialog behind the rail's palette button; the moon/sun button switches the mode.
- **Command palette.** `Ctrl+K` (`Cmd+K` on a Mac) or the search button in the top bar: go to any tab, switch the
  mode, open Appearance, open or re-read the usage, start a new chat, attach files to a chat message. Type to filter,
  arrows to move, Enter to run, Esc to close.
- **Keyboard.** The tab list is one Tab stop; arrow keys (up/down in the rail, left/right in the narrow bar), Home and
  End move between tabs. `/` focuses the open tab's filter, or the chat's message box. In the chat: Enter sends,
  Shift+Enter starts a new line, Esc stops a reply, Ctrl+U attaches files. Every control shows a focus ring; dialogs
  keep Tab inside them and give focus back when they close.

### Live check

Open **Overview → Checks → Live check**. Opening it only reads. *Re-read the account* is separate and never starts a live check.

1. For two logins, add a browser account under **Accounts** and let it take over at a limit. Keep the default first in their group.
   **Using several accounts to get past limits may break Qwen’s terms. Qwen could restrict or close any of them, including your main one.**
2. Start with **look**. Account 1 is the default. Choose account 2 if you added several. *Review check* explains the cost and what
   can happen. *Start check* starts just the named check. Answer the questions as they come. No messages are sent without your agreement.
   A question waits up to 15 minutes. **Stop check** asks to stop; messages already on the way can still count. Hiding the panel does not stop it.
3. Use **chrome** from a different browser: you may be asked to quit your everyday Chrome. **all** checks both logins, including
   simultaneous messages and a follow-up. Look in each account’s Chrome when asked. Only you can tell which login really got a chat.
4. **restart** starts a conversation. Once it tells you to, quit Qwen Proxy, quit account 2’s Chrome and start Qwen Proxy again.
   Within an hour, open **Overview → Checks → Live check** again and choose **after-restart** with the same account 2. It asks again
   before sending the remaining messages. It does not restart or resume by itself.
5. Close other programs using qwen-proxy before **move**, **code** or **summary**. Settings changes apply to them too.
   *Settings* opens separately so you can follow the directions. **code** uses the first group with two Qwen Code accounts.
   **summary** uses about 36,000 tokens. **happened** is for a real limit or captcha, before restarting. Don’t try to cause one.
6. **Copy report** copies only *Report to share*. Copy before another check or a restart. The directions can contain test words
   and chat addresses: keep them private. Use **undo** even if you stopped early, to see what to put back and which test chats to delete.

One check is shared across the dashboard, including trusted WireGuard devices. Opening the panel again reads its latest state
(`GET /ui/api/live-check`). While active it checks every 1.5 s on the visible Overview. `POST /ui/api/live-check/start`
takes the snapshot’s `id`, `check`, `confirm: true` and optionally a `second` browser account id. `/answer` takes `id`, `question`
(the question id) and `answer` (the chosen value); `/cancel` takes `id`. All return the full snapshot. Only a completed `restart`
with `restart_ready: true` shows the instructions to continue after restarting. A stale click gets 409;
the page reads again instead of repeating it. See [the live test guide](LIVE_TEST.md) for costs and the optional commands.

### The Chat tab

Talks to the proxy's own `POST /v1/chat/completions` with `stream: true`, the way an agent does (same origin, so the
CSP's `connect-src 'self'` covers it; `/v1` needs no dashboard token). Its turns count against the same Qwen limits
as your agents' turns: the chat limit on the web models, the weekly Agent limit on `code/` models; they show up in
Requests. The model list is `GET /v1/models`, grouped by route (web chat, each project, Qwen Code). Replies stream
with the reasoning collapsed above the answer, Markdown built as DOM (links only for http, https and mailto), code
blocks coloured by `highlight.js` (a small tokenizer for C-like, Python, shell, SQL, JSON, CSS, HTML/XML, YAML/TOML
and diff; text nodes only; plain above 60 000 characters), and the first-token time, total and token counts under
each reply. A captcha, a hard block, keep-alives ("Qwen is quiet") and errors show in the reply itself; a 429 also
refreshes the usage strip. A failed reply offers *Retry* and *Edit and send again* (the message and its attachments
go back into the box; later turns are removed).

- **Rendering cost and failures.** `markdown.js` is linear in the reply (one inline pass, emphasis on a delimiter
  stack, a link's text never parsed for links again); quotes and lists nest at most 16 deep, inline elements 16 deep,
  tables 64 columns; deeper markup reads as text. While a reply streams, its finished blocks (up to the last blank
  line outside a fence, `settled()`) are rendered once and only the rest again, at most every 60 ms (longer when a
  redraw is slow, up to 1 s); the whole reply is rendered once more when it ends. If the renderer throws, the reply
  shows as plain text with "Could not format this reply"; the turn always ends with Send, Stop and the model picker
  usable and the stream reader released. Tables keyed by server or model values (error codes, fence languages, file
  extensions, check states) have no inherited keys. In Requests, Logs and Overview one row the page cannot show is
  logged to the console and the others keep updating.

- **Attachments.** The clip button (or Ctrl+U) opens a file picker for several files; files can also be dropped
  anywhere on the tab or pasted into the message box (a pasted screenshot is named `pasted-HHMMSS.png`). Each shows
  as a chip with a thumbnail or type icon, its name, size and type, and a Remove button (a Tab stop; while a file is
  being read it stops the read). Files are read with `FileReader` into base64 `data:` URLs, with progress on the
  chip, so the page does not freeze; Send waits until they are read. A sent message shows its images as thumbnails
  that open larger and its files with name and size.
- **What is sent.** The user message's `content` becomes an array: the typed text as `{"type": "text"}` (left out
  when there is none), PNG, JPEG, GIF, WebP and BMP images as `{"type": "image_url", "image_url": {"url":
  "data:..."}}`, and every other file as `{"type": "file", "file": {"filename", "file_data": "data:..."}}`. A message
  without attachments stays a plain string. Every turn sends the whole conversation again, earlier attachments
  included, exactly as first sent (the proxy reuses its Qwen chat only while the earlier messages come back
  unchanged); the reply's status line says how much is on its way ("Sending 3 attachments, 20.6 MB in all") and Stop
  cancels the upload too.
- **Limits checked before reading**, as `src/qwen_proxy/attachments.py` has them (the constants are at the top of
  `assets/attachments.js`): 20 MB per file; 5 files besides images and 5 images per message (`MAX_FILES_PER_MESSAGE`,
`MAX_IMAGES`; files or images over the count are not added and a note says so); a name
  of at most 255 characters without control characters; no empty files, folders, archives, programs, audio or video
  (Qwen takes PDF, Word, Excel, PowerPoint, text and images; an unknown type is left to the server, which takes any
  file whose bytes are text). A refused file stays as a red chip saying why and blocks Send until it is removed;
  files over the count are not added and a note says so. With a `code/` model selected, a file that is neither an
  image nor text is marked amber (Qwen Code takes images and inlines text files only): the first Send only warns,
  a second one sends it anyway. When the server refuses a request (a 400), its own message is shown in the reply.
- **API key.** *API key* in the chat's header opens a field for a Qwen API key, only needed when the server has no
  Qwen login of its own (browser-less without `QWEN_API_KEY`); it is sent as `Authorization: Bearer` with the chat's
  `/v1` requests. A 401 reply offers *Set an API key*. The key is held in the page's memory only: it is never
  written to the browser's storage, the field shows it masked, and it stays set across *New chat* until *Clear* or a
  reload.
- **Model limits.** The picker marks the ids of a limited model ("qwen4-max · limit reached, back 03:00", greyed but
  still choosable: the limit may be over when it is sent) and, while one is chosen, a note under the picker says until
  when, with a live countdown. A 429 `model_quota_exhausted` (its body's `error.model` and `error.recovers_at`, else
  `Retry-After`) shows a card naming the model and its reset time, with *Send to X* for up to two other models of the
  same route (plain ids first) besides *Retry* and *Edit*; it has no Retry-After countdown.
- **Retry-After.** For other 429s and 503 `qwen_blocked` with `Retry-After`, the error card counts down each
  second, then marks *Retry* as the button to press. The countdown stops when the card is gone (Retry, Edit) or a
  new chat starts. For `qwen_blocked`, `error.scope` is `proxy_web_session`, `error.retry_after` matches the header
  in seconds and `error.retry_at` is the local deadline (ISO 8601 with offset), not a reset time from Qwen.
  An already open stream carries the same error fields in SSE, without a new header.

### What is stored where

| What | Where | How long |
|---|---|---|
| Appearance (`{"mode", "accent", "custom"}`) | `localStorage["qwen-proxy.theme"]` | until changed |
| The chat's chosen model | `localStorage["qwen-proxy.chat.model"]` | until changed |
| The conversation and its attachments | this page's memory only | until New chat, a reload or closing the tab |
| The chat's API key | this page's memory only | until Clear, a reload or closing the tab (New chat keeps it) |
| The dashboard token (`/ui/api/session`) | `api.js` module memory | until a reload |

Nothing else is written to the browser's storage; prompts and replies are never kept by the server's request log.

## Serving and security

- `GET /ui`, `GET /ui/` → `index.html`; `GET /ui/assets/{file}` → `.css`, `.js`, `.svg` from `ui/assets/` only.
  A name with `..`, `/`, `\`, `:`, a NUL or a leading dot, another extension, or a file that resolves outside
  `ui/assets/` is 404. Any other `/ui` path is 404. Missing `index.html` is 503 `ui_missing`.
- Every `/ui*` response carries `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` and the CSP
  `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`.
- The Host/Origin guard (`server/guard.py`) runs first. `/ui*` never gets CORS headers or preflight answers,
  even for origins in `QWEN_PROXY_ALLOWED_ORIGINS` **(deviation: stricter than the API)**.
- `QWEN_PROXY_UI=0` (`serve --no-ui`) makes every `/ui*` path 404. The page reads the value per request, but a
  change made from the dashboard is reported as needing a restart.
- Write bodies must be `Content-Type: application/json` (415 otherwise).
- Errors: `{"error": {"message", "type", "code"}}`; validation errors of forms add `"fields": {field: message}`.

### Tokens and origins

The dashboard is on loopback by default. The optional [WireGuard listener](../README.md#wireguard) serves the
same `/ui` on the private IP and port. Every permitted peer can administer the proxy. The checks below protect
against other sites, not against a peer: there is no separate dashboard password. Open the page at the private
address so its API requests use that same origin. `--no-ui` disables the dashboard on both listeners.

| Route kind | Needs |
|---|---|
| `GET /ui/api/session` | `Sec-Fetch-Site` absent or `same-origin`, and no `Origin` other than the page's own → else 403 `forbidden` |
| other `GET /ui/api/*` | `Sec-Fetch-Site` absent (curl, scripts), `same-origin` or `none` (typed in the address bar) → else 403 `forbidden` |
| every POST/PUT/DELETE | `X-QP-Token` (403 `bad_ui_token`, constant-time compare) AND the same-origin check below |

The primary listener requires `Sec-Fetch-Site: same-origin` for writes. Browsers can omit Fetch Metadata over
private HTTP, so the WireGuard listener requires the exact `Origin` (e.g. `http://10.77.0.5:8090`) for every
write. If `Sec-Fetch-Site` is present it must be `same-origin`. A failed check returns 403.

No GET starts a process, calls Qwen, writes a file or changes the server's state. That is why listing an MCP
server's tools (it starts the server) and listing Claude Code's servers (it replaces the import keys) are POSTs
**(deviation from the first contract, where both were GETs)**. The same-origin checks stop other tools and pages
from making changes by accident.

The token is `secrets.token_urlsafe(32)`, made when the app is built and kept only in memory.

## Read routes

- `GET /ui/api/session` → `{"token", "version"}`
- `GET /ui/api/status` → `{"health": <the /health object>, "doctor": [{"id","label","state","detail","fix"}], "server": {"version","base_url","started_at","uptime_s","transport","wireguard"}}`.
  `doctor` rows: `config`, `transport`, `login`, `memory`, `custom_instruction`, `tools`, `update`, from what the server
  last read (nothing is sent to Qwen by this GET). `login` is `unknown` until the server or a recheck has looked.
  On the primary listener, `health.mcp_url` gives the local Streamable HTTP endpoint when available.
  For trusted WireGuard peers, `server.base_url` uses the tunnel address and port with `/v1`. The response
  replaces `health.mcp_url` with the tunnel's `/mcp` URL and adds `server.mcp_url` with the same value.
  Both MCP fields are `null` if MCP is unavailable.
  `server.wireguard` **(addition)**: null when there is no WireGuard address or for a caller that is not trusted, else `{"address","url","state","message"}`
  (`tunnel.py`). `state`: `listening`; `waiting` (this computer has not had the address since the start), `away` (it had it) or `port` (another
  program has the port there), each with a sentence in `message`. The server looks every 3 seconds and goes on by itself.
  `health.tool_calls` is the number of tool calls returned in completed chat replies across the web and Qwen Code
  routes since server start. It includes calls read by the normal parser and does not count downstream tool executions.
  `health.mlx` reports the local assistant's `mode`, `state`, managed MLX-VLM `version`, `model`, `auto_update` and `error`.
  `health.mlx.attempts`, `repaired` and `rejected` count only local repair attempts and their outcomes.
  Answer review has its own mode (`review`), counts (`reviews`, `flagged`) and `last_verdict`.
  `last_ms` is the duration in milliseconds of the most recent repair attempt or review.
- `GET /ui/api/logs?after=&limit=(1-500)&level=` → `{"lines": [{"seq","t","level","logger","message"}], "next", "dropped"}`.
  An `after` beyond the newest line (the server restarted) starts again from the oldest.
- `GET /ui/api/logs/stream?after=` → SSE, one line object per `data:` event, `: keep-alive` after 15 s of
  silence. It ends when the client leaves and when the server stops (also on Ctrl+C while the page is open).
- `GET /ui/api/requests?limit=(1-200)` (once there are accounts, a caller that `/health` does not tell of them gets no `account`, `account_label`,
  `moves` or `backend_reason`, and of `error` only the code) → `{"requests": [...]}` newest first, fields as in the contract plus
  `"queued_ms"` **(addition)**: time spent waiting for a concurrency slot and for send pacing, summed over every
  send of the request (re-sends and the re-run after a 401 included), and `"timing"` **(addition)**: null for a
  request that sent no chat turn to Qwen, else, in ms on a monotonic clock (`qwen_proxy/timing.py`, measured in
  `QwenClient` where the upstream chunks are decoded, not after the server's holds):

  | field | what |
  |---|---|
  | `total_ms` | the request's whole duration (`duration_ms`) |
  | `queued_ms` | as above |
  | `retry_ms` | attempts that did not answer (429 re-sends, backup models, refusal re-sends, attempts the stall guard ended, the run before a 401 re-run) and the waits between them, pacing excluded |
  | `rollover_ms` | asking the outgrown chat for a handoff summary before the new chat's turn (`QWEN_PROXY_ROLLOVER`); 0 when the conversation did not move or `QWEN_PROXY_ROLLOVER` is `full` (a summary that failed still counts the time it took). That turn's sends are not counted in `attempts`; a captcha in it is in `captcha_ms` |
  | `upload_ms`, `uploads` | uploading the turn's tool results over 30 000 characters and its images, summed over the request (re-uploads for a move to a new chat included), and how many uploads were made. A request that met Qwen's daily upload limit also has, outside `timing`, `upload_limit: {daily, recovers_at, inlined, shortened, left_out_chars, missing, uploads}`: the daily limit or a short one, the reset time, the files that went into the prompt as text, how many of them were shortened to fit and by how many characters, the older files only named in it (the last three only when it happened), and the uploads made; the details show it as *Upload limit*. A turn that [moved](ACCOUNTS.md#moving-at-a-limit) has, also outside `timing`, `moves: [{from, to, event, ms}]` (account ids; `route: "code"` for one between Qwen Code accounts, `backup: true` when a backup model then answered, `project`: what was done about the project there); the details show it as *Moved* |
  | `attempts` | sends of the turn to Qwen |
  | `setup_ms` | the answering attempt: from its start (after pacing) to its completion request: creating the chat when there is none yet (with a captcha on `chats/new`), the prompt and payload; on a follow-up and on the Qwen Code route about 0 |
  | `first_byte_ms` | the answering attempt: from its completion request to Qwen's first SSE data line (in browser mode the tab's login check and readiness gate before the in-page fetch included) |
  | `waiting_ms` | from Qwen's first SSE data line to the first reasoning, answer or tool call (to the end of the stream when none came): the model reading the prompt and thinking in silence. On the web route Qwen shows its thinking only as a later summary, so most of a thinking turn's wait is here |
  | `thinking_ms` | first reasoning event to the first answer event; 0 without reasoning, and 0 when the reasoning came with or after the first answer chunk; the silent time before it is `waiting_ms` |
  | `answer_ms` | first content, tool call (Qwen's own `function_call` included), or image/video generation chunk to the end of the stream; for a video, the task polling too |
  | `captcha_ms` | time spent in `captcha.wait_for_human` during this request; it is inside the phase it interrupted, not added to the others |
  | `reasoning_chars`, `answer_chars` | characters decoded (counts only, never text) |
  | `tool_calls` | tool calls in the answering attempt's reply (Qwen Code: all choices of the assembled answer, or distinct calls per choice in a stream, not argument fragments) |
  | `finish_reason` | the upstream's own `finish_reason` of the answering attempt (`stop`, `tool_calls`, `length`, ...); only the Qwen Code route gives one, else null |
  | `thinking_mode` | the thinking mode sent (`Auto`, `Thinking`, `Fast`, `off`; on the Qwen Code route `code off` or `code budget N`) |
  | `bytes` | bytes Qwen sent on the web route's completion streams, summed over the request's attempts (0 for a turn Qwen Code answered from the start) |
  | `empty_chunks` | of those, SSE chunks of the reply in use that decoded to nothing: no reasoning, answer, tool call or media (Qwen's `response.created`, usage-only and empty deltas, search or memory phases) |
  | `alternative_chunks` | chunks of another response than the reply in use (an A/B alternative), set aside |
  | `stalls` | web attempts the stall guard ended (`QWEN_PROXY_STALL_TIMEOUT`): Qwen had sent nothing usable for that long after its first byte |

  What no field covers is `total_ms` minus the others, never below 0; the page shows it as "other". It is the
  proxy's work before the first attempt (the login check, an API-key token refresh that is due, the project lookup,
  the chat-reuse lookup), the image upload of `/v1/images/edits`, and the end of the response after the stream.
  Each finished chat request also logs one INFO line whose phases add up to the total, e.g.
  `timing qwen4-max@rt_sp: total 35.2s = wait 0.0 + first byte 0.8 + waiting 3.3 + thinking 18.7 + answer 12.4 + other 0.0 (attempts 1, captcha 0.0, mode Auto)`
  (`+ retry N` joins the sum when an earlier attempt failed, `+ rollover N` when the old chat was asked for a
  summary, `+ upload N` when the turn uploaded files (`, uploads N` in the brackets), `, upload limit (N as text, M shortened, K missing)`
  in the brackets when Qwen took no more uploads, `, stalls N` in the brackets
  when the stall guard ended an attempt, `+ setup N` from 0.05 s on, and `, rollover summary` or `, rollover full`
  closes the brackets when the conversation moved to a new chat).
  `/health.timing` is
  `{"requests", "total", "wait", "upload", "setup", "first_byte", "waiting", "thinking", "answer"}`: medians in ms
  over the latest 50 requests with a `timing` (failed ones included; `wait` is `queued_ms`), null before the first.
  `"backend"` and `"backend_reason"` **(addition)**: for a chat request, the route that answered (`"code"`, the
  Qwen Code route, or `"web"`) and why (`code/router.py`), e.g. `"weekly Agent limit 80% left > 20% reserve"`;
  null for the other endpoints. A reason can gain a suffix: `"; asked again after an empty reply"` when the first
  Qwen Code reply had no content and no tool call and it was sent once more, or `"; without the project's
  instruction: WHY"`. A turn that moved to the web route before any answer reads `"backend": "web"`,
  `"backend_reason": "Qwen Code failed before output: REASON"`; REASON is `"empty reply"` after a second empty
  reply, `"empty reply, finish_reason length"` after one that ran out of tokens (never asked again: it would end the
  same way), or `"the retry after an empty reply failed: CODE"` (a `code/` id is never moved: its client gets the
  empty reply). A streamed turn moves inside the response it began: its client already has Qwen Code's
  `X-Qwen-Backend: code` header and reasoning, and the web route's answer goes on in that stream with its `id` and
  `model` and no second role chunk. After the web route stalled twice (`QWEN_PROXY_STALL_TIMEOUT`) a turn Qwen Code
  takes reads `"backend": "code"`, `"backend_reason": "web route stalled, weekly Agent limit ..."` (a streamed one
  goes on in the web route's stream the same way); one it may not take reads `"backend": "web"`,
  `"backend_reason": "web route stalled; WHY"` (WHY as for any turn that stays on the web route). A resend after the
  first stall is in `"switches"` as `{"from": M, "to": M, "reason": "stall"}`.
  `"rollover"` **(addition)**: `"summary"` or `"full"` when the conversation outgrew its chat and this request
  moved it to a new one (with a handoff summary, or with the whole history: `QWEN_PROXY_ROLLOVER=full`, a failed
  summary, or a summary asked fewer than 3 turns before), else null. Also `"summary"` when the conversation went to another
  account or a smaller backup model with one (`QWEN_PROXY_HANDOFF`); `rollover_ms` has the time it took.
  `"tokens"`: `{"prompt", "completion"}` from the upstream's usage, plus `"cached"` **(addition)** on the Qwen Code
  route when the gateway reports `prompt_tokens_details.cached_tokens` (the prompt tokens its prompt cache served,
  see `QWEN_CODE_CACHE`); set back to null when an empty Qwen Code reply is dropped.
  `"history"` **(addition)**: for a turn the Qwen Code route served (the gateway answered, and the turn did not
  then go to the web route), `{"chars", "duplicate", "deduped"}`: the characters of the messages as the client sent
  them (content, reasoning, tool call arguments), the part of them in tool results that repeat an earlier one
  exactly (2000+ characters; counted whether or not `QWEN_CODE_DEDUPE` is on), and what the pointers took out (0
  while it is off; a repeat whose first copy cannot be named unambiguously goes up whole and is not in it); null for
  other requests, web-route requests included.
  `"tab"` **(addition)**: how the Qwen tab was at the request's last send in browser mode (`tab_state.py`, read by
  the readiness gate's own evaluate), else null: `{"state": visibilityState, "hidden", "focus": document.hasFocus(),
  "input_s": seconds since the page's last trusted input (a person's or the proxy's mouse moves; null = none since
  the page loaded), "tick_s": seconds since the proxy's own last mouse move (null = none yet)}`. Focus emulation
  makes `focus` true while qwen-proxy is attached. The request's details show it as "Qwen tab at send".
- The captcha banner shows who is handling a pending captcha. After a verification block, the red banner and the
  Status tile (*Web cooldown*) count down `health.captcha.blocked.remaining`, not the pending captcha's timer.
  Only the proxy's web sends are paused locally. Qwen Code has a separate quota.
  Choose **Show the browser**, complete any verification in the attached Qwen tab, refresh that tab, then choose
  **Recheck proxy tab**. Your regular Chrome window may use a different profile.
  With several accounts the banner names the account (*Account work: ...*) and lists the others that wait for you; click one
  to change to it. The one that has waited longest comes first, and the one shown stays until it is over. Its buttons and its link act on the named account. A login that is left to you
  (`health.login.waiting`, or the account's) shows there too.
- `GET /ui/api/control` **(addition)** → `{"id", "restart": {"possible","reason","message","under_way"}, "running_requests", "signing_in": [label],
  "waiting": [{"key","label","secret","pending"}], "after": {"url","moves","message"}|null, "put_back": [{"key","label","secret","refused","back","why","at"}]}`
  (`server/control_api.py`). `id` is new at each start of the server. `reason` is null or `terminal`, `no_app`, `old_app` or `not_allowed`
  (`control_api.may_restart`: this computer or a trusted WireGuard peer), with a sentence in `message`. `running_requests` counts the `/v1`
  requests without a complete answer. `signing_in` names the sign-ins that a restart would end: `Qwen Code` for the default Qwen Code login, else the
  account's label; empty for a viewer that may not use the accounts. `waiting` is every row of `GET /ui/api/settings` with a `pending` that no flag, environment or `.env` file
  overrides. `after` is where the caller finds the dashboard after a restart; `moves`: not here. `put_back` lists what the app undid after
  a failed start, whoever asked for that start, from `~/.qwen-proxy/put-back.json`; a secret is only `"set"`.
- `GET /ui/api/projects` →
  `{"default", "allowed", "map", "from_prompt", "header", "known", "last", "warning", "models": [str], "restart": bool, "entries": [...], "note": str|null}`.
  `entries` cover every configured name (allowed, mapped, default), each
  `{"name", "directories", "default", "allowed": bool, "qwen_id", "last_used", "models": [str]}`
  **(addition: `allowed`, per-entry `models`, and `note`)**. `models` lists `base@name`,
  `base-thinking@name`, `base-fast@name` and `base-nothink@name` for the live (else built-in) base models, only while `QWEN_PROJECT_HEADER=1`.
- `GET /ui/api/chats?older_than=&project=` → as in the contract. `total` counts all recorded chats of this
  login before the filters **(clarification)**. `prunable` is false for ids that are not UUIDs, running chats and records with no confirmed owner.
  With `&account=all` or the id of one account (`default` too) **(addition)** it covers the added accounts: each chat has `"account"`, and there are
  `"accounts": [{"id","label","chats","reason"}]` for all of them and `"accounts_error"` (accounts.json cannot be read, so only the default
  account's chats are listed). `reason` (of the accounts asked for) is why nothing can be deleted there now, else null: `closed` (its Chrome does not
  run), `signed_out`, `unchecked`, `off`, `removed` (`label` null, its chats are not `prunable`), `no_login` (`QWEN_BROWSER=0` without a key).
  A chat can itself have `prunable:false` with `reason` of `running`, `owner_unknown` (no login confirmed at creation) or `wrong_login` (a different login is known).
  Nothing is asked of Qwen
  and no Chrome is started for it. A caller who may not use the added accounts gets the default one only, and 403 for another id.
- `GET /ui/api/mcp` → `{"path", "servers": [...], "warning"}`; each server
  `{"name","transport","target","command","args","env","headers","url","disabled","timeout","auto_approve","allowed_tools","is_self"}`.
  `args` and `url` are masked as in `qwen-proxy mcp list`; `env` and `headers` values are always `"***"`.
  A mask is `***` or `***` + the last 4 characters (values over 12 characters). Masked: arguments after a
  `--key`/`--token`-like flag, `KEY=value` with a secret-looking key, known key prefixes (`sk-`, `ghp_`, ...), and in
  every URL the userinfo password (or a bare userinfo), every query value, the fragment, path segments of 16+
  characters with at least 2 letters and 2 digits, and the segment after one named like key/token/secret.
- `GET /ui/api/settings` → `{"path", "locked_note", "groups": [{"name", "description", "settings": [row]}]}`. `kind` is `"str"` for path
  and decimal (`QWEN_PROXY_MIN_INTERVAL`) settings **(deviation)**. Secrets show `"set"` or null and their `default` is
  null. Each row also has `"locked": bool` and `"locked_why"` **(addition)**: `"expert"` for the settings nobody changes here, `"not_allowed"` for those
  that this caller may not change (see `POST /ui/api/settings`), else null. `"locked_note"` beside `groups` is the sentence for the first kind.
  A bad flag, environment or `.env` value still overrides config.env even when the running value fell back to a default.
  `QWEN_PROXY_BROWSER_PATH` is a `select` of the four browser names, plus the path that is set, if one is. `QWEN_PROXY_URL` has no row: nothing reads it. **(Addition)** What the page needs to draw a fitting control, all from `settings.SETTINGS`
  (`SettingSpec.choices`, `minimum`, `maximum`, `step`, `unit`, `placeholder`, `input_type`):

  | field | what |
  |---|---|
  | `input` | `toggle` (a bool), `select` (a fixed set of values), `number`, `text`, `secret`, `list` (comma-, `;`- or `;;`-separated values) |
  | `choices` | for `select`: `[{"value", "label", "hint"}]` in display order (`hint`: one sentence on what picking it does); else null. On/off settings are bool toggles stored as `"1"`/`"0"`, never selects |
  | `min`, `max`, `step`, `unit` | for `number` (each may be null; `unit` is `s`, `%`, `chars` or `per min`); all null otherwise |
  | `placeholder` | a short example for `text`/`list` inputs, or null |
  | `separator` | for `list`: what the items are separated by, as the setting is parsed (`SettingSpec.list_separator`): `","`, `";;"` (`QWEN_PROXY_TITLE_SKIP`, `QWEN_PROXY_REFUSAL_PATTERNS`, whose regexes may hold commas) or `";"` (`QWEN_PROJECT_MAP`); null otherwise |
  | `pending` | the value config.env holds when the running server uses another one (a restart-only setting saved since the start, or one a flag, the environment or `.env` overrides), in `value`'s form; a key the file no longer holds while the running value came from it shows its default. Secrets show `"set"`, or `""` for a value removed. Null when nothing is pending. Values are compared parsed, so `~/x` or `on` vs `1` are not pending |

  `description` is one sentence about what the group is for. Every setting is in a named group (no "Other").
  **Local assistance** groups the eight `QWEN_PROXY_MLX_*` settings. A change on the page is used at once (`MLX.follow`): a managed
  model stays as it is when only the review, the timeout or the updates change, even after a failed installation.
  `external` uses a running OpenAI-compatible server on loopback, such as llama.cpp on Windows.
  On Apple Silicon, `managed` authorizes installing MLX-VLM and downloading weights.
  [Answer review](../README.md#optional-answer-review) is a separate opt-in: unlike masked punctuation repair,
  `suspicious` and `all` send potentially sensitive assistant text excerpts to the local model. `all` also delays
  streaming by buffering web text answers.
  Choices and ranges are checked by `settings.check_value`, the same check `qwen-proxy config set` and server start use.
- `GET /ui/api/alerts` **(addition)** → `{"on","server","changeable","message","target","targets": [{"value","label","needs","ready","note"}]}`
  (`server/setup_api.py`). `server` is the host alerts go to, null for a caller that is not trusted. `message` says why `changeable` is false. `targets` are
  the choices of `QWEN_PROXY_NTFY_TARGET` with what each needs, and in `note` what is missing now. The topic is never in it.
- `GET /ui/api/local-model` **(addition)** → `{"changeable","message","managed": {"possible","message","installed"},"settings": {"mode","port","url","model","model_id",
  "review","auto_update","timeout"},"overridden": {field: where},"state","says","progress","error","running": {"model","version"}|null}`. `state` is that of
  `health.mlx`, `says` a sentence on it, `error` one while it is `unavailable`. `progress`, only while a managed model starts:
  `{"step": "environment"|"packages"|"model","number","of","since","downloaded"}`; `downloaded` is the size of the model's files in Hugging Face's cache.
- `GET /ui/api/code` → the `/health.code` object (`mode`, `logged_in`, `plan`, `reserve`, `remaining_pct`,
  `remaining_read_at`, `remaining_pct_age_s`, `exhausted_until`, `cooldown_until`, `requests`, `fallbacks`,
  `empty_replies` (Qwen Code replies that finished with no text and no tool call), `last_error`, `prompt_tokens`
  (the prompt tokens of every Qwen Code attempt since the start), `cached_tokens` (the part of them its prompt cache
  served), `history_chars`, `duplicate_chars` and `deduped_chars` (the request record's `history` added up since the
  start, once per turn; `duplicate_chars / history_chars` is the share `QWEN_CODE_DEDUPE` could remove))
  plus `"login"`: the dashboard's Qwen Code login (`code/login_flow.LOGIN.snapshot()`):
  `{"state": "idle"|"pending"|"ok"|"failed"|"expired", "user_code", "authorization_url", "expires_at" (epoch s),
  "opened": "chrome"|"browser"|"none"|null, "plan", "error"}` **(addition)**. Read from memory and the login file; nothing
  is sent to auth.qwen.ai, api.qwen.ai or Qwen. No token is ever in it.
- `GET /ui/api/usage` → the `/v1/usage` object as last read **(addition)**. It never reads Qwen (no GET does); the
  page reads with `POST /ui/api/usage/refresh`. `available` is null until the first read. `models`: the models Qwen
  refuses now, `[{"model", "exhausted", "recovers_at" (ISO or null), "seen_at", "message"}]`; empty, or absent on an
  older server, when none is (the page treats both the same). `uploads`: the daily file-upload limit,
  `{"exhausted", "recovers_at" (ISO, approximate, or null), "seen_at", "message"}`; the Usage dialog shows it.
- `GET /ui/api/accounts` **(addition)** → `{"configured", "error", "rotation": {"on","captcha","order","return","events"}, "browser": [...],
  "code": [...], "groups": [{"name","browser","code","projects","other_projects"}], "moves": [...]}`, times ISO in UTC, unknown values null.
  A browser row: `{"id","label","default","enabled","running","signed_in","login_problem","group","limits": [{"kind","model","since","until"}]}`; a Qwen Code
  row has `logged_in`, `verified`, `linked_browser` and `weekly_left_pct` in place of `running`, `signed_in` and `login_problem`. An added account also has
  `deletable` (false: its profile folder or login file is the person's own and is never deleted) and, a browser one, `chats` (how many are recorded). Every row has
  `signin`, null or `{"state": "opening"|"waiting"|"confirmed"|"failed", "reason": null|"timeout"|"cancelled"|"closed"|"wrong_login"|"same_login"|"no_answer"|
  "no_chrome"|"refused", "message", "since", "until", "url", "code"}`: the [sign-in](#routes-that-start-something-and-write-routes) that is waited for, or how the
  last one ended, for 10 minutes. `message` is one sentence for the person, or null; `until` is null while a Qwen Code login is opening and once it is over; `url`
  and `code` are what a Qwen Code login is approved with while it waits. It is always null on the default Qwen Code row, and on every row for a viewer that may not use the
  accounts. Limit kinds: chat, model, upload,
  captcha, block, code_quota, code_rate, reserve. It starts no Chrome and asks Qwen nothing: `running` is true while a tab is attached or a Chrome that the server started runs, false for a
  minute after a Chrome could not be started, else null; `signed_in` is what the last check said, and
  `login_problem` one sentence on why it did not confirm the login (null when it did): `signed_in` is then false when nobody is signed in or Qwen
  refuses the sign-in, and null when Qwen did not say. For the default account, whose chats go on, it is only told; `weekly_left_pct` is null when older than 30
  minutes. After a restart `limits` is empty until a turn meets one again. `moves`: `{"time","request_id","route","model","from","to","reason","note"}`,
  the newest 20 of the kept requests that are over. No email, path or token is in it.
- `GET /ui/api/usage/estimate` **(addition)** → `{"recording","since","rows": [{"account","route","model","period_start","sends","prompt_tokens","tokens_complete",
  "periods","limit","used_pct","at_least","confidence","reason"}]}`, web chat models only. `limit` is `{"sends": [low, high]|null, "prompt_tokens": ...}`; it and
  `used_pct` are null, and `confidence` is "none", until the limit was reached often enough to learn it, and again when more was sent than it allowed. `limit` can be there with
  `used_pct` null: while the limit holds, and when something since the last limit is not known. `confidence`: none or low, never more. `used_pct` is a range, never one number; with
  `at_least` true only its low end says something (the high one is 100). `reason` is one or more whole sentences for the person, with times of the computer qwen-proxy runs on. `period_start` is since when `sends` counts: the end of the last limit, or 24 hours ago when that is later; null while the limit holds.
- Callers that `/health` does not tell of the accounts get the default account only from these routes and from `usage/history`, and a fixed sentence in
  `error`. `GET /ui/api/logs` and `/ui/api/logs/stream` are a 403 for them once there is an `accounts.json`, or was one since the server started; a stream that
  is open then ends.
- `GET /ui/api/usage/history?days=30` (1-180) → what `qwen-proxy usage history --json` prints **(addition)**, read from
  `sends.db`; the *Usage history* dialog shows it. `{"since","days","path","recording","accounts": [{"account","label","models","limits",
  "uploads"}]}`. A model has `route`, `model`, `sends`, `refused`, `unsure`, the token sums (null when Qwen reported none),
  `tokens_unknown`, `tokens_complete`, `chars`, `first` and `last`; a limit has `route`, `kind`, `model`, `times`,
  `last_met`, `recovers_at` and `ended`, and for the chat, model and weekly limits `periods` and `since_then`. A web model also has `estimate`, the fields of a row of
  `/ui/api/usage/estimate` without account, route and model.
- `GET /ui/api/desktop` **(addition)** → `{"id","available","message","login":{"enabled","revision","message"},"update":{"message","offer"},"crash"}`.
  On this computer or a trusted WireGuard peer, read the app status without checking GitHub. `id` is the start in `/control`. Unknown login state:
  `enabled` and `revision` null. `crash` is null or `{"at","message"}`. `offer` is null or `{"sha","installed","offer","expires"}`:
  two full commit ids, an opaque offer and the expiry in Unix seconds. The background check below never authorizes an installation.
- `GET /ui/api/update` → `{"enabled","repo","installed": {"version","commit","short","kind","where"},"latest": {"sha","short","date","message"}|null,"behind","ahead","checked_at","error","command"}`
  from the last check **(addition)**; nothing is sent to GitHub.
- `GET /ui/api/models` → as in the contract, each model with `"project": name|null` **(addition)**;
  `model@project` ids are listed while `QWEN_PROJECT_HEADER=1` and `QWEN_PROXY_LIST_PROJECT_MODELS=1`.

## Routes that start something, and write routes

- `POST /ui/api/control/restart` `{"id"}` **(addition)** → 202 `{"id","after"}` once the app that runs the server has said that it restarts it (at most 10 s). `id` is the
  one of `GET /ui/api/control`: a page that has missed a restart gets a 409 `other_start` instead of a second one. Who asks at the same time gets the same answer. 403
  `not_allowed`; 409 `terminal`, `no_app`, `old_app`, `update`, `stopping`, `busy` or `no_answer`, each with a sentence. The server asks on the pipe on which it
  reported its start, and the app answers on the server's stdin, so no other program or user can ask the app (`restarting.py`). With the
  request goes what the server runs on for each waiting setting. If the start fails, the app writes back those that can be the cause and that
  nobody has changed since, and starts again. If that start fails too, only what is proven stays back (a port in use, a value that cannot be used); the others are the
  person's again and are not in `put_back`. For its own **Restart** and **Start** it compares with `config.env` as of the last start that worked
  ([desktop.md](desktop.md#use-the-window-and-menu)).
- `POST /ui/api/control/put-back/seen` `{}` → the control object, after `put_back` was cleared.
- `POST /ui/api/accounts` `{"kind": "browser", "label", "take_over"?}` or `{"kind": "code", "label", "browser": id|null, "take_over"?}` **(addition)** → the new
  `GET /ui/api/accounts` object with `"added": id`. Adds the account and starts its sign-in, as the next route does. `take_over` (default false): it joins, as the last
  one, the group of the account with the same Qwen login, else the default account's, else the one for other projects; without any, a group `main` is made, the default
  account first, for every project that is in none. 400 with `error.fields` (`label`, `browser`, ...).
- `POST /ui/api/accounts/{id}/login` `{}` → the object. It returns at once; the server waits (`signin.py`), and closing the page changes nothing. A browser account
  (`default` too): its Chrome opens with a window on the computer the server runs on, for at most 10 minutes, until Qwen names the login; while that goes on, a second
  call only brings the window forward. The default account has none with `QWEN_BROWSER=0` (409). A Qwen Code account: the login it has is checked first; when Qwen does not
  confirm it, a device login starts, with its approval page in the Chrome of the linked browser account. A login that is another account's is not kept.
- `POST /ui/api/accounts/{id}/login/cancel` `{}` → the object. Ends the waiting; the account stays, and a Chrome that is open too.
- `DELETE /ui/api/accounts/{id}` `{"delete_profile"?, "forget_chats"?}` for a browser account, `{"delete_credentials"?}` for a Qwen Code one (each default false) → the
  object with `"notice"`: what stays and what is gone. It ends the sign-in that is waited for and the account's Chrome, also one that a command started, when it has that
  account's profile. 409, and the account stays: it answers a request, or one waits at its captcha; the files to delete are the person's own; with `delete_profile`, its
  Chrome could not be closed. Nothing is deleted at Qwen; `delete_credentials` revokes the login there. Once
  the account is out of accounts.json the answer is a 200 whatever happens, and `notice` names what could not be deleted. With the last added account the groups go too, unless one still
  matters ([ACCOUNTS.md](ACCOUNTS.md#undoing-it)).
- `PUT /ui/api/accounts/groups/{name}` `{"browser": [ids], "code": [ids], "projects": [names], "other_projects": bool}` (all four), `DELETE` of the same path, and
  `PATCH /ui/api/accounts/{id}` `{"label"?, "enabled"?, "take_over"?}` (`take_over`: true as above, false takes it out of its group) **(addition)** → the new `GET /ui/api/accounts` object, with `"notice"`: a sentence about chats that stay
  behind or a Chrome that stays open. 400: the body or a rule; 409: the account or group is gone, another command holds the file for 10 s, or accounts.json cannot be
  used; 403 `account_forbidden` for callers that may not use the accounts.

- `POST /ui/api/mcp/{name}/tools` (body `{}` or none) → `{"ok","tools": [{"name","description","allowed","auto"}],"error"}`.
  Starts the server, up to 20 s **(deviation: a GET in the first contract)**.
- `POST /ui/api/mcp/import/claude/list` (body `{}` or none) →
  `{"candidates": [{"key","name","transport","target","source","status","note"}]}` **(deviation: was
  `GET /ui/api/mcp/import/claude`)**. Each listing makes new keys (a hash of a random listing id, the source, the
  name and the target); keys of an earlier listing stop working, and every key expires after 5 minutes.
- `POST /ui/api/settings` `{"key","value"|null,"confirm"?: true}` → `{"ok", "applied", "restart", "note"}`. A value outside the
  setting's `choices` (compared case-insensitively) or its `min`/`max` is 400 `invalid_request`, e.g.
  `QWEN_CODE_MODE: must be one of off, explicit, prefer, fallback` or `QWEN_CODE_RESERVE: must be from 0 to 100%`,
  and nothing is stored.
  Settings that widen access or choose a program, profile, folder or config are refused with 403 `setting_locked` ("… change this with
  `qwen-proxy config set`"), set or unset: `QWEN_HOST`, `QWEN_PUBLIC_URL`, `QWEN_PROXY_ALLOWED_HOSTS`, `QWEN_PROXY_ALLOWED_ORIGINS`,
  `QWEN_PROXY_UI`, `QWEN_CHROME`, `QWEN_BROWSER_PROFILE`, `QWEN_PROXY_MCP_CONFIG`, `QWEN_PROXY_URL`, `QWEN_PROXY_DUMP_SSE`,
  `QWEN_PROXY_ALLOW_API_RESET`, `QWEN_PROXY_UPDATE_REPO` (`dashboard.LOCKED`).
  **(Addition)** Only this computer or a trusted WireGuard peer changes `QWEN_PROXY_WIREGUARD`, `QWEN_PROXY_BROWSER_PATH`, `QWEN_PROXY_NTFY_URL`,
  `QWEN_PROXY_NTFY_TARGET` and the `QWEN_PROXY_MLX_*` other than the timeout (`setup_api.TRUSTED`); others get 403 `not_allowed`. Where a slip
  costs something the answer is a 409 `needs_confirmation`, and nothing is saved: `message` is the question, and the same request with
  `"confirm": true` is the yes. Asked about are: the managed local model and another model for it, its automatic updates, the review of replies, every change of
  the WireGuard address, a new topic in place of one, and another browser. `QWEN_PROXY_BROWSER_PATH` takes `chrome`, `edge`, `brave` or `chromium` when it is
  installed, never a path; the managed model is a 409 `not_here` on anything but a Mac with Apple silicon.
  `applied` is true only when the running server now uses the value. When a flag, the environment or a `.env`
  file wins, the answer is `applied: false, restart: false` with a `note` saying which source wins
  **(deviation: a restart would not help)**; settings read only at start give `restart: true`.
- `POST /ui/api/alerts/topic` `{"confirm"?: true}` **(addition)** → the `GET /ui/api/alerts` object with `"subscribe"`: makes a random topic on ntfy.sh and uses it at once.
  `POST /ui/api/alerts/subscribe` `{}` → `{"topic","server","web","app"}`: the topic, its web page and the link that opens ntfy's Android app. These two
  answers are the only ones that hold it. `POST /ui/api/alerts/test` `{}` → `{"ok","message"}`: one test alert, as `qwen-proxy notify-test` sends it, and what became of it.
  `POST /ui/api/alerts/off` `{}` → the object. 403 `not_allowed`; 409 `alerts_off` without a topic; 409 `overridden` when a flag, the environment or `.env` sets it.
- `POST /ui/api/local-model` `{field: value|null, ..., "confirm"?}` **(addition)** → the `GET /ui/api/local-model` object: saves the fields in one write and uses them at once.
  `{"mode": "off"}` also ends an installation. Sending `{"mode": "managed"}` again after a failure asks before retrying. 400 with `error.fields`.
  `POST /ui/api/local-model/test` `{}` → `{"ok","message"}`: one short question to it, which counts as no repair.
- `POST /ui/api/chats/prune` `{"ids","confirm": "DELETE <n>","older_than"?}` → `{"deleted","gone","failed","errors"}`;
  ids must be UUIDs in this login's record, at most 200, no repeats; deletion goes through `chats.delete_chats`. A login that was refused, a captcha or
  a WAF block ends it early, with `"stopped: WHY"` last in `errors`. It can take minutes (a captcha waits up to 3; one by one, a second apart, after
  a refused batch), so the page waits up to 15 minutes for the answer.
  With `older_than` (as for `GET /ui/api/chats`, e.g. `7d`; 400 when it cannot be read) a chat is deleted only if it is still unused for that
  long at the moment the request to Qwen leaves: looked at before a batch, again after a captcha or another wait, and before each single one.
  A chat used since, one with a turn running in it now and one no longer in the record stay, and are counted in `"kept"`. Without the
  field the server still checks the login, the record and running turns. Without either field (`account`, `older_than`) it reports any kept chats in `errors` instead of `kept`.
  With `"account"` (an id, or `default`) **(addition)** all ids must be chats of that account, and they are deleted with its login only: an added account's
  Chrome must run and be signed in with the login that is known for it, asked again after every wait. No Chrome is started. The answer then
  always has `kept` (a chat with a turn running stays, also without `older_than`) and `"stopped"`: null or `{"reason","message"}`, with the reasons above and
  `owner_unknown`, `wrong_login`, `unchecked` (Qwen did not say whose sign-in it is, or it is not known whose it should be), `unreadable`, `captcha`, `limit`, `error`.
  A stop leaves the untried chats in the record; they aren't counted as used (`kept`). A limit (429)
  stops the run, here and without `account`. Unknown and removed accounts have different 400 messages. Without the field it is the default login's chats, as before.
- `POST /ui/api/chats/retitle/preview` `{"account","ids"}` **(addition)** → `{"account","changes","skipped","stopped"}`. One account, up to 200 ids.
  Each proposed change is `{"id","before","title","proof"}`. `POST /ui/api/chats/retitle` `{"account","changes","confirm":true}` sends the changes
  exactly as previewed → `{"account","renamed","skipped","failed","stopped"}`. `renamed` lists ids; `skipped` and `failed` list `{"id","reason"}`.
  `stopped` is null or `{"reason","message"}`. The page does not retry a confirmed rename automatically.
- `POST /ui/api/chats/forget` `{"ids"}` → `{"forgotten"}`. Rechecks for running turns at submission and skips those chats, adding `"kept"` with their count when nonzero. `running` takes precedence over other row reasons, even on older records.
- `POST /ui/api/mcp/{name}` `{"disabled"?, "auto_approve"?: {tool: bool}, "allowed"?: {tool: bool}}` → the server object.
  Blocking a tool of a server with no `allowedTools` lists its tools once (starts it).
- `POST /ui/api/captcha/focus` `{"account"?: id}` → `{"ok"}`; false when no browser tab is open (it never launches one).
  `account` is an added account; without it, or with `default`, it is the default one. Also false for an unknown or removed id, and for
  any added account when the caller is not shown them (`health.accounts`).
- `POST /ui/api/captcha/recheck` `{"account"?: id}` → `{"state": "clear"}` or state `cooldown`, `verification` or
  `unavailable`. `account` as above; where `focus` answers false for it, this answers `unavailable`.
  Only *Recheck proxy tab* sends this request ([token and same-origin checks](#tokens-and-origins)),
  not the status poll. It inspects the attached tab without launching or refreshing it or sending a chat.
  The recheck can end a cooldown only if the same tab loaded a new Qwen page after the block and no verification
  is detected. Neither `clear` nor an elapsed timer guarantees Qwen will accept the next web request.
- `POST /ui/api/usage/refresh` `{"refresh"?: true}` → the usage object. Reads Qwen when the last read is over 3 min old;
  `refresh: true` reads now, at most every 30 s **(addition)**.
- `POST /ui/api/usage/reset` `{"grantId", "confirm": "USE <grantId>"}` → `{"ok", "grant_id", "note", "usage"}`. Spends the
  reset card (it must be one Qwen lists now); restores the weekly Agent limit only. 400 `fields.confirm` without the exact
  text, 404 `unknown_reset_card`, 409 `reset_conflict`. Logged at WARNING. Works whatever `QWEN_PROXY_ALLOW_API_RESET`
  says (that setting is for `POST /v1/usage/reset` only, and is locked here) **(addition)**.
- `POST /ui/api/desktop/check` `{"id"}` and `POST /ui/api/desktop/login` `{"id","enabled":boolean,"revision"}` **(additions)** → the desktop object.
  Check for an update or set Launch at Login using the last revision read. `POST /ui/api/desktop/install` `{"id","offer","sha","confirm":true}`
  → 202 `{"id","after"}` when the app accepts the request, not a promise the installation will succeed. The page sends the original offer and
  commit only after confirmation. It never repeats these writes automatically, even after a change of server.
- `POST /ui/api/update/check` → the update object after asking GitHub (at most every 30 s; otherwise the last check)
  **(addition)**.
- `POST /ui/api/code/login` → the login object of `GET /ui/api/code` **(addition)**. Starts Qwen Code's device login
  (`LOGIN.start()`): asks auth.qwen.ai for a code, opens the approval page in a new Chrome window (`code/tab.py`, so the Qwen tab
  is not hidden) and polls in the
  background; it answers once the code is shown. While one is pending it returns that one. Already logged in: `state`
  `ok` without a request.
- `POST /ui/api/code/login/cancel` → the login object, after a pending login is stopped **(addition)**.
- `POST /ui/api/code/logout` → the `GET /ui/api/code` object plus `"logged_out"` (false: there was no login) and
  `"error"` **(addition)**. Stops a pending login, forgets the stored login and revokes its refresh token at
  auth.qwen.ai (`CodeAuth.logout`, as `qwen-proxy code logout`). When the revoke fails the login is still forgotten here
  and `error` says so (200).
- `POST /ui/api/account/recheck` → a bare JSON array of doctor rows **(deviation: not wrapped in an object)**;
  reads Qwen at most once per 30 s.

### MCP servers

The MCP tab and `/ui/api/mcp` manage the servers Qwen can call (stdio, Streamable HTTP or SSE).
Other agents call Qwen at `/mcp` on the running proxy (Streamable HTTP, [SPEC §10](SPEC.md)).

- `POST /ui/api/mcp` body `{"name","transport","command","args","env","url","headers","timeout","disabled"}` →
  the new server object. Unknown fields are a field error. A new server never has auto-approved tools.
  400 with `fields` for invalid input; 409 `mcp_exists` for a taken name. On add or edit, the recursion guard
  returns 400 `mcp_self` for this proxy's own `/mcp` URL (field `url`) or a command that would run the legacy
  `qwen-proxy-mcp` or `qwen-portal-mcp` server (field `command`).
- `PUT /ui/api/mcp/{name}` same body, every field optional → the updated object. Fields left out keep their
  value; a new `name` renames the server in place (409 if taken). Unknown keys of the entry,
  `autoApprove` and `allowedTools` are kept. For `env`/`headers`: `"***"`, `""` or the mask of the stored value keeps
  it, `null` removes the key, a key left out is kept. **(Addition)** A mask in `args` or `url` stands for the stored
  secret it was shown for, wherever it now is: a masked argument goes back to the stored one after the same flag,
  else at the same index, else the only one shown that way; a masked piece (a whole argument, a `KEY=` value, a URL
  password, path segment, query value or fragment) to the stored piece with that mask at the same place, else the
  only one with that mask. A value in the exact mask form that matches no stored secret, or several that nothing
  tells apart, is a 400 field error (`fields.args`/`url`/`env`/`headers`: "re-enter the secret value for …") and
  nothing is saved; the same holds for `POST /ui/api/mcp`, which has no stored secrets. A value stored as it is
  (even one that looks like a mask) is kept. Changing `transport` clears the fields of the old one.
- `DELETE /ui/api/mcp/{name}` body `{"confirm": "<name>"}` → `{"removed": true}`; 400 (`fields.confirm`) otherwise, 404 if missing.
- `POST /ui/api/mcp/import/claude` body `{"keys": [...]}` → `{"imported": [name], "skipped": [{"name","reason"}]}`.
  An unknown, expired or superseded key is 400 `stale_import` and nothing is imported. Only candidates that
  were `new` when listed AND are still new against the file are imported (`merge_candidates`); used keys stop working.
- Each add, edit, delete and import is logged at WARNING with the name and the masked target, never `env` or `headers`.

### Projects

- `POST /ui/api/projects` `{"name", "directory"?, "make_default"?}` → the `GET /ui/api/projects` object.
  Adds the name to `QWEN_PROJECTS_ALLOWED`, maps `directory=name` in `QWEN_PROJECT_MAP` (replacing another
  mapping of the same folder), and with `make_default` sets `QWEN_PROJECT` and drops `QWEN_PROJECT_ID`
  (a pinned id would otherwise still win). 400 `fields.name` for an empty name, over 150 characters, spaces at
  either end, or one with `=` `;` `,` `@` `/` `\` `?` `#` `%`, `..` or a control character (`projects.check_project_name`,
  the same check `config set` applies to `QWEN_PROJECT`, `QWEN_PROJECTS_ALLOWED` and the `QWEN_PROJECT_MAP` names;
  `/v1/models` and the dashboard never list a name it refuses); `fields.directory` for a folder with `=` or `;`.
  The page puts names into paths with `encodeURIComponent`.
- `DELETE /ui/api/projects/{name}` → the updated object; removes the name from the allowed list, the map and
  the default (case-insensitively). 404 when no setting names it. Nothing is created or deleted at Qwen.
- Values are written with `settings_store.set_values` (the checks of `config set`, one write) and applied to
  the running server unless a flag, the environment or a `.env` file sets that key; then `restart` is true
  (until a later save applies it) and `note` names the winning source.
