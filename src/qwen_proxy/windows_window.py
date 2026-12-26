"""Windows control window. The notification icon owns the message loop and worker."""

from __future__ import annotations

import sys
import threading

from .tray_icon import image

_WG = "WireGuard "
_BACKGROUND = "#f4f7f8"
_INK = "#16292f"
_MUTED = "#50646b"
_LINE = "#dce4e7"
_TEAL = "#006e79"
_ERROR = "#ad2831"
_BODY = ("Segoe UI", 10)
_HEADING = ("Segoe UI Semibold", 11)


def _main_thread():
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Run the control window on the main thread")


def _dpi_aware():
    if sys.platform == "win32":
        import ctypes

        # Before creating the first HWND, so Tk measures fonts in physical pixels.
        ctypes.windll.user32.SetProcessDPIAware()


class WindowsWindow:
    def __init__(self, controller):
        _main_thread()
        import tkinter as tk
        from tkinter import ttk

        _dpi_aware()
        self.tk, self.ttk = tk, ttk
        self.controller = controller
        self.buttons = {}
        self.link_buttons = {}
        self.links = None
        self.dialog = None
        self.confirming = None
        self.pumping = False
        self.destroyed = False
        self.root = tk.Tk()
        self.root.withdraw()
        try:
            self._build()
            self.refresh()
            # Leave space for the links that arrive after startup.
            width, height = self.root.minsize()
            height = max(height, self.px(430 if self.compact else 530))
            x = max(0, (self.root.winfo_screenwidth() - width) // 2)
            y = max(0, (self.root.winfo_screenheight() - height) // 2)
            self.root.geometry(f"+{x}+{y}")
        except Exception:
            self.destroy()
            raise

    def px(self, value):
        return round(value * self.scale)

    def _logo(self):
        from PIL import ImageTk

        return ImageTk.PhotoImage(image(size=self.px(36)), master=self.root)

    def _build(self):
        root, px = self.root, self.px
        self.scale = root.winfo_fpixels("1i") / 96
        root.title("Qwen Proxy")
        root.configure(background=_BACKGROUND, padx=px(16), pady=px(12))
        root.protocol("WM_DELETE_WINDOW", root.withdraw)
        root.bind("<Escape>", lambda _: root.withdraw())
        self.compact = root.winfo_screenheight() < px(700)
        root.resizable(True, False)
        root.columnconfigure(0, weight=1)
        style = self.ttk.Style(root)
        style.configure("Q.TButton", font=_BODY, padding=(px(7), px(1 if self.compact else 3)))
        style.configure("Q.TRadiobutton", font=_BODY, background="white")

        header = self.tk.Frame(root, bg=_BACKGROUND)
        header.grid(sticky="ew", pady=(0, px(12)))
        header.columnconfigure(1, weight=1)
        self.logo = self._logo()
        root.iconphoto(True, self.logo)
        self.tk.Label(header, image=self.logo, bg=_BACKGROUND, bd=0).grid(row=0, column=0)
        self._text(header, "Qwen Proxy", font=("Segoe UI Semibold", 16)).grid(
            row=0, column=1, sticky="w", padx=px(10))
        self.version = self._text(header, color=_MUTED)
        self.version.grid(row=0, column=2)

        server = self._panel()
        server.columnconfigure(1, weight=1)
        self.dot = self._text(server, "●", font=("Segoe UI", 12))
        self.dot.grid(row=0, column=0, padx=(0, px(7)))
        self.state = self._text(server, font=_HEADING)
        self.state.grid(row=0, column=1, sticky="w")
        for i, (action, title) in enumerate((("start", "Start"), ("stop", "Stop"), ("restart", "Restart"))):
            self.buttons[action] = self._button(server, title, lambda key=action: self.controller.submit(key))
            self.buttons[action].grid(row=0, column=i + 2, padx=(px(6), 0))
        self.message = self._text(server, color=_MUTED)
        self.message.grid(row=1, column=1, columnspan=4, sticky="w", pady=(px(4), 0))
        self.crash = self._text(server, color=_MUTED)
        self.crash.grid(row=2, column=1, columnspan=4, sticky="w", pady=(px(4), 0))

        connections = self._panel()
        connections.columnconfigure(1, weight=1)
        self._text(connections, "Connections", font=_HEADING).grid(row=0, column=0, sticky="w")
        self.feedback = self._text(connections, color=_TEAL)
        self.feedback.grid(row=0, column=1, padx=px(8))
        self.network = self.tk.Frame(connections, bg="white")
        self.network.grid(row=0, column=2)
        self.remote = self.tk.BooleanVar(root, False)
        for value, title in ((False, "Local"), (True, "WireGuard")):
            radio = self.ttk.Radiobutton(self.network, text=title, style="Q.TRadiobutton",
                                         variable=self.remote, value=value, command=self.refresh)
            radio.pack(side="left", padx=(px(12), 0))
        self.addresses = self.tk.Frame(connections, bg="white")
        self.addresses.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(8), 0))
        self.addresses.columnconfigure(1, weight=1)

        updates = self._panel()
        updates.columnconfigure(0, weight=1)
        self._text(updates, "Updates", font=_HEADING).grid(row=0, column=0, sticky="w")
        self.buttons["check"] = self._button(updates, "Check for Updates", lambda: self.controller.submit("check"))
        self.buttons["install"] = self._button(updates, "Install Update…", self._confirm)
        self.buttons["check"].grid(row=0, column=1)
        self.buttons["install"].grid(row=0, column=2, padx=(px(6), 0))
        self.notice = self._text(updates, color=_MUTED)
        self.notice.grid(row=1, column=0, columnspan=3, sticky="w", pady=(px(4), 0))

        footer = self.tk.Frame(root, bg=_BACKGROUND)
        footer.grid(sticky="ew")
        self._text(footer, "Close to keep Qwen Proxy in the notification area.", color=_MUTED).pack(side="left")
        self.buttons["quit"] = self._button(footer, "Quit", lambda: self.controller.submit("quit"))
        self.buttons["quit"].pack(side="right")

    def _panel(self):
        px = self.px
        gap = px(5 if self.compact else 10)
        frame = self.tk.Frame(self.root, background="white", highlightbackground=_LINE,
                              highlightthickness=1, padx=px(12), pady=gap)
        frame.grid(sticky="ew", pady=(0, gap))
        return frame

    def _text(self, parent, text="", *, font=_BODY, color=_INK):
        return self.tk.Label(parent, text=text, font=font, fg=color, bg=parent["background"],
                             justify="left", wraplength=self.px(530), padx=0, pady=0, bd=0)

    def _button(self, parent, title, command, width=7):
        button = self.ttk.Button(parent, text=title, command=command, style="Q.TButton", width=-width)

        def enter(_):
            button.invoke()
            return "break"

        button.bind("<Return>", enter)
        return button

    def _connections(self, links):
        table, px = self.addresses, self.px
        for child in table.winfo_children():
            child.destroy()
        self.link_buttons.clear()
        self.links = links
        if not links:
            self.empty = self._text(table, color=_MUTED)
            self.empty.grid(row=0, column=0, sticky="w")
            return
        for row, (key, url) in enumerate(links):
            self._text(table, key.removeprefix(_WG)).grid(row=row, column=0, sticky="w", padx=(0, px(12)))
            address = self.tk.Entry(table, font=("Consolas", 10), fg=_MUTED, readonlybackground="white",
                                    width=1, bd=0, highlightthickness=1, highlightbackground="white",
                                    highlightcolor=_TEAL, exportselection=False)
            address.insert(0, url)
            address.configure(state="readonly")
            address.grid(row=row, column=1, sticky="ew")
            for column, verb in ((2, "open"), (3, "copy")):
                action = f"{verb}:{key}"
                if verb == "open" and not self.controller.view.browser_url(action):
                    continue
                button = self._button(table, verb.capitalize(), lambda name=action: self._link(name), width=5)
                button.grid(row=row, column=column, padx=(px(6), 0), pady=px(0 if self.compact else 2))
                self.link_buttons[action] = button

    def _link(self, action):
        app = self.controller
        if app.busy or action not in self.link_buttons:
            return
        key = action[5:]
        url = dict(self.links).get(key)
        if not url or dict(app.view.links).get(key) != url:
            return
        if action.startswith("open:"):
            if app.view.browser_url(action) == url and app.enabled(action):
                app.submit(action)
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
        except self.tk.TclError:
            self.feedback.configure(text="Copy failed", fg=_ERROR)
        else:
            self.feedback.configure(text="Copied " + key, fg=_TEAL)

    def refresh(self):
        _main_thread()
        if self.destroyed:
            return
        app = self.controller
        view = app.view
        if self.dialog and (self.confirming is not view or not app.enabled("install")):
            self.dialog.destroy()
            self.dialog = self.confirming = None
        color = {"running": "#087845", "external": "#195da9", "error": _ERROR, "stop_failed": _ERROR}
        self.dot.configure(fg="#a65b00" if app.busy else color.get(view.state, _MUTED))
        self.state.configure(text=view.description(app.busy))
        self.version.configure(text="Version " + view.version)
        message = app.message()
        if message:
            self.message.configure(text=message, fg=_ERROR if view.state in ("error", "stop_failed") else _MUTED)
            self.message.grid()
        else:
            self.message.configure(text="")
            self.message.grid_remove()
        crash = getattr(view, "crash", "")
        if crash:
            self.crash.configure(text="Last app error: " + crash)
            self.crash.grid()
        else:
            self.crash.grid_remove()
        self.feedback.configure(text="")
        if any(key.startswith(_WG) for key, _ in view.links):
            self.network.grid()
            for radio in self.network.winfo_children():
                radio.state(["disabled" if app.busy else "!disabled"])
        else:
            self.network.grid_remove()
            self.remote.set(False)
        remote = self.remote.get()
        links = tuple(pair for pair in view.links if pair[0].startswith(_WG) == remote)
        if links != self.links:
            self._connections(links)
        if not links:
            self.empty.configure(text="Looking up links…" if app.busy else "No connections available.")
        for key, button in self.buttons.items():
            button.state(["!disabled" if app.enabled(key) else "disabled"])
        for key, button in self.link_buttons.items():
            enabled = not app.busy if key.startswith("copy:") else app.enabled(key)
            button.state(["!disabled" if enabled else "disabled"])
        notice = app.notice() if app.busy else view.notice
        if not notice and view.target and not app.busy:
            notice = f"Update available: {view.target[:7]}"
        if view.state == "external":
            notice = (notice + "\n" if notice else "") + "Stop the external proxy before installing updates."
        self.notice.configure(text=notice or "Check for updates to see if a newer version is available.")
        # A manual width change can also pin the old height when the links come back.
        self.root.update_idletasks()
        self.root.minsize(self.px(620), self.root.winfo_reqheight())

    def _confirm(self):
        app = self.controller
        if self.dialog or not app.enabled("install"):
            return
        view = self.confirming = app.view
        px = self.px
        dialog = self.dialog = self.tk.Toplevel(self.root, bg="white", padx=px(20), pady=px(18))
        dialog.withdraw()
        dialog.title("Qwen Proxy")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        self._text(dialog, "Install this update?", font=("Segoe UI Semibold", 14)).pack(anchor="w")
        self._text(dialog, f"Revision: {view.target}", font=("Consolas", 10), color=_TEAL).pack(
            anchor="w", pady=px(10))
        details = self._text(dialog, "Installing stops the proxy and interrupts active requests. "
                             "Qwen Proxy will relaunch and start the proxy, even if it is stopped now.")
        details.configure(wraplength=px(410))
        details.pack(anchor="w")

        def finish(install=False):
            if dialog is not self.dialog:
                return
            self.dialog = self.confirming = None
            dialog.destroy()
            if install and view is app.view and app.enabled("install"):
                app.submit("install", confirmed=view)

        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", lambda _: finish())
        cancel = self._button(dialog, "Cancel", finish)
        cancel.configure(default="active")
        cancel.pack(side="right", pady=(px(18), 0))
        self._button(dialog, "Install Update", lambda: finish(True)).pack(
            side="right", padx=px(8), pady=(px(18), 0))
        dialog.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f"+{x}+{y}")
        dialog.deiconify()
        # No wait_window: the tray must still drain changes that invalidate this offer.
        dialog.grab_set()
        cancel.focus_set()

    def show(self):
        _main_thread()
        if not self.destroyed:
            self.root.deiconify()
            # Windows can deny focus to a background process, but not a change of z-order.
            self.root.attributes("-topmost", True)
            self.root.attributes("-topmost", False)
            window = self.dialog or self.root
            window.lift()
            window.focus_force()

    def pump(self):
        _main_thread()
        if self.pumping or self.destroyed:
            return
        self.pumping = True
        try:
            self.root.update()
        finally:
            self.pumping = False

    def destroy(self):
        _main_thread()
        if not self.destroyed:
            self.destroyed = True
            self.root.destroy()

    def relaunch_failed(self):
        import ctypes

        _main_thread()
        # The Tk root and the notification icon may both be gone by now.
        ctypes.windll.user32.MessageBoxW(None, "Update installed, but Qwen Proxy could not relaunch.\n\n"
                                        "Open Qwen Proxy again to start the server.", "Qwen Proxy", 0x10 | 0x10000)
