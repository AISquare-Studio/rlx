"""The tray's macOS half (#34): rlx's glyph in the menu bar, an ``NSStatusItem`` and its menu.

Through pyobjc's AppKit, in the ``tray`` extra, as an accessory app: no Dock icon and no menu
of its own. A status item with a menu opens it on any click, and the menu bar has no
double-click, so *Open rlx* is the menu's first item (the ruling on #34, Q2). The menu is
rebuilt when it is about to open (``menuNeedsUpdate:``), from the service's status: nothing
polls while it is closed. *Quit rlx…* asks in an alert that names the agents it leaves, and
*Quit rlx and stop agents…* and *Restart agents…* (QR1) in one that counts the agents they stop.

The glyph is ``core.glyph``'s PNG at 18 pt, 1x and 2x, in ``[tray] colour``, and a template
when that is ``auto`` (macOS then paints it as its other menu bar icons, dark on a light bar
and light on a dark one).

App settings' change to ``[tray]`` redraws it in place, at once (#93): a thread waits on the
kernel's watch on ``config.toml`` (``services.tray_watch``) and hands the redraw to the main
thread (:func:`follow_config`), which reads ``[tray]`` again (``Tray.follow_config``). The
menu's opening and the parent check read it again too, should a watch be missing.

The service ends this process with ``SIGTERM``, whose default ends it at once; a check every
:data:`PARENT_SECONDS` ends it too if the service died without one. In the login session only:
a service started over SSH has no menu bar, and starts no tray (``service_tray.why_no_tray``).

Imported by ``services.tray.backend_for`` alone, in the tray's process. The suite imports it
where pyobjc is installed, to build its menu and image in memory and check its parent; no test
starts its status item or its event loop (``MacTray.run``).
"""

from __future__ import annotations

import logging
import os
import selectors
import threading
from collections.abc import Callable
from typing import Any

from AppKit import (
    NSAlert,
    NSAlertFirstButtonReturn,
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBitmapImageRep,
    NSControlStateValueOff,
    NSControlStateValueOn,
    NSImage,
    NSMenu,
    NSMenuItem,
    NSStatusBar,
    NSVariableStatusItemLength,
)
from Foundation import NSData, NSObject, NSTimer
from PyObjCTools import AppHelper

from aisquare.core import glyph
from aisquare.services import tray_watch
from aisquare.services.tray import ASKS, QUIT, Look, MenuItem, Tray

_log = logging.getLogger(__name__)

POINTS = 18
"""The glyph's height in the menu bar, in points: drawn at 1x and 2x."""
PARENT_SECONDS = 30.0


def menu_bar_image(look: Look) -> Any:
    """``look`` as an ``NSImage`` :data:`POINTS` points high, from ``core.glyph``'s PNGs: the
    whole mark as wide as it is drawn, the backslash square; a template when ``auto``."""
    small = glyph.icon(look.icon, POINTS, look.colour)
    image = NSImage.alloc().initWithSize_((small.width, small.height))
    for scale in (1, 2):
        drawn = glyph.icon(look.icon, POINTS * scale, look.colour)
        data = drawn.png()
        rep = NSBitmapImageRep.imageRepWithData_(NSData.dataWithBytes_length_(data, len(data)))
        rep.setSize_((small.width, small.height))
        image.addRepresentation_(rep)
    image.setTemplate_(look.colour == "auto")
    return image


def follow_config(tray: Tray, button: Any) -> bool:
    """``[tray]`` read again (``Tray.follow_config``), and ``button`` given the new image when
    the look changed; whether it did. On the main thread, as AppKit wants."""
    if not tray.follow_config():
        return False
    if button is not None:
        button.setImage_(menu_bar_image(tray.look))
    return True


def watching(watch: tray_watch.Watch, then: Callable[[], None]) -> None:
    """``then`` each time ``watch`` says the file changed, until the watch is closed: the
    thread beside the run loop, which waits on the kernel and never wakes for nothing. A
    selector a wait, as changes are rare: a closed watch then says so as it is registered."""
    while True:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(watch, selectors.EVENT_READ)
                selector.select()
            if watch.saw_a_change():
                then()
        except (OSError, ValueError):  # the watch closed, or its folder gone: menu and timer
            _log.info("the tray stopped watching the config", exc_info=True)
            return


