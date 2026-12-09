"""The tray's Linux half (#34): a StatusNotifierItem and its dbusmenu on the session bus.

Through jeepney, pure Python, in the ``tray`` extra: no PyGObject and no system library, which
a uv tool venv could not see. KDE shows the item itself; GNOME shows it with the AppIndicator
extension, and without it there is no ``org.kde.StatusNotifierWatcher`` on the bus. A watcher
not there as the tray starts is waited for (``service_tray.HOST_WAIT_SECONDS``): at a login the
panel may come up after the tray (SV3). None by then, the tray exits with ``EXIT_NO_HOST``, and
the service tries again later (``service_tray.NO_HOST_WAITS``). While the watcher has the item,
the tray says so in the service's folder (``service_tray.SHOWN_FILE``): the service, and the
Doctor, say the icon shows by it.

:class:`Item` answers the host's calls, one message in and the messages out, and touches no
bus, so the suite drives it with jeepney's own messages (``tests/test_tray.py``). The host's
activation (a click, or a double-click, as the desktop has it) opens rlx; the context menu is
the dbusmenu, rebuilt from the service's status when the host says it is about to show it.

The icon is square at every size a host may take (a tray's slots are), the whole mark
letterboxed in it, never squashed (#93). ``[tray] colour``'s ``auto`` is macOS's template: a
StatusNotifierItem has none, so here it is the default's blue, which a light or a dark panel
shows. App settings' change to ``[tray]`` redraws it at once (#93): the bus loop waits on the
kernel's watch on ``config.toml`` too (``services.tray_watch``), reads ``[tray]`` again
(``Tray.follow_config``) and says ``NewIcon``, and the host fetches the new pixmaps.

The loop is :meth:`LinuxTray.run`'s own, on its locals: the config-write and remote guards build
their call graphs by bare name, and a ``send`` or a ``handle`` called on a parameter would join
every function so named to every caller of a ``run``.

Imported by ``services.tray.backend_for`` alone, in ``rlx service tray``.
"""

from __future__ import annotations

import ctypes
import logging
import os
import selectors
import signal
import time
from collections.abc import Callable, Sequence
from typing import Any

from jeepney import (
    DBusAddress,
    HeaderFields,
    Message,
    MessageType,
    new_error,
    new_method_call,
    new_method_return,
    new_signal,
)
from jeepney.bus_messages import MatchRule, message_bus
from jeepney.io.blocking import DBusConnection, open_dbus_connection

from aisquare.core import glyph
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import tray_watch
from aisquare.services.service_tray import EXIT_NO_HOST, HOST_WAIT_SECONDS
from aisquare.services.tray import OPEN, Look, MenuItem, Tray

_log = logging.getLogger(__name__)

ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
ITEM_INTERFACE = "org.kde.StatusNotifierItem"
MENU_INTERFACE = "com.canonical.dbusmenu"
PROPERTIES = "org.freedesktop.DBus.Properties"
INTROSPECTABLE = "org.freedesktop.DBus.Introspectable"
WATCHER = DBusAddress(
    "/StatusNotifierWatcher", "org.kde.StatusNotifierWatcher", "org.kde.StatusNotifierWatcher"
)
UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
ICON_SIZES = (16, 22, 24, 32, 48)
"""The pixmaps the item offers, each square: the host takes the one nearest its panel's size."""
PR_SET_PDEATHSIG = 1
WAIT_SECONDS = 60.0
"""The bus loop's longest wait: it checks its parent, and reads ``[tray]`` again, this often."""

Variant = tuple[str, Any]
Layout = tuple[int, dict[str, Variant], list[Variant]]


def pixmaps(look: Look) -> list[tuple[int, int, bytes]]:
    """``IconPixmap``: ``look`` square at each of :data:`ICON_SIZES`, ARGB32; ``auto`` (a
    template, which no host here paints) in the default's blue."""
    colour: glyph.Colour = "default" if look.colour == "auto" else look.colour
    images = [glyph.icon(look.icon, size, colour, square=True) for size in ICON_SIZES]
    return [(image.width, image.height, image.argb()) for image in images]


