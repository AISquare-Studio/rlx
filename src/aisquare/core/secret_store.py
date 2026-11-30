"""rlx's own secrets in the operating system's credential store (#52, hub #4532 and #4593).

Claude Code's provider keys, set through rlxd's ``env.set`` from the app, are kept here,
never in a file of rlx's: the brain stores what rlxd hands it, and gives each back at a
Claude Code's start. Four calls, for any of rlx's code to adopt:

- :func:`put` ``(name, value)``, :func:`get` ``(names) -> {name: value}`` (a name not
  stored is absent), :func:`delete` ``(name)`` (gone already is fine), :func:`has`
  ``(name)``.

Each item is the service :data:`SERVICE` and the account ``name``, a variable's name. The
store is the platform's own, and only it:

- **macOS**: the login Keychain, through ``/usr/bin/security`` (:data:`SECURITY_TOOL`),
  handoff 4.3's one Keychain reader. A value is written through ``security -i``, its
  command on stdin, as hex (``-X``): never on a command line. An item ``security`` made it
  reads back without a prompt. A thin layer on purpose: rc/0.10.2's
  ``core.claude_accounts`` brings ``_run_security``, ``add_keychain_item``,
  ``keychain_item_data`` and ``delete_keychain_item``, and at the 0.10.2 sync this moves
  onto that ONE runner rather than keep a second.
- **Linux**: the Secret Service, through ``secret-tool`` (:data:`SECRET_TOOL`), the value on
  its stdin.
- **Windows**: Credential Manager, through ``CredWriteW``, ``CredReadW`` and
  ``CredDeleteW`` (ctypes, advapi32), the target ``rlx.claude-code/<name>``.

**A long value** is kept as several items, ``name``, ``name.1``, ``name.2`` and so on, each
as long as one item may be: so a 4 KB ``AWS_SESSION_TOKEN`` is kept without a command line
on every platform. On macOS that is what fits one line of ``security -i``, which reads at
most 4095 characters of a line (Apple's securitytool, ``security.c``: ``MAX_LINE_LEN
4096``), and Claude Code keeps its own lines to 4,032, as does this; a value goes as hex,
two characters a byte. ``-w`` with no value would prompt instead, but through ``getpass``,
which reads the terminal, never stdin, and keeps at most 128 characters (``_PASSWORD_LEN``),
so it cannot take one. On Windows a credential's blob is at most 2,560 bytes
(``CRED_MAX_CREDENTIAL_BLOB_SIZE``). The Secret Service has no such limit.

There is NO plaintext fallback, ever (hub #4593): with no store (no ``secret-tool``, no
Secret Service, a locked Keychain, Credential Manager unavailable) each call raises
:class:`SecretStoreError`, saying why, and nothing is written anywhere. No message, log or
exception of this module holds a value: a store's own output is never passed on, only
what it means. Python cannot zero a ``str``; a value lives in memory until collected.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from typing import Protocol

#: The service every item is kept under.
SERVICE = "rlx.claude-code"

#: macOS's Keychain tool: handoff 4.3's one Keychain reader.
SECURITY_TOOL = "/usr/bin/security"

#: The Secret Service's command-line tool on Linux, found on ``PATH``.
SECRET_TOOL = "secret-tool"

#: How long one store call may take.
TIMEOUT_SECONDS = 10.0

#: A name: a variable's, as Claude Code's are, so it is safe on any command line.
_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,99}")

#: The longest value: rlxd's own limit for a value (64 KiB).
MAX_VALUE = 65_536

#: The longest line given ``security -i``: Claude Code's own limit, under the 4095 characters
#: securitytool reads of one (``MAX_LINE_LEN``), as rc/0.10.2's ``core.claude_accounts`` keeps.
KEYCHAIN_LINE_LIMIT = 4032

#: The most bytes of one Windows credential's blob.
CRED_MAX_CREDENTIAL_BLOB_SIZE = 5 * 512

#: ``security``'s exit code for an item it does not hold (errSecItemNotFound).
_SECURITY_NOT_FOUND = 44


class SecretStoreError(Exception):
    """The store could not do it: ``reason`` says why, and never holds a value."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Backend(Protocol):
    """One item at a time, by its account: :func:`put` and :func:`get` piece a long value
    together from several."""

    def most(self, account: str) -> int | None: ...
    def put(self, account: str, value: str) -> None: ...
    def get(self, account: str) -> str | None: ...
    def delete(self, account: str) -> None: ...


def _check_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise SecretStoreError(f"{name[:100]!r} is not a variable's name")


def _check_value(name: str, value: str) -> None:
    if not value:
        raise SecretStoreError(f"{name}'s value is empty")
    if len(value) > MAX_VALUE:
        raise SecretStoreError(f"{name}'s value is longer than {MAX_VALUE} characters")
    if not all(" " <= ch <= "~" for ch in value):
        raise SecretStoreError(f"{name}'s value is not printable ASCII")


