"""A stand-in StatusNotifierWatcher, for install.yml's ``linux-service-tray`` job (SV3).

KDE Plasma's panel owns ``org.kde.StatusNotifierWatcher`` on the session bus, and a tray icon
shows once its item registers there. This takes that name on the session bus the job started,
answers ``RegisterStatusNotifierItem``, then asks the item for its properties, as a panel
would, and writes one line per item to the file it is given::

    registered <bus name> <sender> id=<Id> title=<Title>

It runs until it is killed. Not a test pytest collects: the job starts it after the rlx service
runs, so the tray it checks is one that started before its host was there (a login's race).

Usage: python sni_watcher.py <log file>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from jeepney import (
    DBusAddress,
    HeaderFields,
    Message,
    MessageType,
    new_error,
    new_method_call,
    new_method_return,
)
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import DBusConnection, open_dbus_connection

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_INTERFACE = "org.kde.StatusNotifierItem"
DO_NOT_QUEUE = 4
PRIMARY_OWNER = 1


def _item_properties(conn: DBusConnection, sender: str, path: str) -> dict[str, Any]:
    item = DBusAddress(path, bus_name=sender, interface="org.freedesktop.DBus.Properties")
    reply = conn.send_and_get_reply(
        new_method_call(item, "GetAll", "s", (ITEM_INTERFACE,)), timeout=5
    )
    if reply.header.message_type is MessageType.error:
        return {}
    return {name: value for name, (_sig, value) in reply.body[0].items()}


def _answer(conn: DBusConnection, msg: Message, log: Path) -> None:
    fields = msg.header.fields
    member = fields.get(HeaderFields.member)
    if member == "RegisterStatusNotifierItem":
        (service,) = msg.body
        sender = str(fields.get(HeaderFields.sender))
        conn.send(new_method_return(msg))
        path = service if str(service).startswith("/") else "/StatusNotifierItem"
        name = sender if str(service).startswith("/") else str(service)
        props = _item_properties(conn, name, path)
        with log.open("a", encoding="utf-8") as out:
            out.write(
                f"registered {service} {sender} id={props.get('Id')} title={props.get('Title')}\n"
            )
        return
    if member == "Get" and msg.body[1:2] == ("IsStatusNotifierHostRegistered",):
        conn.send(new_method_return(msg, "v", (("b", True),)))
        return
    conn.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", "s", (str(member),)))


def main(argv: list[str]) -> int:
    log = Path(argv[1])
    conn = open_dbus_connection("SESSION")
    reply = conn.send_and_get_reply(message_bus.RequestName(WATCHER, DO_NOT_QUEUE), timeout=5)
    if reply.body[0] != PRIMARY_OWNER:
        print(f"could not own {WATCHER}: {reply.body}", file=sys.stderr)
        return 1
    with log.open("a", encoding="utf-8") as out:
        out.write(f"watching as {WATCHER}\n")
    while True:
        msg = conn.receive()
        if msg.header.message_type is MessageType.method_call:
            _answer(conn, msg, log)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