class Item:
    """The StatusNotifierItem at :data:`ITEM_PATH` and its menu at :data:`MENU_PATH`."""

    def __init__(self, tray: Tray) -> None:
        self.tray = tray
        self.revision = 1
        self._icons = pixmaps(tray.look)
        self._actions: dict[int, str] = {}
        self._layout: Layout = (0, {}, [])
        self._rows: list[MenuItem] = []
        self.rebuild()

    # --- the menu --------------------------------------------------------------------------

    def rebuild(self) -> bool:
        """The menu from the service's status as it is now; whether it changed."""
        rows = self.tray.items()
        if rows == self._rows:
            return False
        self._rows = rows
        self._actions = {}
        counter = iter(range(1, 10_000))
        children = [self._entry(row, counter) for row in rows]
        self._layout = (0, {"children-display": ("s", "submenu")}, children)
        self.revision += 1
        return True

    def follow_config(self) -> list[Message]:
        """``[tray]`` read again (``Tray.follow_config``): ``NewIcon`` when the look changed,
        for the host to fetch the new ``IconPixmap``; nothing when it did not."""
        if not self.tray.follow_config():
            return []
        self._icons = pixmaps(self.tray.look)
        return [new_signal(DBusAddress(ITEM_PATH, interface=ITEM_INTERFACE), "NewIcon")]

    def _entry(self, row: MenuItem, counter: Any) -> Variant:
        number = next(counter)
        props: dict[str, Variant] = {}
        if row.separator:
            props["type"] = ("s", "separator")
        else:
            props["label"] = ("s", row.label.replace("_", "__"))  # "_" marks an access key
            props["enabled"] = ("b", row.action is not None or bool(row.children))
        if row.checked is not None:  # a check item: power saver's (PS1)
            props["toggle-type"] = ("s", "checkmark")
            props["toggle-state"] = ("i", 1 if row.checked else 0)
        if row.action is not None:
            self._actions[number] = row.action
        children = [self._entry(child, counter) for child in row.children]
        if children:
            props["children-display"] = ("s", "submenu")
        return ("(ia{sv}av)", (number, props, children))

    def _find(self, number: int, layout: Layout | None = None) -> Layout | None:
        layout = self._layout if layout is None else layout
        if layout[0] == number:
            return layout
        for _, child in layout[2]:
            found = self._find(number, child)
            if found is not None:
                return found
        return None

    # --- the properties --------------------------------------------------------------------

    def item_properties(self) -> dict[str, Variant]:
        lines = [row.label for row in self._rows if row.action is None and not row.separator]
        return {
            "Category": ("s", "ApplicationStatus"),
            "Id": ("s", PRODUCT_NAME),
            "Title": ("s", PRODUCT_NAME),
            "Status": ("s", "Active"),
            "WindowId": ("i", 0),
            "IconName": ("s", ""),
            "IconPixmap": ("a(iiay)", self._icons),
            "OverlayIconName": ("s", ""),
            "AttentionIconName": ("s", ""),
            "ToolTip": ("(sa(iiay)ss)", ("", [], PRODUCT_NAME, " · ".join(lines))),
            "ItemIsMenu": ("b", False),
            "Menu": ("o", MENU_PATH),
        }

    @staticmethod
    def menu_properties() -> dict[str, Variant]:
        return {
            "Version": ("u", 3),
            "TextDirection": ("s", "ltr"),
            "Status": ("s", "normal"),
            "IconThemePath": ("as", []),
        }

    # --- the calls -------------------------------------------------------------------------

    def handle(self, msg: Message) -> list[Message]:
        """The replies (and signals) for one message from the bus: none for anything that is
        not a method call to one of ours."""
        if msg.header.message_type is not MessageType.method_call:
            return []
        fields = msg.header.fields
        path = fields.get(HeaderFields.path)
        interface = fields.get(HeaderFields.interface)
        member = fields.get(HeaderFields.member)
        if path not in (ITEM_PATH, MENU_PATH):
            return [new_error(msg, UNKNOWN_METHOD, "s", (f"no object at {path}",))]
        try:
            return self._call(msg, path, interface, member)
        except Exception as exc:  # one bad call is an error back, never the end of the tray
            _log.warning("the tray could not answer %s.%s", interface, member, exc_info=True)
            return [new_error(msg, "org.freedesktop.DBus.Error.Failed", "s", (str(exc),))]

    def _call(
        self, msg: Message, path: str, interface: str | None, member: str | None
    ) -> list[Message]:
        if interface == INTROSPECTABLE and member == "Introspect":
            return [new_method_return(msg, "s", (_introspection(path),))]
        if interface == PROPERTIES:
            props = self.item_properties() if path == ITEM_PATH else self.menu_properties()
            if member == "GetAll":
                return [new_method_return(msg, "a{sv}", (props,))]
            if member == "Get":
                _, name = msg.body
                if name in props:
                    return [new_method_return(msg, "v", (props[name],))]
                return [new_error(msg, "org.freedesktop.DBus.Error.UnknownProperty", "s", (name,))]
        if path == ITEM_PATH and interface in (ITEM_INTERFACE, None):
            if member in ("Activate", "SecondaryActivate"):
                self.tray.act(OPEN)
                return [new_method_return(msg)]
            if member in ("ContextMenu", "Scroll"):
                return [new_method_return(msg)]
        if path == MENU_PATH and interface in (MENU_INTERFACE, None):
            return self._menu_call(msg, member)
        return [new_error(msg, UNKNOWN_METHOD, "s", (f"{interface}.{member}",))]

    def _menu_call(self, msg: Message, member: str | None) -> list[Message]:
        if member == "GetLayout":
            parent, _depth, _names = msg.body
            layout = self._find(parent) or self._layout
            return [new_method_return(msg, "u(ia{sv}av)", (self.revision, layout))]
        if member == "GetGroupProperties":
            numbers, _names = msg.body
            found = [(n, entry[1]) for n in numbers if (entry := self._find(n)) is not None]
            return [new_method_return(msg, "a(ia{sv})", (found,))]
        if member == "GetProperty":
            number, name = msg.body
            entry = self._find(number)
            if entry is None or name not in entry[1]:
                return [new_error(msg, "org.freedesktop.DBus.Error.InvalidArgs", "s", (name,))]
            return [new_method_return(msg, "v", (entry[1][name],))]
        if member == "Event":
            number, event, _data, _when = msg.body
            self._clicked(number, event)
            return [new_method_return(msg)]
        if member == "EventGroup":
            (events,) = msg.body
            missing = [number for number, *_ in events if self._find(number) is None]
            for number, event, *_ in events:
                self._clicked(number, event)
            return [new_method_return(msg, "ai", (missing,))]
        if member == "AboutToShow":
            changed = self.rebuild()
            out = [new_method_return(msg, "b", (changed,))]
            return out + ([self.layout_updated()] if changed else []) + self.follow_config()
        if member == "AboutToShowGroup":
            changed = self.rebuild()
            updates = [0] if changed else []
            out = [new_method_return(msg, "(aiai)", ((updates, []),))]
            return out + ([self.layout_updated()] if changed else []) + self.follow_config()
        return [new_error(msg, UNKNOWN_METHOD, "s", (f"{MENU_INTERFACE}.{member}",))]

    def _clicked(self, number: int, event: str) -> None:
        action = self._actions.get(number)
        if event == "clicked" and action is not None:
            self.tray.act(action)

    def layout_updated(self) -> Message:
        return new_signal(
            DBusAddress(MENU_PATH, interface=MENU_INTERFACE),
            "LayoutUpdated",
            "ui",
            (self.revision, 0),
        )


