# Qwen Proxy control window for macOS and Windows

Check server status, copy connection links and control the proxy without keeping a terminal open. If you're new to qwen-proxy, [sign in first](../README.md#first-run). If you already have the window, try [updating without a terminal](#subsequent-updates). On Windows, these controls require a version with **Show Window** in the notification area menu.

## Update an existing installation once

Use these steps for a tray-only version or a manual upgrade. On Windows, the launcher uses your virtual environment's `pythonw.exe`. For `tkinter`, select **Tcl/Tk and IDLE** when installing or modifying Python from Python.org.

1. Choose **Quit Qwen Proxy** from the icon's menu if the app is running. Stop any proxy you started in a terminal with `Ctrl+C`.
2. In Terminal or PowerShell, activate the same virtual environment you used for qwen-proxy. Update the package and install the per-user launcher:

   ```sh
   python -m pip install --force-reinstall "qwen-proxy[mcp,tray] @ git+https://github.com/get2work/qwen-proxy.git"
   qwen-proxy tray install
   ```

3. Open the launcher to start the proxy and show the control window. Keep the virtual environment in place: the launcher uses its Python.
   - **macOS:** Open `~/Applications/Qwen Proxy.app` in Finder. Click the menu bar icon for the menu.
   - **Windows:** Open **Qwen Proxy** from the Start menu. Right-click the notification area icon by the clock for the menu.

## Use the window and menu

- Use **Start**, **Stop** or **Restart** in the window or menu. **Stop** leaves the app open. **Restart** reloads saved settings.
- **Restart from the dashboard.** **Restart now** is in the bar above every tab while saved settings wait for a restart, and always on **Overview** beside **Health**. It asks the app for the same **Restart**, also from another device over WireGuard. Replies still running get 2 seconds, then they are cut off. A sign-in in progress ends, and every Chrome that qwen-proxy started closes; the dashboard asks first.
  - If the dashboard doesn't come back within two minutes, look at the app's icon: it says why, and **Start** tries again.
  - After an update installed from a terminal, quit the app and open it again once. Until then the dashboard can't restart the server.
- **WireGuard may be connected later.** If this computer doesn't have the saved [WireGuard address](../README.md#wireguard) yet, the server starts anyway, for this computer. It answers on the WireGuard address a few seconds after you connect the tunnel. The dashboard says that it is waiting.
- **If the server doesn't start with new settings,** the app puts back the ones that can be the cause and starts it again. The window or menu says so, and the dashboard lists what was put back and why. This applies to **Restart** and **Start**, from the app or the dashboard, and also to settings you edited in `config.env` yourself.
  - Only settings that differ from the last start that worked go back, and nothing you change while the app is trying. A busy port undoes only the port. After a failure that names no setting, the new ones that are only read at a start go back; a restart from the dashboard puts back everything that was waiting for it.
  - If the server doesn't start with the old settings either, they were not the cause. Then `config.env` holds your new ones again, and the app shows the error itself. Only a setting that is certainly wrong, such as a port that another program uses, stays put back.
  - A new WireGuard address that this computer doesn't have goes back too, but only while the one before still works, so your phone doesn't lose the dashboard.
  - The app remembers the last start that worked until you quit it. Nothing is put back at its first start, and that includes the one after an update.
- Choose **Open Dashboard** from the menu to open the local web UI in your browser.
- **Closing the window only hides it.** Open Qwen Proxy again from Finder or the Start menu, or choose **Show Window** from the icon's menu, to bring it back. Opening it again also restarts a server that failed, but not one you stopped. **Quit** in the window or **Quit Qwen Proxy** in the menu exits the app and stops only the server it started.

**If the server doesn't start,** the window shows the full reason under the status. The menu shows a shortened version. When the problem can clear by itself, such as a busy port, the status says **Retrying** and the app tries again about every 5 seconds for up to 2 minutes. Choose **Start** to try immediately or **Stop** to cancel.

**If the app itself can't start,** a dialog says what failed and what to do, such as the command that repairs a missing package. If you started it from a terminal, the reason appears there instead.

**If Qwen Proxy is not responding,** the app never closes the running copy for you:

