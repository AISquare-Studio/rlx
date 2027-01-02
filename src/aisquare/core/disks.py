"""The disk a folder is on, as the system tells it: where it is attached, how it is formatted,
whether it is in this computer, and which disk it is (0.10.8, the home's own place).

Asked by ``services.home_place`` before rlx's home goes to a folder the person chose, and again
when that disk is back: a disk can come back under another name, and another one under the same.
Reads only. Every question answers ``None`` where the system does not say.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

NETWORK_KINDS = frozenset(
    {
        "9p",
        "afpfs",
        "afs",
        "ceph",
        "cifs",
        "davfs",
        "fuse.davfs2",
        "fuse.glusterfs",
        "fuse.rclone",
        "fuse.s3fs",
        "fuse.sshfs",
        "ncpfs",
        "nfs",
        "nfs4",
        "smb3",
        "smbfs",
        "webdav",
    }
)
"""The kinds that are a folder of another computer. On macOS the system says it of any kind."""

_SHOWN_KINDS = {
    "apfs": "APFS",
    "exfat": "exFAT",
    "ext4": "ext4",
    "fuseblk": "NTFS",
    "hfs": "Mac OS Extended",
    "msdos": "FAT",
    "ntfs": "NTFS",
    "ntfs3": "NTFS",
    "vfat": "FAT",
}


@dataclass(frozen=True)
class Disk:
    """The disk of one folder."""

    top: Path
    """Its own top folder: ``/Volumes/SSD``."""
    kind: str | None
    """How it is formatted, in the system's word: ``apfs``, ``exfat``, ``ext4``."""
    network: bool = False
    """Whether it is in another computer."""
    for_every_user: bool = False
    """Whether the system was told to forget whose each file on it is, as macOS often does for a
    disk that can be pulled out: every user of this computer may then read all of them."""

    @property
    def shown_kind(self) -> str | None:
        """Its format as a person knows it: ``exFAT``."""
        return _SHOWN_KINDS.get(self.kind or "", self.kind)


def disk_of(folder: Path) -> Disk | None:
    """The disk ``folder``, which is there, is on."""
    if sys.platform == "darwin":
        return _mac_disk_of(folder)
    if sys.platform == "linux":
        return _linux_disk_of(folder)
    return None


def volume_id(disk: Disk) -> str | None:
    """What tells this disk from every other, whatever it is called: the volume's own UUID."""
    if sys.platform == "darwin":
        return _mac_volume_id(disk.top)
    if sys.platform == "linux":
        return _linux_volume_id(disk.top)
    return None


def computer_id() -> str | None:
    """What tells this computer from every other, as a digest: the system's own id is not
    written to a disk that may go to somebody else."""
    said: str | None = None
    if sys.platform == "darwin":
        said = _mac_computer_id()
    elif sys.platform == "linux":
        for name in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                said = Path(name).read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                continue
            if said:
                break
    if not said:
        return None
    return hashlib.sha256(f"rlx home {said}".encode()).hexdigest()[:32]


def room_taken(info: os.stat_result) -> int:
    """How much of its disk a file takes, in bytes: its length where the system does not say."""
    blocks = getattr(info, "st_blocks", None)
    return info.st_size if blocks is None else int(blocks) * 512


# --- macOS --------------------------------------------------------------------------------------

_MNT_LOCAL = 0x00001000
_MNT_IGNORE_OWNERSHIP = 0x00200000


class _StatFs(ctypes.Structure):
    """``struct statfs`` of macOS (sys/mount.h, 64-bit inodes)."""

    _fields_ = (
        ("f_bsize", ctypes.c_uint32),
        ("f_iosize", ctypes.c_int32),
        ("f_blocks", ctypes.c_uint64),
        ("f_bfree", ctypes.c_uint64),
        ("f_bavail", ctypes.c_uint64),
        ("f_files", ctypes.c_uint64),
        ("f_ffree", ctypes.c_uint64),
        ("f_fsid", ctypes.c_int32 * 2),
        ("f_owner", ctypes.c_uint32),
        ("f_type", ctypes.c_uint32),
        ("f_flags", ctypes.c_uint32),
        ("f_fssubtype", ctypes.c_uint32),
        ("f_fstypename", ctypes.c_char * 16),
        ("f_mntonname", ctypes.c_char * 1024),
        ("f_mntfromname", ctypes.c_char * 1024),
        ("f_flags_ext", ctypes.c_uint32),
        ("f_reserved", ctypes.c_uint32 * 7),
    )