def _run(argv: list[str], stdin: bytes | None) -> tuple[int, bytes, bool]:
    """``argv``, never a shell, given ``stdin``: its exit code, its stdout, and whether it
    wrote to stderr. What it wrote there is never passed on: a store's own words could
    hold what it was given."""
    try:
        done = subprocess.run(
            argv,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        raise SecretStoreError(f"{argv[0]} is not here") from None
    except subprocess.TimeoutExpired:
        raise SecretStoreError(f"{argv[0]} did not answer within {TIMEOUT_SECONDS:g} s") from None
    except OSError as exc:
        raise SecretStoreError(f"{argv[0]} could not start ({exc.strerror})") from None
    return done.returncode, done.stdout, bool(done.stderr.strip())


class _Keychain:
    """macOS's login Keychain, through ``security``: a thin layer (see the module)."""

    def most(self, account: str) -> int | None:
        """The most characters one item holds: what fits Claude Code's line, as hex, with
        room for any piece's account (``name.<n>``) on it."""
        return (KEYCHAIN_LINE_LIMIT - len(self._line(f"{account}.99999", ""))) // 2

    @staticmethod
    def _line(account: str, hex_value: str) -> str:
        return f'add-generic-password -U -a "{account}" -s "{SERVICE}" -X "{hex_value}"\n'

    def put(self, name: str, value: str) -> None:
        line = self._line(name, value.encode().hex())
        if len(line) > KEYCHAIN_LINE_LIMIT:
            raise SecretStoreError(f"{name} is too long for one Keychain item")
        code, _, _ = _run([SECURITY_TOOL, "-i"], line.encode("ascii"))
        # `security -i` goes on past a command that failed: read it back.
        if code != 0 or self.get(name) != value:
            raise SecretStoreError("the Keychain did not take it (is the login Keychain locked?)")

    def get(self, name: str) -> str | None:
        code, out, _ = _run(
            [SECURITY_TOOL, "find-generic-password", "-a", name, "-s", SERVICE, "-w"], None
        )
        if code == _SECURITY_NOT_FOUND:
            return None
        if code != 0:
            raise SecretStoreError(
                f"the Keychain could not be read (security exited {code}: is it locked?)"
            )
        return out.decode("ascii", errors="replace").removesuffix("\n")

    def delete(self, name: str) -> None:
        code, _, _ = _run(
            [SECURITY_TOOL, "delete-generic-password", "-a", name, "-s", SERVICE], None
        )
        if code not in (0, _SECURITY_NOT_FOUND):
            raise SecretStoreError(
                f"the Keychain item could not be deleted (security exited {code})"
            )


class _SecretService:
    """The Secret Service on Linux, through ``secret-tool``."""

    def most(self, account: str) -> int | None:
        """No limit: the value goes on ``secret-tool``'s stdin, whole."""
        del account
        return None

    def _tool(self) -> str:
        found = shutil.which(SECRET_TOOL)
        if found is None:
            raise SecretStoreError(
                "no secret service: secret-tool is not installed (rlx keeps no secret in a file)"
            )
        return found

    def put(self, name: str, value: str) -> None:
        code, _, _ = _run(
            [self._tool(), "store", f"--label=rlx: {name}", "service", SERVICE, "account", name],
            value.encode("ascii"),
        )
        if code != 0:
            raise SecretStoreError(
                f"the Secret Service did not take it (secret-tool exited {code}: "
                "is one running and unlocked?)"
            )

    def get(self, name: str) -> str | None:
        code, out, complained = _run(
            [self._tool(), "lookup", "service", SERVICE, "account", name], None
        )
        if code != 0:
            # secret-tool exits 1, silently, for an item it does not hold; a missing or
            # locked Secret Service exits 1 too, but says why on stderr.
            if code == 1 and not complained:
                return None
            raise SecretStoreError(
                f"the Secret Service could not be read (secret-tool exited {code}: "
                "is one running and unlocked?)"
            )
        return out.decode("ascii", errors="replace")

    def delete(self, name: str) -> None:
        code, _, complained = _run(
            [self._tool(), "clear", "service", SERVICE, "account", name], None
        )
        if code != 0 and (code != 1 or complained):
            raise SecretStoreError(
                f"the Secret Service item could not be deleted (secret-tool exited {code})"
            )


class _CredentialManager:
    """Windows' Credential Manager, through advapi32's ``Cred*W``."""

    def __init__(self) -> None:
        self._api = _windows_api()

    def most(self, account: str) -> int | None:
        """``CRED_MAX_CREDENTIAL_BLOB_SIZE``: a credential's blob is at most 2,560 bytes."""
        del account
        return CRED_MAX_CREDENTIAL_BLOB_SIZE

    def put(self, name: str, value: str) -> None:
        error = self._api.write(f"{SERVICE}/{name}", value.encode("ascii"))
        if error:
            raise SecretStoreError(f"Credential Manager did not take it (error {error})")

    def get(self, name: str) -> str | None:
        error, blob = self._api.read(f"{SERVICE}/{name}")
        if error == _ERROR_NOT_FOUND:
            return None
        if error:
            raise SecretStoreError(f"Credential Manager could not be read (error {error})")
        return blob.decode("ascii", errors="replace")

    def delete(self, name: str) -> None:
        error = self._api.delete(f"{SERVICE}/{name}")
        if error not in (0, _ERROR_NOT_FOUND):
            raise SecretStoreError(
                f"the Credential Manager item could not be deleted (error {error})"
            )


#: Windows' ERROR_NOT_FOUND: no such credential.
_ERROR_NOT_FOUND = 1168


class _WindowsApi(Protocol):
    def write(self, target: str, blob: bytes) -> int: ...
    def read(self, target: str) -> tuple[int, bytes]: ...
    def delete(self, target: str) -> int: ...


def _windows_api() -> _WindowsApi:
    """Credential Manager's three calls, through ctypes: Windows alone."""
    if sys.platform == "win32":
        return _Advapi32()
    raise SecretStoreError("Credential Manager is Windows'")


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    class _Advapi32:
        def __init__(self) -> None:
            dll = ctypes.WinDLL("advapi32", use_last_error=True)
            self._write = dll.CredWriteW
            self._write.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
            self._write.restype = wintypes.BOOL
            self._read = dll.CredReadW
            self._read.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
            ]
            self._read.restype = wintypes.BOOL
            self._delete = dll.CredDeleteW
            self._delete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
            self._delete.restype = wintypes.BOOL
            self._free = dll.CredFree
            self._free.argtypes = [ctypes.c_void_p]
            self._free.restype = None

        def write(self, target: str, blob: bytes) -> int:
            buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
            credential = _CREDENTIALW()
            credential.Type = _CRED_TYPE_GENERIC
            credential.TargetName = target
            credential.CredentialBlobSize = len(blob)
            credential.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
            credential.Persist = _CRED_PERSIST_LOCAL_MACHINE
            credential.UserName = target.rsplit("/", 1)[-1]
            ok = self._write(ctypes.byref(credential), 0)
            ctypes.memset(buffer, 0, len(blob))
            return 0 if ok else ctypes.get_last_error()

        def read(self, target: str) -> tuple[int, bytes]:
            found = ctypes.POINTER(_CREDENTIALW)()
            if not self._read(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
                return ctypes.get_last_error(), b""
            try:
                size = found.contents.CredentialBlobSize
                return 0, ctypes.string_at(found.contents.CredentialBlob, size)
            finally:
                self._free(found)

        def delete(self, target: str) -> int:
            if self._delete(target, _CRED_TYPE_GENERIC, 0):
                return 0
            return ctypes.get_last_error()


def _backend() -> _Backend:
    """This platform's store, and only it: there is no other (hub #4593)."""
    if sys.platform == "darwin":
        return _Keychain()
    if sys.platform == "win32":
        return _CredentialManager()
    if sys.platform.startswith("linux"):
        return _SecretService()
    raise SecretStoreError(f"rlx knows no credential store on {sys.platform}")


def _piece(name: str, index: int) -> str:
    """The account of ``name``'s piece ``index``: ``name`` itself first."""
    return name if index == 0 else f"{name}.{index}"


def _pieces_after(backend: _Backend, name: str, first: int) -> Iterator[int]:
    """Each piece of ``name`` the store holds from ``first`` on, in order, until one it lacks."""
    index = first
    while backend.get(_piece(name, index)) is not None:
        yield index
        index += 1


def put(name: str, value: str) -> None:
    """Keeps ``value`` as ``name``, in place of any value it had: in pieces, each as long as
    one item of the store may be, and no piece of an older, longer value left."""
    _check_name(name)
    _check_value(name, value)
    backend = _backend()
    most = backend.most(name) or len(value)
    pieces = [value[at : at + most] for at in range(0, len(value), most)]
    # The later pieces first, so a reader never pieces the new start to an old end.
    for index in reversed(range(len(pieces))):
        backend.put(_piece(name, index), pieces[index])
    for index in list(_pieces_after(backend, name, len(pieces))):
        backend.delete(_piece(name, index))


def get(names: Iterable[str]) -> dict[str, str]:
    """Each of ``names`` the store holds, and its value, its pieces put together: a name it
    does not hold is absent. Raises :class:`SecretStoreError` when the store cannot be read."""
    wanted = list(names)
    for name in wanted:
        _check_name(name)
    backend = _backend()
    found: dict[str, str] = {}
    for name in wanted:
        first = backend.get(name)
        if first is None:
            continue
        parts = [first]
        index = 1
        while (part := backend.get(_piece(name, index))) is not None:
            parts.append(part)
            index += 1
        found[name] = "".join(parts)
    return found


def delete(name: str) -> None:
    """Forgets ``name``, every piece of it: one it did not hold is fine."""
    _check_name(name)
    backend = _backend()
    later = list(_pieces_after(backend, name, 1))
    backend.delete(name)
    for index in later:
        backend.delete(_piece(name, index))


def has(name: str) -> bool:
    """Whether the store holds ``name``."""
    _check_name(name)
    return _backend().get(name) is not None
