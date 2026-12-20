# Qwen Proxy control window for macOS

Run the proxy without keeping Terminal open. If you're new to qwen-proxy, [sign in first](../README.md#first-run). On Windows, the [notification area app](../README.md#menu-bar-and-notification-area) can check for updates but can't install them.

## Update an existing installation once

1. Choose **Quit Qwen Proxy** in the menu bar if the app is running. Stop any proxy you started in Terminal with `Ctrl+C`.
2. In Terminal, activate the same virtual environment you used for qwen-proxy. Update the package and install the launcher:

   ```sh
   python -m pip install --force-reinstall "qwen-proxy[mcp,tray] @ git+https://github.com/get2work/qwen-proxy.git"
   qwen-proxy tray install
   ```

3. In Finder, open `~/Applications/Qwen Proxy.app`. The control window opens and the app starts the proxy. Keep the virtual environment in place: the launcher uses its Python.

## Use the window and menu bar

- Use **Start**, **Stop** or **Restart** in the window or menu bar. **Stop** leaves the app open. **Restart** reloads saved settings.
- Choose **Open Dashboard** from the menu to open the local web UI in your browser.
- **Closing the window doesn't quit the app or stop the proxy.** Click the menu bar icon and choose **Show Window** to bring it back. **Quit** in the window or **Quit Qwen Proxy** in the menu exits the app and stops only the server it started.

**Already running in Terminal?** If the app detects that proxy on the configured port, it shows the local links but can't stop, restart or update it. Press `Ctrl+C` in the original terminal, wait for the app to show **Stopped**, then choose **Start**.

## Connections

While the proxy is running, you can **Copy** any URL in **Connections**. Only three links also have an **Open** button for your browser:

- **Dashboard** (`/ui`) and **Verification** (`/ui#verify`) appear only when the web UI is available.
- **Models** (`/v1/models`) opens the model list even with the web UI off.

The other URLs are copy-only. Use **API base** (`/v1`) as the base URL in your OpenAI client. **Chat** (`/v1/chat/completions`) is the full endpoint, not the base URL. **MCP** (`/mcp`) appears when the app detects the Streamable HTTP endpoint.

If the app started the proxy with a [WireGuard listener](../README.md#wireguard), switch between **Local** and **WireGuard** for the same Open and Copy options. Use local URLs on your Mac and WireGuard URLs only on trusted peers.

## Subsequent updates

1. Choose **Check for Updates** in the window or menu bar. Checking alone installs nothing. Background checks and the web dashboard can't start an installation.
2. If **Install Update…** is enabled in the window, finish any active requests first. Click it, review the commit and confirm with **Install Update**. The offer expires after five minutes; check again if needed.
3. Leave the app open. It stops its server, installs the exact commit you confirmed and verifies it. On success the app relaunches and starts the proxy, even if it was stopped before the update.

**If Install Update is unavailable:** Update checks must be enabled and point to the official `get2work/qwen-proxy` repository. Your installed revision must be behind `main`, with no local commits ahead of it. Only pip installs from the official Git URL in a writable, isolated virtual environment qualify. Local checkouts, editable installs and forks don't. Stop any external proxy before installing.

**Manual upgrade:** In-app updates use `pip install --no-deps`, so they don't install or upgrade dependencies. If a new revision needs different dependencies or you can't install from the window, repeat the [steps above](#update-an-existing-installation-once) in the same virtual environment. That command installs the official Git version with its dependencies.

## Login and settings

**Launch at Login** in the menu bar is off by default. It applies to your account starting at your next login. Reinstalling the launcher keeps your choice.

The app reads your [saved settings](../README.md#configuration) (`~/.qwen-proxy/config.env` by default). Use `qwen-proxy config set KEY VALUE` and restart the server rather than relying on shell variables or one-off flags.

If the app starts before the WireGuard tunnel is ready at login, connect the tunnel and choose **Start**.