class _AttrList(ctypes.Structure):
    """``struct attrlist`` of macOS (sys/attr.h)."""

    _fields_ = (
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    )


_ATTR_BIT_MAP_COUNT = 5
_ATTR_VOL_INFO = 0x80000000
_ATTR_VOL_UUID = 0x00040000


def _mac_disk_of(folder: Path) -> Disk | None:
    if sys.platform == "win32":
        return None
    libc = ctypes.CDLL(None, use_errno=True)
    # An Intel Mac keeps the older, shorter structure under the plain name.
    ask = getattr(libc, "statfs$INODE64", None) if os.uname().machine == "x86_64" else None
    found = _StatFs()
    if (ask or libc.statfs)(os.fsencode(folder), ctypes.byref(found)) != 0:
        return None
    return Disk(
        top=Path(os.fsdecode(found.f_mntonname)),
        kind=found.f_fstypename.decode("ascii", "replace") or None,
        network=not found.f_flags & _MNT_LOCAL,
        for_every_user=bool(found.f_flags & _MNT_IGNORE_OWNERSHIP),
    )


def _mac_volume_id(top: Path) -> str | None:
    libc = ctypes.CDLL(None, use_errno=True)
    wanted = _AttrList(bitmapcount=_ATTR_BIT_MAP_COUNT, volattr=_ATTR_VOL_INFO | _ATTR_VOL_UUID)
    answer = ctypes.create_string_buffer(64)
    failed = libc.getattrlist(
        os.fsencode(top), ctypes.byref(wanted), answer, ctypes.c_size_t(64), ctypes.c_ulong(0)
    )
    length = int.from_bytes(answer.raw[:4], sys.byteorder)
    if failed or length < 20 or not any(answer.raw[4:20]):
        return None
    return str(uuid.UUID(bytes=answer.raw[4:20]))


def _mac_computer_id() -> str | None:
    answer = ctypes.create_string_buffer(16)
    wait = (ctypes.c_long * 2)(1, 0)  # a struct timespec: one second
    if ctypes.CDLL(None, use_errno=True).gethostuuid(answer, ctypes.byref(wait)) != 0:
        return None
    return str(uuid.UUID(bytes=answer.raw)) if any(answer.raw) else None


# --- Linux --------------------------------------------------------------------------------------

_MOUNTS = Path("/proc/self/mountinfo")
_BY_UUID = Path("/dev/disk/by-uuid")


def _mounts(text: str) -> list[tuple[Path, str, str]]:
    """Each line of ``mountinfo`` as where it is attached, its kind and its device."""
    found: list[tuple[Path, str, str]] = []
    for line in text.splitlines():
        head, _, tail = line.partition(" - ")
        fields, rest = head.split(" "), tail.split(" ")
        if len(fields) < 5 or len(rest) < 2:
            continue
        found.append((Path(_unescaped(fields[4])), rest[0], _unescaped(rest[1])))
    return found


def _unescaped(text: str) -> str:
    """A name as ``mountinfo`` writes it: a space is ``\\040``."""
    for code in ("\\040", "\\011", "\\012", "\\134"):
        text = text.replace(code, chr(int(code[1:], 8)))
    return text


def _linux_mount_of(folder: Path) -> tuple[Path, str, str] | None:
    try:
        target = Path(os.path.realpath(folder))
        mounts = _mounts(_MOUNTS.read_text(encoding="utf-8", errors="surrogateescape"))
    except OSError:
        return None
    best: tuple[Path, str, str] | None = None
    for mount in mounts:
        on_it = target == mount[0] or mount[0] in target.parents
        # The later of two at one place hides the earlier.
        if on_it and (best is None or len(mount[0].parts) >= len(best[0].parts)):
            best = mount
    return best


def _linux_disk_of(folder: Path) -> Disk | None:
    mount = _linux_mount_of(folder)
    if mount is None:
        return None
    return Disk(top=mount[0], kind=mount[1], network=mount[1] in NETWORK_KINDS)


def _linux_volume_id(top: Path) -> str | None:
    if sys.platform == "win32":
        return None
    mount = _linux_mount_of(top)
    if mount is None or not mount[2].startswith("/dev/"):
        return None
    try:
        device = os.stat(mount[2]).st_rdev
        for name in sorted(os.listdir(_BY_UUID)):
            if os.stat(_BY_UUID / name).st_rdev == device:
                return name
    except OSError:
        return None
    return None