- **Windows:** Open it again from the Start menu. After a few seconds, a message explains how to quit the running copy.
- **macOS:** The same message can appear, but macOS may pass the request to the running copy instead, and then nothing happens. If **Qwen Proxy** is listed under **Force Quit** in the Apple menu, quit it there. Menu bar apps may not be listed. Otherwise, run `pkill -f 'qwen_proxy\.tray'` in Terminal. Then open the app again.

**Already running in a terminal?** If the app detects that proxy on the configured port, it shows the local links but can't stop, restart or update it, and neither can the dashboard. Press `Ctrl+C` in the original terminal, wait for the app to show **Stopped**, then choose **Start**.

## Connections

While the proxy is running, you can **Copy** any URL in **Connections**. Only three links also have an **Open** button for your browser:

- **Dashboard** (`/ui`) and **Verification** (`/ui#verify`) appear only when the web UI is available.
- **Models** (`/v1/models`) opens the model list even with the web UI off.

The other URLs are copy-only. Use **API base** (`/v1`) as the base URL in your OpenAI client. **Chat** (`/v1/chat/completions`) is the full endpoint, not the base URL. **MCP** (`/mcp`) appears when the app detects the Streamable HTTP endpoint.

If the app started the proxy with a [WireGuard listener](../README.md#wireguard), switch between **Local** and **WireGuard** for the same Open and Copy options. Use local URLs on the computer running the proxy and WireGuard URLs only on trusted peers.

## Subsequent updates

1. On the **dashboard**, choose **Overview → Update → Check for updates**. Or choose **Check for Updates** in the window or menu. A check never installs anything. The dashboard's ordinary update report and background checks don't make an install offer.
2. If offered an update, finish active requests and sign-ins, check saved settings and review the exact commit before confirming installation. In the window use **Install Update…**. Offers expire after five minutes; checking again replaces the previous offer.
3. Leave the app open. It stops its server, installs the exact commit you confirmed in the current virtual environment and verifies it. On success the app relaunches and starts the proxy, even if it was stopped before the update.

An accepted update is not a successful installation. The dashboard may disconnect for several minutes or move to a new address. Open it again from the app and check the installed commit. On failure the app can restart the old version only if it can verify that installation and confirm it is safe to start. If the dashboard stays down, look at the app window before retrying. Never start another installer while the first may still be running.

**If Install Update is unavailable:** Update checks must be enabled and point to the official `get2work/qwen-proxy` repository. Your installed revision must be behind `main`, with no local commits ahead of it. Only pip installs from the official Git URL in a writable, isolated virtual environment qualify. Local checkouts, editable installs and forks don't. Stop any external proxy before installing.

**Windows:** The in-app installer ignores your `PATH` and looks for Git at `%ProgramFiles%\Git\cmd\git.exe` first, then `%LOCALAPPDATA%\Programs\Git\cmd\git.exe`. If Git is installed elsewhere, you can still check for updates in the app, but you must install them manually.

**Manual upgrade:** In-app updates use `pip install --no-deps`, so they don't install or upgrade dependencies. If a new revision needs different dependencies or you can't install from the window, repeat the [steps above](#update-an-existing-installation-once) in the same virtual environment. That command installs the official Git version with its dependencies.

## Login and settings

**Launch at Login** under **Overview → Qwen Proxy app** or in the menu is off by default. It applies to the app user's next login on the server computer, not the device viewing the page. It reports the app's own login item (macOS LaunchAgent or Windows Startup shortcut); system policy can still prevent launch. Reinstalling the launcher keeps your choice.

These dashboard controls work only for the app's own server, from the same computer or a trusted WireGuard peer. If the app is out of date, quit it and open it again. If it doesn't answer, close its menu, check the app and refresh the status before trying again.

**Last app error** on **Logs** is a time and a short description of the latest unexpected server error the app recorded, not a live health check. It can be old or missing. The dashboard doesn't show the private log, paths, traceback or exception text. When the server is down, check the app window for the current startup problem.

The app reads your [saved settings](../README.md#configuration) (`~/.qwen-proxy/config.env` by default). Change them on the dashboard's **Settings** tab, or with `qwen-proxy config set KEY VALUE` and a restart, rather than relying on shell variables or one-off flags.

The app can start before the WireGuard tunnel is ready at login: the server runs at once and uses the tunnel when it is up.
