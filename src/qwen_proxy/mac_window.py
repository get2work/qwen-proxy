"""The macOS control window shares the menu's main thread, worker and snapshots."""

from __future__ import annotations

from functools import lru_cache

_WIDTH = 520
_INSET = 20
_WG = "WireGuard "


@lru_cache(maxsize=1)
def _target_class():
    import objc
    from Foundation import NSObject

    class QwenProxyWindowTarget(NSObject):
        @objc.IBAction
        def pressed_(self, sender):
            self.callback(str(sender.identifier()))

        # Finder can reopen the running app instead of launching a second process.
        @objc.namedSelector(b"applicationShouldHandleReopen:hasVisibleWindows:", b"Z@:@Z")
        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
            self.reopen()
            return False

    return QwenProxyWindowTarget


class MacWindow:
    def __init__(self, controller):
        import AppKit as kit

        self.kit = kit
        self.controller = controller
        self.target = _target_class().alloc().init()
        self.target.callback = self._pressed
        self.target.reopen = controller.reopen
        kit.NSApplication.sharedApplication().setDelegate_(self.target)  # not retained; pystray sets none
        self.buttons = {}
        self.rows = []
        self.links = None
        self.sheet = None
        style = kit.NSWindowStyleMaskTitled | kit.NSWindowStyleMaskClosable | kit.NSWindowStyleMaskMiniaturizable
        self.window = kit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (_WIDTH + 2 * _INSET, 1)), style, kit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setTitle_("Qwen Proxy")

        self.dot = self._text("●")
        self.state = self._text("")
        self.state.setFont_(kit.NSFont.boldSystemFontOfSize_(17))
        self.version = self._text("", secondary=True)
        self.message = self._wrapping_label(6)
        self.crash = self._wrapping_label()
        self.crash.setTextColor_(kit.NSColor.secondaryLabelColor())
        self.network = kit.NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            ["Local", "WireGuard"], kit.NSSegmentSwitchTrackingSelectOne, self.target, b"pressed:")
        self.network.setIdentifier_("network")
        self.network.setSelectedSegment_(0)
        self.network.setControlSize_(kit.NSControlSizeSmall)
        self.addresses = self._column([], 6)
        self.feedback = self._text("", secondary=True)
        self.notice = self._wrapping_label()

        for key, title in (("start", "Start"), ("stop", "Stop"), ("restart", "Restart"),
                           ("check", "Check for Updates"), ("install", "Install Update…"), ("quit", "Quit")):
            self.buttons[key] = self._button(title, key)
        buttons = self.buttons
        self.content = self._column([
            self._row(self.dot, self.state, self._space(), self.version),
            self.message,
            self.crash,
            self._row(buttons["start"], buttons["stop"], buttons["restart"], self._space()),
            self._rule(),
            self._row(self._text("Connections", bold=True), self.network, self._space(), self.feedback),
            self.addresses,
            self._rule(),
            self.notice,
            self._row(buttons["check"], buttons["install"], self._space(), buttons["quit"]),
        ], 12)
        self.content.setTranslatesAutoresizingMaskIntoConstraints_(False)
        parent = self.window.contentView()
        parent.addSubview_(self.content)
        self.content.leadingAnchor().constraintEqualToAnchor_constant_(parent.leadingAnchor(), _INSET).setActive_(True)
        self.content.topAnchor().constraintEqualToAnchor_constant_(parent.topAnchor(), _INSET).setActive_(True)
        self.refresh()
        self.window.center()

    def _text(self, text, *, bold=False, secondary=False):
        kit = self.kit
        field = kit.NSTextField.labelWithString_(text)
        if bold:
            field.setFont_(kit.NSFont.boldSystemFontOfSize_(kit.NSFont.systemFontSize()))
        if secondary:
            field.setTextColor_(kit.NSColor.secondaryLabelColor())
        return field

    def _wrapping_label(self, lines=4):
        field = self.kit.NSTextField.wrappingLabelWithString_("")
        field.setPreferredMaxLayoutWidth_(_WIDTH)
        field.setMaximumNumberOfLines_(lines)
        field.widthAnchor().constraintEqualToConstant_(_WIDTH).setActive_(True)
        return field

    def _button(self, title, action):
        button = self.kit.NSButton.buttonWithTitle_target_action_(title, self.target, b"pressed:")
        button.setIdentifier_(action)
        return button

    def _rule(self):
        rule = self.kit.NSBox.alloc().init()
        rule.setBoxType_(self.kit.NSBoxSeparator)
        rule.widthAnchor().constraintEqualToConstant_(_WIDTH).setActive_(True)
        rule.heightAnchor().constraintEqualToConstant_(1).setActive_(True)
        return rule

    def _column(self, views, spacing):
        stack = self.kit.NSStackView.stackViewWithViews_(views)
        stack.setOrientation_(self.kit.NSUserInterfaceLayoutOrientationVertical)
        stack.setAlignment_(self.kit.NSLayoutAttributeLeading)
        stack.setSpacing_(spacing)
        return stack

    def _row(self, *views):
        row = self.kit.NSStackView.stackViewWithViews_(views)
        row.setDistribution_(self.kit.NSStackViewDistributionFill)
        row.setAlignment_(self.kit.NSLayoutAttributeCenterY)
        row.setSpacing_(8)
        row.widthAnchor().constraintEqualToConstant_(_WIDTH).setActive_(True)
        return row

    def _space(self):
        space = self.kit.NSView.alloc().init()
        space.heightAnchor().constraintEqualToConstant_(0).setActive_(True)
        return space

    def _connections(self, links):
        kit = self.kit
        for row in self.rows:
            row.removeFromSuperview()
        self.rows.clear()
        self.link_buttons = {}
        self.links = links
        if links:
            labels = [self._text(key.removeprefix(_WG)) for key, _ in links]
            width = max(label.intrinsicContentSize().width for label in labels)
            for label, (key, url) in zip(labels, links):
                label.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
                address = self._text(url, secondary=True)
                address.setSelectable_(True)
                address.setToolTip_(url)
                address.setLineBreakMode_(kit.NSLineBreakByTruncatingMiddle)
                horizontal = kit.NSLayoutConstraintOrientationHorizontal
                address.setContentHuggingPriority_forOrientation_(200, horizontal)
                address.setContentCompressionResistancePriority_forOrientation_(500, horizontal)
                views = [label, address]
                for action in ("open", "copy"):
                    name = f"{action}:{key}"
                    if action == "open" and not self.controller.view.browser_url(name):
                        continue
                    button = self._button(action.capitalize(), name)
                    button.setControlSize_(kit.NSControlSizeSmall)
                    button.setToolTip_(f"{action.capitalize()} {key}: {url}")
                    self.link_buttons[name] = button
                    views.append(button)
                self.rows.append(self._row(*views))
        else:
            self.empty = self._text("", secondary=True)
            self.rows.append(self.empty)
        for row in self.rows:
            self.addresses.addArrangedSubview_(row)

    def refresh(self):
        app = self.controller
        view = app.view
        colors = self.kit.NSColor
        color = {"running": colors.systemGreenColor, "external": colors.systemBlueColor,
                 "error": colors.systemRedColor, "stop_failed": colors.systemRedColor}.get(view.state)
        self.dot.setTextColor_(colors.systemOrangeColor() if app.busy else (color or colors.secondaryLabelColor)())
        self.state.setStringValue_(view.description(app.busy))
        self.version.setStringValue_("Version " + view.version)
        message = app.message()
        self.message.setStringValue_(message)
        self.message.setToolTip_(message)
        self.message.setHidden_(not message)
        crash = getattr(view, "crash", "")
        self.crash.setStringValue_("Last app error: " + crash if crash else "")
        self.crash.setToolTip_(crash)
        self.crash.setHidden_(not crash)
        self.feedback.setStringValue_("")
        remote = any(key.startswith(_WG) for key, _ in view.links)
        self.network.setHidden_(not remote)
        self.network.setEnabled_(not app.busy)
        if not remote:
            self.network.setSelectedSegment_(0)
        wireguard = self.network.selectedSegment() == 1
        links = tuple(pair for pair in view.links if pair[0].startswith(_WG) == wireguard)
        if links != self.links:
            self._connections(links)
        if not links:
            self.empty.setStringValue_("Looking up links…" if app.busy else "No connections available.")
        for key, button in self.buttons.items():
            button.setEnabled_(app.enabled(key))
        for key, button in self.link_buttons.items():
            button.setEnabled_(not app.busy if key.startswith("copy:") else app.enabled(key))
        notice = app.notice() if app.busy else view.notice
        if not notice and view.target and not app.busy:
            notice = f"Update available: {view.target[:7]}"
        if view.state == "external":
            notice = (notice + "\n" if notice else "") + "Stop the external proxy before installing updates."
        notice = notice or "Check for updates to see if a newer version is available."
        self.notice.setStringValue_(notice)
        self.notice.setToolTip_(notice)
        size = self.content.fittingSize()
        frame = self.window.frame()
        self.window.setContentSize_((_WIDTH + 2 * _INSET, size.height + 2 * _INSET))
        self.window.setFrameTopLeftPoint_((frame.origin.x, frame.origin.y + frame.size.height))

    def show(self):
        self.kit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if self.window.isMiniaturized():
            self.window.deminiaturize_(None)
        self.window.makeKeyAndOrderFront_(None)

    def relaunch_failed(self):
        # The menu loop is gone. Finder launches have no visible stderr.
        alert = self.kit.NSAlert.alloc().init()
        alert.setMessageText_("Update installed, but Qwen Proxy could not relaunch.")
        alert.setInformativeText_("Open Qwen Proxy again to start the server.")
        alert.runModal()

    def _pressed(self, action):
        if action == "network":
            self.refresh()
        elif action.startswith("copy:"):
            key = action[5:]
            url = dict(self.links).get(key)
            if url and not self.controller.busy:
                board = self.kit.NSPasteboard.generalPasteboard()
                board.clearContents()
                ok = board.setString_forType_(url, self.kit.NSPasteboardTypeString)
                self.feedback.setStringValue_("Copied " + key if ok else "Copy failed")
        elif action == "install":
            if not self.sheet and self.controller.enabled("install"):
                self._confirm()
        else:
            self.controller.submit(action)

    def _confirm(self):
        view = self.controller.view
        alert = self.sheet = self.kit.NSAlert.alloc().init()
        alert.setMessageText_(f"Install Qwen Proxy {view.target[:7]}?")
        alert.setInformativeText_(
            f"Revision: {view.target}\n\nInstalling stops the proxy and interrupts active requests. "
            "The app will relaunch and start the proxy, even if it is stopped now.")
        alert.addButtonWithTitle_("Cancel")
        alert.addButtonWithTitle_("Install Update")

        def completed(response):
            self.sheet = None
            if response == self.kit.NSAlertSecondButtonReturn:
                self.controller.submit("install", confirmed=view)

        alert.beginSheetModalForWindow_completionHandler_(self.window, completed)