def _introspection(path: str) -> str:
    interface = ITEM_INTERFACE if path == ITEM_PATH else MENU_INTERFACE
    return (
        '<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN" '
        '"http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">'
        f'<node><interface name="{interface}"/><interface name="{PROPERTIES}"/>'
        f'<interface name="{INTROSPECTABLE}"/></node>'
    )


def _die_with_the_service(tray: Tray) -> int:
    """The service's pid (as it passed it, else this process's parent), and the kernel told to
    end this process when it dies."""
    parent = tray.service_pid or os.getppid()
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except (OSError, AttributeError):
        _log.warning("the tray could not ask to end with the service", exc_info=True)
    return parent


def _watcher_here(conn: DBusConnection) -> bool:
    reply = conn.send_and_get_reply(message_bus.NameHasOwner(WATCHER.bus_name), timeout=5)
    return bool(reply.body and reply.body[0])


def _watcher_comes(conn: DBusConnection, seconds: float) -> bool:
    """Whether the watcher comes onto the bus within ``seconds``, as a panel that starts after
    this tray does at a login (SV3). Nothing else the bus says meanwhile is to this tray: no
    name is its own yet."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            msg = conn.receive(timeout=left)
        except TimeoutError:
            return False
        if _watcher_came_back(msg):
            return True
    return False


def _register(conn: DBusConnection, name: str) -> None:
    call = new_method_call(WATCHER, "RegisterStatusNotifierItem", "s", (name,))
    reply = conn.send_and_get_reply(call, timeout=5)
    if reply.header.message_type is MessageType.error:
        raise OSError(f"the tray host refused the item: {reply.body}")


class LinuxTray:
    """The item on the session bus until the service ends this process. ``alive`` and ``wait``
    are the suite's, to end the loop and shorten its waits; the service's tray lives while the
    service does, and waits :data:`WAIT_SECONDS` at most. ``host_wait``: how long it waits for
    a watcher that is not on the bus as it starts."""

    def __init__(
        self,
        *,
        alive: Callable[[], bool] | None = None,
        wait: float = WAIT_SECONDS,
        host_wait: float = HOST_WAIT_SECONDS,
    ) -> None:
        self.alive = alive
        self.wait = wait
        self.host_wait = host_wait

    def run(self, tray: Tray) -> int:
        parent = _die_with_the_service(tray)
        if os.getppid() != parent:  # it died before the kernel was told: nothing to show
            return 0
        try:
            conn = open_dbus_connection("SESSION")
        except (OSError, KeyError, ValueError) as exc:
            _log.info("no session bus for the tray: %s", exc)
            return EXIT_NO_HOST
        with conn:
            # Heard before the watcher is asked for: one that comes between the two is not missed.
            rule = MatchRule(
                type="signal",
                sender=message_bus.bus_name,
                interface=message_bus.interface,
                member="NameOwnerChanged",
                path=message_bus.object_path,
            )
            rule.add_arg_condition(0, WATCHER.bus_name)
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            if not _watcher_here(conn) and not _watcher_comes(conn, self.host_wait):
                _log.info("no StatusNotifierItem host on the session bus")
                return EXIT_NO_HOST
            name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
            conn.send_and_get_reply(message_bus.RequestName(name), timeout=5)
            _register(conn, name)
            tray.say_shown(True)  # the Doctor says the icon shows by this, not by a tray alone
            watch = tray_watch.config_watch(tray.config) if tray.config is not None else None
            item = Item(tray)
            selector = selectors.DefaultSelector()
            selector.register(conn.sock, selectors.EVENT_READ)
            if watch is not None:
                selector.register(watch, selectors.EVENT_READ)
            alive = self.alive or (lambda: os.getppid() == parent)
            # After the watch is set: a change since the service read the file is drawn.
            news = True
            try:
                while alive():
                    out: list[Message] = item.follow_config() if news else []
                    while True:  # every message the connection holds, read or buffered
                        try:
                            msg = conn.receive(timeout=0)
                        except TimeoutError:
                            break
                        change = _watcher_change(msg)
                        if change:
                            _register(conn, name)  # the panel restarted: show the item again
                            tray.say_shown(True)
                            continue
                        if change == "":  # the panel went: no icon until it comes back
                            tray.say_shown(False)
                            continue
                        out += item.handle(msg)
                    for message in out:
                        conn.send(message)
                    ready = selector.select(timeout=self.wait)
                    news = not ready  # the wait's end: read it again, should a watch be missing
                    if watch is not None and any(key.fileobj is watch for key, _ in ready):
                        try:
                            news = watch.saw_a_change()
                        except OSError:  # its folder gone: the wait's end reads it from now on
                            _log.info("the tray stopped watching the config", exc_info=True)
                            selector.unregister(watch)
                            watch.close()
                            watch, news = None, True
            finally:
                tray.say_shown(False)
                selector.close()
                if watch is not None:
                    watch.close()
        return 0


def _watcher_came_back(msg: Message) -> bool:
    return bool(_watcher_change(msg))


def _watcher_change(msg: Message) -> str | None:
    """The watcher's new owner on the bus, when ``msg`` says it changed: ``""`` when it went
    (the panel quit), ``None`` for any other message."""
    fields = msg.header.fields
    if msg.header.message_type is not MessageType.signal:
        return None
    if fields.get(HeaderFields.member) != "NameOwnerChanged":
        return None
    body: Sequence[Any] = msg.body
    if len(body) == 3 and body[0] == WATCHER.bus_name:
        return str(body[2])
    return None
