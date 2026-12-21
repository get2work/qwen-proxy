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
- Choose **Open Dashboard** from the menu to open the local web UI in your browser.
- **Closing the window only hides it.** Choose **Show Window** from the icon's menu to bring it back. **Quit** in the window or **Quit Qwen Proxy** in the menu exits the app and stops only the server it started.

**Already running in a terminal?** If the app detects that proxy on the configured port, it shows the local links but can't stop, restart or update it. Press `Ctrl+C` in the original terminal, wait for the app to show **Stopped**, then choose **Start**.

## Connections

While the proxy is running, you can **Copy** any URL in **Connections**. Only three links also have an **Open** button for your browser:

- **Dashboard** (`/ui`) and **Verification** (`/ui#verify`) appear only when the web UI is available.
- **Models** (`/v1/models`) opens the model list even with the web UI off.

The other URLs are copy-only. Use **API base** (`/v1`) as the base URL in your OpenAI client. **Chat** (`/v1/chat/completions`) is the full endpoint, not the base URL. **MCP** (`/mcp`) appears when the app detects the Streamable HTTP endpoint.

If the app started the proxy with a [WireGuard listener](../README.md#wireguard), switch between **Local** and **WireGuard** for the same Open and Copy options. Use local URLs on the computer running the proxy and WireGuard URLs only on trusted peers.

## Subsequent updates

1. Choose **Check for Updates** in the window or menu. Checking alone installs nothing. Background checks and the web dashboard can't start an installation.
2. If **Install Update…** is enabled in the window, finish any active requests first. Click it, review the commit and confirm with **Install Update**. The offer expires after five minutes; check again if needed.
3. Leave the app open. It stops its server, installs the exact commit you confirmed in the current virtual environment and verifies it. On success the app relaunches and starts the proxy, even if it was stopped before the update.

**If Install Update is unavailable:** Update checks must be enabled and point to the official `get2work/qwen-proxy` repository. Your installed revision must be behind `main`, with no local commits ahead of it. Only pip installs from the official Git URL in a writable, isolated virtual environment qualify. Local checkouts, editable installs and forks don't. Stop any external proxy before installing.

**Windows:** The in-app installer ignores your `PATH` and looks for Git at `%ProgramFiles%\Git\cmd\git.exe` first, then `%LOCALAPPDATA%\Programs\Git\cmd\git.exe`. If Git is installed elsewhere, you can still check for updates in the app, but you must install them manually.

**Manual upgrade:** In-app updates use `pip install --no-deps`, so they don't install or upgrade dependencies. If a new revision needs different dependencies or you can't install from the window, repeat the [steps above](#update-an-existing-installation-once) in the same virtual environment. That command installs the official Git version with its dependencies.

## Login and settings

**Launch at Login** in the menu is off by default. It applies to your account starting at your next login. Reinstalling the launcher keeps your choice.

The app reads your [saved settings](../README.md#configuration) (`~/.qwen-proxy/config.env` by default). Use `qwen-proxy config set KEY VALUE` and restart the server rather than relying on shell variables or one-off flags.

If the app starts before the WireGuard tunnel is ready at login, connect the tunnel and choose **Start**.
