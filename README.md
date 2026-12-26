# qwen-proxy

**Use your own [chat.qwen.ai](https://chat.qwen.ai) account as a local, OpenAI-compatible API** (`http://127.0.0.1:8090/v1`), so any OpenAI client, such as [Enma Studio](https://enma.studio/), an editor, an SDK or a coding agent, can talk to Qwen models like `qwen4-max`.

![The qwen-proxy dashboard in dark mode, Overview tab: the navigation rail on the left and the usage strip at the top; the API and MCP addresses beside the local assistance status, the weekly Agent limit at 72.5% with the plan, credits and reset cards, the recent chat requests with their median times and a chart, and the account checks](.github/readme/dashboard-status.png)

qwen-proxy is an unofficial project: read the [Disclaimer](#disclaimer) before you use it.

## What it does

- **OpenAI-compatible API on your own Qwen account.** Chat completions with streaming, reasoning (`reasoning_content`), web search and Qwen's other chat modes, picked by [model suffix](#models). By default every request runs in a real Chrome tab on chat.qwen.ai, signed in with your login.
- **[Qwen Code route](#qwen-code-route).** With a Plus or Pro plan, agent turns can go to Qwen Code's API (api.qwen.ai) instead: no browser and no captcha.
- **[Tool calling](#tool-calling)** for OpenAI clients (`tools` / `tool_calls`).
- **[Dashboard](#dashboard)** at `http://127.0.0.1:8090/ui`: limits and health, requests with a timing breakdown, logs, projects, chats, MCP servers, models and settings, in light or dark mode, with a built-in chat.
- **[File attachments](#file-attachments)** in chat requests: PDF, Word, Excel, PowerPoint, text and code files and images, uploaded to Qwen for you.
- **[Qwen Projects](#qwen-projects).** File chats under a project, chosen per request by header, `model@project` or the system prompt's project folder.
- **[Captcha handling](#captchas).** The Chrome window comes forward and beeps for you; an opt-in solver can drag Qwen's slider; [unattended mode](#running-unattended) makes captchas rarer.
- **[MCP](#mcp) both ways.** Local agents can ask Qwen over Streamable HTTP at `/mcp`, and Qwen can use approved tools from your MCP servers.
- **[Images, video and speech](#images-video-and-speech)** on OpenAI-style endpoints: text-to-image, image edits, text-to-video and text-to-speech.

Also: [chat reuse](#chat-reuse) (a follow-up continues the same Qwen chat instead of resending the history), [backup models and refusal retries](#backup-models-and-refusals) (before anything reaches your client, in the same Qwen chat), [chat titles and cleanup](#chat-titles-and-cleanup) (`qwen-proxy chats prune` deletes old chats qwen-proxy created), [login options](#login-and-tokens) (your Chrome login, a Qwen API key, or a browser-less mode), and [local only by default](#security) (binds to `127.0.0.1`, with an optional second listener for [trusted WireGuard peers](#wireguard)).

## Quick start

You need Python 3.10 or newer and a Chromium-based browser (Chrome, Chromium, Edge or Brave).

**1. Install**

```powershell
pip install "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
```

**2. Log in once, then start the server**

```powershell
qwen-proxy warmup   # log in at chat.qwen.ai in the indicated browser and leave it open
qwen-proxy          # starts the server and prints its address
```

**3. Point your client at it**

```text
Base URL   http://127.0.0.1:8090/v1
API key    anything, for example qwen-proxy
Model      qwen4-max
```

For a [local MCP client](#use-qwen-from-other-agents), choose **Streamable HTTP** and use the MCP URL printed at startup (normally `http://127.0.0.1:8090/mcp`) instead of `/v1`.

To run without keeping a terminal open, use the optional [macOS menu bar or Windows notification area app](#menu-bar-and-notification-area) instead of starting the server in step 2.

For more ways to install, a first request with curl or Python, and what each step does, see [Install](#install) and [First run](#first-run).

## Contents

- **Start here:** [How it works](#how-it-works) · [Common tasks](#common-tasks) · [Disclaimer](#disclaimer) · [Install](#install) · [First run](#first-run) · [Menu bar and notification area](#menu-bar-and-notification-area) · [Use with Enma Studio](#use-with-enma-studio) · [Coming from qwen-portal](#coming-from-qwen-portal) · [Updates](#updates)
- **Features:** [Dashboard](#dashboard) · [Qwen Code route](#qwen-code-route) · [Usage and limits](#usage-and-limits) · [Login and tokens](#login-and-tokens) · [Captchas](#captchas) · [Running unattended](#running-unattended) · [When Qwen stalls](#when-qwen-stalls) · [Qwen Projects](#qwen-projects) · [Chat reuse](#chat-reuse) · [Chat titles and cleanup](#chat-titles-and-cleanup) · [Prompt style](#prompt-style) · [Tool calling](#tool-calling) · [Local assistance (llama.cpp and MLX-VLM)](#local-assistance) · [Backup models and refusals](#backup-models-and-refusals) · [Running several agents at once](#running-several-agents-at-once) · [File attachments](#file-attachments) · [Images, video and speech](#images-video-and-speech) · [MCP](#mcp): [Connect an agent over HTTP](#use-qwen-from-other-agents) / [Let Qwen use tools](#let-qwen-use-tools) · [Security](#security) · [Recommended Qwen account settings](#recommended-qwen-account-settings)
- **Reference:** [Configuration](#configuration) · [CLI](#cli) · [Endpoints](#endpoints) · [Models](#models) · [Errors](#errors) · [Troubleshooting](#troubleshooting) · [Development](#development) · [Credits](#credits) · [License](#license)

## How it works

Your client sends an OpenAI request to qwen-proxy. qwen-proxy sends it on to Qwen by one of two routes and passes the reply back.

```mermaid
flowchart LR
    client["Your client<br/>Enma, SDK, agent"] <-->|"OpenAI API<br/>127.0.0.1:8090/v1"| proxy["qwen-proxy"]
    proxy <-->|"web route (default)"| tab["Your Chrome tab<br/>chat.qwen.ai"]
    proxy <-->|"Qwen Code route<br/>QWEN_CODE_MODE"| code["api.qwen.ai"]
```

| Route | How it reaches Qwen | Counts against | Captchas |
|---|---|---|---|
| **Web** (default) | A `fetch()` inside your logged-in chat.qwen.ai tab, driven over the Chrome DevTools Protocol | Qwen's chat limit | Possible; see [Captchas](#captchas) |
| **Qwen Code** (opt-in, Plus or Pro) | Qwen Code's OpenAI-compatible API, with qwen-proxy's own Qwen Code login | The weekly Agent limit | None |

## Common tasks

| I want to... | Do this | Read more |
|---|---|---|
| Use it from Enma Studio | Base URL `http://127.0.0.1:8090/v1`, model `qwen4-max` | [Use with Enma Studio](#use-with-enma-studio) |
| Log in to Qwen Code | **Log in to Qwen Code** on the dashboard's Overview, or `qwen-proxy code login` | [Qwen Code route](#qwen-code-route) |
| Send agent turns to Qwen Code first | *When to use it* in the dashboard's Qwen Code card, or `qwen-proxy config set QWEN_CODE_MODE prefer` | [Qwen Code route](#qwen-code-route) |
| Run it unattended | Set `QWEN_PROXY_AUTO_LOGIN`, keep the Qwen tab in its own window | [Running unattended](#running-unattended), [Logging back in](#logging-back-in) |
| Deal with a captcha | Solve it in the Chrome window that came forward | [Captchas](#captchas) |
| Check my Qwen account setup | `qwen-proxy doctor` | [Recommended Qwen account settings](#recommended-qwen-account-settings) |
| Use several Qwen accounts | **Add account** on the dashboard's Accounts page | [Several Qwen accounts](docs/ACCOUNTS.md) |
| See my plan, weekly limit and credits | The dashboard's top bar, or `qwen-proxy usage` | [Usage and limits](#usage-and-limits) |
| See what was sent and which limits were met | **History** on the dashboard's Overview, or `qwen-proxy usage history` | [What qwen-proxy sent](#what-qwen-proxy-sent) |
| Try a model myself, with files | The dashboard's Chat tab, `http://127.0.0.1:8090/ui#chat` | [The Chat tab](#the-chat-tab) |
| Send a PDF or other file with a request | A `file` content part | [File attachments](#file-attachments) |
| Change a setting | The dashboard's Settings tab, or `qwen-proxy config set KEY VALUE` | [Configuration](#configuration) |
| Get an alert on my phone when Qwen needs me | The phone alerts in the dashboard's Settings: make a topic, subscribe the phone, send a test | [Mobile alerts](#mobile-alerts-with-ntfy) |
| Use the dashboard from my phone | The WireGuard address in the dashboard's Settings, then **Restart now** | [WireGuard](#wireguard) |
| Update qwen-proxy | **Overview → Update → Check for updates** on the dashboard, or run the line that `qwen-proxy update` prints | [Updates](#updates) |
| Delete old chats it created | **Delete chats unused for 7 days** on the dashboard's Qwen chats tab, or `qwen-proxy chats prune` | [Chat titles and cleanup](#chat-titles-and-cleanup) |
| Let Claude Code or another local agent ask Qwen | Choose Streamable HTTP and paste the **MCP (HTTP)** URL printed by `qwen-proxy` | [Use Qwen from other agents](#use-qwen-from-other-agents) |
| Understand an error | Look up its `code` | [Errors](#errors), [Troubleshooting](#troubleshooting) |

## Disclaimer

**Unofficial project.** qwen-proxy is an independent, community-made tool. It is not affiliated with, endorsed by, or sponsored by Alibaba Group, Alibaba Cloud, or the Qwen team. "Qwen" and related names and logos are trademarks of their respective owners and are used here only to describe what the tool connects to.

**Your account, your responsibility.** qwen-proxy works with your own Qwen account and acts on your behalf. You alone are responsible for following Qwen's Terms of Service and usage policies. Automated or high-volume use can lead to rate limiting, restrictions, or suspension of your account.

**Captchas go to you.** When Qwen shows a captcha, qwen-proxy brings the browser window forward and waits for a person to complete it. Only if you turn on `QWEN_PROXY_CAPTCHA_SOLVE` (off by default) does it first drag Qwen's slider captcha once itself, in your own browser tab; any other captcha, and a slider it does not pass, still goes to you. It never sends a captcha to an outside solving service. Whether solving a captcha automatically is allowed is yours to check against Qwen's terms.

**No warranty.** The software is provided "AS IS", without warranty of any kind (see [LICENSE](LICENSE)). The authors accept no liability for any loss or damage arising from its use, including lost or suspended accounts and lost or exposed data.

**Your data.** Prompts, files, and tool results you send through qwen-proxy go to Qwen and are handled under Qwen's own privacy terms. MCP tools run on your machine with your user permissions; review what each server can do and which tools you approve.

**Lawful use only.** Use qwen-proxy for lawful personal, research, or educational purposes. This disclaimer is not legal advice; if you are unsure whether your use is permitted, consult the applicable terms or a qualified professional.

---

# Getting started

## Install

Requires Python 3.10 or newer and a Chromium-based browser (Chrome, Chromium, Edge or Brave).

From GitHub:

```powershell
pip install "git+https://github.com/get2work/qwen-proxy.git"

# with the optional MCP SDK, needed for /mcp and letting Qwen use MCP tools
pip install "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
```

From a local clone:

```powershell
git clone https://github.com/get2work/qwen-proxy.git
cd qwen-proxy
pip install ".[mcp]"      # or: pip install .   (without MCP)
```

This installs the `qwen-proxy` command. `python -m qwen_proxy` does the same thing.

For terminal-only use on Windows, `pip install --user` puts `qwen-proxy.exe` in `%APPDATA%\Python\Python3XX\Scripts`. Add that folder to `PATH`, or use `python -m qwen_proxy`.

## First run

1. **Sign in to chat.qwen.ai in the browser qwen-proxy uses.**

   ```powershell
   qwen-proxy warmup
   ```

   On macOS and Windows, the default is Chrome with a dedicated [profile](#chrome-login-default) at `~/.qwen/browser-profile`. `warmup` prints the profile path on launch. If a browser already answers on DevTools port 9222, `warmup` attaches to it instead and warns that its profile may differ.

   Log in at chat.qwen.ai in that window, finish any verification and leave it open. For use with agents, set up the account as in [Recommended Qwen account settings](#recommended-qwen-account-settings); `qwen-proxy doctor` checks it.

2. **Start the server.**

   ```powershell
   qwen-proxy
   ```

   The terminal shows the default model, the Web UI (`/ui` when enabled), the OpenAI base URL (`/v1`), `/v1/models` and `/v1/chat/completions`. The **MCP (HTTP)** line shows the [local MCP URL](#use-qwen-from-other-agents) or explains what's missing (the `[mcp]` extra or a loopback bind).

   Routine logs stay out of the terminal by default. See **Logs** on the [dashboard](#dashboard), or use `qwen-proxy serve --log-level info` or `QWEN_DEBUG=1` for console diagnostics.

   If you skip step 1, the server tries to attach to or launch the browser at startup and tries again on the first request if needed. Until you log in there, requests run as a guest, and guests cannot use `qwen4-max`.

3. **Point your client at it.**

   | Setting  | Value |
   |----------|-------|
   | Base URL | `http://127.0.0.1:8090/v1` |
   | API key  | anything, e.g. `qwen-proxy` (only a real [Qwen API key](#api-keys) is used) |
   | Model    | `qwen4-max`, or any id from `/v1/models` |

If port 8090 is busy and you have not set a port yourself, qwen-proxy takes the next free one (up to 8190) and prints `port 8090 is busy; using 8091`.

Tools that read the standard variables need `$env:OPENAI_BASE_URL = "http://127.0.0.1:8090/v1"` and `$env:OPENAI_API_KEY = "qwen-proxy"`.

<details>
<summary><b>Send a first request</b> with curl, PowerShell or the OpenAI Python SDK</summary>

With curl (`curl.exe` ships with Windows 10 and later):

```powershell
'{"model": "qwen4-max", "messages": [{"role": "user", "content": "Hello"}]}' |
  curl.exe -s http://127.0.0.1:8090/v1/chat/completions -H "Content-Type: application/json" --data-binary "@-"
```

With PowerShell's own `Invoke-RestMethod`:

```powershell
$body = @{ model = "qwen4-max"; messages = @(@{ role = "user"; content = "Hello" }) } | ConvertTo-Json -Depth 5
(Invoke-RestMethod http://127.0.0.1:8090/v1/chat/completions -Method Post -ContentType "application/json" -Body $body).choices[0].message.content
```

With the OpenAI Python SDK (`pip install openai`; not a dependency of qwen-proxy):

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8090/v1", api_key="qwen-proxy")
reply = client.chat.completions.create(model="qwen4-max", messages=[{"role": "user", "content": "Hello"}])
print(reply.choices[0].message.content)
```

</details>

## Menu bar and notification area

After [signing in](#first-run), stop any server running in a terminal with `Ctrl+C`. If the tray controller is running, choose **Quit Qwen Proxy** before running the install commands below.

Activate a per-user virtual environment you can keep in place. The launcher runs Python in isolated mode (`-I`), so it can't see packages installed with `--user` or supplied through `PYTHONPATH`. Reinstall with dependencies to pick up the latest Git revision even when the version number hasn't changed:

```powershell
python -m pip install --force-reinstall "qwen-proxy[mcp,tray] @ git+https://github.com/get2work/qwen-proxy.git"
qwen-proxy tray install
```

This creates a launcher for your user account. Open it normally:

- **macOS:** In Finder, open `~/Applications/Qwen Proxy.app`. Click the menu bar icon for the menu.
- **Windows:** Open **Qwen Proxy** from the Start menu. Right-click the icon by the clock for the menu. The launcher uses the virtual environment's `pythonw.exe`. The window needs `tkinter` (select **Tcl/Tk and IDLE** in the Python.org installer).

The launcher starts the server without a terminal. The [control window](docs/desktop.md) shows server status and connection links. Closing it only hides the window. Choose **Show Window** from the menu to bring it back. Windows versions without **Show Window** are tray-only. Use the [manual upgrade steps](docs/desktop.md#update-an-existing-installation-once) to move to a version with the window.

Use **Start**, **Stop** or **Restart** in the window or menu. **Stop** leaves the controller open. The menu also has **Open Dashboard**, **Launch at Login** (off by default, just for your account) and **Quit Qwen Proxy**. Only one controller runs at a time.

Keep the virtual environment in place: the launcher uses its Python. The server reads your usual [saved settings](#configuration) (`~/.qwen-proxy/config.env` by default), including [WireGuard](#wireguard). The app doesn't change your shell configuration. Use `qwen-proxy config set` for settings you need outside the terminal rather than relying on shell variables or one-off flags.

To remove just the launcher and login registration, choose **Quit Qwen Proxy**, then run `qwen-proxy tray uninstall`. This keeps the Python package and your configuration.

## Use with Enma Studio

In [Enma Studio](https://enma.studio/), add an OpenAI-compatible provider with:

- base URL `http://127.0.0.1:8090/v1`
- any API key, e.g. `qwen-proxy`
- model `qwen4-max`

Then let qwen-proxy file each chat under the Qwen Project of the folder Enma works in, and allow the project names it may create:

```powershell
qwen-proxy config set QWEN_PROJECT_FROM_PROMPT 1
qwen-proxy config set QWEN_PROJECTS_ALLOWED my-app,other-app
```

Restart `qwen-proxy` after a `config set`. If the [Qwen Proxy app](docs/desktop.md) runs it: **Restart now** on the dashboard, in the bar above every tab or on **Overview** beside **Health**, or **Restart** from the app's icon.

<details>
<summary><b>Details:</b> how Enma's projects map to Qwen Projects, and how to check it works</summary>

- Enma's system prompt for every chat and sub-agent names the project folder (`You work inside a single project directory: D:\code\my-app`). qwen-proxy reads that line and uses the Qwen Project `my-app`, creating it if the name is in `QWEN_PROJECTS_ALLOWED`. Details: [Project from the system prompt](#project-from-the-system-prompt).
- Each Enma chat and sub-agent keeps its own Qwen chat through [chat reuse](#chat-reuse); later turns post only the new messages.
- Keep the project's instruction and files empty on chat.qwen.ai, because Qwen applies them to every chat in the project.
- Turn off account memory, custom instructions and the built-in tools as in [Recommended Qwen account settings](#recommended-qwen-account-settings), and run `qwen-proxy doctor` to check.

After a request from Enma, check `/health`:

```powershell
(Invoke-RestMethod http://127.0.0.1:8090/health) | ConvertTo-Json -Depth 5
```

You should see:

- `project.last.source` is `prompt` and `project.last.name` is the folder name (`my-app`).
- `chat_reuse.enabled` is `true`, and from the second turn of a chat on, `chat_reuse.reused` grows and `chat_reuse.last_reason` is `reused`.
- `captcha.pending` is `false`. If it is `true`, solve the captcha in the Chrome window.
- `account.memory` and `account.custom_instruction` are `off`, and `account.tools_on` lists nothing but image generation or web search. Otherwise see [Recommended Qwen account settings](#recommended-qwen-account-settings).

</details>

## Coming from qwen-portal

qwen-proxy replaces qwen-portal's headless server. Stop qwen-portal, then:

```powershell
pip uninstall qwen-portal
pip install "qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"
qwen-proxy config import-portal --dry-run   # shows what would be copied
qwen-proxy config import-portal
```

The default Chrome profile (`~/.qwen/browser-profile`) and DevTools port (9222) are unchanged. If you set a relative profile path, check [where it now points](#chrome-login-default).

<details>
<summary><b>Details:</b> what <code>import-portal</code> copies, and the old and new names side by side</summary>

`import-portal` copies `~/.qwen-portal/config.env` into `~/.qwen-proxy/config.env`, renaming `QWEN_PORTAL_*` keys to `QWEN_PROXY_*`, and copies or merges `~/.qwen-portal/mcp.json` into `~/.qwen-proxy/mcp.json`. Keys you already set in qwen-proxy are kept unless you pass `--overwrite`. Entries that run `qwen-portal-mcp` are not imported, since an MCP server that calls itself would loop. `~/.qwen-portal` is left unchanged, and uninstalling qwen-portal does not delete it.

| qwen-portal | qwen-proxy |
|---|---|
| `qwen-portal --headless` | `qwen-proxy` |
| `qwen-portal-warmup` | `qwen-proxy warmup` |
| `qwen-portal-mcp` | [Streamable HTTP at `/mcp`](#use-qwen-from-other-agents) |
| `~/.qwen-portal/config.env` | `~/.qwen-proxy/config.env` |
| `~/.qwen-portal/mcp.json` | `~/.qwen-proxy/mcp.json` |
| `QWEN_PORTAL_CONFIG` | `QWEN_PROXY_CONFIG` (an environment variable only; not copied) |
| `QWEN_PORTAL_DUMP_SSE`, `_CAPTCHA_SOUND`, `_CAPTCHA_FOCUS` | `QWEN_PROXY_DUMP_SSE`, `_CAPTCHA_SOUND`, `_CAPTCHA_FOCUS` |
| `QWEN_PORTAL_MCP_CONFIG`, `_URL`, `_MCP_MODEL`, `_MCP_TIMEOUT`, `_MCP_LOG_LEVEL` | `QWEN_PROXY_MCP_CONFIG`, `_URL`, `_MCP_MODEL`, `_MCP_TIMEOUT`, `_MCP_LOG_LEVEL` |
| `QWEN_API_KEY`, `QWEN_TOKEN`, `QWEN_HOST`, `QWEN_PORT`, `QWEN_BROWSER*`, `QWEN_PROJECT*`, `QWEN_REUSE_*` | unchanged |
| `QWEN_CHROME` (warmup only) | still read, by the server too; the new name `QWEN_PROXY_BROWSER_PATH` wins |
| Terminal UI, line REPL, agent launchers, Python library | not part of qwen-proxy |

`QWEN_PORTAL_*` environment variables are not read. While `~/.qwen-portal` has settings and `~/.qwen-proxy` has none, `qwen-proxy` prints a one-line reminder to run `import-portal`.

</details>

## Updates

qwen-proxy never installs updates automatically. Background checks and `qwen-proxy update` only report what's available.

**macOS and Windows:** When the [Qwen Proxy app](docs/desktop.md#subsequent-updates) runs the server, choose **Overview → Update → Check for updates** on the dashboard. If offered, choose **Review update…**, compare the two commits and confirm with **Install update**. Finish active requests and sign-ins first. Leave the app open: it stops its server, installs that exact commit from `get2work/qwen-proxy` in the same virtual environment and relaunches. You can also use **Check for Updates** and **Install Update…** in the control window. Only pip installs from the official Git URL in a writable, isolated virtual environment qualify.

**Manual update:** Stop qwen-proxy. In the [menu bar or notification area app](#menu-bar-and-notification-area), choose **Quit Qwen Proxy**. Then run:

```sh
qwen-proxy update
```

**This installs nothing.** It prints the status and the line that updates qwen-proxy, with the full path of the Python that qwen-proxy runs on. Copy that line and run it, then start qwen-proxy again. You don't need to activate the virtual environment. `--check` asks GitHub again.

- **If it prints `to update` in front of `python -m pip`,** your version is older than this. The command begins at `python` and works only in the activated virtual environment; [here is how to do it without one](docs/LIVE_TEST.md#if-it-prints-to-update-and-python--m-pip).
- **If a package is missing after an update,** run the line again without `--no-deps`. For the app, repeat its [install steps](#menu-bar-and-notification-area).
- Without app controls, the dashboard shows the steps for the app and, folded under them, the command. There and in `/health` it has plain `python`, because they never show a path of your computer's Python.

<details>
<summary><b>Details:</b> how the update check works, and how to turn it off</summary>

qwen-proxy looks for a newer commit on `main` of [get2work/qwen-proxy](https://github.com/get2work/qwen-proxy) once at start (in the background) and every 12 hours, through GitHub's API without a login, and compares it with what is installed: the commit pip recorded for a `git+https` install, or the checkout's `HEAD` for an editable or source install. These background checks only report the result. When it is behind, qwen-proxy logs one INFO line, the dashboard shows "Update available (N commits behind)", and `/health` has `update: {installed, latest, behind, checked_at, command}`.

GitHub's rate limit (60 requests an hour without a login) and network errors are only noted in the status. `QWEN_PROXY_UPDATE_CHECK=off` turns it off completely: no request is made.

</details>

---

# Features

## Dashboard

While the server runs, open the Web UI address shown in the terminal (normally `http://127.0.0.1:8090/ui`). It shows what qwen-proxy is doing: your Qwen [usage and limits](#usage-and-limits), the server and account checks, recent requests with a timing breakdown each, live logs, projects, chats, MCP servers, models and settings, and it has a Chat tab to talk to the proxy's models yourself. You can change settings and manage MCP servers there.

A rail on the left groups the tabs:

| Tab | What it is for |
|---|---|
| **Overview** | The API and MCP addresses, local assistance, your limits, the latest chat requests (typical total and first-byte time, errors), the account checks with *Re-read the account*, health tiles, the [Qwen Code](#qwen-code-route) card with its login, the update notice, reset cards and credits |
| **Chat** | A chat with the proxy's own models, with file and image attachments ([below](#the-chat-tab)) |
| **Requests** | The last 200 requests: model, project, chat, route, status and a timing bar split into its phases; filters for errors, running, web chat and Qwen Code; click a row for the details |
| **Logs** | The last 2000 log lines, live, with keys and tokens masked; *Copy* or *Download* what is shown |
| **Accounts** | Your [Qwen accounts](docs/ACCOUNTS.md): add, sign in and remove them, their limits, and the groups in which they stand in for each other |
| **Projects** | The [Qwen Projects](#qwen-projects) qwen-proxy may use, their folders, the default, and the switches that let a request choose one |
| **Qwen chats** | The chats qwen-proxy created: delete all old ones with one button, or choose some to rename, delete or forget |
| **MCP** | The address [other agents](#use-qwen-from-other-agents) connect to, and your [MCP servers](#let-qwen-use-tools) with their tools |
| **Models** | The models and their context windows, and the backup-model rules |
| **Settings** | Every [setting](#configuration), grouped on five sub-tabs with one search over all of them, with drop-downs, switches and number fields |

The usage strip at the top shows on every tab. The open tab is in the address (`/ui#requests`), so a reload or a bookmark comes back to it. Below 900 px wide the rail becomes a bar across the top.

**Light or dark.** The moon/sun button in the rail switches between light, dark and the system's setting; the palette button next to it picks an accent colour (six named ones, or your own, adjusted until text stays readable). The choice is kept in the browser.

**Command palette and shortcuts.** `Ctrl+K` (`Cmd+K` on a Mac), or the search button in the top bar, opens a palette: go to any tab, switch the mode, open the usage details, start a new chat or attach files. `/` jumps to the open tab's filter, or to the chat's message box. The tabs can be walked with the arrow keys.

![The dashboard's Requests tab in dark mode: the filters, a summary of the typical turn, and one row per request with its model, project, chat, route (code or web), status, duration and tokens; one row is open and shows the route that answered and its time split into setup, first byte, model silent, thinking and answer](.github/readme/dashboard-requests.png)

`QWEN_PROXY_UI=0` or `qwen-proxy --no-ui` turns it off: everything under `/ui` is then 404. The API the page uses is described in [docs/DASHBOARD.md](docs/DASHBOARD.md).

![The dashboard's Accounts tab in dark mode: the Add account button; moving at a limit is on; the browser accounts "default", limited until its chat limit is back, and "work", ready, with a switch, Rename and Remove; the group "main" with both in order of use and the project my-app; and a recent move of my-app from default to work at the chat limit](.github/readme/dashboard-accounts.png)

### The Chat tab

The Chat tab talks to the proxy's own `/v1/chat/completions` the way an agent does, so its messages use the same Qwen limits as your agents: the chat limit on web models, the weekly Agent limit on `code/` models; they show up under Requests like any other. Pick a model from the list (grouped into web chat, each project, and Qwen Code), type, and press Enter (Shift+Enter for a new line, Esc to stop a reply). Replies stream with the thinking folded above the answer, Markdown and coloured code blocks, and the time to the first token, the total and the token counts under each one. A failed reply offers *Retry* and *Edit and send again*.

Attach files with the clip button or `Ctrl+U`, by dropping them on the tab, or by pasting (a pasted screenshot becomes a PNG). The page checks the [limits](#file-attachments) before it sends: up to 20 MB a file, and per message up to 5 files besides images and 5 images (more are not added, and the page says so); PDF, Word, Excel, PowerPoint, text and images are accepted. A `code/` model reads only images and text files, so the page warns before it sends another kind there, which Qwen Code then refuses. The conversation and its attachments stay in the page's memory only and are gone when you reload, start a new chat or close the tab; only the chosen model is remembered.

![The dashboard's Chat tab in dark mode: a message to qwen4-max-thinking with an image of a bar chart, a Markdown file and a PDF attached, and the reply with its folded reasoning, a table and a list, then the model that answered, the time to the first token, the total and the token counts](.github/readme/dashboard-chat.png)

*API key* in the chat's header takes a Qwen API key for the chat's requests, needed only when the server has no Qwen login of its own ([browser-less mode](#browser-less-mode) without `QWEN_API_KEY`).

<details>
<summary><b>Details:</b> what the dashboard shows, what it can and cannot change, and how it is protected</summary>

**What it shows:** on every tab, a strip in the top bar with Qwen's [usage and limits](#usage-and-limits) (the weekly Agent limit as a bar with the % left and "resets in 2d 4h", credits left, the number of reset cards, and a red "chat limit reached, back at 14:32" when Qwen's chat limit was hit); click it for the details. An "Update available" notice appears there when a newer commit is on GitHub ([Updates](#updates)). Below that: the server and account checks, the last 200 requests (model, project, chat, route, status, time waited and duration, never their text), the last 2000 log lines live with keys and tokens masked, the projects, the chats qwen-proxy created, the MCP servers, the settings and the models. A captcha banner has a button that brings the browser window forward.

**Where a request's time went.** Each chat request's timing bar, and one INFO line in the log when it ends, split its time into phases that add up to the total:

```text
timing qwen4-max@my-app: total 35.2s = wait 0.0 + first byte 0.8 + waiting 3.3 + thinking 18.7 + answer 12.4 + other 0.0 (attempts 1, captcha 0.0, mode Auto)
```

`wait` is the queue and [pacing](#running-several-agents-at-once); `first byte` runs from the request to Qwen until its first byte; `waiting` is the silence after that, while Qwen reads the prompt and thinks without showing it (on the web route most of a thinking turn's wait); `thinking` runs until the first answer text; `answer` to the end; `other` is what no phase covers (the login and project lookup, the end of the response). When they happen, `+ retry` (attempts that did not answer), `+ rollover` ([chat reuse](#chat-reuse)), `+ upload` (attachments and long tool results uploaded, with `, uploads N` in the brackets, and `, not attached N` when Qwen's [per-message caps](#file-attachments) left attachments out) and `+ setup` (creating the chat, from 0.05 s) join the sum, and `, stalls N` ([When Qwen stalls](#when-qwen-stalls)) the brackets. The request's details also count the bytes Qwen sent and its empty chunks. `/health`'s `timing` has the medians of the latest 50 chat requests.

**What it can change:**

- Settings, sorted into sub-tabs with one search over all of them, saved to `~/.qwen-proxy/config.env` with the same checks as `config set`. Most apply at once; the page says when one needs a restart or is overridden by the environment, a `.env` file or a flag. Eleven are only for experts and read-only here ("change this with `qwen-proxy config set`"), because they widen who can reach the server or name a program, profile, folder or config it uses: `QWEN_HOST`, `QWEN_PUBLIC_URL`, `QWEN_PROXY_ALLOWED_HOSTS`, `QWEN_PROXY_ALLOWED_ORIGINS`, `QWEN_PROXY_UI`, `QWEN_CHROME`, `QWEN_BROWSER_PROFILE`, `QWEN_PROXY_MCP_CONFIG`, `QWEN_PROXY_DUMP_SSE`, `QWEN_PROXY_ALLOW_API_RESET` and `QWEN_PROXY_UPDATE_REPO`.
- [Phone alerts](#mobile-alerts-with-ntfy), the [WireGuard address](#wireguard), [the local model](#local-assistance) and [which browser to start](#choosing-the-browser): only from this computer or a trusted WireGuard peer. The page asks first when a change installs or downloads something, sends reply text to the local model, or moves the dashboard's address.
- Reset cards: "Use reset card" in the usage details, after you type `USE <id>`. It restores the weekly Agent limit only.
- Projects: add a name (with an optional folder for `QWEN_PROJECT_MAP` and "make default"), or remove one; per row *Make default* and *Folder*; and the two switches `QWEN_PROJECT_HEADER` and `QWEN_PROJECT_FROM_PROMPT`, which apply at once. The names and folders only edit `QWEN_PROJECTS_ALLOWED`, `QWEN_PROJECT_MAP` and `QWEN_PROJECT`; the Qwen project is created on first use and is never deleted from here. With `QWEN_PROJECT_HEADER=1` the page lists the `model@project` ids to paste into a client.
- MCP servers: add, edit and delete them (delete asks you to type the name), import them from Claude Code, switch them or their tools on and off, and auto-approve tools. New and imported servers start with no auto-approved tools. The dashboard refuses entries that point back to the proxy's own `/mcp` URL or launch a legacy Qwen MCP command. Values of `env` and `headers` are never shown again; leave them as `***` to keep them. Secret-looking arguments and URL parts (query values, token-like path segments, the fragment, a password) are shown masked, as `***` plus at most their last 4 characters. A masked value you leave in the form keeps the stored secret, also when you add or move lines around it. A masked value that matches no stored secret is refused ("re-enter the secret value"), so a mask is never saved in place of a secret.
- Chats qwen-proxy created: delete them at Qwen (you type `DELETE <n>` once, also for the button that takes all old ones) or forget them.
- The Qwen Code login, and in the same card when to use it: the **Log in to Qwen Code** button (see [Qwen Code route](#qwen-code-route)).

**App controls.** When the [Qwen Proxy app](docs/desktop.md#use-the-window-and-menu) runs the server, you can restart it or [install an update](#updates). Under **Overview → Qwen Proxy app**, switch **Launch at Login** on or off for the app user's next login on that computer. **Logs → Last app error** shows a dated summary, not a traceback or necessarily the current problem.

**Secrets.** Settings mask saved keys and tokens. On the proxy computer or a trusted WireGuard device, making a [phone alert](#mobile-alerts-with-ntfy) topic or choosing **Subscribe a phone** reveals the secret topic. Keep it private.

The dashboard cannot change your Qwen account settings or shut down the server. Its Chat tab sends chats through the same `/v1` API as any client, not through the dashboard's own routes.

**Security.** The page is plain local files with a strict Content-Security-Policy, loads nothing from elsewhere and cannot be framed, and like the API it is refused to foreign `Host` names and web pages (it gets no CORS). Reading never starts anything: no `GET` under `/ui/api` starts an MCP server, calls Qwen or changes a file, and one sent by another site's page (`Sec-Fetch-Site` other than `same-origin` or `none`) is refused, so a link or image elsewhere cannot even read it. Everything else (every change, listing an MCP server's tools, which starts it, and listing Claude Code's servers) is a `POST`, `PUT` or `DELETE` that needs a session token and must pass the [same-origin checks](#request-checks), so scripts and other tools cannot make changes by accident. Every MCP server added, edited, deleted or imported is logged at WARNING with its masked command line. These checks keep other sites out, not other users. Keep the server on loopback unless you trust every [WireGuard peer](#wireguard) you allow to administer it.

</details>

## Qwen Code route

A Plus or Pro plan includes Qwen Code, whose OpenAI-compatible API (`https://api.qwen.ai/compatible-mode/v1`) draws on the **weekly Agent limit** instead of the chat limit. With this route on, qwen-proxy sends agent turns there first and keeps the web route for the rest. You get native tool calls and thinking, and no browser or captcha is involved.

On the [dashboard](#dashboard)'s Overview, in the Qwen Code card: **Log in to Qwen Code**, approve it on the page that opens (Plus or Pro), then choose under *When to use it* and **Save**. It applies from the next turn on. Or in a terminal:

```powershell
qwen-proxy code login                          # approve the login on chat.qwen.ai (Plus or Pro)
qwen-proxy config set QWEN_CODE_MODE prefer    # then restart qwen-proxy
```

`QWEN_CODE_MODE` decides which turns go to Qwen Code:

| `QWEN_CODE_MODE` | Which turns go to Qwen Code |
|---|---|
| `off` (default) | None. `code/<model>` ids are refused. |
| `explicit` | Only requests for a `code/<model>` id, such as `code/qwen4-max-thinking`. |
| `prefer` | Plain text turns of a model in `QWEN_CODE_MODELS`, while the weekly Agent limit is above `QWEN_CODE_RESERVE` % (default 20). |
| `fallback` | Only while the web route has a captcha waiting or a hard block, and for a turn the web route [stalled on twice](#when-qwen-stalls). |

`QWEN_CODE_CACHE` (on by default) sends Qwen Code's prompt-cache markers, so the history a turn shares with the one before it is billed as a cache hit. The dashboard's Overview tab has a Qwen Code card with the login, the weekly % left and the cache hit rate.

`QWEN_CODE_DEDUPE` (off by default) sends a tool result that repeats an earlier tool result of the same request character for character (2000 characters or more) as a one-line pointer to the first copy, such as `[Same output as the earlier result of tool call call_1 (read_file), 5321 characters, unchanged.]`, but only when that first copy can be named unambiguously: its tool call id appears on no other tool result before the repeat and on exactly one earlier tool call, and the id and tool name are plain (letters, digits, `_.:-`, at most 120 characters). Otherwise the repeat is sent whole. So nothing is lost and earlier messages never change, which keeps the prompt cache working. Even while it is off, `/health`'s `code.duplicate_chars` and `code.history_chars` count how much of the history such repeats are, so you can see the possible saving before you turn it on (`code.deduped_chars` is what was actually taken out).

<details>
<summary><b>Details:</b> which turns go where, fallback to the web route, empty replies, thinking, projects and prompt caching</summary>

The weekly Agent limit is shared with Agent, Coder and Deep Research, and resets every week whether used or not. Ordinary chat through the browser tab does not touch that limit.

- **No browser, no captcha.** Tool calls, thinking (`reasoning_content`) and streaming are native. The [tool-call parser](#tool-calling) never runs on this route. The proxy strips raw `<keep>…</keep>` wrappers from visible answer prose. The route is chosen before anything waits on the Chrome tab (its login, a captcha, a block).
- **What goes there** (`QWEN_CODE_MODE=prefer`): plain text turns of a model in `QWEN_CODE_MODELS`, while the weekly Agent limit (the dashboard's "Agent limit … % left", read at most every 5 minutes) is above `QWEN_CODE_RESERVE` %. That % is read through the web route, so while the web route is logged out or blocked the reads fail. A % last read more than 30 minutes ago counts as unknown, and `prefer` then keeps turns on the web route (reason "usage unknown"). Turns with a chat-type suffix (`-search`, `-deep-research`, `-web-dev`, `-artifacts`, `-slides`, `-image`, `-video`, …), images, [attached files](#file-attachments) other than text files, a `files` field or a `conversation_id` stay on the web route. Text files go along inline (below).
- **`QWEN_CODE_MODE=fallback`** uses Qwen Code only while the web route has a captcha waiting or a hard block. As the web route cannot serve the turn then, it also uses Qwen Code when the % is unknown, without the reserve, and logs one WARNING ("Qwen Code used without a fresh weekly %") until a fresh % is read. `/health`'s `code.remaining_pct_age_s` says how old the % is.
- **Fallback.** A Qwen Code turn that fails before the gateway's first event (weekly limit used up, 429, a gateway error, no login) runs on the web route instead. After a 402 (`insufficient_quota`) the route is skipped until Qwen's `reset_at` (for an hour when `reset_at` is missing or already past). After a 429 it is skipped for its `Retry-After` (60 s by default). After the first event the turn is metered and never runs again on the web route: a stream ends with an error event, as on the web route, and a 402 or 429 the gateway sends as a later event is passed on and marks the route the same way.
- **Streaming.** A streamed turn sends the model's reasoning live, and a `: keep-alive` line every 10 s while it thinks, so a client sees it working.
- **Empty replies.** A turn that ends with no content and no tool call (thinking only, or nothing at all) is asked again once, in the same response. If the second reply is empty too and the mode is `prefer` or `fallback`, the turn continues on the web route, still in the same response (the request details say "Qwen Code failed before output: empty reply"), while a `code/<model>` turn gets the second reply as it came. An empty reply that ran out of output tokens (`finish_reason: length`) is not asked again, since it would run out again: it goes straight to the web route, or as it came to a `code/<model>` client. A turn that moved to the web route mid-stream still carries the response header `X-Qwen-Backend: code` (it was sent with the first byte); the dashboard's request record shows the route that really answered. Each empty reply logs one WARNING with its `finish_reason`, completion tokens and reasoning length (never the text) and counts in `/health`'s `code.empty_replies`. The dashboard's request details count, per turn: `attempts`, `reasoning_chars`, `answer_chars`, `tool_calls` and the gateway's `finish_reason`.
- **Without `stream`.** A non-streamed request is still streamed from the gateway and put back together into one answer (content, `reasoning_content`, `tool_calls`, `finish_reason`, `usage`), so a long thinking turn is not cut off by an idle timeout. When the client disconnects, the gateway stream is dropped.
- **`code/<model>`** (for example `code/qwen4-max-thinking`) always uses Qwen Code, in every mode but `off`, and its errors reach the client; nothing falls back silently. Its `image_url` parts go to the gateway as they are.
- **Attached files.** Qwen Code has no file upload, so a text file [attachment](#file-attachments) is sent inline, as a text part: a `File NAME:` line, then the file in a backtick fence longer than any run of backticks in it (so nothing in the file can close it or pass for another file). A PDF, Office file, image, or text that is not clean UTF-8 or UTF-16 (control characters other than tab, line breaks and form feed count as binary) sent as a `file` part cannot go: a `code/<model>` turn gets 400 (`... cannot go to Qwen Code, which reads only text files; the web route takes it: use the model id without code/`), and in `prefer` or `fallback` the turn stays on the web route. Such a turn that [stalls twice](#when-qwen-stalls) on the web route is not moved to Qwen Code either; it ends with the stall's 504.
- **Thinking.** `-nothink`/`none` and `-fast`/`low`/`minimal` turn thinking off. The default (`medium`) and `-thinking` (`high`) send Qwen Code's budgets (`qwen4-max`: 131072; `xhigh`: 262144), always kept below `max_tokens`.
- **Projects.** `model@project` works: the project's instruction is put in front of the system message. Its files cannot be carried (logged once per project). The instruction is read through the web route. While that has a captcha or a block, or gives no answer within 10 s (a logged-out tab being logged back in), the turn goes without it, with a WARNING in the log and a note in the dashboard's request details.
- **Stateless.** Every turn sends the whole history and is metered.
- **Prompt caching** (`QWEN_CODE_CACHE`, on by default). Each turn is sent with the prompt-cache markers Qwen Code itself sends: `cache_control: {"type": "ephemeral"}` on the system message and, for a streamed turn, on the last message with content. They are never put on `tools`, and never over a client's own markers. So the history a turn shares with the one before it is billed as a cache hit instead of fresh input. The cache lasts about 5 minutes, which agent turns seconds apart stay well inside. If the gateway answers 400 naming the markers (`cache_control`, or the shape of a message's `content`), the turn is sent once more without them; only if that resend goes through are the markers switched off until the server restarts (one WARNING). A 400 about anything else, or one the resend gets too, leaves caching on and reaches the turn as usual. The dashboard's request details show `tokens: {prompt, completion, cached}` per turn: `cached` is the part of `prompt` read from the cache (left out when the gateway reports none). `/health`'s `code.prompt_tokens` / `code.cached_tokens` add them up since the start, so `cached_tokens / prompt_tokens` is the hit rate. A streamed turn has `tokens` only when its client asks for `stream_options.include_usage`.

</details>

<details>
<summary><b>Details:</b> logging in to Qwen Code, the login at start, and where the login is kept</summary>

```powershell
qwen-proxy code login    # opens the approval page and prints its link and code; approve it (Plus or Pro)
qwen-proxy code login --no-browser   # only prints the link and the code
qwen-proxy code status   # logged in or not, the plan, when the access token expires
qwen-proxy code logout   # revokes the login at auth.qwen.ai and deletes it here
```

`code login` opens the link Qwen Code itself opens, `https://chat.qwen.ai/authorize?user_code=<CODE>&client=cli&entry=qwen_code&paywallScene=cli` (not the `/device?user_code=` link auth.qwen.ai returns, which only opens the chat). It opens it in a new window of the proxy's Chrome, over its DevTools port: that Chrome is already signed in to chat.qwen.ai, and the Qwen tab the proxy works in is left as it is. Without that Chrome (not running, headless, or `QWEN_BROWSER=0`) it opens in your default browser, which must be signed in to chat.qwen.ai with the Plus or Pro account. On a Mac with [several accounts](docs/ACCOUNTS.md#on-a-mac) it opens nothing then, and you open the printed link yourself. It says which it did, and always prints the link and the code too. Only `https://chat.qwen.ai` pages are ever opened.

**Login at start.** When `QWEN_CODE_MODE` is not `off` and there is no Qwen Code login in `code_credentials.json` (none yet, or deleted after Qwen refused the refresh token), the server starts one login in the background as it starts, once the browser is up. The approval page opens as above, and the terminal shows the code and how long it is valid (and the link, when no browser could be opened). The server answers at once and does not wait for it. One line is logged when it ends (logged in with plan X; or expired or failed, with `qwen-proxy code login` to try again); it is never retried on its own. The dashboard's **Log in to Qwen Code** button (`POST /ui/api/code/login`) starts the same login. A login made while the server runs, from the CLI or the dashboard, is used from the next turn on, without a restart. The code appears only in the terminal and the dashboard, never in the log.

The login is qwen-proxy's own (`~/.qwen-proxy/code_credentials.json`, never Qwen Code's `~/.qwen` file): an access token for 15 minutes and a refresh token that changes on every refresh. When Windows will not let the file be replaced (another program has it open), the new pair is kept in memory, used, and saved at the next use or at shutdown, with a WARNING. Tokens are never logged or shown. `/health` has `code: {mode, logged_in, plan, reserve, remaining_pct, remaining_read_at, remaining_pct_age_s, exhausted_until, cooldown_until, requests, fallbacks, empty_replies, last_error, prompt_tokens, cached_tokens}` (`cooldown_until`: when the route is used again after a 429), and the dashboard's request list says which route answered each turn and why (`X-Qwen-Backend: code` on the response).

</details>

## Usage and limits

qwen-proxy reads what chat.qwen.ai shows under Settings → Usage: your plan, the weekly Agent limit, credits and reset cards. The dashboard shows it in its top bar.

```powershell
qwen-proxy usage                  # a summary
qwen-proxy usage --json           # the /v1/usage object
qwen-proxy usage reset [GRANT_ID] # use a reset card (asks first; --yes to skip the question)
qwen-proxy usage history          # what qwen-proxy itself sent, and the limits it met (--days N, --json)
```

<details>
<summary><b>Details:</b> what is read, the chat limit, <code>/v1/usage</code>, and reset cards</summary>

It reads from Qwen's usage service (`sg-entitlement.qwen.com` and `sg-member.qwen.com`), the way the page itself does: in browser mode from inside the chat.qwen.ai tab, browser-less with `QWEN_API_KEY` (without a key it says `unavailable`). It reads once at start and then at most every 3 minutes when asked. Each part that fails is listed in `errors`, and the others are still shown.

- **Plan**: `free`, `lite`, `plus` or `pro`, when it ends, and Qwen's subscription status number.
- **Agent limit**: the weekly limit shared by Qwen Code, Agent, Coder and Deep Research: % left and when it resets.
- **Credits**: total, subscription and bonus, whether any are left, and the latest changes (a video costs 30).
- **Reset cards**: each card's id, period (`7D`, `5H`, `30D`) and expiry.
- **Chat limit**: ordinary chat has its own limit, which has no usage endpoint. When a chat turn hits it (Qwen's `quota_exhausted`), the request fails with HTTP 429, code `quota_exhausted`, a `Retry-After` header and the time it is back in the message. It is not sent again to that account and no [backup model](#backup-models-and-refusals) is tried, because the limit is the account's, not the model's. With [several accounts](docs/ACCOUNTS.md#moving-at-a-limit) and moving on, the next account of the group takes the turn. The next turn sent after that and answered clears it; so does its reset time, or a day when Qwen gave none. A request with an API key of the caller's own neither sets nor clears this limit or a model's.
- **Model limits**: Qwen also limits some models on their own ("You've reached the limit for Qwen4-Max. Quota resets: ... Switch to another model to continue."), while other models still answer. That reply is never passed on as an answer: the request fails with HTTP 429, code `model_quota_exhausted`, the Qwen model id in `error.model`, the reset time in `error.recovers_at` (ISO, or null) and `Retry-After`, with the time filled into Qwen's text. qwen-proxy remembers it per model (`qwen4-max`, `qwen4-max-thinking`, `qwen4-max@project` are one model): until the reset time, later turns for that model are not sent to Qwen, except one turn every 15 minutes, which is sent to see whether the limit is over (a refused one ends like the others, a turn it answers clears the limit), so a wrong reset time cannot lock a model out. `Retry-After` is the time until the reset, at most 900 s (the next such turn). A reset time more than 10 days away (Qwen's longest limit is a week) or one that is not a time counts as unknown (`recovers_at` null, `Retry-After: 900`). When the limit arrives after part of a streamed answer was already sent, the stream ends with an error frame naming the limit (`model_quota_exhausted`, `model`, `recovers_at`) and Qwen's text is not sent; without streaming, or with tools, it is the 429. To have qwen-proxy switch models by itself, set backup models, for example `QWEN_PROXY_FALLBACK_MODELS=qwen3.8-max` (or `qwen4-max=qwen3.8-max` for this model only): a [backup model](#backup-models-and-refusals) then takes such a turn, also every later turn while the limit is remembered, the summary turn of a [chat rollover](#chat-reuse) included, and the client gets its answer (the switch is shown as `rate_limit`). Without one the client gets the 429. With [moving](docs/ACCOUNTS.md#moving-at-a-limit) on, the other accounts of the group are tried with the same model first. When the backups are limited too, the 429 still names the model that was asked for (its `model`, `recovers_at` and `Retry-After`), and the message lists the limited backups. The Qwen Code route is not used for it, as for the chat limit.
- **Upload limit**: Qwen also limits how many files an account may upload in a day, whatever the model. While that limit holds, large tool results and text file attachments go into the prompt as text instead of a file. If a conversation is then too long for its model, large tool results and text files of earlier messages are shortened, the oldest first and the newest results last, each with a note in the prompt saying how much was left out (at least 2000 characters stay). What you typed is never shortened. An image, PDF or Office file of an earlier message, needed again when the conversation moves to a new Qwen chat, is replaced by a note that names it. In your newest message such a file, or a text file too long for the prompt, fails with HTTP 429, code `upload_quota_exhausted`, the approximate time it is back in `error.recovers_at` (Qwen gives whole hours; null when it gives none) and `Retry-After`. No backup model is tried, since it would need the same upload. qwen-proxy remembers the limit per account and tries one upload every 15 minutes to see whether it is over. Repeated turns with an image cost Qwen nothing meanwhile. Any other `RateLimited` answer to an upload is a short rate limit: large results of that turn still go as text, a file fails with `rate_limit_exceeded`, and the next turn tries again.

`GET /v1/usage` (`?refresh=1` reads now) returns `{available, plan: {tier, expires, status}, agent: {remaining_percent, resets_at, low}, credits: {total, subscription, bonus, any_left, history}, reset_cards: [{id, period, expires}], chat: {exhausted, recovers_at}, models: [{model, exhausted, recovers_at, seen_at, message}], uploads: {exhausted, recovers_at, seen_at, message}, updated_at, errors: {part: message}}` (`models` lists each model whose limit Qwen reported and that is not back yet; `message` is Qwen's text with the time filled in; `uploads` is the upload limit). `/health` has the same as `usage`, without the history. It is the usage of the server's own login (the browser's, or `QWEN_API_KEY`).

**Reset cards.** A reset card restores the **weekly Agent limit only**; it does not touch the chat limit. qwen-proxy never uses one by itself. You can use one:

- with `qwen-proxy usage reset`. It asks `Use reset card <id> (<period>, expires <date>)? It restores the weekly Agent limit only. [y/N]`, and refuses without a terminal unless you pass `--yes`;
- in the dashboard (type `USE <id>`);
- or with `POST /v1/usage/reset` and the body `{"grant_id": "...", "confirm": true}`. That API route answers 403 `reset_disabled` until you run `qwen-proxy config set QWEN_PROXY_ALLOW_API_RESET 1`; the dashboard cannot change that setting.

Every use is logged at WARNING.

</details>

### What qwen-proxy sent

Qwen has no usage meter for ordinary chat, so qwen-proxy keeps its own record in `~/.qwen-proxy/sends.db` (next to `config.env`). **History** on the dashboard's Overview shows it per account and model, for up to the last 180 days, and `qwen-proxy usage history` prints it: how much was sent, and how much went out between one limit and the next. It asks Qwen nothing, and it knows only what went through this proxy: chats in Qwen's own page or app count toward the same limits and are not in it. It says `not enough data yet` where a percentage of the chat limit would be, because Qwen does not publish that limit.

For each web chat model it also estimates how much of the limit is used: `about 41-73 % (low confidence)`. Qwen has no meter for this, so it is learned from your own limits: what was sent between the end of one and the start of the next. It stays "not enough data yet" until three such periods are recorded that are within a factor of two of each other. The confidence is never above low.

- It is a range on purpose. Nobody knows how long Qwen counts, or whether it counts turns or tokens.
- Left out: a limit met more than an hour after the last send or after fewer than 10 sends (something other than qwen-proxy reached it), a period with a chat limit of the whole account inside, and one so long that the count may have started again unseen.
- It counts only what went through qwen-proxy. Use of the same login on Qwen's website is not included. If that changes a lot, the amounts differ and no share is shown; if it is always about the same, the limit shown is what is left for qwen-proxy, not Qwen's own.
- It assumes that Qwen has not changed the limit, and that nobody who took a part of it stopped. Neither can be known before it shows: while less is sent than the old limit, a doubled limit makes the share twice too high. Once more was sent than the old limit allowed, no share is shown until the limit was reached a few more times.
- If Qwen counts by fixed hours of the clock, or frees the limit bit by bit, the share can be wrong.
- `at least 36 %`: nothing at all was recorded for an hour or more in this period (a break, qwen-proxy did not run), or `QWEN_PROXY_SEND_LOG=0` is set, so more can have been used. This is only shown while no new period can have begun since the last limit ended, which is as long as the longest wait Qwen has announced so far.
- No share is shown after that, so not after a night: a message on Qwen's website in the pause would have begun a period that nobody sees. It comes back, as a range, once the pause is longer ago than that wait. There is none either when the chat limit of the whole account was reached in between, or the computer's clock was set back. What was sent and where the limit was before are still shown. A pause under an hour is not noticed.

<details>
<summary><b>Details:</b> what is recorded, what never is, and how long it is kept</summary>

- **Sends**: one row for every request that asks Qwen for an answer, so a retry, a backup model, a rollover's summary and a Qwen Code attempt are rows of their own. Each has the time, account id, route, the model sent and asked for, what it was for, new chat or follow-up, whether Qwen took it, how it ended, the token counts Qwen reported (empty when it reported none, never 0), the characters sent, the project name and the request id.
- **Limits**: one row per limit, from the first refusal until something gets through again, however often it is met in between and across restarts: a model's limit, the account's chat limit, the upload limit, the Qwen Code quota and rate limit, captchas that stopped a request, and hard blocks. With the reset time when Qwen gave one.
- **Uploads**: the size of each file Qwen was asked to take, and whether it took it.
- **Never**: message text, chat titles, file names, URLs, emails, tokens, API keys or a hash of one, and error messages. A model name that does not look like one is recorded as `(other)`. Requests with an API key of the caller's own are kept together under `api-key`, apart from your accounts, and without their limits: the record does not know which of these logins met one.

Rows are kept for 180 days, and the oldest quarter is dropped sooner when the file is over 100 MB (a limit that still holds stays). A file that is damaged or in an older format is renamed to `sends.db.corrupt-<time>` and a new one is started. If it only lacks its last byte, which an earlier version could cut off on Windows, the byte is put back and nothing is lost; the file as it was stays under that name. If the file cannot be written, requests go on, one warning is logged, and what is sent meanwhile is missing from the record.

`qwen-proxy config set QWEN_PROXY_SEND_LOG 0` turns it off; then nothing is written. Delete `sends.db` to drop what is there.

</details>

## Login and tokens

On the web route, qwen-proxy needs a chat.qwen.ai login. There are three ways to give it one:

| Login | How | Good for |
|---|---|---|
| [Chrome login](#chrome-login-default) (default) | `qwen-proxy warmup`, then log in in that window | Everyday use. The supported and tested way. |
| [Qwen API key](#api-keys) | Copy a key with the bookmarklet, then `qwen-proxy config set QWEN_API_KEY <key>` | Using an account other than the Chrome profile's, or [browser-less mode](#browser-less-mode) |
| [Browser-less mode](#browser-less-mode) | `QWEN_BROWSER=0` plus an API key | Machines without a browser. Lightly tested. |

The [Qwen Code route](#qwen-code-route) has its own login, `qwen-proxy code login`.

To keep more than one Qwen login and choose one per request or per project, see [Several Qwen accounts](docs/ACCOUNTS.md). Using several accounts may be against Qwen's terms. To [check two real accounts](docs/LIVE_TEST.md), open **Overview → Checks → Live check** and start with `look` (in a terminal: `qwen-proxy live-check look`). **Copy report** takes only the report to share. Keep the directions private.

### Chrome login (default)

With `QWEN_BROWSER=1` (the default), web chats run inside the attached chat.qwen.ai tab. Both `qwen-proxy warmup` and the server check DevTools port 9222 first. The browser and profile settings apply only when launching a browser.

**Dedicated profile.** Keep the default `~/.qwen/browser-profile` or set `QWEN_BROWSER_PROFILE` to a dedicated folder. Absolute paths are unchanged. Relative paths now start at `~/.qwen-proxy`, not the shell's working directory. No files are moved. To keep the old location, set its absolute path. Where supported, the proxy requests `0700` only for a new profile folder, not its parents or existing directories.

**If Chrome won't start**, check that the reported profile path is a directory you can read and write. If Chrome exits before DevTools opens, check whether another process is using that dedicated profile.

- **Log in about once a month.** Your chat.qwen.ai login lasts about 30 days. After that, requests fail with 401 `invalid_api_key` and a message asking you to log in again in the proxy's Chrome, unless [`QWEN_PROXY_AUTO_LOGIN`](#logging-back-in) does it for you.
- **The 15-minute access token renews itself.** When Qwen answers 401 because the tab's access token expired, qwen-proxy renews it inside the tab, the way the page does, and sends the request once more.

### Choosing the browser

Without a choice, qwen-proxy launches the first browser it finds, in this order: Chrome, Chromium, Edge, Brave. To pick one, choose it in the dashboard's Settings (*Browser path*) and restart. It has a sign-in of its own, so you may have to sign in to Qwen again. The path of a program can only be set with a command:

```powershell
qwen-proxy --browser edge                                   # this run only
qwen-proxy config set QWEN_PROXY_BROWSER_PATH edge          # every run
qwen-proxy config set QWEN_PROXY_BROWSER_PATH "C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
```

`qwen-proxy warmup --browser edge` works the same way. Firefox and Safari are refused, because they do not offer the Chrome DevTools Protocol. If a browser already listens on port 9222, qwen-proxy uses that one and logs that your choice was not used; close it first to switch.

### Captchas

By default qwen-proxy leaves every captcha to you. When Qwen shows one in the tab, qwen-proxy brings the browser window to the front, beeps every 30 s, and waits up to 3 minutes for you to solve it. Then it continues the request.

A client that gives up and asks again meets the same captcha. The beep then goes on, but the window comes forward and your phone is alerted only once in 3 minutes. What did not get through is tried again when a client comes back, and every 15 s while one waits. A new captcha, or one on another account, does both at once.

With [several accounts](docs/ACCOUNTS.md) it raises the Chrome of the account that needs you. When two need you at once, the first stays in front, and the next follows when that one is solved or its time is over. A hard block, which nobody can solve right away, gives way to a captcha and never covers one by itself. **Show the browser** on the dashboard brings its account's Chrome forward at once, whatever is in front.

| Setting | Default | What it does |
|---|---|---|
| `QWEN_PROXY_CAPTCHA_FOCUS` | `1` | Bring the browser window to the front (`--no-captcha-focus` turns it off for one run) |
| `QWEN_PROXY_CAPTCHA_SOUND` | `1` | Beep, and repeat the beep every 30 s (`--no-captcha-sound` turns it off for one run). On a Mac without a terminal, as in the menu bar app, it is the system sound *Glass* |
| `QWEN_PROXY_NTFY_URL` | empty (off) | Send a [mobile alert with ntfy](#mobile-alerts-with-ntfy) when web verification needs you |
| `QWEN_PROXY_NTFY_TARGET` | `verify` | Where a tap takes you: verification page (`verify`), Jump Desktop web (`jump`) or no link (`none`) |
| `QWEN_PROXY_CAPTCHA_SOLVE` | `0` | `1`: drag Qwen's slider captcha once by itself before calling you |
| `QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS` | `1` | `2`: allow a second drag after the slider snapped back or said it failed |
| `QWEN_PROXY_BLOCK_BACKOFF` | `300` | Local web cooldown in seconds after a verification block |
| `QWEN_PROXY_BACKOFF` | `5` | Seconds between requests for 5 minutes after a captcha |

While a captcha waits, `GET /health` shows `captcha.pending: true`. If it is not solved in time, the request fails with 503 `captcha_required`: solve the captcha in the window and retry. To make captchas rarer, see [Running unattended](#running-unattended).

**503 `qwen_blocked`** means the proxy paused web requests locally after a verification block. On the [dashboard](#dashboard), choose **Show the browser**, complete any verification in the attached Qwen tab, refresh that tab, then choose **Recheck proxy tab**. Your usual Chrome window may use a different profile. The [authenticated recheck](docs/DASHBOARD.md#routes-that-start-something-and-write-routes) (`POST /ui/api/captcha/recheck`) sends no chat. Neither a clear result nor the end of the countdown guarantees Qwen will accept the next request.

#### Verification from a phone

Open `/ui#verify` on your Mac's proxy address over a **trusted VPN only** (for example, `http://10.77.0.5:8090/ui#verify` with [WireGuard](#wireguard)). This status-only view has the same access as the full dashboard. It doesn't collect credentials or embed, extract or relay the CAPTCHA or desktop.

1. Tap **Show the browser** to bring the proxy's Qwen tab to the front on the Mac.
2. Tap **Open Jump Desktop**. [Jump Desktop web](https://app.jumpdesktop.com/) opens in a separate tab. Sign in there and choose **My Computers → your Mac**. The Mac needs [Jump Desktop Connect 7 or later](https://docs.jumpdesktop.com/viewer/browser/).
3. In Chrome on the Mac, complete any verification manually in the proxy's Qwen tab. During a local cooldown, refresh that tab before returning to `/ui#verify`.

Status refreshes automatically. Only during a local cooldown can you tap **Recheck proxy tab**. Neither action retries a failed request.

With several accounts the page names the account it is about and lists the others that wait for you: tap one to change to it. `/ui#verify/<account id>` is the page of one added account.

#### Mobile alerts with ntfy

Get a **CAPTCHA needed** alert when the web route is waiting for manual verification, and a **Login needed** alert when [automatic login](#logging-back-in) leaves a login to you. Alerts are off by default. The ntfy provider receives the alert and its metadata, including the private destination URL if present, but no login credentials, session data or screenshots. The same captcha sends one alert in 3 minutes, however often clients ask again. An alert that the service did not take is sent again.

1. In the dashboard's Settings, make a new topic. It gets a long random name on `ntfy.sh` and works at once. **Keep it secret.** Public ntfy topics have no access control: anyone who knows the name can read or publish alerts. The page shows it only when you ask for it.
2. Subscribe to that topic on your phone:
   - **[Web push](https://ntfy.sh/app) (no app install):** On Android, use Chrome or Firefox. On iPhone (iOS 16.4+), open the site in Safari, choose **Share → Add to Home Screen**, then open it from that icon. A regular iOS tab can't receive background push. Subscribe, allow notifications and enable background notifications. [Reopen the web app at least weekly](https://docs.ntfy.sh/subscribe/web/).
   - **Mobile app:** Install ntfy and allow notifications. On Android the dashboard's link opens the app and subscribes; on iPhone, add the topic by its name.
3. Choose what a tap opens (`QWEN_PROXY_NTFY_TARGET`) and send a test alert. The page says whether the server took it.

In a terminal: `qwen-proxy config set QWEN_PROXY_NTFY_URL "https://<server>/<topic>"`, a restart, then `qwen-proxy notify-test`. Your own HTTPS ntfy server works the same way, also on the page.

- **`verify` (default):** Opens [the verification page](#verification-from-a-phone) at `http://<WG_IP>:<port>/ui#verify` over your VPN only when `QWEN_PROXY_WIREGUARD` is configured, the dashboard is enabled and the port is known. Otherwise the alert is text-only. The alert of an added account opens that account's page (`/ui#verify/<account id>`); its id is all the alert says about it. If a cross-site link is blocked, open the address directly or use a bookmark. Keep the dashboard's origin checks enabled.
- **`jump` (no WireGuard on the phone):** Links directly to [Jump Desktop web](https://app.jumpdesktop.com/) without sharing a private address. Sign in and select your Mac running Jump Desktop Connect 7 or later. No mobile app is needed.
- **`none`:** Text only, no link.

<details>
<summary><b>Details:</b> the slider solver, hard blocks, backoff, and the <code>captcha</code> fields of <code>/health</code></summary>

When Qwen shows a captcha in the tab, qwen-proxy:

- with `QWEN_PROXY_CAPTCHA_SOLVE=1` only, and only for the slider captcha, first drags the slider itself, once (`QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS=2` allows a second drag after the slider snapped back or said it failed). It presses nothing but the slider handle and never types. When the slider passes, the page sends the waiting request again by itself. When it does not, or the captcha is another kind, qwen-proxy goes on as below, as if the solver were off (a hard block is different, see below),
- brings the browser window to the front (`QWEN_PROXY_CAPTCHA_FOCUS`, or `--no-captcha-focus` to turn it off). For the same captcha it does so again after 3 minutes, or when a client comes back and the window of another account came forward since,
- beeps, and repeats the beep every 30 s (`QWEN_PROXY_CAPTCHA_SOUND`, or `--no-captcha-sound`),
- waits up to 3 minutes for you to solve it, then continues the request.

**Hard blocks.** A slider block (verdict 300 or 69634) or Qwen's block page starts a local cooldown (`QWEN_PROXY_BLOCK_BACKOFF`, default 300 seconds). The `qwen_blocked` error includes `scope: "proxy_web_session"`, `retry_after` (seconds left, matching HTTP `Retry-After`) and `retry_at` (ISO 8601 time with offset). This is the proxy's deadline, not an upstream reset time or a Qwen Code quota. If streaming has already started, the same error arrives in an SSE event before `[DONE]` instead of an HTTP 503.

**When the solver's drag fails,** nc.js always moves on to a harder challenge. `captcha.solver.last` and the log say which: `escalated:100` (click the characters), `escalated:200` (type the image code), `escalated:260` (pick the images) or `blocked:300` (hard block). `failed` means none showed within 3 s.

**Backoff.** After a captcha, and when the chat.qwen.ai tab reloads under two requests within 5 minutes, qwen-proxy spaces its requests to Qwen `QWEN_PROXY_BACKOFF` seconds apart (default 5) for the next 5 minutes. `QWEN_PROXY_BACKOFF=0` turns this off.

**What `/health` shows.** While it waits, `GET /health` shows `captcha.pending: true` with the seconds `remaining`, and a streaming response keeps sending `: keep-alive` comments.

- `captcha.solver` reports the auto-solver since the start: `enabled` (the setting is on), `solving` (a drag is running now), `attempts` (drags made), `solved` and `failed` (their outcomes), `handed_to_human` (captchas left to a person, the solver off included) and `last` (the last drag's outcome: `solved`, `escalated:100`, `escalated:200`, `escalated:260`, `blocked:300`, `failed`, `short`, `timeout`, `stuck` or `error`; `null` before the first).
- `captcha.state` is `none`, `waiting`, `solving` or `blocked`. `captcha.blocked` is null, or `{since, until, remaining, code, detail}` during the local cooldown (`code` `300` or `waf_nc_block`, `detail` nc.js's error code). `captcha.blocks` counts them.
- `captcha.tab` counts captchas by how the Qwen tab was when one appeared, `{hidden, visible, unknown}`, and `captcha.last_tab` is that reading for the last one (see [Running unattended](#running-unattended)).

If the captcha is not solved in time, the request fails with 503 `captcha_required`. A request that Qwen may already have received is not sent again, so your message is not duplicated. Solve the captcha in the window and retry. With `QWEN_BROWSER_HEADLESS=1` there is no window, so a captcha always ends in 503.

</details>

### Logging back in

When the Chrome tab is logged out (no login in the tab, or Qwen refuses to renew it), requests run as a guest or fail with 401 until someone logs in. With `QWEN_PROXY_AUTO_LOGIN`, qwen-proxy logs the tab back in by itself, once, before it sends the request:

| `QWEN_PROXY_AUTO_LOGIN` | What it does |
|---|---|
| `off` (default) | Nothing: it waits for you to log the tab back in. |
| `google` | Opens Qwen's login page, clicks "Continue with Google" and lets the Google session already in the Chrome profile finish. If Google shows an account chooser, it clicks the Qwen account last seen logged in (or the only one). It never types anything into Google. |
| `password` | Fills Qwen's own email and password form with `QWEN_PROXY_LOGIN_EMAIL` and `QWEN_PROXY_LOGIN_PASSWORD` and clicks "Log in". Without both set, it logs a warning at start and does nothing. A password Qwen refused is not sent again until the email or password changes, also after a restart (a retried wrong password can lock the account). |

```powershell
qwen-proxy config set QWEN_PROXY_AUTO_LOGIN google
```

<details>
<summary><b>Details:</b> what goes to you, the cooldown, and <code>/health</code>'s <code>login</code></summary>

Anything it cannot finish (a Google password, 2FA or consent page, a code step, a captcha, a wrong password, 30 s without a login) goes to you like a captcha: the window to the front, a beep every 30 s, a [mobile alert](#mobile-alerts-with-ntfy) if you use them, and up to 3 minutes to log in.

- One attempt per logout, then none for 10 minutes. A tab that turns out to be logged in already starts no wait.
- The wait and the refused password are kept in `relogin_state.json` next to the config file (the time of the last attempt and a salted fingerprint, never the email or password), so a restart or a second qwen-proxy keeps to them.
- `qwen-proxy doctor`, `qwen-proxy usage`, the dashboard and the start only check the login; the first chat request logs back in.
- The activity tick stays off the tab meanwhile.
- `/health` shows `login: {method, attempts, last, reason, cooldown, running, waiting}` (never the email or password). `waiting` is null, or `{since, waited, remaining}` in seconds while it waits for you. `last` is `logged_in`, `by_person`, `already`, `failed`, `cooldown`, `no_credentials` or `refused`.

</details>

### Running unattended

In browser mode Qwen's own page signs every request for qwen-proxy (its Aliyun anti-bot module, "baxia"), so a captcha mostly means the page had too little to sign with. To make captchas rarer when nobody is at the machine, qwen-proxy does what the site itself does:

- waits for the page's anti-bot module before each request,
- sends the site's own headers,
- keeps the tab lightly active (`QWEN_PROXY_ACTIVITY`, mouse moves only),
- spaces out bursts of new chats (`QWEN_PROXY_NEWCHAT_JITTER`),
- keeps the tab awake, and never moves the mouse into a hidden tab,
- records how the tab was at each send.

What helps most on your side: keep the chat.qwen.ai tab in a window of its own and do not minimise it, and set [`QWEN_PROXY_AUTO_LOGIN`](#logging-back-in). These lower the odds; they do not prevent a captcha. When one appears, it is handled as described in [Captchas](#captchas).

<details>
<summary><b>Details:</b> exactly what each measure does</summary>

- **It waits for the page's anti-bot module.** Before a request to chat.qwen.ai, and again after the tab loads or reloads, it waits (up to 10 s, checking every 0.2 s) until the page reports its anti-bot module ready, the same check the site makes before its own protected calls. Captchas in our logs came on the first chat after a start, sent without that wait. If the module never gets ready, a warning is logged once for that page load and requests go on.
- **It sends the site's headers.** Each request carries `Accept: application/json`, a new `X-Request-Id`, `Timezone` and `Accept-Language` as the page would set them (time zone and language read from the page once per page load), and, on chat completions only, `X-Accel-Buffering: no`. It never adds the anti-bot header `bx-ua` itself: the page's module only signs a request that does not have one.
- **It keeps the tab lightly active.** While qwen-proxy runs, it moves the mouse over the tab `QWEN_PROXY_ACTIVITY` times a minute (default 4) and gives the chat input focus about once a minute, only when nothing else on the page has the focus. It never clicks and never types. It pauses while a request runs or a captcha is up (also one another qwen-proxy on the same tab waits on). `QWEN_PROXY_ACTIVITY=0` turns it off.
- **It spaces out bursts of new chats.** On top of `QWEN_PROXY_MIN_INTERVAL`, a send that creates a new chat waits a random 0.2 to 1.5 times `QWEN_PROXY_NEWCHAT_JITTER` seconds (default 1.0) after the last send. Follow-ups in an existing chat are not delayed, and an idle gap longer than that is not lengthened.
- **It keeps the tab awake.** On every attach and page load it turns on focus emulation for the tab (`Emulation.setFocusEmulationEnabled`), so the page reports itself focused while qwen-proxy is attached; it does not make a hidden tab visible. A Chrome that qwen-proxy launches itself also gets `--disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows`, so a covered or background window keeps running at full speed. A Chrome you started is left as it is; qwen-proxy logs a hint once: keep the chat.qwen.ai tab in a window of its own and do not minimise it. Chrome slows down timers in a hidden tab (another tab in front, or the window minimised), and Qwen's anti-bot checks run on such timers. The one captcha whose tab state we could check came while the tab was hidden and unfocused.
- **It never moves the mouse into a hidden tab.** Before each activity tick it reads the tab. When the page says it is hidden (`document.visibilityState`), or its window is minimised (CDP `Browser.getWindowForTarget`; focus emulation cannot hide that), the tick is skipped.
- **It records how the tab was.** Each send to Qwen records whether the tab was hidden, `document.hasFocus()`, and the seconds since the page's last input (yours or the proxy's) and since the proxy's own last mouse move, at no extra cost (the readiness check reads them). They show in the dashboard's request details and at DEBUG in the log. At a captcha they are logged at INFO and counted in `/health` `captcha.tab` (hidden versus visible).

</details>

### When Qwen stalls

Sometimes Qwen accepts a turn and then sends nothing usable for minutes: one turn on the web route took 299 s, 287 of them silent before the answer. qwen-proxy now notices. Once Qwen's first byte has arrived, a turn whose reply sends no thinking, answer or tool call for `QWEN_PROXY_STALL_TIMEOUT` seconds (default 120) is stopped and sent once more in a new chat with the whole history. If that stalls too, the turn goes to [Qwen Code](#qwen-code-route) when `QWEN_CODE_MODE` would send it there during a captcha, or else it fails with a 504 that says how long Qwen was silent. `0` turns the guard off.

<details>
<summary><b>Details:</b> what counts, what it costs, what is logged</summary>

- **What counts as silence.** The time since the last chunk that gave the reply something: thinking, answer text, a tool call, image or video generation; before the first of them, since Qwen's first byte. Bytes that decode to nothing (empty chunks, usage, search or memory phases) and the chunks of an A/B "alternative response" do not count, so they can no longer keep a dead turn alive. A captcha during the stream restarts the count. Nothing counts before Qwen's first byte (the queue, pacing, uploads, creating the chat, a captcha): there the browser's own limit applies as before, 60 s without a single byte, then a 504 that is not sent again. After the first byte that limit counts as a stall too. Only plain chat turns are watched, not `-search`, research, image or video turns.
- **The resend.** Only when nothing of the answer has reached your client: a streamed turn may have sent its role chunk, keep-alives and thinking (then a `[retrying MODEL]` thinking line marks the resend), and an answer held back for the refusal check or because tools were offered has not gone out. The stalled request is aborted in the tab and Qwen is asked to stop writing it (the request the page's Stop button sends). The resend goes to a new chat, never into the stalled one, where Qwen may still be writing: the chat-reuse cache forgets the stalled chat, as after a rejected turn (`/health` then reads `chat_reuse.last_reason: follow-up stalled`), and later turns continue the new chat. The cost: the whole history goes up again in that chat (its large tool results uploaded again), so one stall costs the 120 s plus one full first turn.
- **After part of the answer went out** (a streamed turn without tools), the stream ends with an error event, as for any upstream failure mid-stream. A non-streamed reply has sent nothing yet, so it can still go to Qwen Code.
- **Qwen Code** takes a turn that stalled twice under the same rules as during a captcha: `QWEN_CODE_MODE` `fallback` or `prefer`, logged in, a model in `QWEN_CODE_MODELS`, above `QWEN_CODE_RESERVE`. A streamed turn goes on in the same response, with its id and model and no second role chunk; when thinking from the web route already went out, a `[switched to code/MODEL]` thinking line comes before Qwen Code's. The request's details read `backend: code`, `backend_reason: web route stalled, ...`.
- **The log** has one WARNING after 30 s with nothing usable (`Qwen has sent nothing usable for 30 s: N bytes, M empty chunks, K alternative-response chunks (chat ID)`, only while the guard is on with a limit over 30 s, never for a turn it does not watch) and one when the guard fires, naming what happens next. The request's `timing` counts `bytes`, `empty_chunks`, `alternative_chunks` and `stalls`; a stalled attempt's time is in `retry_ms`, and the timing line adds `, stalls N`. No prompt or answer text is logged.

</details>

### API keys

Instead of the Chrome tab's login, requests can use a Qwen API key: your own access token plus its refresh token. A key works whatever the Chrome profile is logged in as, and it is what [browser-less mode](#browser-less-mode) needs.

To get one, create a bookmark with this URL, open chat.qwen.ai while logged in, and click the bookmark. It copies the key to the clipboard:

```javascript
javascript:(async()=>{if(location.host!=='chat.qwen.ai'){location.href='https://chat.qwen.ai/';return}try{const v=(document.documentElement.outerHTML.match(/qwen-chat-fe\/([\d.]+)\//)||[])[1]||'0.3.65';const r=await fetch('https://auth.qwen.ai/api/v2/auths/refresh',{credentials:'include',headers:{source:'web',Version:v,Timezone:new Date().toString().replace(/\s*\(.*\)\s*$/,''),'x-request-origin':location.origin}});const j=await r.json().catch(()=>null);const d=j&&j.data;if(!j||!j.success||!d||!d.access_token||!d.refresh_token){alert('qwen-proxy: could not read the tokens (HTTP '+r.status+'). Log in to chat.qwen.ai and try again.');return}const k=btoa(d.access_token+'|'+d.refresh_token);try{await navigator.clipboard.writeText(k);alert('qwen-proxy API key copied to the clipboard.')}catch(e){prompt('qwen-proxy API key:',k)}}catch(e){alert('qwen-proxy: '+e.message)}})();
```

Store it with `qwen-proxy config set QWEN_API_KEY <key>`, or set `QWEN_API_KEY` in the environment or a `.env` file. Treat a key like a password. `~/.qwen-proxy/config.env` and `.env` hold it in plain text; keep `.env` out of version control.

<details>
<summary><b>Details:</b> accepted key forms, refresh and revocation, and per-request keys</summary>

Accepted forms:

- `base64(access_token|refresh_token)`, the bookmarklet's output,
- `access_token|refresh_token`,
- a bare access-token JWT, which cannot be refreshed and stops working after about 15 minutes.

Any of them may start with `Bearer `.

- When a request finds the access token less than 4 minutes from expiring, qwen-proxy refreshes it in the background and the request goes on with the current token. From 2 minutes before it expires (no request came earlier, or the background refresh failed, which logs one WARNING) the request itself waits for the refresh. It is also refreshed once after a 401. Refreshed tokens are kept in memory only.
- The refresh token lasts about 30 days and is not rotated. When it has expired, requests fail with 401 `invalid_api_key`: run the bookmarklet again and replace the key.
- Qwen also revokes the refresh token early, apparently when the browser session the key was copied from renews its login or logs out. Requests then fail with 401 `key_revoked`, and the server log says so once at WARNING. Copy a new key, or use the Chrome login.
- In Chrome mode the refresh runs inside the chat.qwen.ai tab.

**Per-request keys.** A client can send a Qwen key as its OpenAI API key (`Authorization: Bearer <key>` or `x-api-key: <key>`), or as a `token` field in the request body. Precedence: body `token` > header > `QWEN_API_KEY` > the Chrome tab's login. Header values that are not Qwen keys, such as `qwen-proxy` or `sk-...`, are ignored.

</details>

### Browser-less mode

With `QWEN_BROWSER=0`, qwen-proxy talks to chat.qwen.ai over plain HTTP, with the WAF headers and cookies a browser would send built locally. No browser is started, so there is no Chrome login: give it an [API key](#api-keys).

```powershell
qwen-proxy config set QWEN_BROWSER 0
qwen-proxy config set QWEN_API_KEY <key from the bookmarklet>
qwen-proxy
```

> **Lightly tested.** Chrome mode is the supported and tested way to run qwen-proxy. In browser-less mode, expect to copy a new key often, or use Chrome mode.

<details>
<summary><b>Details:</b> the test results, guests, challenges and uploads</summary>

**Tested status (2026-12-17).** Browser-less mode was tried with one `QWEN_API_KEY`, and it worked only while the key's own access token was valid (about 15 minutes). By the time we tested further, Qwen had already revoked that key's refresh token, apparently because the browser session it was copied from had renewed its login, so every request failed with 401 `key_revoked`. A full chat in browser-less mode was not completed in that test. No firewall challenge was seen on the direct calls that were made.

- Without a key in the settings, qwen-proxy prints a note at startup, and each request must carry its own key; a request with none runs as a guest.
- Nobody can solve a captcha in this mode. When Qwen's WAF answers with a challenge, the request fails with 502 `upstream_error` ("browser-less mode cannot pass a challenge, try QWEN_BROWSER=1"); a challenged token refresh fails with 503 `captcha_required`.
- Uploads, image edits, video and speech use the same HTTP connection.

</details>

## Qwen Projects

By default every request opens a chat in your chat.qwen.ai chat list. qwen-proxy can put its chats in a Qwen Project instead: one fixed project, or one chosen per request.

| Way to pick the project | Turn it on with | Missing project |
|---|---|---|
| [Default project](#default-project) | `QWEN_PROJECT=<name>`, or `QWEN_PROJECT_ID=<id>` | A name is created; an id never is |
| [Header](#per-request-projects) `X-Qwen-Project: <name>` | `QWEN_PROJECT_HEADER=1` | Created if listed in `QWEN_PROJECTS_ALLOWED`, else 400 `project_not_found` |
| [Model suffix](#per-request-projects) `qwen4-max@<name>` | `QWEN_PROJECT_HEADER=1` | Same as the header |
| [System prompt folder](#project-from-the-system-prompt) | `QWEN_PROJECT_FROM_PROMPT=1` | Created if mapped or allowed; never fails the request |

All of this is on the dashboard's **Projects** tab: *Make default*, *Folder*, and under *Routing* the switches *By model id* (`QWEN_PROJECT_HEADER`) and *By the agent's folder* (`QWEN_PROJECT_FROM_PROMPT`).

**Keep the project's instruction and files empty.** Qwen applies them to every chat in the project, so replies change. If the project has either, qwen-proxy logs a warning and shows it as `project.warning` in `/health`.

### Default project

Set `QWEN_PROJECT=<name>` (up to 150 characters). qwen-proxy creates the project on first use, with no instruction and no files, and finds it by name after that. To use an existing project without ever creating one, set `QWEN_PROJECT_ID=<id>`; when both are set, the id is used.

### Per-request projects

**Header:** set `QWEN_PROJECT_HEADER=1` and send `X-Qwen-Project: <name>`. Names listed in `QWEN_PROJECTS_ALLOWED` (comma-separated, case-insensitive) are created when missing. Any other name must already exist, or the request fails with 400 `project_not_found`.

**Model suffix:** clients that cannot send headers can append `@<project>` to the model, for example `qwen4-max@my-app` or `qwen4-max-thinking@my-app`. It needs `QWEN_PROJECT_HEADER=1` and follows the same `QWEN_PROJECTS_ALLOWED` rules. The response's `model` field echoes the id you sent. Without `QWEN_PROJECT_HEADER=1`, such a model id fails with 400 `project_routing_disabled`; a bare `@` fails with 400 `project_error`.

### Project from the system prompt

Set `QWEN_PROJECT_FROM_PROMPT=1` and qwen-proxy looks for `project directory: <path>` in the system or developer messages. It takes the path's last part (`D:\code\my-app` gives `my-app`) as the project name. The path ends at the first space unless it is in quotes or backticks.

- To choose names yourself, map directories: `QWEN_PROJECT_MAP='D:\code\my-app=my-app;/home/me/other=other'`. Paths match case-insensitively, with `\` and `/` treated the same and trailing slashes ignored. Mapped names are created when missing.
- An unmapped name is created only if it is in `QWEN_PROJECTS_ALLOWED`. Otherwise it is used only if that project already exists.
- A name from the prompt never fails a request, since the client did not ask for it. If the project cannot be used (not found, the account is at its project limit, ...), the request falls back to `QWEN_PROJECT` / `QWEN_PROJECT_ID`, or to no project, and the reason is logged.

### Precedence and limits

- Header > model suffix > prompt directory > `QWEN_PROJECT_ID` / `QWEN_PROJECT`. A name equal to `QWEN_PROJECT` resolves to the default project.

<details>
<summary><b>Details:</b> logging, errors, media requests, the project limit and caching</summary>

- Each resolved project is logged with its source (`header`, `suffix`, `prompt` or `default`), and `/health` shows the last one as `project.last`.
- The project is resolved before any output, so a refusal is a plain HTTP 400 even on a streaming request.
- Images, video and speech follow the same rules except the prompt directory, as they have no system prompt.
- Qwen limits the number of projects per account (10 when the account's limit cannot be read). At the limit, qwen-proxy answers 400 `project_limit_reached` instead of creating one.
- A cached project id is checked again after 60 s, in the background: the request that finds the check due goes on with the cached id. If you delete the project on chat.qwen.ai, qwen-proxy notices with that check and resolves or creates it again on the next request. So after a deletion one more turn (and any sent while the check runs) still goes out with the old project id, which Qwen accepts without an error. Deleting a project on chat.qwen.ai deletes its chats.

</details>

## Chat reuse

OpenAI clients resend the whole conversation every turn. When a request continues a conversation qwen-proxy already answered (the same earlier messages, followed by the reply it returned), it posts only the new messages (a user message or tool results) into the same Qwen chat. It is on by default; `QWEN_REUSE_CHATS=0` sends every request to a new chat.

<details>
<summary><b>Details:</b> when a new chat starts, size caps, retries, and <code>conversation_id</code></summary>

- Applies to `/v1/chat/completions` in the normal and search modes, without a `files` field and without an explicit `conversation_id`. Messages with images or [attached files](#file-attachments) are reused like any other; a follow-up uploads only its own. A turn that goes to a new chat with the whole history (a first request, a rejected or stalled follow-up, a full rollover) is one Qwen message, so it carries at most 5 attached documents and 5 images ([how the rest are kept](#file-attachments)); long tool results are uploaded as files outside that count, all of them, as before.
- A new chat starts when anything earlier differs: an edited or regenerated message, another model or suffix, other tools, system prompt, project or login, a chat still busy with another request, or a chat that would grow past `QWEN_REUSE_MAX_CHARS` (default 1500000 characters) or the model's own cap.
- **At the size limit** the conversation rolls over: the old chat is first asked for a handoff summary (the request takes that much longer, shown as `rollover` in its timing), and the new chat starts with the system messages, that summary and the latest messages, so the following turns continue the new chat. The summary may be at most 10% of the cap and 40000 characters. Attachments: the latest messages, kept word for word, keep their files and images, which are uploaded to the new chat again (within the per-message caps); the files and images of the summarized messages are not, and the summary ends with their names (`Files and images attached in the summarized part, not attached in this chat: report.pdf, an image (image/png).`), so the model knows they existed. `QWEN_PROXY_ROLLOVER=full` sends the whole history to the new chat instead, and keeps the outgrown chat in the cache as before; so does a summary that fails (an empty, too short or too long reply, a tool call, an error in the old chat, or an old chat busy with another request), with one WARNING in the log. A captcha, a block, a login failure or a rate limit during the summary turn does not fall back: the request fails with that error, like any other turn. No new summary is asked within 3 turns of the last one: a conversation that outgrows its chat again that soon gets the whole history, with a WARNING that the summary did not shrink the chat enough. `/health`'s `chat_reuse.rollovers` counts both kinds as `{summary, full}`.
- For a model whose context window is known, that cap is the window less its answer length (32000 when unknown) and 82000 tokens for the prompt, at two characters per token and never below 100000: about 229000 characters for `qwen3.5-omni-plus`. A model whose window is unknown is capped at 400000. The live model list is read when the server starts with a logged-in browser, so the caps use Qwen's own numbers from the first request. The log says when a chat is left for its size.
- If Qwen rejects a follow-up before answering (any Qwen error except a login error, a captcha, a rate limit or an unknown model), the request is sent once more as a new chat with the full history. The rejected chat is forgotten at once, so even if that new chat fails too, the next request starts fresh instead of returning to it.
- A reply from a [backup model](#backup-models-and-refusals) does not break reuse: the next request (same requested model) continues the same chat, starting from the requested model again.
- The cache is in memory: up to 256 chats, each forgotten after 2 hours idle, all cleared on restart.
- `QWEN_REUSE_CHATS=0` sends every request to a new chat.

`/health` reports `chat_reuse: {enabled, cached_chats, reused, new, last_reason, rollovers: {summary, full}}` (`rollovers` is `{"summary": 0, "full": 0}` until a conversation outgrows its chat), and each request logs whether it reused a chat or why not.

Every chat response also carries two extra fields, `conversation_id` and `parent_id` (in the non-streaming body, and in the last streaming chunk). Send them back in the request body to continue that Qwen chat explicitly; such a request bypasses the cache.

</details>

## Chat titles and cleanup

Every request that starts a Qwen chat leaves it in your chat.qwen.ai history. qwen-proxy names each chat it creates after what you asked (for example `my-app: Fix the failing build`), records it, and lets you delete old ones. It never deletes anything automatically, and it never touches chats you started in the web app.

**On the [dashboard](#dashboard)**, tab **Qwen chats**: **Delete chats unused for 7 days** says how many there are, asks once and shows how far it is. You can change the days. With [several accounts](docs/ACCOUNTS.md) it covers all of them or the one you choose; an account whose Chrome is not open keeps its chats until you open it. You can also select individual chats.

To fix empty titles, `Untitled chat` or titles starting with `[`, tick the chats and choose **Preview titles**. Compare the changes before confirming **Rename**. The preview uses the local record, not Qwen's current title: **renaming can overwrite edits made on chat.qwen.ai**. The dashboard skips chats without a saved request. Without a confirmed original login, older records can only be forgotten here.

**Only the Qwen login that made a chat can delete it.** Cleanup never starts Chrome or signs you in. If somebody else is signed in, use the original login and try again. If qwen-proxy couldn't confirm the login at creation, including for older records, delete the chat yourself on chat.qwen.ai. **Forget** removes the local record and stops this server from automatically reusing that chat. It stays on chat.qwen.ai, so a client can still ask for it explicitly by `conversation_id`. A turn still running on this server keeps its chat.

In a terminal, for the default account:

```powershell
qwen-proxy chats list                       # recorded chats of the current login, least recently used first
qwen-proxy chats prune --dry-run            # candidates, without asking Qwen
qwen-proxy chats prune                      # delete chats unused for 7 days, after a y/N prompt
```

<details>
<summary><b>Details:</b> the record, title placeholders, what titles skip, and <code>retitle</code></summary>

qwen-proxy records each chat it creates in `~/.qwen-proxy/chats.json` (next to `config.env`, so `QWEN_PROXY_CONFIG` moves it too): the chat id, account, a fingerprint of the confirmed login (not the email or token), project, model, title and when it was created and last used. Chats you start in the web app are never recorded, so the commands below never touch them.

**Titles.** Every chat qwen-proxy creates is renamed once, in the background, so the reply is not delayed. That happens after its first reply, or, for a chat a request left behind (a refusal sent again in a new chat, a rejected turn moved, a failed turn, the chat limit), when the request ends. A failed rename only logs a warning with Qwen's status. The title comes from `QWEN_PROXY_CHAT_TITLE`, default `{project}{first}`:

| Placeholder | Becomes |
|---|---|
| `{project}` | The Qwen project's name followed by `: `, or nothing without a project |
| `{first}` | What you asked: one sentence of the newest user message that has words of yours (see below). Never the system prompt. For images and video, the prompt; for speech, the text |
| `{model}` | The model id, such as `qwen4-max` |
| `{date}`, `{time}` | Local date (`2026-12-17`) and time (`14:05`) |

So a chat in the project `my-app` that starts with "Fix the failing build" is titled `my-app: Fix the failing build`. Titles are cut at a word to 100 characters, the web app's limit. A continued chat is not renamed again. `QWEN_PROXY_CHAT_TITLE=0` turns renaming off and leaves Qwen's own title.

Agent harnesses such as Enma Studio write context into the user's message. `{first}` skips it:

- bracketed headers such as `[Project context updated - written by Enma ...]`, `[Standing brief for this project]`, `[Automatic note from the harness - not from the user]`, `[clock]`, `[git]`, `[agents]` (and any `[...]` header of three words or more, or alone on its line), together with the block each one introduces: the rest of its line, the next paragraph, and any headings, lists, tables, code fences and XML-tagged blocks after it. `[Mid-run message from the user]` only loses its header;
- XML-tagged context such as `<project-guides>...</project-guides>`, and lines that are only metadata (`Local time on this machine: ...`, a bare timestamp or path);
- anything matching `QWEN_PROXY_TITLE_SKIP`, e.g. `^Build: \d+$;;^\[ticket\]`.

Of what is left, code fences and markdown are removed and the sentence that reads like a request wins (it ends with `?`, or starts like `Fix`, `Add`, `Can you`, `Please`, `请`...), else the first one. When the newest message has nothing of yours (a harness note, tool results), the one before it is used. With nothing at all, the title is `my-app: chat at 14:05`.

In a terminal, to fix titles for the default browser or configured API key (unlike the dashboard, this does not check the recorded owner):

```powershell
qwen-proxy chats retitle --dry-run          # the new titles, nothing renamed
qwen-proxy chats retitle                    # rename them, after a y/N prompt
qwen-proxy chats retitle --older-than 1d --yes
```

`retitle` works only on chats whose recorded title is empty, `Untitled chat` or starts with `[`, renames them a second apart, and needs `--yes` without a terminal. The record keeps the cleaned request of each new chat (at most 200 characters) for this; records written before that are skipped and counted.

</details>

<details>
<summary><b>Details:</b> cleanup commands and how <code>prune</code> chooses and deletes</summary>

Nothing is ever deleted automatically. List and delete old chats yourself:

```powershell
qwen-proxy chats list                       # recorded chats of the current login, least recently used first
qwen-proxy chats list --all --older-than 7d # every login's chats unused for 7 days
qwen-proxy chats prune --dry-run            # candidates, without asking Qwen
qwen-proxy chats prune                      # delete chats unused for 7 days, after a y/N prompt
qwen-proxy chats prune --older-than 12h --project my-app --yes
qwen-proxy chats forget <id>                # drop a chat from the record, keep it on chat.qwen.ai
```

`qwen-proxy chats retitle` (above) renames chats instead of deleting them.

- `prune` selects only recorded chats of the current login (`QWEN_API_KEY` when set, else the browser's login) whose last use is older than `--older-than` (default `7d`; `d`, `h` and `m` work; an empty or unitless age is an error, and `0m` selects every recorded chat). It never lists your account's chats to delete them.
- It shows the chats and asks `Delete N chats? [y/N]`. `--yes` skips the question; without a terminal (a script, a pipe) it refuses unless `--yes` is given.
- It deletes up to 200 chats per request. Qwen's batch delete stops at the first chat that is already gone, so prune then checks the chats in order, skips the gone ones and sends the batch once more. If that also fails, it deletes the chats one at a time, a second apart. A chat that is already gone counts as deleted. Deleted chats leave the record.
- It rechecks the age and login before deleting. A selection spanning different Qwen logins stops without deletion; use **Qwen chats** to choose individual chats. The command cannot see turns running in another process: use the dashboard while the server is busy.
- `forget` takes a chat id or a unique start of one, as shown by `list`.

</details>

## Prompt style

Qwen's web chat takes one user message per turn, so qwen-proxy writes the conversation into it. `QWEN_PROXY_PROMPT_STYLE` chooses how:

| Value | How the conversation is written |
|---|---|
| `labeled` (default) | `[System]`, `[User]` and `[Assistant]` blocks, tool results headed `[Tool response: NAME (id=...)]`. |
| `user` | The first message of a new chat reads like a person typing: a short framing line, then `Background for this conversation:` with the tool instructions, the system prompt and the context blocks a harness put into your messages (their `[...]` headers removed, their content kept, as for [titles](#chat-titles-and-cleanup)), then earlier turns as `Earlier, I asked: ...` / `You answered: ...` / `Result of NAME (id=...): ...`, and your request last. A continued chat gets only the new messages, as plain text, with any context blocks under `Background for this message:`. |

You might try `user` because it may reduce `qwen4-max` treating the tool instructions as a prompt injection; that is not measured. The tool definitions and the call format are the same in both styles. The setting is read per request and can be changed on the dashboard. The style is part of the [chat reuse](#chat-reuse) key, so a change starts new chats rather than mixing styles in one.

## Tool calling

Send OpenAI `tools` as usual. qwen-proxy describes them to Qwen in the prompt, reads the calls from Qwen's reply, and returns them as `tool_calls` with `finish_reason: "tool_calls"`. It never runs the tools itself: your client runs them and sends the results back as `role: "tool"` messages. With [chat reuse](#chat-reuse), the follow-up turn posts only the tool results.

<details>
<summary><b>Details:</b> streaming, refusals, accepted call formats and long tool results</summary>

- Several calls in one reply are returned together. Call ids look like `call_<24 hex digits>`.
- While tools are offered, the reply text is held until Qwen finishes, so that a call is never streamed as plain text. A streaming client receives `: keep-alive` comments meanwhile, then the text and the calls.
- `tool_choice: "none"` sends the request without tools.
- `qwen4-max` sometimes takes the tool instructions for a prompt injection and answers without calling a tool. A reply with no tool call that shows that (it calls the instructions an injection, or says an offered tool does not exist) counts as a refusal and is sent again as described in [Backup models and refusals](#backup-models-and-refusals). While that is still possible, the reasoning is held back too, so nothing of a refused attempt reaches the client. If the last attempt refuses too, that reply is returned as it is, and that chat is not reused.
- Calls to tool names that were not offered are dropped.
- A call is read from Qwen's text in the `{"tool_calls": [...]}` form the prompt asks for, as a bare `{"name", "arguments"}` object or a list of them, or Qwen's own markup. Trailing commas are tolerated. A JSON call must start a line, except that the `{"tool_calls": [...]}` form also counts at the end of a line of prose (`I'll read them first: {"tool_calls": ...}`), also with closing brackets too many after it at the end of the reply. A call written in the middle of a sentence is taken for an example and stays text.
- For weaker Qwen web models (such as `qwen3.8-max` and `qwen3.7-plus`), the proxy adds a reminder to put the JSON on a new line at the end of the reply, with `name` and `arguments` even for a single argument. If the client offers `spawn_agent`, the reminder also names `agent` and `task` when the schema declares them and asks Qwen to use the listed enum values. Parallel calls go in one `tool_calls` array, each with its own `arguments`. The application supplies the results later; Qwen should not invent them.
- If the `arguments` key is missing, as in `{"name":"lookup":{"query":"abc"}}`, the proxy can recover the object only if every call matches its tool's schema and the `tool_calls` wrapper starts an unfenced line and ends the reply. Inline after prose, it stays text.
- Anything left in the answer text that still looks like a call to an offered tool is logged as a warning (`tool call left in the reply text`), with the reason and a short excerpt, secrets redacted.
- A tool result longer than 30000 characters is uploaded to Qwen as a text file, with the first 2000 characters kept inline. While Qwen's daily [upload limit](#usage-and-limits) holds it stays in the prompt instead.

On the [Qwen Code route](#qwen-code-route), tool calls are native and this parser does not run.

</details>

<a name="local-assistance-with-mlx-vlm"></a>

### Local assistance

**Local model repair is off by default.** On the web route, the deterministic parser runs first. It can fix unambiguous errors in a batch of tool calls at the end of a reply, such as calls without the opening `{` of their `arguments` object or without their own closing `}`. It also restores unescaped `"` inside an argument's text when the whole batch can be read in only one way and that text does not seem to contain another argument. It won't guess at ambiguous arguments. If the damage can have lost, cut or moved an argument, or a call beside the repaired ones can't be read, no call of that batch runs and it stays text. When a reply is cut off, the whole calls before the cut still run.

If a batch lost or gained several of these marks (`{ } [ ] , :`), the parser looks at every way to read it with up to six marks put in or left out. The calls run only if exactly one reading fits the offered tools' schemas, the batch ends the reply, and nothing or an announced action comes before it, on its line (`I'll read both files: {"tool_calls": ...}`) or above it. All calls of the batch run, or none, and no argument is changed. Otherwise the batch stays text. When the calls run, one INFO line in the log names the tools and the marks that were missing or surplus, never an argument.

If the parser cannot read a complete reply consisting only of malformed tool-call JSON, a local model can suggest punctuation fixes. It gets the structure with argument values masked, not images. It cannot add or change names or values. Prose, fenced examples and truncated replies are not candidates. If the suggestion fails validation, the server is unavailable or the request times out, repair leaves the text alone.

The local model helps with repair and optional [answer review](#optional-answer-review). It does not replace Qwen for chat. **Set it up in the dashboard's Settings, under Local assistance.** A change there applies at once, without a restart, and the page shows how far an installation is, stops it, and says what went wrong. The commands below do the same from a terminal; after them, restart qwen-proxy.

**External: llama.cpp on Windows.** If `llama-server.exe` is already listening on `127.0.0.1:8080` with `--alias assistant-local`, choose *External* and enter its address and model ID or alias. In PowerShell, with your server's port:

```powershell
qwen-proxy config set QWEN_PROXY_MLX_URL http://127.0.0.1:8080/v1
qwen-proxy config set QWEN_PROXY_MLX_MODEL_ID assistant-local
qwen-proxy config set QWEN_PROXY_MLX_MODE external
```

The same settings work with other local OpenAI-compatible servers. Give the HTTP or HTTPS URL of the server root, `/v1` or `/v1/chat/completions`. Only `localhost`, `127.0.0.1` and `[::1]` are allowed, not LAN or public addresses. With an explicit URL, qwen-proxy sends a standard OpenAI Chat Completions request body. Choose an endpoint that needs no credentials: qwen-proxy sends none. In `external` mode you install, start and update the server yourself.

**External: MLX-VLM.** Leave `QWEN_PROXY_MLX_URL` and `QWEN_PROXY_MLX_MODEL_ID` empty to use `127.0.0.1` on `QWEN_PROXY_MLX_PORT` (default `8080`) and the MLX model ID selected by `QWEN_PROXY_MLX_MODEL`. Match the preset to the weights your server runs.

```sh
qwen-proxy config set QWEN_PROXY_MLX_PORT 8080
qwen-proxy config set QWEN_PROXY_MLX_MODEL 4b
qwen-proxy config set QWEN_PROXY_MLX_MODE external
```

**Managed: Apple Silicon only.** Choosing `managed` authorizes qwen-proxy to install MLX-VLM in a private Python virtual environment and to download and load the selected weights, now and at each start. On any other computer the page says so and does not offer it. *Off* stops it, also in the middle of an installation; what was downloaded stays for the next time. This leaves your existing Python installation and packages alone. Allow network access and disk space for the first download.

```sh
qwen-proxy config set QWEN_PROXY_MLX_MODEL auto
qwen-proxy config set QWEN_PROXY_MLX_MODE managed
```

On an M5 Pro with 64 GB, start with `auto` (the speed-first `4b` choice). To try the larger model, choose `9b` (`QWEN_PROXY_MLX_MODEL`). Managed upgrades are off unless you switch them on (`QWEN_PROXY_MLX_AUTO_UPDATE`); the weekly check runs at startup.

**Check your setup.** The page can ask the local model one short question and says whether it answered. `GET /health` has `mlx.state` and `mlx.error`. The top-level `tool_calls` counts calls returned in completed web and Qwen Code chat replies since server start, including those read by the normal parser. It doesn't count how often your client ran a tool.

`mlx.attempts`, `mlx.repaired` and `mlx.rejected` track local model repair attempts and their outcomes, not answer reviews. For example, **Repaired: 0 of 0** and **1 flagged** mean the reviewer flagged an answer but the local model attempted no repairs. `mlx.last_ms` shows how long the last review or repair attempt took.

To disable assistance, choose *Off*, or run `qwen-proxy config set QWEN_PROXY_MLX_MODE off` and restart.

#### Optional answer review

Review is a **separate opt-in** in both modes. Unlike punctuation repair, it sends a bounded excerpt of the assistant's answer to your local model. It does not send the conversation history or images, but **the excerpt can contain sensitive values**. Leave `QWEN_PROXY_MLX_REVIEW` at `off` if you want only masked repair.

- `suspicious` checks replies that show signs of a problem when tools were offered but no call was parsed.
- `all` also buffers ordinary web text answers for review before delivery. This delays streaming even when no tools were offered.

To opt in, choose it on the dashboard, or run `qwen-proxy config set QWEN_PROXY_MLX_REVIEW suspicious` (or `all`) and restart. `off` stops review without disabling repair.

Review looks for tool calls left in text, simulated tool results and incomplete answers. It can miss problems or flag a good answer. qwen-proxy replaces the answer with its own fixed warning only if the reviewer flags a leaked call or simulated result with high confidence and the proxy's own rules independently confirm it. The reviewer never runs a tool or rewrites the answer with generated text. `GET /health` reports `mlx.review`, `mlx.reviews`, `mlx.flagged` and `mlx.last_verdict`.

## Backup models and refusals

Set a chain of backup models and a turn the model fails or refuses is forwarded to the next one before any of the answer reaches your client: your client gets that model's answer (HTTP 200), not the error. The error is returned only when every model in the chain failed. Without a chain there is nothing to forward to, and the error is returned as before.

```powershell
qwen-proxy config set QWEN_PROXY_FALLBACK_MODELS "qwen3.8-max,qwen3.7-max,qwen3.7-plus"
# or per requested model: "qwen4-max=qwen3.8-max,qwen3.7-max;*=qwen3.8-max"
```

The response's `model` stays the one you asked for; the `X-Qwen-Model` header and the body field `qwen_model` name the model that answered. The dashboard's request row still shows each switch and its reason, and the model's limit stays marked; each switch is logged at WARNING. `QWEN_PROXY_FALLBACK_NOTE=1` also adds a line `[qwen3.8-max answered instead of qwen4-max: rate_limit]` to `reasoning_content`, just before the answer; the answer and its tool calls are never changed.

<details>
<summary><b>Details:</b> errors, refusals, same-chat edits, streaming and limits</summary>

- **Errors.** These move the turn to the next backup (`QWEN_PROXY_FALLBACK_ON`): a model that is unavailable; Qwen's rate limit (after 3 tries 2 s apart); a [model's limit](#usage-and-limits), at once, also when it is remembered from an earlier turn (nothing is sent to that model, and a backup that is remembered as limited is skipped the same way); an empty reply; a [stall](#when-qwen-stalls) before any output (to a new chat); a 5xx; another Qwen rejection before output, a content-safety verdict included unless it is about the input. Never: login errors (401/403), captchas and WAF blocks (the [Qwen Code route](#qwen-code-route) is for those), invalid requests (400), project errors, the account's chat limit (every model shares it), an input content-safety verdict (every model's input gets the same check), a timeout or transport failure before Qwen answered (the way to Qwen, not the model), and a client that left.
- **When nothing answers.** The client gets the last error. When the requested model was limited, it is that model's 429 (`model`, `recovers_at`, `Retry-After`), and the message names the backups that were limited or failed too.
- **Refusals.** An answer that opens with a refusal ("I can't help with that", "抱歉，我无法……", or one of your `QWEN_PROXY_REFUSAL_PATTERNS`), and a reply that rejects the tool instructions, go to the next backup model. With no backups, the same model is asked again `QWEN_PROXY_REFUSAL_RETRIES` times (default 1). `QWEN_PROXY_REFUSAL_DETECT` chooses which refusals count.
- **In the same chat.** The turn is sent again as an edit of the refused message, under the same parent, the way chat.qwen.ai's "edit" works: the refused reply stays behind as an unused branch and the conversation continues from the new reply. A live test confirmed that Qwen accepts such a branch, with a model switch, both mid-chat and on a chat's first turn. If Qwen rejects a branch, that turn goes once to a new chat with the whole history. After 3 branches in a row are rejected as bad requests (a 5xx or a "try again later" error does not count), re-sends use new chats for 10 minutes; an accepted branch switches branching back on at once. `QWEN_PROXY_REFUSAL_UNDO=0` always uses a new chat.
- **Streaming.** [Answer review](#optional-answer-review) set to `all` holds the web answer for review. Otherwise, without tools, the first characters of the answer (up to 200) are held until they are clearly not a refusal; reasoning streams at once. If the model is switched after some reasoning was sent, a reasoning line `[switched to <model>]` marks it. Once any answer text was sent, nothing is switched.
- **Which model answered.** The response's `model` is the one you asked for, so OpenAI clients stay happy. The `X-Qwen-Model` header and the extra body field `qwen_model` (in the last chunk of a stream) name the model that answered. For a stream, the header names the model answering when the stream started; `qwen_model` is the final word. Each switch is logged at WARNING.
- Images, video and speech never go to another model or chat, and a video is sent once. An image or speech turn may be sent again after a 429, because a 429 means Qwen did not accept it.
- **Stalls.** A turn Qwen [stalls on](#when-qwen-stalls) before any output goes to the next backup model in a new chat (reason `upstream`); with no backup left it is sent once more to the same model in a new chat (reason `stall`).
- **At most 8 sends per request**, counting 429 retries, backups, refusal retries, moves to a new chat, a resend after a stall and the retry after a 401. Then the last error is returned, or the last reply even if it is a refusal, and a warning is logged.
- Every request starts from the requested model again.

`/health` shows `fallback: {by_reason, retries, last}` and `refusals: {seen, tool, text, retried, recovered, undo_in_chat, branch_rejected, undo_back_in}`: `branch_rejected` counts the bad-request rejections of branches in a row, and `undo_back_in` is the seconds until branching is tried again (`null` while it is on).

</details>

## Running several agents at once

Several agents can use one qwen-proxy at the same time. Each conversation gets its own Qwen chat. Sends to Qwen are limited and paced, so a burst does not reach Qwen all at once:

| Setting | Default | Limit |
|---|---|---|
| `QWEN_PROXY_MAX_CONCURRENT` | `4` | Turns sent to Qwen at once; the others wait in order |
| `QWEN_PROXY_MIN_INTERVAL` | `1.0` | Least seconds between the starts of two sends |
| `QWEN_PROXY_NEWCHAT_JITTER` | `1.0` | A send that creates a new chat waits a random 0.2 to 1.5 times this much more |
| `QWEN_PROXY_MAX_PER_MINUTE` | `0` (no cap) | Most sends started in any 60 seconds |

<details>
<summary><b>Details:</b> queueing, what counts as a send, and <code>/health</code>'s <code>concurrency</code></summary>

At most `QWEN_PROXY_MAX_CONCURRENT` turns (default 4) are sent to Qwen at once; the others wait in order, and a waiting stream already receives its role chunk and `: keep-alive` comments. A client that disconnects while it waits leaves the queue.

Sends are also paced, so a burst from several agents does not reach Qwen all at once: two sends start at least `QWEN_PROXY_MIN_INTERVAL` seconds apart (default 1.0), a send that creates a new chat a random 0.2-1.5 x `QWEN_PROXY_NEWCHAT_JITTER` seconds more (default 1.0), and with `QWEN_PROXY_MAX_PER_MINUTE` no more than that many start in any 60 seconds. Every send counts, including the re-sends after a 429, to a backup model or after a refusal, so a retry storm is paced too; video polling, `/health`, `/v1/models`, chat titles and the dashboard are not. Waiting requests keep their order and are never refused, and a waiting stream keeps receiving keep-alives. Because a paced re-send of a stream can start after the stream has begun, its `X-Qwen-Model` header may name the first model; `qwen_model` in the last chunk is the model that answered. This pacing comes before the reactive `QWEN_PROXY_BACKOFF` after a captcha, which still applies.

`/health` shows `concurrency: {limit, active, queued, peak, min_interval, per_minute: {limit, used}, waited_ms_avg}`, and each request on the [dashboard](#dashboard) shows how long it waited. In a live test, 4 and 6 parallel chats worked with the default limit of 4 (before pacing existed). Beyond that the ceiling is Qwen's rate limiting and captchas, which have not been tested; lower the limits or raise the interval if captchas appear.

</details>

## File attachments

Chat requests can attach files to any message's `content` list, as OpenAI `file` parts or Responses `input_file` parts. `file_data` is the file itself as a base64 `data:` URL:

```json
{"role": "user", "content": [
  {"type": "text", "text": "Summarise the report."},
  {"type": "file", "file": {"filename": "report.pdf", "file_data": "data:application/pdf;base64,JVBERi0x..."}},
  {"type": "input_file", "filename": "notes.md", "file_data": "data:text/markdown;base64,IyBOb3Rlcw..."}
]}
```

Images can still come as `image_url` (or `input_image`) parts, as `data:` or http(s) URLs. qwen-proxy uploads every attachment to Qwen and attaches it to the turn the way chat.qwen.ai does; the file goes into the prompt text only when Qwen's per-message caps leave no room for it (below).

| | |
|---|---|
| **Accepted** | PDF, Word (`.doc`, `.docx`), Excel (`.xls`, `.xlsx`), PowerPoint (`.ppt`, `.pptx`), images (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`), and text: `.txt`, `.md`, `.csv`, `.json`, `.xml`, `.html`, `.yaml`, code files and the like, any `text/*` type, or any file whose bytes are text |
| **Size** | Up to 20 MB (20971520 bytes) a file, after decoding, as chat.qwen.ai allows |
| **Count** | Up to 5 `file`/`input_file` parts a message; `image_url` parts are not counted. What one Qwen message carries is capped too (5 documents, 5 images), which matters when a new chat gets the whole history: see below |
| **Name** | Only the last part of a path is kept (`../a/b\c.pdf` goes as `c.pdf`), control and invisible characters (bidi overrides, zero-width characters, line separators) are removed, other spaces become plain ones; then 1 to 255 characters |
| **Web route** | Uploaded and attached; Qwen reads documents and text files first, and the request waits for that (up to 120 s) |
| **[Qwen Code route](#qwen-code-route)** | Only text files (UTF-8, or UTF-16 with a byte order mark, without control characters other than tab, line breaks and form feed), sent inline as a text part: `File NAME:` and the file in a backtick fence; a `code/<model>` request with any other file gets 400, and in `prefer` or `fallback` such a turn stays on the web route |

<details>
<summary><b>Details:</b> how the type is decided, errors, chat reuse and logging</summary>

- **Type.** The file name's extension decides first, because browsers declare many files as `application/octet-stream`; then the declared type; then whether the bytes are text: they decode cleanly as UTF-8, or as UTF-16 with a byte order mark, and hold no control character but tab, line feed, carriage return and form feed (with a NUL, an escape or a bell they are not). Text files go up as `text/plain` with their name. A file named or declared as text whose bytes are not text that way goes up as a `text/plain` document for Qwen to read (a CSV in Windows-1252, a log with colour escapes), and is refused on Qwen Code; with NUL bytes in it, it is binary and refused everywhere. BMP goes only as an `image_url`, as before: nothing shows that chat.qwen.ai takes BMP files, so a `file` part `x.bmp` is refused. Anything else (archives, programs, audio, video) is refused.
- **One Qwen message, many files.** chat.qwen.ai takes at most 5 documents (text files count as documents) and 5 images in one message (`doc_max_count` and `image_max_count` in its configuration). A follow-up in a reused chat carries only its own files, but a new chat with the whole history (the first request of a long conversation, a rejected or stalled follow-up moved to a new chat, a full rollover) folds every earlier message into one, with all their files. Over the caps, nothing is dropped silently: text files are written into the prompt at their place instead (`File NAME:` and a fenced copy; oldest first, until the rest fit), and only when PDF/Office files or images alone exceed 5 are the oldest of them named at their place without being attached (`File report.pdf was attached here; it is not attached again: one message carries at most 5 documents.`). The request's own `files` count toward the caps. Tool results over 30000 characters do not: each is uploaded as a text file as it always was, however many there are, and never takes an attachment's place. One WARNING lists the names and counts, and the request's timing counts `not_attached`.
- **Errors.** A file that cannot be sent is a 400 `invalid_request` before anything is routed or uploaded, naming the part and the file, never its content: `messages[0].content[1] (report.pdf): the file is over the 20971520-byte (20 MB) limit per file`, `messages[0]: 6 files in one message; the limit is 5`, `... Qwen does not take application/zip files; send PDF, Word, Excel, PowerPoint, text or image (PNG, JPEG, GIF, WebP) files`, an empty file, `file_data` that is not a base64 `data:` URL or not valid base64, a missing `filename` or one with no name left once its folders and invisible characters are removed (`... filename must name a file in at most 255 characters (folders, control and invisible characters are left out)`), binary bytes in a file named or declared as text (`... the file is named or declared as text but holds binary data; ...`), `file_id` (not supported: send the file itself), and a lone surrogate (half of a UTF-16 pair, which cannot be encoded) in any string of a file or image part (`messages[0].content[1]: file.filename holds a lone surrogate (half of a UTF-16 pair), which cannot be encoded; send it as valid Unicode`). A document Qwen cannot read is a 400 `Qwen could not read 'NAME'`; one still being read after 120 s is a 504 `upstream_timeout`.
- **Names of images.** An `image_url` with a `data:` URL is uploaded as `image-1.png`, `image-2.jpg`, ... (the extension from its type); an http(s) one under the last part of its path.
- **Chat reuse.** The same file twice in one turn is uploaded once. A follow-up in the same Qwen chat uploads only the new messages' files; a turn that has to start a new chat with the whole history uploads them again, within the caps above. A summary [rollover](#chat-reuse) uploads the files of the messages it keeps word for word and names those of the summarized ones. The base64 does not count toward the chat's size, so an attachment does not make a conversation [roll over](#chat-reuse).
- **Logging.** The log and the dashboard name each file with its type and size, never its content. Upload time shows as `upload` in the request's [timing](#dashboard).
- **Request size.** qwen-proxy sets no limit on the request body, so five 20 MB files (about 140 MB as base64) are accepted; the whole body is held in memory while it is read. Each file is decoded once per request and its bytes are let go once it is uploaded.

</details>

## Images, video and speech

These endpoints take an optional `model`. OpenAI model names (`dall-e-3`, `gpt-image-1`, `tts-1`, `sora`, ...) and an empty `model` are replaced by `qwen4-max`. Each request creates a chat in your chat.qwen.ai history.

| Endpoint | What it does |
|---|---|
| `POST /v1/images/generations` | [Text to image](#images) |
| `POST /v1/images/edits` | [Image edit](#images) |
| `POST /v1/videos/generations` | [Text to video](#video). **Costs Qwen credits.** |
| `POST /v1/audio/speech` | [Text to speech](#text-to-speech) |
| `GET /v1/audio/voices` | Qwen's speech configuration and speakers |

### Images

`POST /v1/images/generations` takes `{prompt, model, size, n: 1, response_format: "url"}` and returns `{created, data: [{url}]}`. Only `n=1` and URL output are supported. `size` picks the aspect ratio:

| `size` | Aspect ratio |
|---|---|
| `1024x1792` | 9:16 |
| `1792x1024`, `1280x720` | 16:9 |
| `1024x768` | 4:3 |
| `768x1024` | 3:4 |
| a ratio such as `16:9` | used as is |
| anything else | 1:1 |

```python
image = client.images.generate(model="qwen4-max", prompt="a lighthouse at dusk", size="1792x1024")
print(image.data[0].url)
```

`POST /v1/images/edits` takes a multipart upload (`image` file, `prompt`, `model`, `size`) or JSON whose `image` is an `https://` or `data:` URL. Very small images (such as 1x1 pixels) are refused by Qwen.

Chat requests can include images as OpenAI `image_url` parts (`data:` or http(s) URLs), and files as [`file` parts](#file-attachments). qwen-proxy uploads them to Qwen first. The model suffixes `-image` and `-video` also work in chat; the result arrives as a Markdown link in the reply.

### Video

`POST /v1/videos/generations` takes `{prompt, model, size}` and returns `{created, data: [{url}]}`. It needs a logged-in account (guests get 401).

- **Each video costs Qwen credits**, charged when the request is sent, whether or not you wait for the result.
- Qwen renders the video in the background; in testing it took about 3 minutes. qwen-proxy polls it every 10 s for up to `QWEN_PROXY_VIDEO_TIMEOUT` seconds (default 600) and answers when the video is ready. Give your HTTP client a timeout at least that long. A status it cannot read does not end the wait early.
- If the wait runs out, the request fails with 504 `upstream_timeout`, and the message names the Qwen task and chat. The video was paid for, so do not resend: open the chat on chat.qwen.ai to get it.

### Text to speech

`POST /v1/audio/speech` takes `{input, model, voice, response_format}` and returns audio. `response_format` is `wav` (the default) or `pcm`; the audio is 16-bit mono at 24 kHz, and the `X-Sample-Rate` header says so. qwen-proxy first runs a chat turn that repeats your text, then has Qwen voice that reply.

`GET /v1/audio/voices` returns Qwen's speech configuration, including the speaker names (`audio_tts_speakers`, such as `Cherry` and `Ethan`). `voice` is passed to Qwen as is.

```powershell
$body = @{ model = "qwen4-max"; input = "Hello from qwen-proxy"; voice = "Cherry" } | ConvertTo-Json
Invoke-WebRequest http://127.0.0.1:8090/v1/audio/speech -Method Post -ContentType "application/json" -Body $body -OutFile speech.wav
```

## MCP

qwen-proxy speaks MCP in both directions. Both need the `mcp` extra (see [Install](#install)).

| Direction | What you get | Start with |
|---|---|---|
| [Other agents ask Qwen](#use-qwen-from-other-agents) | `ask_qwen`, `list_qwen_models` and `qwen_agent` over Streamable HTTP | `http://127.0.0.1:8090/mcp` (default) |
| [Qwen uses your tools](#let-qwen-use-tools) | `qwen_agent` hands Qwen a task it may solve with the tools of your MCP servers | `qwen-proxy mcp add fetch -- uvx mcp-server-fetch` |

![The dashboard's MCP tab in dark mode: the local MCP address for other agents and its three tools, then three MCP servers Qwen can use (fetch, filesystem and a switched-off github server) with their commands or URLs, timeouts and how many tools are always allowed, and buttons to add a server or import from Claude Code](.github/readme/dashboard-mcp.png)

### Use Qwen from other agents

**Streamable HTTP.** [Install](#install) with the `[mcp]` extra and run `qwen-proxy` on loopback (the default). Copy the **MCP (HTTP)** URL from the terminal into your local agent's MCP settings, using the port shown even if it differs from `8090`. For example, in Claude Code:

```powershell
claude mcp add --transport http qwen http://127.0.0.1:8090/mcp
```

Or put the same URL in `.mcp.json`:

```json
{
  "mcpServers": {
    "qwen": { "type": "http", "url": "http://127.0.0.1:8090/mcp" }
  }
}
```

**Migrating from stdio?** The `qwen-proxy-mcp` command has been removed. If your agent used it or `qwen-portal-mcp`, remove the old entry (`claude mcp remove qwen` in Claude Code), start `qwen-proxy` yourself and register the URL above. This doesn't affect third-party stdio servers in the proxy's `mcp.json`.

Keep `qwen-proxy` running. `/mcp` works with `--no-ui` and accepts only local clients by default. With [WireGuard](#wireguard) enabled, permitted peers use the private address instead of `127.0.0.1`. The dashboard's **MCP** tab shows this URL, and manages the other direction: [tools Qwen can use](#let-qwen-use-tools).

Your agent gets three tools:

| Tool | What it does |
|---|---|
| `ask_qwen` | One question to Qwen: `prompt`, optional `system` and `model`, and the flags `thinking`, `search` and `include_reasoning`. An unknown model is refused with the list of base models. |
| `list_qwen_models` | The base models qwen-proxy offers, with the default marked. |
| `qwen_agent` | Hands Qwen a `task` that it may solve with the tools of your [MCP servers](#let-qwen-use-tools) (`max_steps` 1 to 50, default 10; `servers` limits which). Returns the answer and a log of the tool calls. |

Set `QWEN_PROXY_MCP_MODEL` on the proxy to change the default model and `QWEN_PROXY_MCP_TIMEOUT` to change how long it waits for each reply. When Qwen needs a captcha, the tool result tells the calling agent that a person must solve it in the Chrome window.

### Let Qwen use tools

For `qwen_agent`, qwen-proxy connects to third-party MCP servers over stdio, Streamable HTTP or legacy HTTP+SSE. List them in `~/.qwen-proxy/mcp.json` (or the file named by `QWEN_PROXY_MCP_CONFIG`) in the usual `mcpServers` format. Manage them with `qwen-proxy mcp`, or on the dashboard's MCP tab:

```powershell
qwen-proxy mcp list
qwen-proxy mcp add fetch -- uvx mcp-server-fetch            # stdio: NAME -- CMD ARGS...
qwen-proxy mcp add remote --url http://127.0.0.1:9000/mcp   # streamable HTTP; add --sse for the older HTTP+SSE transport
qwen-proxy mcp tools fetch                                  # start it and list its tools
qwen-proxy mcp disable remote                               # also: enable, remove NAME, path
```

**Qwen only sees tools you approved in advance**, because `qwen_agent` has nobody to ask. Approved tools run with your user permissions, so approve only what you would run yourself.

<details>
<summary><b>Details:</b> <code>add</code> options, importing from Claude, approvals, and many tools</summary>

`add` replaces a server of the same name and takes `--env K=V` and `--header K=V` (both repeatable), `--timeout SECONDS` and `--disabled`. Every `mcp` subcommand takes `--mcp-config PATH` before the subcommand.

**Import from Claude.** `qwen-proxy mcp import claude` reads Claude Code's `~/.claude.json` (user scope and every project), `.mcp.json` in the current directory and in each `--project DIR`, and Claude Desktop's config. Each server is marked new, duplicate, conflict or self. The proxy skips self entries (its own `/mcp` URL or a legacy Qwen MCP command). In a terminal you pick from a list; otherwise name the servers or pass `--all`. `--dry-run` only shows what would happen.

```powershell
qwen-proxy mcp import claude --dry-run
qwen-proxy mcp import claude fetch filesystem
```

**Approvals.** `qwen_agent` offers Qwen only tools on the server's `autoApprove` list in `mcp.json`. Imported servers start with no tool approved, since Claude's own approvals are not copied. `allowedTools` limits which tools of a server exist for Qwen at all; `qwen-proxy mcp tools NAME` marks approved tools `A` and hidden ones `-`.

```json
{
  "mcpServers": {
    "fetch": {
      "command": "uvx",
      "args": ["mcp-server-fetch"],
      "autoApprove": ["fetch"]
    }
  }
}
```

Edit the approvals from the command line:

```powershell
qwen-proxy mcp approve fetch fetch            # NAME TOOL...: add tools to the server's autoApprove list
qwen-proxy mcp approve fetch --all            # every tool the server reports (starts it to ask)
qwen-proxy mcp unapprove fetch fetch          # NAME TOOL... or NAME --all
qwen-proxy mcp add fetch --auto-approve fetch -- uvx mcp-server-fetch   # approve while adding (repeatable)
```

Approved tools run with your user permissions, so approve only what you would run yourself. `${VAR}` and `${VAR:-default}` in a server entry are expanded when it starts. Servers' stderr goes to `mcp-servers.log` next to `mcp.json`.

**Many tools.** When more than 60 tools are offered to Qwen, `qwen-proxy` logs a warning, because tool choice gets unreliable. Narrow the set with `allowedTools`, fewer approvals, or `qwen_agent`'s `servers` argument.

</details>

## Security

- **Loopback only by default.** The server binds to `127.0.0.1`. Anyone who can reach it uses your Qwen account, and it has no password of its own.
- **Foreign web pages and host names are refused by default**, so a website you visit cannot use your account through the proxy.

### WireGuard

**Off by default.** Enable this only on a trusted private network. **Every device in that network can do everything on the dashboard**: use your paid Qwen account, change settings, restart qwen-proxy, install the local model, and add MCP servers, which are programs that run on this computer with your user permissions. There is **no extra password**. Use WireGuard and firewall rules that allow only peers you trust with all of that access.

Use the proxy machine's own private IPv4 address (RFC 1918) and an explicit CIDR prefix (`/24` through `/32`), not a peer's IP or the network address. The examples use `10.77.0.5` and trust the whole `10.77.0.0/24` subnet. Substitute the proxy machine's actual WireGuard address and the prefix for your trusted subnet. Choose one:

- **On the dashboard:** enter `10.77.0.5/24` as the WireGuard address in Settings. Before it saves, the page says where the dashboard will be for your phone, and whether this computer has that address now. Then **Restart now**.
- **In a terminal:** `qwen-proxy config set QWEN_PROXY_WIREGUARD 10.77.0.5/24`, then restart qwen-proxy.
- **For one run:** `qwen-proxy --wireguard 10.77.0.5/24`.

Local clients keep using `127.0.0.1`. The second listener binds only `10.77.0.5` on the **same port**, even when the system picks it (`--port 0`). Peers in `10.77.0.0/24` use these URLs (replace `8090` with the actual port on the terminal's **WireGuard** line):

| Service | Peer URL |
|---|---|
| OpenAI base URL | `http://10.77.0.5:8090/v1` |
| Streamable HTTP with the optional `[mcp]` SDK | `http://10.77.0.5:8090/mcp` |
| Dashboard unless disabled with `--no-ui` or `QWEN_PROXY_UI=0` | `http://10.77.0.5:8090/ui` |

`--host` (`QWEN_HOST`) must be a literal loopback IP; leave it at `127.0.0.1`.

**The tunnel may come up later.** If this computer doesn't have the private address yet, qwen-proxy starts on `127.0.0.1` at once and looks for the address every 3 seconds. The dashboard and the log say that it is waiting. When the tunnel goes down and comes back while qwen-proxy runs, no restart is needed. If another program uses the port on either address at the start, startup stops.

qwen-proxy binds the private IP and checks the source CIDR; it **does not establish or verify a WireGuard tunnel**. This mode does not bind publicly, start or configure a WireGuard daemon, or change firewall rules to open the port.

Connect directly using the private IP and port. The second listener rejects forwarded requests and foreign origins, even if the API normally allows them. Dashboard changes still need the session token and an exact same-origin `Origin` header, here `http://10.77.0.5:8090`.

To switch it off, empty the setting on the dashboard, or run `qwen-proxy config unset QWEN_PROXY_WIREGUARD`, and restart without `--wireguard`.

### Request checks

The `Host` and `Origin` checks protect against websites, not against clients on your network. If you already use a reverse proxy, keep authentication there. Setting `QWEN_PUBLIC_URL` allows its host; it does not enable the WireGuard listener.

<details>
<summary><b>Details:</b> the Host and Origin checks, CORS, the dashboard token, content types, image URLs and chat deletion</summary>

- **Host check.** By default the primary listener accepts loopback names (`localhost`, `127.0.0.1`, `[::1]`) with the server's port. Other hosts get 403 `forbidden_host` to stop DNS rebinding. `QWEN_PROXY_ALLOWED_HOSTS` and the host of `QWEN_PUBLIC_URL` allow additional names on that listener only.
- **Origin check.** On the primary listener, a request that carries an `Origin` header (which browsers add for web pages) gets 403 `forbidden_origin` unless the origin is loopback or listed in `QWEN_PROXY_ALLOWED_ORIGINS`. API clients such as curl, the OpenAI SDK and Enma Studio send no `Origin`.
- **CORS for allowed origins only.** On the primary listener, origins listed in `QWEN_PROXY_ALLOWED_ORIGINS` get CORS: their preflight `OPTIONS` requests are answered and responses carry `Access-Control-Allow-Origin`, so a web page you trust can call the API. Other origins get no CORS headers. Neither the dashboard (`/ui`) nor `/mcp` gets CORS.
- **Dashboard changes need its session token and its own page.** Every change made through `/ui/api` needs the `X-QP-Token` header, which `/ui/api/session` gives only to the dashboard page's own origin, and a same-origin check. The primary listener requires `Sec-Fetch-Site: same-origin`. The WireGuard listener requires the page's exact `Origin` and accepts `Sec-Fetch-Site` only if absent or `same-origin`. Reads sent by another site's page are refused, and settings that widen access or name a program are read-only there; the WireGuard address, the phone alerts, the local model and the browser are only for this computer and trusted peers. The page sends a strict Content-Security-Policy and cannot be framed.
- **JSON only.** JSON endpoints refuse any other `Content-Type` with 415 `unsupported_media_type`, so a web page cannot post a form or plain text to them. The only multipart endpoint is `/v1/images/edits`.
- **No local file paths.** Images are accepted as uploads, `data:` URLs or http(s) URLs, and [file attachments](#file-attachments) only as base64 `data:` URLs, never as paths on your disk. An http(s) URL is downloaded only from public addresses, up to 64 MB. In browser mode the download runs in the chat.qwen.ai tab and does not follow redirects, since their targets cannot be checked there: pass the final URL. In browser-less mode each redirect is checked like the first URL.
- **Chats are deleted only on request.** `qwen-proxy chats prune` deletes only chats in `chats.json` for the current login, and qwen-proxy refuses to send `DELETE /api/v2/chats/`, which would delete every chat of the account. Only plain chat ids (8-64 of `A-Z a-z 0-9 _ -`) are put into a URL, and both transports check every DELETE after URL normalisation (`%2e`, `.`, `..`, whitespace).

</details>

## Recommended Qwen account settings

For use with agents, set these at chat.qwen.ai → Settings → Personalization. qwen-proxy does not change them for you; it reads them at start and every hour, warns in the log, and shows them in `/health` as `account: {memory, custom_instruction, tools_on}`. `qwen-proxy doctor` prints the same findings and exits with 1 when something differs from this list.

| Setting on chat.qwen.ai | Set it to | Why |
|---|---|---|
| Memory: "Reference saved memories" and "Reference the chat history" | **Off**, and clear the stored memories under "Manage" | Otherwise Qwen carries facts between unrelated chats: in testing it recalled code words and personal details from other chats inside brand-new ones. |
| Customize Qwen: "Enable in new chat" | **Off** | A custom instruction is applied to every chat, qwen-proxy's included. |
| Advanced (the built-in tools) | **Off as a whole** | The built-in tools (code interpreter, web scraping, retrieve historical memory, update memory and others) compete with the tools your client sends. In testing, the model sometimes used its own tools, or ran ours on Qwen's side, instead of returning a tool call. "Retrieve historical memory" also reads other chats. |

**Exceptions you may switch on yourself:** "Image generation" if you use `/v1/images/generations`, and "Web search" if you want the `-search` model variants to search. qwen-proxy does not warn about these two. Whether a `-search` request searches while "Web search" is off has not been tested.

```powershell
qwen-proxy doctor
```

`doctor` uses the same browser (or `QWEN_API_KEY`) as the server, so it works while the server runs, and sends only GET requests to Qwen. It reports the config file, whether a newer qwen-proxy is on GitHub, the browser, the login, memory, the custom instruction and the built-in tools that are on.

---

# Reference

## Configuration

Every setting is a variable such as `QWEN_PORT`. There are three ways to set one:

| Way | Applies to | Example |
|---|---|---|
| **`qwen-proxy config`** (recommended for pip installs) | Every run, wherever you start qwen-proxy. Stored in `~/.qwen-proxy/config.env`. | `qwen-proxy config set QWEN_PROJECT_FROM_PROMPT 1` |
| **Command-line flags** of `qwen-proxy serve` | This run only | `qwen-proxy --port 8091` |
| **Environment variables, or a `.env` file** | Where they are set | `$env:QWEN_PORT = "8091"` |

Precedence, highest first: command-line flags > environment variables > `.env` > `~/.qwen-proxy/config.env` > built-in defaults. `config set` and `config unset` tell you when a higher source hides the stored value. The dashboard's Settings tab edits the same file.

```powershell
qwen-proxy config set QWEN_PROJECT_FROM_PROMPT 1
qwen-proxy config list            # what is stored (keys and tokens masked)
qwen-proxy config list --all      # every setting, the value in effect and where it comes from
qwen-proxy config unset QWEN_PROJECT_FROM_PROMPT
qwen-proxy config path            # where the file is
```

![The dashboard's Settings tab in light mode: the search field over all settings, "Changed only", the five sub-tabs with how many settings each has changed, and on "Accounts & login" the Login group, where Auto login is set to Google and marked as changed from its default, with a link to reset it](.github/readme/dashboard-settings.png)

<details>
<summary><b>Details:</b> value formats, Windows paths, <code>.env</code> files, and which flags exist</summary>

1. **`qwen-proxy config`**, stored in `~/.qwen-proxy/config.env` and used wherever you start qwen-proxy. Unknown keys are refused; `--force` stores them anyway. On/off settings take `1/0`, `true/false`, `yes/no` or `on/off`. Windows paths need no escaping: `qwen-proxy config set QWEN_PROJECT_MAP "D:\code\my-app=my-app"`. A change applies the next time qwen-proxy starts. To use another file, set the environment variable `QWEN_PROXY_CONFIG` to its path.
2. **Command-line flags** of `qwen-proxy serve` for this run only: `--browser`, `--host`, `--wireguard`, `--port`, `--no-captcha-sound`, `--no-captcha-focus`, `--fallback-models`, `--no-ui` and the project flags (see [CLI](#cli)).
3. **Environment variables, or a `.env` file** in the directory you start qwen-proxy from or one of its parents. In `.env`, put Windows paths in single quotes or use forward slashes: python-dotenv expands escapes such as `\n` inside double quotes.

</details>

### All settings

Grouped as on the dashboard's Settings tab. Click a group to open it.

<details>
<summary><b>Login</b>: API key, logging back in</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_API_KEY` | none | [Qwen API key](#api-keys). None = the Chrome tab's own login |
| `QWEN_TOKEN` | none | Alias of `QWEN_API_KEY` (`QWEN_API_KEY` wins) |
| `QWEN_PROXY_AUTO_LOGIN` | `off` | After a logout, [log the tab back in](#logging-back-in): `google` (the Google session in Chrome; nothing is ever typed into Google) or `password` (`QWEN_PROXY_LOGIN_EMAIL`/`QWEN_PROXY_LOGIN_PASSWORD` in Qwen's own form). Anything else goes to you like a captcha; one try, then a 10 min cooldown |
| `QWEN_PROXY_LOGIN_EMAIL` | none | Qwen account email for `QWEN_PROXY_AUTO_LOGIN=password` |
| `QWEN_PROXY_LOGIN_PASSWORD` | none | Its password. Never logged or shown (masked everywhere); once Qwen refuses it, it is not sent again until the email or password changes |

</details>

<details>
<summary><b>Qwen Code</b>: the api.qwen.ai route</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_CODE_MODE` | `off` | The [Qwen Code route](#qwen-code-route): `off`, `explicit` (only `code/<model>` ids), `prefer` (Qwen Code first while the weekly Agent limit is above `QWEN_CODE_RESERVE`) or `fallback` (only while the web route has a captcha or a block) |
| `QWEN_CODE_RESERVE` | `20` | % of the weekly Agent limit the Qwen Code route leaves for you; at or below it turns stay on the web route |
| `QWEN_CODE_MODELS` | `qwen4-max,qwen3.8-max,qwen3.8-flash` | Models the Qwen Code route takes: `id`, or `web-id=code-id` to send one model as another |
| `QWEN_CODE_CACHE` | `on` | [Prompt caching](#qwen-code-route) on the Qwen Code route: `on` sends Qwen Code's `cache_control` markers, `off` sends the messages as they came |
| `QWEN_CODE_DEDUPE` | `off` | [Duplicate tool results](#qwen-code-route) on the Qwen Code route: `on` sends a tool result of 2000+ characters that repeats an earlier one exactly as a short pointer to that one, when the earlier one can be named unambiguously (else whole); `off` sends it whole and only counts it |
| `QWEN_CODE_USER_AGENT` | (qwen-proxy's own) | User-Agent sent to `auth.qwen.ai` and `api.qwen.ai`; the default is `qwen-proxy/<version> (QwenCode-compatible; <platform>; <arch>)` |

</details>

<details>
<summary><b>Local assistance</b>: optional tool-call repair and answer review</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_MLX_MODE` | `off` | [Local assistance](#local-assistance): `external` uses a running local OpenAI-compatible server such as llama.cpp or MLX-VLM; `managed` authorizes MLX-VLM installation and model downloads on Apple Silicon only |
| `QWEN_PROXY_MLX_MODEL` | `auto` | `auto` and `4b` select `mlx-community/Qwen3.5-4B-4bit`; `9b` selects `mlx-community/Qwen3.5-9B-4bit` |
| `QWEN_PROXY_MLX_PORT` | `8080` | External server port on `127.0.0.1` when `QWEN_PROXY_MLX_URL` is empty (1-65535). Use a different port from qwen-proxy |
| `QWEN_PROXY_MLX_URL` | empty | Optional external endpoint, e.g. `http://127.0.0.1:8080/v1`. Root, `/v1` or `/v1/chat/completions` on `localhost`, `127.0.0.1` or `[::1]` only. Overrides `QWEN_PROXY_MLX_PORT` |
| `QWEN_PROXY_MLX_MODEL_ID` | empty | Optional external model ID or alias (e.g. `assistant-local`). If empty, use the ID from `QWEN_PROXY_MLX_MODEL` |
| `QWEN_PROXY_MLX_TIMEOUT` | `4` | Seconds to wait for the local model (0.1-30) |
| `QWEN_PROXY_MLX_AUTO_UPDATE` | `false` | Set to `true` to check for and install managed MLX-VLM upgrades at startup at most once a week. Does not update qwen-proxy |
| `QWEN_PROXY_MLX_REVIEW` | `off` | [Answer review](#optional-answer-review): `suspicious` checks suspect replies with unparsed calls; `all` also buffers web text answers, delaying streaming. Both send potentially sensitive answer excerpts to the local model |

</details>

<details>
<summary><b>Captchas</b>: solver, beep, focus, mobile alerts, backoff, tab activity</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_CAPTCHA_SOLVE` | `0` | Drag Qwen's slider captcha once by itself before calling you; anything else, or a drag that fails, goes to you as before (`0` = always wait for you). See [Captchas](#captchas) |
| `QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS` | `1` | Drags per slider captcha with `QWEN_PROXY_CAPTCHA_SOLVE` on: `1` or `2` (a second only after the slider snapped back or said it failed) |
| `QWEN_PROXY_CAPTCHA_SOUND` | `1` | Beep while a [captcha](#captchas) waits |
| `QWEN_PROXY_CAPTCHA_FOCUS` | `1` | Bring the browser window to the front for a captcha |
| `QWEN_PROXY_NTFY_URL` | empty (off) | Full HTTPS topic URL for [mobile alerts with ntfy](#mobile-alerts-with-ntfy). Secret: the dashboard shows it only when you ask for it |
| `QWEN_PROXY_NTFY_TARGET` | `verify` | Alert link: `verify` (WireGuard dashboard if available), `jump` (Jump Desktop web) or `none` (text only) |
| `QWEN_PROXY_BACKOFF` | `5` | After a [captcha](#captchas), or when the tab reloaded under two requests within 5 minutes: seconds between Qwen requests for the next 5 minutes (`0` = off) |
| `QWEN_PROXY_BLOCK_BACKOFF` | `300` | Local web cooldown in seconds after a [verification block](#captchas) (503 `qwen_blocked`) |
| `QWEN_PROXY_ACTIVITY` | `4` | Mouse movements a minute over the chat.qwen.ai tab, plus a focus event about once a minute, that keep its anti-bot check fed while the proxy runs; never a click or a key (`0` = off, at most `60`). See [Running unattended](#running-unattended) |

</details>

<details>
<summary><b>Pacing</b>: how many sends at once, and how fast</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_MAX_CONCURRENT` | `4` | Chat, image and video turns sent to Qwen at once; more wait in order (`0` = unlimited). See [Running several agents at once](#running-several-agents-at-once) |
| `QWEN_PROXY_MIN_INTERVAL` | `1.0` | Least seconds between the starts of two sends to Qwen, re-sends included; later ones wait in order (`0` = off) |
| `QWEN_PROXY_NEWCHAT_JITTER` | `1.0` | A send that creates a new chat waits a random 0.2 to 1.5 times this many seconds more after the last send, so a burst of new chats is not evenly spaced; follow-ups are not delayed (`0` = off). See [Running unattended](#running-unattended) |
| `QWEN_PROXY_MAX_PER_MINUTE` | `0` | Most sends to Qwen started in any 60 seconds; more wait (`0` = no cap) |
| `QWEN_PROXY_ACCOUNT_GAP` | `0.5` | With [several Qwen accounts](docs/ACCOUNTS.md), least seconds between sends of two different accounts. The four settings above count per account (`0` = off) |

</details>

<details>
<summary><b>Accounts</b>: moving between the accounts of a group</summary>

These settings are for [groups of accounts](docs/ACCOUNTS.md#groups). Read the [warning](docs/ACCOUNTS.md) first. Without a group that has a second enabled account they change nothing. Two real accounts were tried on a Mac, and a conversation moved between them. Not seen for real yet: a move at a limit, at a captcha, and Qwen Code with two logins ([how it works](docs/ACCOUNTS.md#moving-at-a-limit)).

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_ROTATE` | `1` | Let a turn that meets a limit go to the next account of its group: a web chat turn to the next browser account, whose Chrome is started when it does not run, a Qwen Code turn to the next Qwen Code account. `0` = it stays and gets the limit error |
| `QWEN_PROXY_ROTATE_ON` | `chat_limit,model_limit,upload_limit,code_quota` | Which limits move a turn; also possible: `code_rate`, and `block`, which can cost the next account a block too. `off` = none |
| `QWEN_PROXY_ROTATE_CAPTCHA` | `never` | At a captcha that needs you: `never` = the request waits for you, as without a group. `wait` = it waits up to 3 minutes, then moves; pick this one when you turn it on. `now` = the next account takes the turn at once. The captcha stays open and the alert goes out either way ([more](docs/ACCOUNTS.md#captchas-and-blocks)) |
| `QWEN_PROXY_ROTATE_ORDER` | `list` | `list` = the order of the group. `least_used` = a new conversation starts on the account that took the fewest sends of the model in the last 24 hours (Qwen Code: of any model in the last 7 days, as its limit is weekly and the account's), or since its last limit when that is over. Without the record of sends (`QWEN_PROXY_SEND_LOG=0`, a file that cannot be read, a disk that takes over 1 s) the group's order is used |
| `QWEN_PROXY_ROTATE_RETURN` | `0` | Bring a conversation that moved back to the group's first account once no limit of that account is known any more, with your next message (never between a tool call and its result); its whole history is then sent again. Only with `QWEN_PROXY_ROTATE_ORDER=list` |
| `QWEN_PROXY_ROTATE_RESERVE` | `1` | `QWEN_CODE_RESERVE` counts as a limit, so the next account is used before anyone's reserve |
| `QWEN_PROXY_HANDOFF` | `auto` | A conversation too long for the account that a limit sends it to, or for a smaller [backup model](#backup-models-and-refusals), goes on there with a summary of its earlier part. `auto` = `summarize` for a turn that has another account of its group to go to while `QWEN_PROXY_ROTATE` is on, else `off`. `summarize` also works with one account, for a smaller backup model. `off` = it stays and gets the limit error, or goes to the backup model as it is. Needs `QWEN_REUSE_CHATS` |

</details>

<details>
<summary><b>Chats</b>: reuse, rollover, titles, prompt style</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_REUSE_CHATS` | `1` | [Chat reuse](#chat-reuse); `0` sends every request to a new chat |
| `QWEN_REUSE_MAX_CHARS` | `1500000` | Start a new chat once a reused one would grow past this many characters. Each model is also capped by its [context window](#models), counted at about 2 characters per token; chats that are mostly Chinese, Japanese or Korean text use more tokens per character and can reach the model's limit first, so lower this for them |
| `QWEN_PROXY_ROLLOVER` | `summary` | When a conversation outgrows its chat (`QWEN_REUSE_MAX_CHARS`): `summary` asks the old chat for a handoff summary and starts the new chat with it (at most 10% of the cap) and the latest messages (at most 25% of the cap, tool calls kept with their results); `full` sends the whole history again. A failed summary falls back to `full` with a warning |
| `QWEN_PROXY_CHAT_TITLE` | `{project}{first}` | [Title](#chat-titles-and-cleanup) of each new chat; `0` keeps Qwen's own title |
| `QWEN_PROXY_TITLE_SKIP` | none | Extra lines or `[headers]` a harness writes into messages, as regular expressions separated by `;;`, case-insensitive: skipped in [titles](#chat-titles-and-cleanup) (and moved to the background with `QWEN_PROXY_PROMPT_STYLE=user`) |
| `QWEN_PROXY_PROMPT_STYLE` | `labeled` | How the history is written to Qwen: `labeled` (`[System]` / `[User]` / `[Assistant]` blocks) or `user` (like a person typing). See [Prompt style](#prompt-style) |

</details>

<details>
<summary><b>Models</b>: reasoning, backup models, context windows, video</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_REASONING` | `on` | Pass Qwen's thinking on as `reasoning_content`; `off` (or `0`) = only the answer, for clients that show no thinking |
| `QWEN_PROXY_FALLBACK_MODELS` | none | [Backup models](#backup-models-and-refusals): `qwen3.7-max,qwen3.8-max` for every model, or rules per base model `qwen4-max=qwen3.7-max,qwen3.8-max;*=qwen3.8-max` (`model=` alone: no backups for it). This is how a turn moves to another model by itself when a [model's limit](#usage-and-limits) is reached: `qwen3.8-max` |
| `QWEN_PROXY_FALLBACK_ON` | `unavailable,rate_limit,upstream,refusal` | When to move to a backup model; `off` = never. `upstream` covers rejections, 5xx, empty replies and stalls before output |
| `QWEN_PROXY_FALLBACK_NOTE` | `off` | When a backup model answered, add `[<backup> answered instead of <model>: <reason>]` to `reasoning_content` before the answer. The answer and tool calls are unchanged; with `QWEN_PROXY_REASONING=off` only `X-Qwen-Model` / `qwen_model` say it |
| `QWEN_PROXY_CONTEXT_LENGTH` | none | Context window overrides for `/v1/models`, `model=tokens` pairs: `qwen4-max=962000;*=200000` (`k` and `m` work; `*` = models with no known window) |
| `QWEN_PROXY_VIDEO_TIMEOUT` | `600` | Seconds to wait for a [video](#video) to render |
| `QWEN_PROXY_STALL_TIMEOUT` | `120` | Seconds a web chat turn may go without anything usable from Qwen after it started answering; then it is [sent once more](#when-qwen-stalls) in a new chat, and a second stall goes to Qwen Code or fails (`0` = off: wait as long as Qwen keeps the stream open; 0-3600) |

</details>

<details>
<summary><b>Refusals</b>: detection, retries, same-chat edits</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_REFUSAL_DETECT` | `all` | Which refusals are caught: `all` (ordinary refusals and rejected tool instructions), `tools` (only the latter) or `off` |
| `QWEN_PROXY_REFUSAL_RETRIES` | `1` | Same-model retries after a refusal when no backup model takes it (`0` = off, at most `3`) |
| `QWEN_PROXY_REFUSAL_UNDO` | `1` | Send a refused or failed turn again as an edit in the same Qwen chat; `0` = always in a new chat with the whole history |
| `QWEN_PROXY_REFUSAL_PATTERNS` | none | Extra refusal phrases: regular expressions separated by `;;`, case-insensitive |

</details>

<details>
<summary><b>Projects</b>: default project, per-request projects, folder map</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROJECT` | none | Default [Qwen Project](#qwen-projects) name, created if missing |
| `QWEN_PROJECT_ID` | none | Existing project id to use; never created; beats `QWEN_PROJECT` |
| `QWEN_PROJECT_HEADER` | `0` | Honour `X-Qwen-Project` and `model@project` |
| `QWEN_PROJECT_FROM_PROMPT` | `0` | Take the project from the system prompt's `project directory:` line |
| `QWEN_PROJECT_MAP` | none | `DIR=NAME;DIR=NAME`: project name for a prompt directory |
| `QWEN_PROJECTS_ALLOWED` | none | Comma-separated project names that header, suffix and prompt may create |
| `QWEN_PROXY_LIST_PROJECT_MODELS` | `1` | With `QWEN_PROJECT_HEADER=1`, `/v1/models` also lists `model@project` and its `-thinking`, `-fast` and `-nothink` variants for every name in `QWEN_PROJECTS_ALLOWED`, `QWEN_PROJECT_MAP` and `QWEN_PROJECT` |

</details>

<details>
<summary><b>Browser</b>: Chrome or browser-less, which browser, which profile</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_BROWSER` | `1` | `1` = requests run in Chrome; `0` = [browser-less mode](#browser-less-mode) |
| `QWEN_BROWSER_HEADLESS` | `0` | Launch Chrome headless. Captchas cannot be solved then |
| `QWEN_PROXY_BROWSER_PATH` | auto | Browser to launch: `chrome`, `edge`, `brave`, `chromium` or the path of a Chromium-based executable |
| `QWEN_CHROME` | none | Older name of `QWEN_PROXY_BROWSER_PATH` (that one wins) |
| `QWEN_BROWSER_PROFILE` | `~/.qwen/browser-profile` | [Dedicated user data directory](#chrome-login-default) on launch; relative to `~/.qwen-proxy` unless absolute |

</details>

<details>
<summary><b>Server</b>: address, port, who may connect, dashboard, logging</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PORT` | `8090` | Port. Only while it is not set anywhere, a busy 8090 moves to the next free port up to 8190; `0` lets the system pick a free port |
| `QWEN_HOST` | `127.0.0.1` | Primary bind address (see [Security](#security)) |
| `QWEN_PROXY_WIREGUARD` | empty (off) | Private IP/CIDR string for a second [WireGuard](#wireguard) listener on the same port, e.g. `10.77.0.5/24`. Restart required |
| `QWEN_PUBLIC_URL` | none | Base URL shown in the banner when the server sits behind another proxy; its host is also allowed |
| `QWEN_PROXY_ALLOWED_HOSTS` | none | Extra `Host` header values the server answers, comma-separated (`name` or `name:port`; `*` = any) |
| `QWEN_PROXY_ALLOWED_ORIGINS` | none | Web page origins allowed besides loopback, comma-separated (`*` = any) |
| `QWEN_PROXY_UI` | `1` | The [dashboard](#dashboard) at `/ui`; `0` = off |
| `QWEN_DEBUG` | `0` | Debug logging |
| `QWEN_PROXY_DUMP_SSE` | none | Folder to write each raw Qwen reply to, secrets redacted (see [Troubleshooting](#troubleshooting)) |

</details>

<details>
<summary><b>MCP</b>: the <code>/mcp</code> endpoint and the MCP servers file</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_MCP_CONFIG` | `~/.qwen-proxy/mcp.json` | MCP servers whose tools Qwen may use |
| `QWEN_PROXY_URL` | `http://127.0.0.1:8090` | Unused legacy setting, kept for compatibility. `/mcp` uses the proxy's actual host and port |
| `QWEN_PROXY_MCP_MODEL` | `qwen4-max` | Default model for `ask_qwen` and `qwen_agent` when the caller omits `model` |
| `QWEN_PROXY_MCP_TIMEOUT` | `300` | Seconds to wait for each Qwen reply over `/mcp` (`0` = no limit) |
| `QWEN_PROXY_MCP_LOG_LEVEL` | `INFO` | Unused legacy setting, kept for compatibility |

</details>

<details>
<summary><b>Updates and usage</b>: the update check, the record of sends and reset cards over the API</summary>

| Variable | Default | Meaning |
|---|---|---|
| `QWEN_PROXY_SEND_LOG` | `1` | Keep a [record of what goes to Qwen](#what-qwen-proxy-sent) and of the limits it meets in `sends.db`: times, models, counts and sizes, never text. `0` = nothing is written |
| `QWEN_PROXY_UPDATE_CHECK` | `on` | Look for a newer commit on GitHub at start and every 12 hours ([Updates](#updates)); `off` = no request at all |
| `QWEN_PROXY_UPDATE_REPO` | `https://github.com/get2work/qwen-proxy` | The repository whose `main` the update check compares with (dashboard: read-only) |
| `QWEN_PROXY_ALLOW_API_RESET` | `0` | Allow `POST /v1/usage/reset` to use a [reset card](#usage-and-limits). Set it with `qwen-proxy config set` only (the dashboard shows it read-only) |

</details>

<details>
<summary><b>Values that are refused</b>, and what happens to a bad value</summary>

`config set` refuses a value a setting cannot use. Project names (in `QWEN_PROJECT`, `QWEN_PROJECTS_ALLOWED` and the names of `QWEN_PROJECT_MAP`) cannot contain `= ; , @ / \ ? # %`, `..`, control characters or spaces at either end.

For the following settings, a bad value that reaches the server another way does not stop it:

- a bad backup-model, refusal, context-length or project-name setting turns that feature off with an error in the log;
- a bad `QWEN_PROXY_MAX_CONCURRENT`, `QWEN_PROXY_MIN_INTERVAL`, `QWEN_PROXY_NEWCHAT_JITTER`, `QWEN_PROXY_MAX_PER_MINUTE`, `QWEN_PROXY_ACCOUNT_GAP`, a `QWEN_PROXY_ROTATE` setting, `QWEN_PROXY_HANDOFF`, `QWEN_PROXY_ACTIVITY`, `QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS`, `QWEN_PROXY_REFUSAL_RETRIES` or `QWEN_PROXY_REFUSAL_UNDO` (a word, or a negative number), or a `QWEN_PROXY_AUTO_LOGIN` other than `off`, `google` or `password`, or a `QWEN_PROXY_ROLLOVER` other than `summary` or `full`, or a `QWEN_CODE_MODE`, `QWEN_CODE_RESERVE` or `QWEN_CODE_MODELS` the Qwen Code route cannot use, is logged as a warning and the default is used. A bad `QWEN_PROXY_ROTATE` itself counts as `0`.

</details>

## CLI

`qwen-proxy` with no subcommand, or with only flags, runs `serve`. Ctrl+C stops it and closes a browser it launched.

```
qwen-proxy [serve] [--browser PATH] [--host HOST] [--wireguard IP/PREFIX] [--port PORT] [--log-level LEVEL]
                   [--no-captcha-sound] [--no-captcha-focus]
                   [--project NAME] [--project-id ID] [--[no-]project-from-prompt] [--[no-]project-header]
                   [--projects-allowed A,B] [--project-map 'DIR=NAME;...'] [--fallback-models 'A,B'] [--no-ui]
qwen-proxy warmup [--browser PATH]
qwen-proxy accounts {list | add browser LABEL [--profile PATH] [--port N] [--no-open]
                     | add code LABEL [--credentials PATH] [--link ACCOUNT]
                     | login ID [--no-browser] | rename ID LABEL | enable ID | disable ID
                     | remove ID [--delete-profile] [--delete-credentials] [--forget-chats]
                     | group {list | add NAME | remove NAME | use NAME ACCOUNT... | drop ACCOUNT
                              | projects NAME [PROJECT...] | rest NAME [--off]}}
qwen-proxy tray [install | uninstall]
qwen-proxy notify-test
qwen-proxy config {set KEY VALUE [--force] | unset KEY | list [--all] | path | import-portal [--dry-run] [--overwrite]}
qwen-proxy mcp [--mcp-config PATH] {list | add NAME [options] [--auto-approve TOOL]... (-- CMD ARGS... | --url URL)
                                    | remove NAME | enable NAME | disable NAME
                                    | approve NAME (TOOL... | --all [--timeout S]) | unapprove NAME (TOOL... | --all)
                                    | tools NAME [--timeout S] | path
                                    | import claude [NAMES...] [--all] [--project DIR] [--dry-run]}
qwen-proxy chats {list [--older-than AGE] [--project NAME] [--all]
                  | prune [--older-than AGE] [--project NAME] [--dry-run] [--yes] [--browser PATH]
                  | retitle [--older-than AGE] [--dry-run] [--yes] [--browser PATH]
                  | forget ID... | path}
qwen-proxy code {login [--no-browser] | status | logout}
qwen-proxy doctor [--browser PATH]
qwen-proxy usage [--json] [--browser PATH] [history [--days N] [--json] | reset [GRANT_ID] [--yes]]
qwen-proxy update [--check]
qwen-proxy live-check CHECK [--url URL] [--first NAME] [--second NAME] [--model MODEL] [--out FOLDER]   # docs/LIVE_TEST.md
qwen-proxy --version
```

<details>
<summary><b><code>serve</code> flags</b></summary>

| `serve` flag | Meaning |
|---|---|
| `--browser PATH` | `QWEN_PROXY_BROWSER_PATH` for this run: `chrome`, `edge`, `brave`, `chromium` or an executable path |
| `--host HOST` | Primary address to bind (`QWEN_HOST`) |
| `--wireguard IP/PREFIX` | Add the private [WireGuard](#wireguard) listener for this run (`QWEN_PROXY_WIREGUARD`) |
| `--port PORT` | Port, used as given with no fallback (`QWEN_PORT`) |
| `--log-level LEVEL` | Console logging: `critical`, `error`, `warning`, `info`, `debug` or `trace`. Quiet by default; `QWEN_DEBUG=1` enables `debug` |
| `--no-captcha-sound`, `--no-captcha-focus` | Turn off the captcha beep or window focus for this run |
| `--project NAME`, `--project-id ID` | Default project for this run. `--project` alone also drops a `QWEN_PROJECT_ID` set elsewhere, and `--project-id` alone drops `QWEN_PROJECT` |
| `--project-from-prompt`, `--no-project-from-prompt` | `QWEN_PROJECT_FROM_PROMPT` on or off |
| `--project-header`, `--no-project-header` | `QWEN_PROJECT_HEADER` on or off |
| `--projects-allowed A,B` | `QWEN_PROJECTS_ALLOWED` |
| `--project-map 'DIR=NAME;...'` | `QWEN_PROJECT_MAP`. Quote it in PowerShell, where `;` separates commands |
| `--fallback-models 'A,B'` | `QWEN_PROXY_FALLBACK_MODELS` for this run: [backup models](#backup-models-and-refusals) for every model, or `'model=a,b;*=c'`. A value that does not parse stops the start with an error |
| `--no-ui` | No [dashboard](#dashboard) for this run (`QWEN_PROXY_UI=0`) |

</details>

## Endpoints

| Endpoint | Notes |
|---|---|
| `POST /mcp` | [Streamable HTTP](#use-qwen-from-other-agents) on the API port for local agents and explicitly allowed [WireGuard](#wireguard) peers. Requires the `[mcp]` extra and a loopback bind, not the dashboard |
| `POST /v1/chat/completions` | Streaming (`"stream": true`) and non-streaming; `reasoning_content`; [tool calls](#tool-calling); `image_url` and [`file` / `input_file`](#file-attachments) parts. Extra body fields: `reasoning_effort` (`none`, `minimal`, `low`, `medium`, `high`; default `medium`), `thinking_mode` (`Auto`, `Thinking`, `Fast`), `chat_type`, `conversation_id`, `parent_id`, `files`, `aspect_ratio`, `token`. Optional `X-Qwen-Project` header |
| `POST /v1/completions` | Legacy completions: one prompt, `n=1`, reasoning off |
| `GET /v1/models` | The account's live catalog with the [suffix variants](#models) and each model's context window |
| `GET /v1/models/{id}` | One model card; 404 for a model not in the catalog |
| `POST /v1/embeddings` | Zero vectors (`dimensions` 1 to 4096, default 1536), so clients that probe it do not fail. Not real embeddings |
| `POST /v1/images/generations` | [Text to image](#images) |
| `POST /v1/images/edits` | [Image edit](#images), multipart or JSON |
| `POST /v1/videos/generations` | [Text to video](#video) |
| `POST /v1/audio/speech` | [Text to speech](#text-to-speech) |
| `GET /v1/audio/voices` | Qwen's speech configuration and speakers |
| `GET /v1/usage` | Qwen's [usage and limits](#usage-and-limits), cached 3 minutes; `?refresh=1` reads now |
| `POST /v1/usage/reset` | Use a reset card: `{"grant_id", "confirm": true}`. 403 `reset_disabled` unless `QWEN_PROXY_ALLOW_API_RESET=1` |
| `GET /health` | `status`, `service`, `mcp_url` ([local MCP URL](#use-qwen-from-other-agents) when available), and the `mlx` ([local assistance](#local-assistance)), `captcha`, `login` ([Logging back in](#logging-back-in)), `chat_reuse`, `project`, `refusals`, `fallback`, `models` (`largest: {id, context}`), `concurrency`, `account` (`{memory, custom_instruction, tools_on}`, see [Recommended Qwen account settings](#recommended-qwen-account-settings)), `usage` ([Usage and limits](#usage-and-limits), without the credit history), `update` ([Updates](#updates)), `code` ([Qwen Code route](#qwen-code-route)) and `timing` (medians in ms of the latest 50 chat requests: `total`, `wait`, `upload`, `setup`, `first_byte`, `waiting`, `thinking`, `answer`; see [docs/DASHBOARD.md](docs/DASHBOARD.md)) objects. With [several accounts](docs/ACCOUNTS.md) also `accounts`, and `rotation` while `QWEN_PROXY_ROTATE` is on and a group has a second enabled account: only for callers on this computer and trusted WireGuard peers |

Streaming responses start with a role chunk. If Qwen fails within the first half second, you get a plain HTTP error. After that the response is a `200` event stream: a later failure arrives as `data: {"error": {...}}` followed by `data: [DONE]`, and while Qwen is silent the server sends `: keep-alive` every 10 s.

## Models

`GET /v1/models` lists the live chat.qwen.ai catalog of the account in use, so it depends on who is logged in; guests do not get `qwen4-max`, the default model. If the catalog cannot be read, a built-in list is served instead.

Each base model is listed with these variants:

| Suffix | Effect |
|---|---|
| `-thinking` | `reasoning_effort: high` |
| `-search` | web search |
| `-search-thinking` | both |
| `-fast` | Qwen's "Fast" mode (`reasoning_effort: low`): no thinking |
| `-nothink` | thinking off (`reasoning_effort: none`) |
| `-web-dev` | web development mode |
| `-deep-research` | deep research |
| `-artifacts` | artifacts |
| `-slides` | slides |

These suffixes also work but are not listed: `-learn`, `-travel`, `-image` / `-t2i` (text to image), `-video` / `-t2v` (text to video, [costs credits](#video)), and the aliases `-deepresearch`, `-webdev`, `-full-stack`, `-fullstack`, `-artifact`, `-slide`. Suffixes combine (`qwen4-max-search-thinking`) and can be followed by [`@project`](#per-request-projects). A `chat_type` in the body other than `t2t` beats the suffix, and so does a `reasoning_effort` in the body.

**Thinking modes.** Add `-thinking`, `-fast` or `-nothink` to a model id to pick Qwen's thinking mode:

| Model id | Qwen's mode | Thinking | Same as `reasoning_effort` |
|---|---|---|---|
| `qwen4-max-thinking` | "Thinking" | Forced on | `high` |
| `qwen4-max` | "Auto" | Qwen decides | `medium` (the default) |
| `qwen4-max-fast` | "Fast" | Off (on chat.qwen.ai) | `low` |
| `qwen4-max-nothink` | No mode set | Off | `none` |

<details>
<summary><b>Details:</b> thinking modes, and context windows</summary>

**Thinking modes.** `-thinking` forces thinking ("Thinking"), the default lets Qwen decide ("Auto"), `-fast` is Qwen's "Fast" mode, which on chat.qwen.ai turns thinking off, and `-nothink` turns thinking off with no mode set. In practice `-fast` and `-nothink` both give no thinking, and their requests are nearly the same: neither asks for a thinking summary, and `-fast` only adds the "Fast" mode and its fields. The suffixes combine with the others and with a project: `qwen4-max-fast@rt_sp`, `qwen4-max-search-nothink`. A `reasoning_effort` in the request body (`none`, `minimal`, `low`, `medium`, `high`) beats the suffix. `/v1/models` lists the `-fast` and `-nothink` variants next to `-thinking`, also with each `@project`. The dashboard's Requests tab and the `timing` log line show the mode each request sent. On the web route most of a thinking turn's wait is `waiting`: Qwen thinks silently before it sends a summary of its thinking. `-fast`, `-nothink` or the [Qwen Code route](#qwen-code-route) shorten it.

**Context window.** Each model card carries the model's context window from Qwen's live list under the names clients read: `context_length`, `context_window`, `max_context_length`, `max_input_tokens` and `top_provider.context_length`, plus `max_output_tokens` when known (`qwen4-max`: 1000000 and 131072). Models without a known window get 131072. `QWEN_PROXY_CONTEXT_LENGTH` overrides them, and `context_source` says where a number came from (`live`, `builtin`, `override`, `default`). Enma Studio fills in the context window when a model is added, so re-add or edit models you added before this version.

</details>

## Errors

Errors use the OpenAI shape:

```json
{"error": {"message": "...", "type": "server_error", "code": "captcha_required"}}
```

| Status | `code` | Cause |
|---|---|---|
| 400 | `invalid_request` | A malformed request: missing or wrong fields, `n` other than 1, an image that is a local path, a [file attachment](#file-attachments) that cannot be sent (too large, too many, a type Qwen does not take, or one a `code/` model cannot read) |
| 400 | `project_not_found` | The header or `model@project` names a project that does not exist and is not in `QWEN_PROJECTS_ALLOWED`, or `QWEN_PROJECT_ID` does not exist |
| 400 | `project_limit_reached` | The account is at its project limit, so the project cannot be created |
| 400 | `project_routing_disabled` | `model@project` without `QWEN_PROJECT_HEADER=1` |
| 400 | `project_error` | Any other unusable project, such as a bare `@` or a name over 150 characters |
| 401 | `invalid_api_key` | Qwen refused the login: log in again in Chrome, or get a new API key |
| 401 | `key_revoked` | Qwen revoked the API key's refresh token: copy a new key, or use the Chrome login |
| 403 | `forbidden_host` | The `Host` header is not allowed (see [Security](#security)) |
| 403 | `forbidden_origin` | A web page's `Origin` is not allowed |
| 403 | `reset_disabled` | `POST /v1/usage/reset` while `QWEN_PROXY_ALLOW_API_RESET` is off |
| 404 | `model_not_found` | The model is not available to this login (see [Troubleshooting](#troubleshooting)) |
| 404 | `not_found` | No such endpoint |
| 404 | `unknown_reset_card` | The account has no reset card with that id |
| 409 | `reset_conflict` | Qwen answered the reset with 409 (as chat.qwen.ai does, its message is passed on) |
| 415 | `unsupported_media_type` | The body is not declared `application/json` |
| 429 | `rate_limit_exceeded` | Qwen's rate limit, after up to 3 attempts 2 s apart |
| 429 | `quota_exhausted` | The account's chat limit is reached; `Retry-After` and the message say when it is back. Not retried, no backup model; another account may [take the turn](docs/ACCOUNTS.md#moving-at-a-limit). The error has `recovers_at`: when the limit is over (ISO time), null when Qwen did not say. In a stream that has begun, which has no `Retry-After`, too |
| 429 | `model_quota_exhausted` | One model's limit is reached; the body adds `model` and `recovers_at`, with `Retry-After` (at most 900). That model is not sent turns until then, but for one every 15 minutes. For automatic switching set `QWEN_PROXY_FALLBACK_MODELS` (e.g. `qwen3.8-max`): a backup model then takes the turn and you get its answer; this 429 comes only when no backup answered ([Model limits](#usage-and-limits)). Mid-stream it is the stream's error frame |
| 429 | `upload_quota_exhausted` | Qwen's daily file-upload limit is reached and the newest message holds a file that cannot go as text; the body adds `recovers_at` (approximate), with `Retry-After`. Not retried, no backup model ([Upload limit](#usage-and-limits)). Once a stream has begun it is the stream's error frame |
| 500 | `internal_error` | A bug in qwen-proxy; the server log has one line about it, with the traceback at debug level |
| 502 | `upstream_error` | Any other Qwen, browser or network failure |
| 503 | `captcha_required` | A captcha was not solved in time, or cannot be (headless or browser-less) |
| 503 | `qwen_blocked` | [Local web cooldown](#captchas); `Retry-After` and `error.scope`, `error.retry_after`, `error.retry_at` |
| 504 | `upstream_timeout` | Qwen or the browser went silent for too long; "Qwen stalled: ..." when a turn stalled twice ([When Qwen stalls](#when-qwen-stalls)) |
| 400-503 | `account_…`, `unknown_account`, `unknown_group`, `accounts_unreadable` | See [Several accounts: problems and fixes](docs/ACCOUNTS.md#problems-and-fixes) |

## Troubleshooting

Click a problem to see the fix.

<details>
<summary><b>No menu bar or notification area icon, or the app can't start or stop the server</b></summary>

- **No icon:** Check the menu bar on macOS or the hidden icons by the clock on Windows. With the app closed, run `qwen-proxy tray` in the original virtual environment to try it interactively in the foreground. If you moved or replaced the environment, [install the launcher again](#menu-bar-and-notification-area) from the new one.
- **Server already running:** The app can only stop or restart a server it started. Stop a separate `qwen-proxy` with `Ctrl+C` in its own terminal first, then choose **Start**.
- **The phone gets no page after a login of the computer:** Connect [WireGuard](#wireguard) on the computer. qwen-proxy runs already and answers there within a few seconds.
- **Startup failed (…):** The app names the error type. `~/.qwen-proxy/tray-error.log` keeps where the latest such failure happened, without the error text because it can contain credentials. Run `qwen-proxy serve` in a terminal for the full message.

</details>

<details>
<summary><b>404 <code>model_not_found</code> for <code>qwen4-max</code>, or <code>/v1/models</code> without it</b></summary>

The request ran as a guest: the browser is not logged in, or qwen-proxy is attached to another browser on port 9222. Run `qwen-proxy warmup`, log in to chat.qwen.ai in that window, or set an [API key](#api-keys). If some other browser already holds port 9222, close it first.

</details>

<details>
<summary><b>401 <code>invalid_api_key</code></b></summary>

The login expired. In Chrome mode, log in to chat.qwen.ai in the proxy's window again (`qwen-proxy warmup` opens it). With an API key, run the bookmarklet again and replace the key.

</details>

<details>
<summary><b>401 <code>key_revoked</code></b></summary>

Qwen revoked the refresh token of your API key, which happens when the browser session the key came from renews its login or logs out. `/v1/models` fails the same way instead of showing the built-in list. Copy a new key with the bookmarklet, or use the Chrome login (`QWEN_BROWSER=1`).

</details>

<details>
<summary><b>503 <code>captcha_required</code></b></summary>

Solve the captcha in the browser window, then retry. See [Captchas](#captchas).

</details>

<details>
<summary><b>Replies follow instructions you did not write</b></summary>

Your account's custom instructions (chat.qwen.ai personalization settings) apply to every chat, including qwen-proxy's. Turn them off there if they interfere. A project's instruction does the same inside that project.

</details>

<details>
<summary><b>403 <code>forbidden_host</code> or <code>forbidden_origin</code></b></summary>

The request came through a host name or a web page that is not allowed. See [Security](#security).

</details>

<details>
<summary><b>Garbled replies, tool calls that show up as text, or reasoning that repeats</b></summary>

Record what Qwen sent: set `QWEN_PROXY_DUMP_SSE` to a folder (`$env:QWEN_PROXY_DUMP_SSE = "dumps"`), restart qwen-proxy and reproduce the problem. Each reply is written raw to `sse-<time>-<id>.txt` in that folder, with authorization, cookie, token and JWT values redacted; still read a dump before you share it. Unset the variable afterwards, since dumps grow quickly.

</details>

<details>
<summary><b>Port already in use</b></summary>

Without a configured port, qwen-proxy moves on from 8090 by itself and prints the port it took. A port from `--port`, `QWEN_PORT` or the config file is used as given, so choose another one. `netstat -ano | findstr :8090` shows which process holds the port.

</details>

<details>
<summary><b>Old behaviour after upgrading</b></summary>

Another install may shadow the new one. Check `where.exe qwen-proxy` and `pip show qwen-proxy`, uninstall until none is left, and install again.

</details>

<details>
<summary><b>Known limitations</b></summary>

- `qwen4-max` occasionally ignores the tool instructions on the first try. qwen-proxy sends the turn again (see [Backup models and refusals](#backup-models-and-refusals)), but a retry can be refused too.
- Refusal detection holds back the first ~200 characters of a streamed answer, so text starts a little later.
- Re-sending a turn as an edit in the same chat is confirmed live: Qwen accepts the branch and the model switch. Whether the model then sees only the branch, and not the refused reply, could not be confirmed, because the test account's memory was on (see below).
- Use either a copied API key or the browser login for an account, not both: using an old key may sign the browser out (seen once; the cause is not proven).
- Captchas can appear on the first requests after a start. In the live tests two typically appeared and cleared by themselves during the first request; if one stays, solve it in the browser window (see [Captchas](#captchas)).
- `QWEN_PROXY_ALLOWED_HOSTS=*` turns off the DNS rebinding protection of the `Host` check. Name the hosts instead.
- A video takes about 3 minutes, and its credits are charged when the request is sent.
- Browser-less mode is only lightly tested, and API keys can be revoked early; see [Browser-less mode](#browser-less-mode).
- Qwen's thinking summaries can be in Chinese; the answer itself follows your prompt. The summaries are written by Qwen (the request asks for `thinking_format: "summary"`, the only format chat.qwen.ai's own page uses), and no request field sets their language. `QWEN_PROXY_REASONING=off` leaves them out.

</details>

<details>
<summary><b>Account memory and custom instructions</b></summary>

Qwen accounts have a Memory feature ("Reference saved memories" and "Reference chat history"), on by default. With it on, Qwen stores facts from one chat and brings them into others: in a live test it recalled code words and personal details from unrelated chats inside brand-new ones. For an agent that is leakage between conversations.

When the browser is logged in, qwen-proxy reads the account's settings at start and every hour (it never changes them). If memory is on, it logs one warning, and `/health` shows `account: {memory, custom_instruction, tools_on}`: the first two as `on`, `off` or `unknown` (`unknown` in browser-less mode, or when Qwen does not say), and `tools_on` as the names of the built-in tools that are on (`null` when unknown). See [Recommended Qwen account settings](#recommended-qwen-account-settings).

Turn memory off at chat.qwen.ai → Settings → Personalization → Memory, or keep the chats in a [Qwen project](#qwen-projects) (`QWEN_PROJECT`), whose memory stays inside the project. `custom_instruction` is `on` when the account's custom instructions apply to new chats; they then shape every reply, qwen-proxy's included (see "Replies follow instructions you did not write" above).

</details>

## Development

```powershell
git clone https://github.com/get2work/qwen-proxy.git
cd qwen-proxy
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev,mcp]"
python -m pytest -q
```

The tests need no network, Chrome or Qwen account. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) describes the modules, and [docs/SPEC.md](docs/SPEC.md) is the behaviour spec the implementation was built from.

## Credits

- [Qwen-Reverse](https://github.com/AnonymoDGH/Qwen-Reverse) by AnonymoDGH, a reverse-engineered async Python client for chat.qwen.ai that served as a reference.
- [gpt4free](https://github.com/xtekky/gpt4free) (MIT), whose reverse-engineering work was an early reference.
- [Enma Studio](https://enma.studio/), used to build and test it.
- The libraries it runs on: [aiohttp](https://github.com/aio-libs/aiohttp), [FastAPI](https://github.com/fastapi/fastapi), [Uvicorn](https://github.com/encode/uvicorn), [python-multipart](https://github.com/Kludex/python-multipart), [python-dotenv](https://github.com/theskumar/python-dotenv), [cryptography](https://github.com/pyca/cryptography) and the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

## License

MIT, Copyright (c) 2026 get2work. See [LICENSE](LICENSE). Built with [Enma Studio](https://enma.studio/).