def menu_item(row: MenuItem, target: Any) -> Any:
    """``row`` as an ``NSMenuItem`` whose click goes to ``target``'s ``clicked:``. A function,
    not a method of :class:`_Menu`: pyobjc takes each of an ``NSObject``'s methods for a
    selector, and one with an argument but no trailing ``_`` fails the class at import."""
    if row.separator:
        return NSMenuItem.separatorItem()
    selector = "clicked:" if row.action is not None else None
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(row.label, selector, "")
    item.setTarget_(target)
    item.setRepresentedObject_(row.action)
    item.setEnabled_(row.action is not None or bool(row.children))
    if row.checked is not None:  # a check item: power saver's (PS1)
        item.setState_(NSControlStateValueOn if row.checked else NSControlStateValueOff)
    if row.children:
        sub = NSMenu.new()
        sub.setAutoenablesItems_(False)
        for child in row.children:
            sub.addItem_(menu_item(child, target))
        item.setSubmenu_(sub)
    return item


def asked(tray: Tray, action: str = QUIT) -> bool:
    """The alert of a row that asks first (``tray.ASKS``: *Quit rlx…*, *Quit rlx and stop
    agents…*, *Restart agents…*): whether the person said yes."""
    question = tray.question_for(action)
    alert = NSAlert.new()
    alert.setMessageText_(question.title)
    alert.setInformativeText_(question.detail)
    alert.addButtonWithTitle_(question.button)
    alert.addButtonWithTitle_("Cancel")
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    return bool(alert.runModal() == NSAlertFirstButtonReturn)


class _Menu(NSObject):  # type: ignore[misc]
    """The menu's delegate and its rows' target; the status item's button, which it redraws."""

    def menuNeedsUpdate_(self, menu: Any) -> None:
        follow_config(self.tray, self.button)
        if self.button is not None:
            self.button.setToolTip_(self.tray.tooltip())
        menu.removeAllItems()
        for row in self.tray.items():
            menu.addItem_(menu_item(row, self))

    def clicked_(self, sender: Any) -> None:
        action = sender.representedObject()
        if action in ASKS:
            if asked(self.tray, str(action)):
                self.tray.act(ASKS[str(action)])
            return
        if action:
            self.tray.act(str(action))

    def check_(self, _timer: Any) -> None:
        if os.getppid() != self.parent:  # the service died without stopping this tray
            AppHelper.stopEventLoop()
            return
        # The tooltip says the last batch of agents killed from outside and brought back
        # (PK1), as the service's status has it: read with the parent's check, no timer more.
        if self.button is not None:
            self.button.setToolTip_(self.tray.tooltip())
        follow_config(self.tray, self.button)  # should the watch have missed it, or be gone


def delegate_for(tray: Tray, button: Any = None) -> Any:
    """A :class:`_Menu` for ``tray``, redrawing ``button``. ``new``, not ``alloc().init()``:
    the config-write guard reads calls by name (tests/test_config_writes_stay_in_the_cli.py),
    and a call named ``init`` would join every ``run`` to the CLI's ``init``, which writes the
    config."""
    delegate = _Menu.new()
    delegate.tray = tray
    delegate.button = button
    delegate.parent = tray.service_pid or os.getppid()
    return delegate


class MacTray:
    """The status item until the service ends this process."""

    def run(self, tray: Tray) -> int:
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        button = item.button()
        delegate = delegate_for(tray, button)
        watch = tray_watch.config_watch(tray.config) if tray.config is not None else None
        tray.follow_config()  # after the watch is set: a change since the service read it
        button.setImage_(menu_bar_image(tray.look))
        button.setToolTip_(tray.tooltip())
        menu = NSMenu.new()
        menu.setAutoenablesItems_(False)
        menu.setDelegate_(delegate)
        item.setMenu_(menu)
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            PARENT_SECONDS, delegate, "check:", None, True
        )
        if watch is not None:

            def redraw() -> None:  # the watch's thread: AppKit's redraw is the main thread's
                AppHelper.callAfter(follow_config, tray, button)

            watcher = threading.Thread(
                target=watching, args=(watch, redraw), name="rlx-tray-config", daemon=True
            )
            watcher.start()
        AppHelper.runEventLoop()
        return 0
