#!/usr/bin/env python3
"""erase_evidence.py: the evidence behind space.erase (tasks #50 and #58,
crates/rlxd/src/runner/erase_layouts.rs). See README.md beside it.

It reads published Claude Code builds as bytes and NEVER runs one. For each (version,
platform) named:

- The npm platform package, @anthropic-ai/claude-code-<platform>@<version>, from `npm pack`
  (which runs no install script): the Bun single-file binary inside, its file layout (where
  each per-session path is written) and its storage-v5 checks, V1-V6 below.
- The native installer's build, from https://downloads.claude.ai/claude-code-releases (the
  base claude.ai/install.sh and the updater use): when the manifest's SHA-256 for the
  platform is the npm binary's, it is that same file, since the installer and the updater
  install nothing else; otherwise its claude.zst is fetched, checked against both
  manifests, and read as the npm binary is.
- On darwin, the macOS app bundle the updater may install instead (claude.app.tar.zst,
  checked against manifest.zst.json): its binary is read as the npm one is.
- V0, once per version: the npm wrapper, @anthropic-ai/claude-code, downloads nothing and
  runs the platform package's binary.

A pair is "absent" (Claude Code builds no storage-v5 backend there, whatever its runtime
config) only when every check holds on every build of it. Anything not found, not matching
or not fetched leaves it "unverified", never "absent".

    rlxd/tests/probes/erase_evidence.py <workdir> <out.json> [--platform P ...] VERSION ...
    rlxd/tests/probes/erase_evidence.py --self-test
    rlxd/tests/probes/erase_evidence.py --summary <out.json> storage_v5_evidence.json
    rlxd/tests/probes/erase_evidence.py --merge <out.json> storage_v5_evidence.json

--summary writes what is checked in beside this script: each pair's verdict, the SHA-256 of
every build read and of its embedded module graph, and the chunk each check found it in.
--merge adds <out.json>'s pairs to it, keeping the rest: how a newer version is added.

Pairs already in <out.json> are kept and not read again, so it adds one more (version,
platform) at a time. Each download is deleted as soon as it is read.
"""

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request

NAME = rb"[\w$]+"
BASE = "https://downloads.claude.ai/claude-code-releases"
PLATFORMS = (
    "darwin-arm64",
    "darwin-x64",
    "linux-x64",
    "linux-arm64",
    "linux-x64-musl",
    "linux-arm64-musl",
    "win32-x64",
    "win32-arm64",
)

# --- The file layout (task #50) ---------------------------------------------------------

# One per path: the function that writes it. Names are minified anew in each version, so
# each name is NAME and each parameter one lower-case letter.
PATTERNS = {
    "file_history": rb'function N\([a-z],[a-z]\)\{N\([a-z],[a-z]\);let [a-z]=N\(\);'
    rb'return N\([a-z],"file-history",[a-z]\|\|N\(\),[a-z]\)\}',
    "tasks": rb'function N\([a-z]\)\{return N\(N\(\),"tasks",N\([a-z]\)\)\}',
    "task_list_id": rb"function N\(\)\{if\([\w$.]+CLAUDE_CODE_TASK_LIST_ID\)"
    rb"return [\w$.]+CLAUDE_CODE_TASK_LIST_ID;.{0,400}?\}function",
    "debug": rb"defaultLogPath\([a-z]=this\.deps\.sessionId\(\)\)\{return "
    rb'N\(this\.deps\.configHomeDir\(\),"debug",`\$\{[a-z]\}\.txt`\)\}',
    "subagents": rb'function N\(\)\{return N\(N\(\),N\(\),"subagents"\)\}',
    "session_env": rb'function N\(([a-z])=N\(\)\)\{let [a-z]=N\(N\(\),"session-env",\1\)',
}

# Claude Code's own project purge names these, per session, in one function.
OWN_PURGE = [
    b"reason:`tasks for session ${",
    b"reason:`debug log for session ${",
    b"reason:`file edit history for session ${",
]

# Code that would join a path into todos/: none is expected.
TODOS_WRITERS = [rb'\(\s*N\(\),"todos"', rb'"todos",N\(', rb"todos/\$\{", rb'N\(N\(\),"todos"']


def named(pattern):
    """`pattern`, its N a minified name."""
    return re.compile(pattern.replace(b"N", NAME), re.S)


def blob(data):
    """(start, end) of a Bun single-file binary's embedded module graph: the modules, their
    table and the Offsets struct, up to the end of the trailer "\\n---- Bun! ----\\n"."""
    trailer = data.rfind(b"\n---- Bun! ----\n")
    if trailer < 32:
        raise ValueError("no Bun trailer")
    (byte_count,) = struct.unpack_from("<Q", data, trailer - 32)
    start = trailer - 32 - byte_count
    if start < 0:
        raise ValueError("the Bun graph runs off the file")
    return start, trailer + 16


def modules(data):
    """The modules of a Bun single-file binary: (name, start, end) in the file.

    The trailer "\\n---- Bun! ----\\n" follows an Offsets struct (byte_count: u64, then the
    module table's StringPointer {offset: u32, length: u32}, ...). The embedded blob starts
    32 bytes before byte_count's span. Each record of the table starts with its name's
    StringPointer, then its contents'; its size is whichever divides the table and yields
    names under /$bunfs/.
    """
    start, end = blob(data)
    trailer = end - 16
    table_offset, table_length = struct.unpack_from("<II", data, trailer - 24)
    for size in range(32, 80, 4):
        if table_length % size or table_length == 0:
            continue
        records = []
        for k in range(table_length // size):
            name_at, name_len, body_at, body_len = struct.unpack_from(
                "<IIII", data, start + table_offset + k * size
            )
            name = data[start + name_at : start + name_at + name_len]
            if not name.startswith((b"/$bunfs/", b"B:/~BUN")):
                records = None
                break
            records.append((name.decode(), start + body_at, start + body_at + body_len))
        if records:
            return records
    raise ValueError("no Bun module table found")


def chunk_of(mods, offset):
    """The module `offset` is in: its file name."""
    for name, start, end in mods:
        if start <= offset < end:
            return name.rsplit("/", 1)[-1]
    return None


def hits(mods, matches):
    return [
        {"offset": m.start(), "chunk": chunk_of(mods, m.start()), "text": m.group(0)[:420].decode("utf-8", "replace")}
        for m in matches[:3]
    ]


def layout(mods, data):
    """The file layout's checks (task #50): each path's writer, the own purge, todos/."""
    found = {k: hits(mods, list(named(p).finditer(data))) for k, p in PATTERNS.items()}
    # The tool-results folder: <project folder>/<session id>/tool-results.
    tool_results = []
    for var in re.finditer(rb"var (" + NAME + rb')="tool-results";', data):
        name = re.escape(var.group(1))
        builder = re.compile(
            rb"function " + NAME + rb"\([a-z](?:,[a-z]){1,2}\)\{(?:let [a-z]=[^;]{0,160};)?return "
            + NAME + rb"\([^;{}]{0,80}?,[a-z]," + name + rb"\)\}"
        )
        window = data[var.end() : var.end() + 6000]
        tool_results += [
            {"offset": var.end() + m.start(), "chunk": chunk_of(mods, var.end() + m.start()),
             "text": m.group(0)[:420].decode("utf-8", "replace")}
            for m in builder.finditer(window)
        ]
    found["tool_results"] = tool_results[:3]
    purge_at = data.find(OWN_PURGE[2])
    window = data[max(0, purge_at - 3000) : purge_at + 200] if purge_at >= 0 else b""
    found["own_purge"] = (
        [{"offset": purge_at, "chunk": chunk_of(mods, purge_at)}]
        if purge_at >= 0 and all(p in window for p in OWN_PURGE)
        else []
    )
    todos_writers = sum(len(named(p).findall(data)) for p in TODOS_WRITERS)
    missing = sorted(k for k, v in found.items() if not v)
    return {
        "ok": not missing and todos_writers == 0,
        "missing": missing,
        "found": found,
        "todos_literal_count": data.count(b'"todos"'),
        "todos_writers": todos_writers,
    }


# --- The storage-v5 backend (task #58) -------------------------------------------------


# Names a storage-v5 backend's code would carry: no module but the Bun-built JavaScript
# may name one, and no copy may sit outside the module graph (in Bun's own runtime).
TERMS = (b"statMeta", b"listEntries", b"storageV5", b"pinStorageV5", b"tengu_hover_rest", b"CLAUDE_CODE_HOVER_REST")
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# Where a module's import names another: /$bunfs/root/ on macOS and Linux, B:/~BUN/root/ on Windows.
ROOT = rb"(?:/\$bunfs/root/|B:/~BUN/root/)"


def expand(body):
    """`body` and what it holds as text: decompressed when zstd, decoded when UTF-16."""
    texts = [body]
    if body[:4] == ZSTD_MAGIC:
        if shutil.which("zstd") is None:
            raise RuntimeError("zstd is needed to read a compressed module")
        texts.append(subprocess.run(["zstd", "-d", "-c", "-q"], input=body, capture_output=True, check=True).stdout)
    for t in list(texts):
        if t.count(b"\x00") > len(t) // 4:
            texts.append(t.decode("utf-16-le", "ignore").encode("utf-8"))
    return texts


class Source:
    """The modules of one binary, by name: the JavaScript Bun built (`// @bun`), and the rest."""

    def __init__(self, data, mods):
        self.data = data
        self.mods = mods
        self.bodies = {}
        self.others = []
        for name, start, end in mods:
            body = data[start:end]
            if body.startswith(b"// @bun"):
                self.bodies[name.rsplit("/", 1)[-1]] = body
            else:
                self.others.append((name.rsplit("/", 1)[-1], body))

    def exporting(self, export_name):
        """(module, local name) of the module that defines `export_name`, following the
        one re-export import Bun writes (`import{L}from"…/chunk-X.js";export{L as E}`)."""
        found = []
        for chunk, body in self.bodies.items():
            for exports in re.finditer(rb"export\{([^}]*)\}", body):
                for item in exports.group(1).split(b","):
                    parts = item.strip().split(b" as ")
                    if len(parts) == 2 and parts[1] == export_name.encode():
                        found.append((chunk, parts[0]))
        if len(found) != 1:
            return None
        chunk, local = found[0]
        for _ in range(4):
            source = self.imported(chunk, local)
            if source is None:
                return chunk, local
            chunk, local = source
        return None

    def imported(self, chunk, local):
        """(module, its name there) when `local` is imported into `chunk`, else None."""
        body = self.bodies.get(chunk, b"")
        for imp in re.finditer(rb'import\{([^}]*)\}from"' + ROOT + rb'([^"]+)"', body):
            for item in imp.group(1).split(b","):
                parts = item.strip().split(b" as ")
                if parts[-1] == local:
                    return imp.group(2).decode(), parts[0]
        return None

    def aliases(self, chunk, name):
        """Every (module, local name) by which `chunk`'s `name` is in scope."""
        out = [(chunk, name)]
        for other, body in self.bodies.items():
            for imp in re.finditer(rb'import\{([^}]*)\}from"' + ROOT + re.escape(chunk.encode()) + rb'"', body):
                for item in imp.group(1).split(b","):
                    parts = item.strip().split(b" as ")
                    if parts[0] == name:
                        out.append((other, parts[-1]))
        return out

    def function_span(self, chunk, name):
        """(start, end) of `function name(…){…}` in `chunk`, the braces matched."""
        body = self.bodies[chunk]
        found = list(re.finditer(rb"(?<![\w$.])function " + re.escape(name) + rb"\(", body))
        if len(found) != 1:
            return None
        i = found[0].end()
        depth = 1  # the parameter list's parentheses, then the body's braces
        while depth and i < len(body):
            depth += {40: 1, 41: -1}.get(body[i], 0)
            i += 1
        if body[i : i + 1] != b"{":
            return None
        depth, j = 0, i
        while j < len(body):
            if body[j] == 123:
                depth += 1
            elif body[j] == 125:
                depth -= 1
                if depth == 0:
                    return found[0].start(), j + 1
            j += 1
        return None


def uses(body, name):
    """Offsets where the identifier `name` occurs in `body`, outside import and export lists."""
    lists = [m.span() for m in re.finditer(rb"(?:import|export)\{[^}]*\}", body)]
    return [
        m.start()
        for m in re.finditer(rb"(?<![\w$.])" + re.escape(name) + rb"(?![\w$])", body)
        if not any(a <= m.start() < b for a, b in lists)
    ]


def prose(body, start, end):
    """Whether body[start:end] is a word in a message, such as "(tengu_hover_rest is off":
    a space or "(" before it and a space or ").,;" after. In code these names are only
    ever quoted ("tengu_hover_rest"), a member (.CLAUDE_CODE_HOVER_REST, .statMeta) or a
    key (CLAUDE_CODE_HOVER_REST:), never a bare word."""
    return body[start - 1 : start] in (b" ", b"(") and body[end : end + 1] in (b" ", b")", b".", b",", b";")


def text(body, span):
    return body[span[0] : span[1]][:600].decode("utf-8", "replace")


def storage_v5(src):
    """V1-V5: Claude Code builds no storage-v5 backend, whatever its runtime config."""
    v = {}

    def check(key, ok, chunk=None, quoted=None, why=None):
        v[key] = {"ok": bool(ok), "chunk": chunk, "text": quoted, "why": None if ok else why}

    factory = src.exporting("tryCreateV5Backend")
    pin = src.exporting("pinStorageV5FromEnv")
    adopt = src.exporting("adoptStorageV5EnvPin")
    record = src.exporting("recordHoverRestDecision")
    if None in (factory, pin, adopt, record) or len({factory[0], pin[0], adopt[0], record[0]}) != 1:
        for key in ("V1", "V2", "V3", "V4", "V5"):
            check(key, False, why="the storage-v5 module's four exports were not found in one module")
        return v
    home = factory[0]
    body = src.bodies[home]
    F, P, A, R = factory[1], pin[1], adopt[1], record[1]

    # V1: tryCreateV5Backend builds nothing, on every path.
    span = src.function_span(home, F)
    stub = rb"function " + re.escape(F) + rb"\(\)\{if\(!" + NAME + rb"\(\)\)return;return\}"
    ok = span is not None and re.fullmatch(stub, body[span[0] : span[1]]) is not None
    reassigned = [o for o in uses(body, F) if body[o + len(F) : o + len(F) + 1] == b"="]
    check("V1", ok and not reassigned, home, text(body, span) if span else None,
          "tryCreateV5Backend is not the stub `function F(){if(!N())return;return}`")

    # V2: pinStorageV5FromEnv's backend is only that stub, called by no one with another
    # factory; adoptStorageV5EnvPin hands on only the pin's own backend.
    span = src.function_span(home, P)
    shape = (
        rb"function " + re.escape(P) + rb"\(([a-z])=" + re.escape(F) + rb"\)\{let ([a-z])=" + NAME
        + rb"\.CLAUDE_CODE_HOVER_REST;if\(\2===void 0\)return;if\(" + re.escape(R)
        + rb'\(\2\)!=="pinned"\)return;return\{backend:' + NAME + rb"\(\)\?\1\(\):void 0,configHome:"
        + NAME + rb"\(\)\}\}"
    )
    pin_ok = span is not None and re.fullmatch(shape, body[span[0] : span[1]]) is not None
    calls_ok = True
    for chunk, alias in src.aliases(home, P):
        b = src.bodies[chunk]
        for o in uses(b, alias):
            if span and chunk == home and span[0] <= o < span[1]:
                continue
            if b[o + len(alias) : o + len(alias) + 2] != b"()":
                calls_ok = False
    for chunk, b in src.bodies.items():
        for m in re.finditer(rb"\.pinStorageV5FromEnv(?![\w$])", b):
            if b[m.end() : m.end() + 2] != b"()":
                calls_ok = False
    a_span = src.function_span(home, A)
    adopt_ok = False
    if a_span is not None:
        a_body = body[a_span[0] : a_span[1]]
        head = re.match(
            rb"function " + re.escape(A) + rb"\(([a-z])\)\{let ([a-z])=" + NAME
            + rb"\(\)\?\1\.backend:void 0;if\(\2===void 0\)return;", a_body
        )
        if head:
            local = head.group(2)
            returns = re.findall(rb"(?<![\w$])return(?![\w$])([^;}]*)", a_body)
            builds = re.search(rb"[{,]backend:", a_body)
            adopt_ok = all(r.strip() in (b"", local) for r in returns) and builds is None
    check("V2", pin_ok and calls_ok and adopt_ok, home,
          (text(body, span) if span else "") + " … " + (text(body, a_span) if a_span else ""),
          "the env pin's backend is not only the stub's, or it is called with an argument, "
          "or adoptStorageV5EnvPin hands on more than the pin's backend")

    # V3: the start-up chooser reads the remote flag and the env var only to record the
    # decision; what it returns is the stub's result or a pin's backend. Every other read of
    # either is one of the known, inert kinds.
    choosers = []
    r_aliases, f_aliases, a_aliases = (dict(src.aliases(home, n)) for n in (R, F, A))
    for chunk, b in src.bodies.items():
        r_alias = r_aliases.get(chunk)
        f_alias = f_aliases.get(chunk)
        a_alias = a_aliases.get(chunk)
        if None in (r_alias, f_alias, a_alias):
            continue
        shape = (
            rb"function (" + NAME + rb")\(([a-z])\)\{if\(" + re.escape(r_alias) + rb"\(" + NAME
            + rb'\.CLAUDE_CODE_HOVER_REST\?\?' + NAME + rb'\("tengu_hover_rest",!1\)\),\2===void 0\)'
            + rb"return " + NAME + rb"\(\)\?" + re.escape(f_alias) + rb"\(\):void 0;return "
            + re.escape(a_alias) + rb"\(\2\)\}"
        )
        choosers += [(chunk, m) for m in re.finditer(shape, b)]
    r_span = src.function_span(home, R)
    p_span = src.function_span(home, P)
    stray = []
    for chunk, b in src.bodies.items():
        for m in re.finditer(rb"tengu_hover_rest", b):
            o = m.start()
            if prose(b, o, m.end()):
                continue  # a word in a message, such as "tengu_hover_rest is off"
            if any(c == chunk and ch.start() <= o < ch.end() for c, ch in choosers):
                continue
            if chunk == home and r_span and r_span[0] <= o < r_span[1]:
                continue  # the recorder's own log lines
            window = b[max(0, o - 40) : o + 60]
            if re.search(NAME + rb'\("tengu_hover_rest",!1\)&&\{CLAUDE_CODE_HOVER_REST:"1"\}', window):
                continue  # a child it starts gets the env var, so pins the same stub
            stray.append((chunk, b[max(0, o - 80) : o + 80].decode("utf-8", "replace")))
        for m in re.finditer(rb"CLAUDE_CODE_HOVER_REST", b):
            o = m.start()
            if prose(b, o, m.end()):
                continue
            if any(c == chunk and ch.start() <= o < ch.end() for c, ch in choosers):
                continue
            if chunk == home and p_span and p_span[0] <= o < p_span[1]:
                continue
            window = b[max(0, o - 60) : o + 140]
            if (
                re.search(NAME + rb'\("tengu_hover_rest",!1\)&&\{CLAUDE_CODE_HOVER_REST:"1"\}', window)
                or b[o - 1 : o] in (b",", b"{") and re.match(rb"CLAUDE_CODE_HOVER_REST:\(\)=>" + NAME + rb"[,}]", b[o : o + 40])
                or b[o - 2 : o] in (b',"', b'["') and b[o + 22 : o + 24] in (b'",', b'"]')
                or re.match(
                    rb'CLAUDE_CODE_HOVER_REST\?\(await import\("' + ROOT + rb'[\w.-]+"\)\)\.pinStorageV5FromEnv\(\):void 0',
                    b[o : o + 140],
                )
            ):
                continue  # an env registry or list entry, or the CLI's own env pin
            stray.append((chunk, b[max(0, o - 80) : o + 80].decode("utf-8", "replace")))
    ok = len(choosers) == 1 and not stray
    check("V3", ok, choosers[0][0] if choosers else None,
          choosers[0][1].group(0).decode("utf-8", "replace") if choosers else None,
          "the chooser was not found exactly once, or the flag or env var is read elsewhere: %r"
          % stray[:3])

    # V4: no storage-v5 store is defined anywhere: statMeta, which every backend user calls,
    # is only ever called or named in a log line, and listEntries is defined only by the
    # node-fs wrapper over paths (or named by the cache that wraps an existing backend).
    other = []
    for chunk, b in src.bodies.items():
        for m in re.finditer(rb"(?<![\w$])statMeta(?![\w$])", b):
            pre, post = b[m.start() - 1 : m.start()], b[m.end() : m.end() + 1]
            if (pre == b"." and post == b"(") or prose(b, m.start(), m.end()):
                continue
            other.append((chunk, "statMeta", b[m.start() - 60 : m.end() + 60].decode("utf-8", "replace")))
        for m in re.finditer(rb"(?<![\w$])listEntries(?![\w$])", b):
            pre, post = b[m.start() - 1 : m.start()], b[m.end() : m.end() + 1]
            if pre == b"." and post == b"(":
                continue
            if re.match(
                rb"listEntries\(([a-z])\)\{return\(await " + NAME + rb"\(\1,\{withFileTypes:!0\}\)\)\.map\(",
                b[m.start() : m.start() + 120],
            ) and b[m.start() - 6 : m.start()] == b"async ":
                continue  # the node-fs wrapper: readdir over a path
            if b[m.start() - 6 : m.start()] == b"async " and re.match(
                rb'listEntries\(([a-z]),\{startup:[a-z]\}\)\{let [a-z]=\1==="skills"\?"sync_session_refs_skills"',
                b[m.start() : m.start() + 120],
            ):
                continue  # the skills and plugins sync manifest, read from the server
            if pre == b'"' and post == b'"' and re.search(
                rb"new Proxy\(" + NAME + rb"\.backend,\{get\(", b[max(0, m.start() - 200) : m.start()]
            ):
                continue  # a cache wrapped around a backend that already exists
            other.append((chunk, "listEntries", b[m.start() - 60 : m.end() + 60].decode("utf-8", "replace")))
    # Every other module (scripts, preludes, compressed libraries, text, native addons),
    # expanded, names none of these; and Bun's runtime, outside the graph, names none.
    try:
        for name, raw in src.others:
            for t in expand(raw):
                other += [(name, term.decode(), "a module Bun did not build names it") for term in TERMS if term in t]
    except (RuntimeError, subprocess.CalledProcessError) as e:
        other.append(("?", "?", "a module could not be read: %s" % e))
    start, end = blob(src.data)
    for term in TERMS:
        for m in re.finditer(re.escape(term), src.data):
            if not start <= m.start() < end:
                other.append(("runtime", term.decode(), "named outside the module graph"))
                break
    calls = sum(len(re.findall(rb"\.statMeta\(", b)) for b in src.bodies.values())
    check("V4", not other and calls > 0, None, "statMeta calls: %d" % calls,
          "a statMeta or listEntries definition, a module or the runtime naming one, or none "
          "called at all: %r" % other[:3])

    # V5 (supporting): its own words for what it does instead.
    check("V5", b"today's direct file access" in body, home, None, "the log line is missing")
    v["V5"]["supporting"] = True
    return v


MIRROR_RULE = b"downloadsMirrorUrl setting must be https://claude.fedstart.com/claude-downloads"


def updater(src):
    """V6: the native updater installs only what the public manifests' SHA-256 names. It
    downloads from the public base and refuses a binary whose SHA-256 isn't the manifest's;
    when it installs the macOS app bundle, it refuses an archive whose SHA-256 isn't; and
    the one other base it may take, an organization's downloadsMirrorUrl (2.1.331 on), must
    be FedStart's."""
    for chunk, b in src.bodies.items():
        if b'="https://downloads.claude.ai/claude-code-releases"' not in b:
            continue
        if b"Checksum mismatch: expected ${" not in b or b"/manifest.zst.json" not in b:
            continue
        bundles = b"claude.app.tar.zst" in b
        why = []
        if bundles and b'("archive_checksum")' not in b:
            why.append("it installs the app bundle without checking its archive")
        settings = [c for c, other in src.bodies.items() if b"downloadsMirrorUrl" in other]
        mirror = [c for c, other in src.bodies.items() if MIRROR_RULE in other]
        if settings and not mirror:
            why.append("it takes a downloadsMirrorUrl without the FedStart rule")
        return {"ok": not why, "chunk": chunk, "installs_bundle": bundles,
                "mirror": ("fedstart" if mirror else "none"), "mirror_chunk": mirror[0] if mirror else None,
                "why": "; ".join(why) or None}
    return {"ok": False, "chunk": None, "why": "the updater's base, manifests or checksum checks were not found"}


# --- Claude Code's auto-memory switch (#68) ----------------------------------------------
#
# The hub's static standard (2026-11-30): M1, the gate's order inside the gate; M3, the
# hosted path off unless a variable rlxd never passes (and 2.1.332 drops from every settings
# env) is set; each enumerated gated subsystem's anchored check located; and (the tester's
# B1 on #718) E1-E3, how a settings env reaches process.env. A pair is proven for the switch
# only when every one holds. The per-run observation rlxd makes (runner::observe) is the
# dynamic half.

SWITCH = b"CLAUDE_CODE_DISABLE_AUTO_MEMORY"
HOSTED = b"CLAUDE_CODE_POST_TURN_MEMORY"


def span_at(body, start):
    """The end of the function whose `function NAME(` starts at `start`: its parameter
    list's parentheses, then its body's braces, matched."""
    i = body.index(b"(", start) + 1
    depth = 1
    while depth and i < len(body):
        depth += {40: 1, 41: -1}.get(body[i], 0)
        i += 1
    if body[i:i + 1] != b"{":
        return None
    depth = 0
    for j in range(i, len(body)):
        if body[j] == 123:
            depth += 1
        elif body[j] == 125:
            depth -= 1
            if depth == 0:
                return j + 1
    return None


def functions_with(src, chunk, needle):
    """(name, start, end) of the innermost function in `chunk` holding each occurrence of
    `needle`: the nearest `function` before it whose braces close after it."""
    body = src.bodies[chunk]
    starts = list(re.finditer(rb"(?<![\w$.])function ([\w$]+)\(", body))
    found = []
    for occurrence in re.finditer(re.escape(needle), body):
        at = occurrence.start()
        for m in reversed([m for m in starts if m.start() < at]):
            end = span_at(body, m.start())
            if end is not None and end > at:
                found.append((m.group(1), m.start(), end))
                break
    return found


def memory_checks(src):
    """M1, M3, the gated subsystems and M4, for one binary's modules."""
    out = {}

    def check(key, ok, chunk=None, why=None):
        out[key] = {"ok": bool(ok), "chunk": chunk, "why": None if ok else why}

    # M1: inside the gate, the switch is read before any setting the gate reads (process.env
    # itself is what a settings env writes: E1-E3), and nothing else says
    # forced_on; the enabled check is off when the gate is; the memory gate is that check.
    gate_shape = (
        rb"function (" + NAME + rb")\(\)\{(?:if\(" + NAME + rb'\(\)\)return"off";)*let ([a-z])=process\.env\.'
        + SWITCH + rb';if\(' + NAME + rb'\(\2\)\)return"off";if\(' + NAME + rb'\(\2\)\)return"forced_on";return '
        + NAME + rb'\(\)\?"off":"unset"\}'
    )
    gates = [(c, m) for c, b in src.bodies.items() for m in re.finditer(gate_shape, b)]
    forced = sum(b.count(b'return"forced_on"') for b in src.bodies.values())
    if len(gates) != 1 or forced != 1:
        for key in ("M1", "M3", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "E1", "E2", "E3"):
            check(key, False, why="the memory gate was not found exactly once, or another says forced_on")
        return out
    home, g = gates[0][0], gates[0][1].group(1)
    g_aliases = dict(src.aliases(home, g))
    enabled = [
        (c, m) for c, b in src.bodies.items()
        for alias in [g_aliases.get(c)] if alias
        for m in re.finditer(
            rb"function (" + NAME + rb")\(\)\{switch\(" + re.escape(alias)
            + rb'\(\)\)\{case"off":return!1;case"forced_on":return!0;case"unset":break\}', b)
    ]
    master = []
    if len(enabled) == 1:
        e_chunk, e = enabled[0][0], enabled[0][1].group(1)
        e_aliases = dict(src.aliases(e_chunk, e))
        master = [
            (c, m) for c, b in src.bodies.items()
            for alias in [e_aliases.get(c)] if alias
            for m in re.finditer(
                rb"function (" + NAME + rb")\(\)\{if\(" + NAME + rb"\(\)\)return!1;return "
                + re.escape(alias) + rb"\(\)\}", b)
        ]
    check("M1", len(enabled) == 1 and len(master) == 1, home,
          "the enabled check or the memory gate over it was not found exactly once")
    if out["M1"]["ok"] is False:
        for key in ("M3", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "E1", "E2", "E3"):
            check(key, False, why="M1 does not hold")
        return out
    env_checks(src, home, gates[0][1], check)
    m_chunk, m_name = master[0][0], master[0][1].group(1)
    gate_of = dict(src.aliases(m_chunk, m_name))

    def gated(chunk, needle, shape):
        """The function holding `needle` checks the memory gate as `shape` (GATE its alias)."""
        alias = gate_of.get(chunk)
        if not alias:
            return False
        pattern = shape.replace(b"@NAME@", NAME).replace(b"@GATE@", re.escape(alias))
        return any(
            re.search(pattern, src.bodies[chunk][start:end], re.S) is not None
            for _, start, end in functions_with(src, chunk, needle)
        )

    def anywhere(needle, shape):
        hits = [c for c, b in src.bodies.items() if needle in b and gated(c, needle, shape)]
        return hits[0] if hits else None

    # M3: the hosted memory server's path is on only with a variable rlxd never passes (and
    # 2.1.332 drops from every settings env), and it is the one way extractMemories writes
    # with the gate off.
    hosted = [(c, m) for c, b in src.bodies.items()
              for m in re.finditer(rb"function (" + NAME + rb")\(\)\{if\(!" + NAME + rb"\." + HOSTED + rb"\)return null;", b)]
    extract = None
    if len(hosted) == 1:
        h_chunk, h = hosted[0][0], hosted[0][1].group(1)
        h_aliases = dict(src.aliases(h_chunk, h))
        for c, b in src.bodies.items():
            alias = h_aliases.get(c)
            if alias and b"[extractMemories] skipping" in b and gated(
                c, b"[extractMemories] skipping",
                rb"@NAME@=" + re.escape(alias) + rb"\(\),(@NAME@)=@NAME@!==null.{0,4000}?if\(!\1&&!@GATE@\(\)\)"):
                extract = c
    check("M3", extract is not None, extract,
          "the hosted memory path is not gated on " + HOSTED.decode() + " alone, or extractMemories' gate was not found")
    # The gated subsystems, each anchored by a string of its own.
    s = {
        "S1": ("the memory prompt", anywhere(b"memory_load_prompt", rb"@GATE@\(\)&&!@NAME@\(\)")),
        "S2": ("extractMemories' local path", extract),
        "S3": ("the memory recall selector", anywhere(b"memory_recall_select", rb"@GATE@\(\)&&@NAME@\(\)")),
        "S4": ("the memory files loaded at start", anywhere(b"memory_files_started", rb"if\(@GATE@\(\)&&!@NAME@\(\)\)")),
        "S5": ("the unsaved memory sync", anywhere(b"sync_unsaved", rb"@GATE@\(\)")),
    }
    # Agent memory: an agent's memory is added only with the gate on.
    agents = [c for c, b in src.bodies.items() if gate_of.get(c)
              and re.search(rb"(?<![\w$.])" + re.escape(gate_of[c]) + rb"\(\)&&" + NAME + rb"\.memory", b)]
    s["S6"] = ("agent memory", agents[0] if agents else None)
    # The team and user memory store: on only with the gate.
    store = None
    for c, b in src.bodies.items():
        alias = gate_of.get(c)
        if not alias:
            continue
        for m in re.finditer(rb"function " + NAME + rb"\(\)\{if\(!" + re.escape(alias) + rb"\(\)\)return!1;return (" + NAME + rb")\(\)\}", b):
            inner = m.group(1)
            span = src.function_span(c, inner)
            if span and b"hasTeamStore" in b[span[0]:span[1]]:
                store = c
    s["S7"] = ("the team memory store", store)
    # Auto-dream: its module's run check is off with the gate.
    dream = None
    for c, b in src.bodies.items():
        alias = gate_of.get(c)
        if alias and b.count(b"auto_dream") >= 3 and re.search(
                rb"function " + NAME + rb"\(\)\{(?:if\([^;{}]{0,40}\)return!1;)*if\(!" + re.escape(alias) + rb"\(\)\)return!1;", b):
            dream = c
    s["S8"] = ("auto-dream", dream)
    for key, (what, chunk) in s.items():
        check(key, chunk is not None, chunk, what + "'s gate check was not located")
    # M4 (supporting): the disabled telemetry names the switch.
    check("M4", any(b'"tengu_memdir_disabled"' in b and b"disabled_by_env_var" in b for b in src.bodies.values()),
          None, "the telemetry is missing")
    out["M4"]["supporting"] = True
    return out


def env_checks(src, gate_home, gate_match, check):
    """E1-E3 (the tester's B1 on #718): how a settings `env` reaches process.env, which the
    gate reads. rlxd puts the switch in its own --settings env too, so a source applied
    before that layer can't turn it back on; and fails closed when any other source names a
    memory variable.

    - E1: applyConfigEnvironmentVariables assigns the legacy .claude.json env first, then,
      in one loop over the enabled sources, each source's filtered env onto process.env.
    - E2: that loop's source list adds flagSettings and policySettings and keeps the order
      of its fixed list: user, project, local, then flagSettings (rlxd's --settings), then
      policySettings, last.
    - E3: the switch's name is in no drop set: its every occurrence is the gate's read, the
      memory telemetry's, or the env schema's export."""
    loop = (
        rb"this\.assignFromAboveTheRepository\(this\.appliedGlobalConfigEnv\)(?:[^{}]|\{\}){0,400}?"
        rb"for\(let (" + NAME + rb") of (" + NAME + rb")\(\)\)\{let (" + NAME + rb")=this\.filterSettingsEnv\("
        + NAME + rb"\(\1\)\?\.env,\1,.{0,300}?\}\);if\(" + NAME + rb"\(\1\)\)\{[^{}]*Object\.assign\(process\.env,\3\);"
        rb"[^{}]*\}else this\.assignFromAboveTheRepository\(\3\)\}"
    )
    legacy = rb"this\.appliedGlobalConfigEnv=this\.filterSettingsEnv\(this\.getLegacyEnvMap\(\),\"globalConfig\"\),this\.assignFromAboveTheRepository"
    assign = rb"assignFromAboveTheRepository\((" + NAME + rb")\)\{Object\.assign\(process\.env,\1\);"
    found = [(c, m) for c, b in src.bodies.items() if b"applyConfigEnvironmentVariables(){" in b
             for m in re.finditer(loop, b, re.S)
             if re.search(legacy, b) and re.search(assign, b)]
    check("E1", len(found) == 1, found[0][0] if len(found) == 1 else None,
          "the legacy env, then each enabled source's env onto process.env, was not found once")
    sources = None
    if len(found) == 1:
        env_chunk, sources = found[0][0], found[0][1].group(2)
    order = rb'\["userSettings","projectSettings","localSettings","flagSettings","policySettings"\]'
    lists = [(c, m) for c, b in src.bodies.items()
             for m in re.finditer(
                 rb"function (" + NAME + rb")\(\)\{[^{}]*?" + rb"(" + NAME + rb")\.add\(\"flagSettings\"\),\2\.add\(\"policySettings\"\);"
                 rb"let (" + NAME + rb")=(" + NAME + rb")\.filter\(", b)
             if re.search(rb"(?<![\w$.])" + re.escape(m.group(4)) + rb"=" + order, b)]
    linked = False
    if sources is not None and len(lists) == 1:
        home, name = lists[0][0], lists[0][1].group(1)
        linked = (home == env_chunk and name == sources) or dict(src.aliases(home, name)).get(env_chunk) == sources
    check("E2", linked, lists[0][0] if len(lists) == 1 else None,
          "the loop's sources are not the fixed list with flagSettings after the project's and policy last")
    gate_span = (gate_match.start(), gate_match.end())
    stray = []
    for c, b in src.bodies.items():
        for m in re.finditer(SWITCH, b):
            at = m.start()
            if c == gate_home and gate_span[0] <= at < gate_span[1]:
                continue
            if b[m.end():m.end() + 5] == b":()=>":
                continue
            if b'"tengu_memdir_disabled"' in b[at:at + 300]:
                continue
            stray.append(c)
    check("E3", not stray, None, "the switch is named somewhere else too: %s" % sorted(set(stray)))


def memory_ok(checks):
    keys = ("M1", "M3", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "E1", "E2", "E3")
    return all((checks.get(k) or {}).get("ok") for k in keys)


def analyse(data):
    """Every check on one binary."""
    out = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    try:
        mods = modules(data)
        start, end = blob(data)
    except ValueError as e:
        out.update({"ok": False, "why": ["no Bun module graph: %s" % e]})
        return out
    out["graph_sha256"] = hashlib.sha256(data[start:end]).hexdigest()
    out["modules"] = len(mods)
    src = Source(data, mods)
    out["layout"] = layout(mods, data)
    out["v"] = storage_v5(src)
    out["v"]["V6"] = updater(src)
    why = []
    if not out["layout"]["ok"]:
        why.append("file layout: missing %s, todos_writers %d" % (out["layout"]["missing"], out["layout"]["todos_writers"]))
    for key in ("V1", "V2", "V3", "V4", "V6"):
        if not out["v"][key]["ok"]:
            why.append("%s: %s" % (key, out["v"][key]["why"]))
    out["ok"] = not why
    out["why"] = why
    return out


# --- Fetching ---------------------------------------------------------------------------


def get(url, dest=None):
    """A plain GET of a public file: the default client, nothing else sent."""
    with urllib.request.urlopen(url, timeout=300) as reply:
        if dest is None:
            return reply.read()
        with open(dest, "wb") as f:
            shutil.copyfileobj(reply, f, 1 << 22)
    return None


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def npm_pack(package, folder):
    subprocess.run(["npm", "pack", "--silent", package], cwd=folder, check=True, capture_output=True)
    tgz = [f for f in os.listdir(folder) if f.endswith(".tgz")]
    if len(tgz) != 1:
        raise RuntimeError("npm pack left %r" % tgz)
    return os.path.join(folder, tgz[0])


def unzstd(path, dest):
    if shutil.which("zstd") is None:
        raise RuntimeError("zstd is needed to read a native download")
    subprocess.run(["zstd", "-d", "-q", "-f", path, "-o", dest], check=True, capture_output=True)


def wrapper(version, folder):
    """V0: the npm wrapper downloads nothing, and runs or links the platform package's binary."""
    tgz = npm_pack("@anthropic-ai/claude-code@%s" % version, folder)
    out = {"tgz_sha256": sha256_of(tgz)}
    with tarfile.open(tgz) as tf:
        files = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
    os.remove(tgz)
    scripts = {k: v for k, v in files.items() if k.endswith((".cjs", ".js", ".mjs"))}
    manifest = json.loads(files.get("package/package.json", b"{}"))
    install = manifest.get("scripts", {}).get("postinstall", "")
    why = []
    if any(re.search(rb"https?://", b) for b in scripts.values()):
        why.append("a script names a URL")
    resolve = rb"require\.resolve\([\w.]+ \+ '/package\.json'\)"  # the platform package, by name
    if not all(re.search(resolve, scripts.get(k, b"")) for k in ("package/install.cjs", "package/cli-wrapper.cjs")):
        why.append("install.cjs or cli-wrapper.cjs does not resolve the platform package")
    if install not in ("node install.cjs", ""):
        why.append("postinstall is %r" % install)
    deps = manifest.get("optionalDependencies", {})
    if sorted(deps) != sorted("@anthropic-ai/claude-code-%s" % p for p in PLATFORMS) or set(deps.values()) != {version}:
        why.append("its platform packages are not the 8 at this version: %r" % deps)
    out.update({"ok": not why, "why": why, "files": sorted(files)})
    return out


def native(version, platform, npm_sha, manifests, folder):
    """The native installer's plain binary for the pair."""
    entry = manifests["plain"].get("platforms", {}).get(platform)
    if entry is None:
        return {"ok": True, "kind": "not_published"}
    if entry.get("checksum") == npm_sha:
        return {"ok": True, "kind": "same_file", "checksum": npm_sha}
    zentry = manifests["zst"].get("platforms", {}).get(platform, {})
    if not re.fullmatch(r"[0-9a-f]{64}", str(zentry.get("checksum", ""))):
        return {"ok": False, "kind": "differs", "checksum": entry.get("checksum"),
                "why": ["the native binary is not the npm one, and manifest.zst.json names no claude.zst to read"]}
    name = entry.get("binary", "claude")
    archive = os.path.join(folder, name + ".zst")
    get("%s/%s/%s/%s.zst" % (BASE, version, platform, name), archive)
    out = {"kind": "read", "checksum": entry.get("checksum"), "zst_sha256": sha256_of(archive)}
    if out["zst_sha256"] != zentry.get("checksum"):
        os.remove(archive)
        out.update({"ok": False, "why": ["its claude.zst is not manifest.zst.json's"]})
        return out
    binary = os.path.join(folder, name)
    unzstd(archive, binary)
    os.remove(archive)
    with open(binary, "rb") as f:
        data = f.read()
    os.remove(binary)
    read = analyse(data)
    out["read"] = read
    why = list(read["why"])
    if read["sha256"] != entry.get("checksum"):
        why.append("the native binary is not manifest.json's")
    out.update({"ok": not why, "why": why})
    return out


def app_bundle(version, platform, manifests, folder):
    """The macOS app bundle the updater may install in place of the plain binary."""
    zentry = manifests["zst"].get("platforms", {}).get(platform, {})
    bundle = zentry.get("bundle")
    if bundle is None:
        return {"ok": True, "kind": "not_published"}
    archive = os.path.join(folder, "claude.app.tar.zst")
    get("%s/%s/%s/claude.app.tar.zst" % (BASE, version, platform), archive)
    out = {"kind": "read", "archive_sha256": sha256_of(archive), "binaries": []}
    if out["archive_sha256"] != bundle.get("checksum"):
        os.remove(archive)
        out.update({"ok": False, "why": ["its archive is not manifest.zst.json's bundle"]})
        return out
    tar = os.path.join(folder, "claude.app.tar")
    unzstd(archive, tar)
    os.remove(archive)
    try:
        read = bundle_contents(tar)
    finally:
        os.remove(tar)
    out.update(read)
    return out


MACHO = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf")


def bundle_contents(tar):
    """A claude.app tar's every entry: each file's name, size and SHA-256; its one Mach-O
    read as a binary is; every other file, expanded, naming none of TERMS."""
    out = {"binaries": [], "entries": []}
    why = []
    with tarfile.open(tar) as tf:
        for m in tf.getmembers():
            if not (m.name == "claude.app" or m.name.startswith("claude.app/")) or ".." in m.name.split("/"):
                why.append("an entry outside claude.app: %r" % m.name)
            if not (m.isfile() or m.isdir()):
                why.append("an entry that is neither a file nor a folder: %r" % m.name)
            if not m.isfile():
                continue
            body = tf.extractfile(m).read()
            out["entries"].append({"name": m.name, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()})
            if body[:4] in MACHO:
                read = analyse(body)
                read["name"] = m.name
                out["binaries"].append(read)
                why += ["%s: %s" % (m.name, w) for w in read["why"]]
                continue
            try:
                named = [t.decode() for t in TERMS for text in expand(body) if t in text]
            except (RuntimeError, subprocess.CalledProcessError) as e:
                named = ["(unreadable: %s)" % e]
            if named:
                why.append("%s names %s" % (m.name, sorted(set(named))))
    if len(out["binaries"]) != 1:
        why.append("%d executables in the bundle, not 1" % len(out["binaries"]))
    out.update({"ok": not why, "why": why})
    return out


def pair(version, platform, work, wrappers):
    """Every published build of one (version, platform): its row."""
    folder = os.path.join(work, "%s-%s" % (version, platform))
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    try:
        if version not in wrappers:
            wrappers[version] = wrapper(version, folder)
        package = "@anthropic-ai/claude-code-%s@%s" % (platform, version)
        tgz = npm_pack(package, folder)
        row = {"version": version, "platform": platform, "package": package,
               "tgz_sha256": sha256_of(tgz), "wrapper": wrappers[version]}
        with tarfile.open(tgz) as tf:
            names = [m.name for m in tf.getmembers()]
            member = next((n for n in ("package/claude", "package/claude.exe") if n in names), None)
            data = tf.extractfile(member).read() if member else b""
        os.remove(tgz)
        row["npm"] = analyse(data) if data else {"ok": False, "why": ["no binary in %r" % names]}
        npm_sha = row["npm"].get("sha256")
        del data
        manifests = {
            "plain": json.loads(get("%s/%s/manifest.json" % (BASE, version))),
            "zst": json.loads(get("%s/%s/manifest.zst.json" % (BASE, version))),
        }
        row["native"] = native(version, platform, npm_sha, manifests, folder)
        row["app_bundle"] = (
            app_bundle(version, platform, manifests, folder)
            if platform.startswith("darwin")
            else {"ok": True, "kind": "not_published"}
        )
        return verdict(row)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def verdict(row):
    """"absent" only when every build of the pair holds every check; else "unverified"."""
    why = []
    for key in ("wrapper", "npm", "native", "app_bundle"):
        part = row.get(key) or {}
        if part.get("ok") is not True:
            why += ["%s: %s" % (key, w) for w in (part.get("why") or ["not read"])]
    row["verdict"] = "unverified" if why else "absent"
    row["why"] = why
    return row


# --- Self-test --------------------------------------------------------------------------

V5_MODULE = (
    b'import{t}from"/$bunfs/root/chunk-log.js";function dea(e=nFs){let o=s.CLAUDE_CODE_HOVER_REST;'
    b'if(o===void 0)return;if(tFs(o)!=="pinned")return;return{backend:ne()?e():void 0,configHome:Ua()}}'
    b"function cea(e){let o=ne()?e.backend:void 0;if(o===void 0)return;if(!PLe(e.configHome)){let r=Ua();"
    b"t(`not handing it on, so this process keeps today's direct file access`,{level:\"warn\"});return}return o}"
    b'function tFs(e){if(typeof e!=="boolean")t(`tengu_hover_rest served a ${typeof e}`);let o=Vid(e);return o}'
    b"function nFs(){if(!ne())return;return}export{dea,cea,tFs,nFs};"
)
REEXPORT = (
    b'import{dea,cea,tFs,nFs}from"/$bunfs/root/chunk-v5.js";'
    b"export{cea as adoptStorageV5EnvPin,dea as pinStorageV5FromEnv,tFs as recordHoverRestDecision,"
    b"nFs as tryCreateV5Backend};"
)
CHOOSER = (
    b'import{cea,tFs,nFs}from"/$bunfs/root/chunk-v5.js";function qX(e){if(tFs(s.CLAUDE_CODE_HOVER_REST??'
    b'w("tengu_hover_rest",!1)),e===void 0)return ne()?nFs():void 0;return cea(e)}export{qX};'
)
USERS = (
    b"async function h(e,r){let n=await e.statMeta(r);if(!n.ok)t(`backend statMeta failed`)}"
    b"class Fs{async listEntries(e){return(await d(e,{withFileTypes:!0})).map((r)=>r.name)}}"
    b'function O2r(e){return new Proxy(e.backend,{get(r,i,o){if(i!=="listEntries")return r[i];return(a,c)=>r.listEntries(a,c)}})}'
    b'function ke(e){return{...ne()&&w("tengu_hover_rest",!1)&&{CLAUDE_CODE_HOVER_REST:"1"}}}'
    b'var envs={CLAUDE_CODE_HOVER_REST:()=>ls,OTHER:()=>x};var names=["A","CLAUDE_CODE_HOVER_REST","B"];'
    b'class _n{async listEntries(e,{startup:n}){let r=e==="skills"?"sync_session_refs_skills":"p";return r}}'
    b'throw Error("no store was handed in, or tengu_hover_rest is off. Or CLAUDE_CODE_HOVER_REST is unset");'
    b't(`an earlier caller started without the storage backend (tengu_hover_rest); this one`);'
)
CLI = b'let s=process.env.CLAUDE_CODE_HOVER_REST?(await import("/$bunfs/root/chunk-re.js")).pinStorageV5FromEnv():void 0;'
UPDATER = (
    b'var f="https://downloads.claude.ai/claude-code-releases";let m=`${r}/${e}/manifest.zst.json`;'
    b'let b=`${r}/${e}/${R}/claude.app.tar.zst`;throw new T(`Checksum mismatch: expected ${n}, got ${oe}`);'
    b'throw new ee("archive_checksum");'
)
MIRROR = b'throw Error("Your organization\'s ' + MIRROR_RULE + b'. Ask your admin.")'
LAYOUT = (
    b'function $D(e,n){Z2n(e,n);let o=rt();return FD(o,"file-history",n||B(),e)}'
    b'function x0(e){return ce(rt(),"tasks",ej(e))}'
    b"function ck(){if(s.CLAUDE_CODE_TASK_LIST_ID)return s.CLAUDE_CODE_TASK_LIST_ID;return MKt(B())}function z(){}"
    b'defaultLogPath(e=this.deps.sessionId()){return J(this.deps.configHomeDir(),"debug",`${e}.txt`)}'
    b'function Q6t(){return s(zie(),B(),"subagents")}'
    b'async function tyo(a=B()){let e=g(rt(),"session-env",a);return e}'
    b'var dne="tool-results";function H0s(e,r,a){let o=r;return f(o,e,dne)}'
    b"reason:`tasks for session ${a}`reason:`debug log for session ${a}`reason:`file edit history for session ${a}`"
)


def fake_binary(chunks, others=None, prefix="/$bunfs/root/"):
    """A Bun single-file binary's tail, laid out as modules() reads one: `chunks` as the
    JavaScript Bun built, `others` as other modules."""
    chunks = {k: b"// @bun\n" + v for k, v in chunks.items()}
    chunks.update(others or {})
    names = sorted(chunks)
    body = b""
    spans = []
    for name in names:
        spans.append((len(body), len(chunks[name])))
        body += chunks[name] + b"\0"
    name_spans = []
    for name in names:
        full = (prefix + name).encode()
        name_spans.append((len(body), len(full)))
        body += full + b"\0"
    table_at = len(body)
    for (n_at, n_len), (b_at, b_len) in zip(name_spans, spans):
        body += struct.pack("<IIIIIIII", n_at, n_len, b_at, b_len, 0, 0, 0, 0)
    table_len = len(body) - table_at
    offsets = struct.pack("<QII", len(body), table_at, table_len) + b"\0" * 16
    return b"\x7fELF-not-run" + b"\0" * 64 + body + offsets + b"\n---- Bun! ----\n"


def self_test():
    good = {
        "chunk-v5.js": V5_MODULE, "chunk-re.js": REEXPORT, "chunk-ch.js": CHOOSER,
        "chunk-users.js": USERS, "cli": CLI, "chunk-up.js": UPDATER, "chunk-mi.js": MIRROR,
        "chunk-layout.js": LAYOUT,
    }
    result = analyse(fake_binary(good))
    assert result["ok"], result["why"]
    # Each check, its pattern missing or changed: never absent.
    breaks = {
        "V1 a factory that builds": ("chunk-v5.js", b"function nFs(){if(!ne())return;return}", b"function nFs(){return new Store()}"),
        "V1 missing": ("chunk-v5.js", b"function nFs(){if(!ne())return;return}", b""),
        "V2 another default": ("chunk-v5.js", b"function dea(e=nFs)", b"function dea(e=mk)"),
        "V2 called with a factory": ("cli", b".pinStorageV5FromEnv()", b".pinStorageV5FromEnv(mk)"),
        "V2 adopt builds": ("chunk-v5.js", b"return}return o}", b"return}return mk()}"),
        "V2 adopt makes one": ("chunk-v5.js", b"return}return o}", b"return}return{backend:mk()}}"),
        "V3 chooser returns another": ("chunk-ch.js", b"return cea(e)}", b"return mk(e)}"),
        "V3 flag read elsewhere": ("chunk-users.js", b"var envs=", b'if(w("tengu_hover_rest",!1))useStore();var envs='),
        "V3 env read elsewhere": ("chunk-users.js", b"var envs=", b"if(process.env.CLAUDE_CODE_HOVER_REST)useStore();var envs="),
        "V4 statMeta defined": ("chunk-users.js", b"class Fs{", b"class St{async statMeta(k){return k}}class Fs{"),
        "V4 statMeta property": ("chunk-users.js", b"class Fs{", b"var st={statMeta:(k)=>k};class Fs{"),
        "V4 listEntries defined": ("chunk-users.js", b"class Fs{", b"class Kv{listEntries(k){return[k]}}class Fs{"),
        "V4 nothing calls statMeta": ("chunk-users.js", b"e.statMeta(r)", b"e.other(r)"),
        "V6 no checksum check": ("chunk-up.js", b"Checksum mismatch: expected ${", b"Downloaded ${"),
        "V6 an open mirror": ("chunk-mi.js", MIRROR_RULE, b"downloadsMirrorUrl setting is taken as given"),
        "V6 a bundle unchecked": ("chunk-up.js", b'throw new ee("archive_checksum");', b""),
        "layout path missing": ("chunk-layout.js", b'"session-env"', b'"elsewhere"'),
        "todos written": ("chunk-layout.js", b"function Q6t", b'function T(){return J(R(),"todos",x)}function Q6t'),
    }
    for label, (chunk, old, new) in breaks.items():
        assert old in good[chunk], label
        broken = dict(good)
        broken[chunk] = good[chunk].replace(old, new)
        assert not analyse(fake_binary(broken))["ok"], "%s was taken as absent" % label
    assert not analyse(b"no graph here")["ok"]
    for label, others in {
        "a script names it": {"runner.mjs": b"export const s={async statMeta(k){return k}}"},
        "UTF-16 text names it": {"prelude.txt": "x.statMeta=()=>1".encode("utf-16-le")},
    }.items():
        assert not analyse(fake_binary(good, others))["ok"], "%s was taken as absent" % label
    assert analyse(fake_binary(good, {"notes.md": b"# nothing here"}))["ok"]
    # An updater from before the mirror setting, or before app bundles, is fine.
    older = dict(good, **{"chunk-mi.js": b"var unrelated=1;",
                          "chunk-up.js": good["chunk-up.js"].replace(b'claude.app.tar.zst', b'claude.zst').replace(b'throw new ee("archive_checksum");', b"")})
    assert analyse(fake_binary(older))["ok"], analyse(fake_binary(older))["why"]
    # Windows names its modules B:/~BUN/root/.
    windows = {k: v.replace(b"/$bunfs/root/", b"B:/~BUN/root/") for k, v in good.items()}
    assert analyse(fake_binary(windows, prefix="B:/~BUN/root/"))["ok"]
    runtime = b"statMeta" + fake_binary(good)
    assert not analyse(runtime)["ok"], "the runtime naming it was taken as absent"
    # A build not read, or not matching, leaves the pair unverified.
    row = {"wrapper": {"ok": True}, "npm": result, "native": {"ok": True}, "app_bundle": {"ok": True}}
    assert verdict(dict(row))["verdict"] == "absent"
    for key in ("wrapper", "npm", "native", "app_bundle"):
        missing = dict(row)
        del missing[key]
        assert verdict(missing)["verdict"] == "unverified", key
        failed = dict(row)
        failed[key] = {"ok": False, "why": ["x"]}
        assert verdict(failed)["verdict"] == "unverified", key
    # The plain native binary is the npm one only by the manifest's SHA-256.
    manifests = {"plain": {"platforms": {"linux-x64": {"checksum": "a" * 64}}}, "zst": {"platforms": {}}}
    assert native("0", "linux-x64", "a" * 64, manifests, ".")["kind"] == "same_file"
    assert native("0", "darwin-x64", "b" * 64, manifests, ".")["kind"] == "not_published"
    differs = native("0", "linux-x64", "b" * 64, manifests, ".")
    assert differs["ok"] is False and differs["kind"] == "differs", differs
    # A compressed module (zstd) is read as what it holds: one naming a backend's method is
    # never absent, and the frame really is read.
    # Enough skewed text that zstd codes its literals, so the name is not in the frame's
    # bytes as written: only reading the frame finds it.
    import random
    rng = random.Random(58)
    filler = "".join(rng.choices("etaoinshrdlucmfwypvbgkjqxz", weights=[12, 9, 8, 8, 7, 7, 6, 6, 6, 4, 4, 3, 3] + [2] * 5 + [1] * 8, k=3000))
    text = (filler[:1500] + " x.statMeta=()=>1; " + filler[1500:]).encode()
    frame = subprocess.run(["zstd", "-q", "-c"], input=text, capture_output=True, check=True).stdout
    assert frame[:4] == ZSTD_MAGIC and b"statMeta" not in frame, "the fixture shows the name as written"
    assert any(b"statMeta" in t for t in expand(frame)), "a zstd module was not read"
    assert not analyse(fake_binary(good, {"lib.min.js": frame}))["ok"], "a zstd module naming it was taken as absent"
    benign = subprocess.run(["zstd", "-q", "-c"], input=b"// a library", capture_output=True, check=True).stdout
    assert analyse(fake_binary(good, {"lib.min.js": benign}))["ok"]
    # A bundle: every entry listed with its hash; one naming a backend's method, never absent.
    import io, tempfile
    with tempfile.TemporaryDirectory() as tmp:
        def bundle(extra):
            path = os.path.join(tmp, "claude.app.tar")
            with tarfile.open(path, "w") as tf:
                for name, body in [("claude.app/Contents/MacOS/claude", b"\xcf\xfa\xed\xfe" + fake_binary(good)),
                                   ("claude.app/Contents/Info.plist", b"<plist/>")] + extra:
                    info = tarfile.TarInfo(name)
                    info.size = len(body)
                    tf.addfile(info, io.BytesIO(body))
            return bundle_contents(path)
        clean = bundle([])
        assert clean["ok"], clean["why"]
        assert [e["name"] for e in clean["entries"]] == ["claude.app/Contents/MacOS/claude", "claude.app/Contents/Info.plist"]
        assert all(len(e["sha256"]) == 64 and e["size"] > 0 for e in clean["entries"])
        assert not bundle([("claude.app/Contents/Resources/store.js", b"x={statMeta(){}}")])["ok"], "a bundle file naming it"
    # Merging keeps every row read before and adds or replaces the new pairs.
    checked_in = {"wrappers": {"2.1.332": {"ok": True}}, "pairs": [
        {"version": "2.1.332", "platform": "darwin-arm64", "verdict": "absent"},
        {"version": "2.1.318", "platform": "darwin-x64", "verdict": "absent"}]}
    document = {"wrappers": {"2.1.333": {"ok": True, "tgz_sha256": "c"}}, "pairs": [
        {"version": "2.1.333", "platform": "darwin-arm64", "verdict": "unverified", "why": ["x"]}]}
    merged = merge(checked_in, document)
    assert [(p["version"], p["platform"]) for p in merged["pairs"]] == [
        ("2.1.318", "darwin-x64"), ("2.1.332", "darwin-arm64"), ("2.1.333", "darwin-arm64")], merged
    assert sorted(merged["wrappers"]) == ["2.1.332", "2.1.333"]
    # The memory switch (#68): a build with the gate and each subsystem's check; then each
    # broken in turn, never proven.
    gate = (
        b'function $g(){if(ms())return"off";let e=process.env.CLAUDE_CODE_DISABLE_AUTO_MEMORY;'
        b'if(He(e))return"off";if(mi(e))return"forced_on";return Wg()?"off":"unset"}'
        b'function GCe(){switch($g()){case"off":return!1;case"forced_on":return!0;case"unset":break}return OI()}'
        b"function iS(){if(ASe())return!1;return GCe()}"
        b'function nYt(){if(!s.CLAUDE_CODE_POST_TURN_MEMORY)return null;return kI("hosted")}'
        b'function FJi(){return x.hasTeamStore()}function wTe(){if(!iS())return!1;return FJi()}'
        b"export{iS,nYt};"
    )
    users = (
        b'import{iS,nYt}from"/$bunfs/root/chunk-mem.js";'
        b'function Kt(u){let G=nYt(),O=G!==null;if(!O&&!iS())return;t("[extractMemories] skipping (mcp)")}'
        b'function MDo(){let h=iS()&&!JTe();l("memory_load_prompt")}'
        b'function kMi(){let y=iS()&&BBe();l("memory_recall_select")}'
        b'function qQr(){if(iS()&&!JTe()){q("memory_files_started")}}'
        b'function VVi(){let h=iS()?1:0;l("sync_unsaved")}'
        b"function wXn(g){if(iS()&&g.memory)return 1}"
        b'function we(){if(No()!==null)return!1;if(!iS())return!1;return 1}var d=["auto_dream","auto_dream","auto_dream"];'
        b'let ye=s.CLAUDE_CODE_DISABLE_AUTO_MEMORY;l("tengu_memdir_disabled",{disabled_by_env_var:1});'
    )
    # How a settings env reaches process.env (E1-E3), and the env schema's export.
    env = (
        b'import{Jr}from"/$bunfs/root/chunk-sources.js";'
        b"class Lc{applyConfigEnvironmentVariables(){this.legacyEnvMapAtLaunch??={...ye().env},"
        b'this.appliedGlobalConfigEnv=this.filterSettingsEnv(this.getLegacyEnvMap(),"globalConfig"),'
        b"this.assignFromAboveTheRepository(this.appliedGlobalConfigEnv),this.fullPassDroppedGitKey=!1;"
        b"for(let H of Jr()){let F=this.filterSettingsEnv(he(H)?.env,H,{onGitKeyDropped:()=>{this.k=!0}});"
        b"if(eK(H)){let A=Object.keys(F).map((N)=>dva(N));Object.assign(process.env,F);for(let N of A)N()}"
        b"else this.assignFromAboveTheRepository(F)}}"
        b"assignFromAboveTheRepository(e){Object.assign(process.env,e);for(let n of Object.keys(e))cva(n)}}"
        b"var Q$s=new Set([\"CLAUDE_CODE_POST_TURN_MEMORY\"]);"
    )
    sources = (
        b'var ks=["userSettings","projectSettings","localSettings","flagSettings","policySettings"];'
        b"function Jr(){let e=HNt(),n=lr();let t=new Set(e);t.add(\"flagSettings\"),t.add(\"policySettings\");"
        b"let o=ks.filter((i)=>t.has(i));return o}export{Jr};"
    )
    schema = b"var fr=L.bool();var Z={CLAUDE_CODE_DISABLE_AUTO_MEMORY:()=>fr};export{Z};"
    memory_good = {"chunk-mem.js": gate, "chunk-memusers.js": users, "chunk-env.js": env,
                   "chunk-sources.js": sources, "chunk-schema.js": schema}

    def memory_of(chunks):
        data = fake_binary(chunks)
        return memory_checks(Source(data, modules(data)))

    checks = memory_of(memory_good)
    assert memory_ok(checks), {k: v for k, v in checks.items() if not v["ok"]}
    memory_breaks = {
        "M1 another variable": ("chunk-mem.js", b"CLAUDE_CODE_DISABLE_AUTO_MEMORY", b"CLAUDE_CODE_SOMETHING_ELSE"),
        "M1 a setting first": ("chunk-mem.js", b'function $g(){if(ms())return"off";', b'function $g(){if(st())return"forced_on";'),
        "M1 the enabled check ignores it": ("chunk-mem.js", b'case"off":return!1;', b'case"off":return!0;'),
        "M3 the hosted path open": ("chunk-mem.js", b"if(!s.CLAUDE_CODE_POST_TURN_MEMORY)return null;", b""),
        "S1 the prompt ungated": ("chunk-memusers.js", b"let h=iS()&&!JTe();l(\"memory_load_prompt\")", b"let h=!JTe();l(\"memory_load_prompt\")"),
        "S2 extraction ungated": ("chunk-memusers.js", b"if(!O&&!iS())return;", b"if(!O)return;"),
        "S3 recall ungated": ("chunk-memusers.js", b"let y=iS()&&BBe();", b"let y=BBe();"),
        "S4 start-up load ungated": ("chunk-memusers.js", b"if(iS()&&!JTe()){q(", b"if(!JTe()){q("),
        "S5 unsaved sync ungated": ("chunk-memusers.js", b"let h=iS()?1:0;l(\"sync_unsaved\")", b"let h=1;l(\"sync_unsaved\")"),
        "S6 agent memory ungated": ("chunk-memusers.js", b"if(iS()&&g.memory)", b"if(g.memory)"),
        "S7 the store ungated": ("chunk-mem.js", b"function wTe(){if(!iS())return!1;return FJi()}", b"function wTe(){return FJi()}"),
        "S8 auto-dream ungated": ("chunk-memusers.js", b"if(!iS())return!1;return 1}", b"return 1}"),
        "E1 the legacy env after the sources": (
            "chunk-env.js",
            b'this.appliedGlobalConfigEnv=this.filterSettingsEnv(this.getLegacyEnvMap(),"globalConfig"),'
            b"this.assignFromAboveTheRepository(this.appliedGlobalConfigEnv),this.fullPassDroppedGitKey=!1;",
            b"this.fullPassDroppedGitKey=!1;"),
        "E1 a source's env not assigned": ("chunk-env.js", b"Object.assign(process.env,F);", b"void F;"),
        "E2 policy before the flag": ("chunk-sources.js", b'"flagSettings","policySettings"]', b'"policySettings","flagSettings"]'),
        "E2 the flag layer not added": ("chunk-sources.js", b't.add("flagSettings"),', b""),
        "E3 a drop set names the switch": ("chunk-env.js", b'new Set(["CLAUDE_CODE_POST_TURN_MEMORY"])',
                                            b'new Set(["CLAUDE_CODE_POST_TURN_MEMORY","CLAUDE_CODE_DISABLE_AUTO_MEMORY"])'),
    }
    for label, (chunk, old, new) in memory_breaks.items():
        assert old in memory_good[chunk], label
        broken = dict(memory_good)
        broken[chunk] = memory_good[chunk].replace(old, new)
        assert not memory_ok(memory_of(broken)), "%s was taken as proven" % label
    # The verdict: the npm binary the evidence holds, every check, and one module graph.
    pair = {"npm": {"sha256": "a" * 64, "graph_sha256": "g"}, "native": {"kind": "same_file"},
            "app_bundle": {"kind": "read", "binaries": [{"graph_sha256": "g"}]}}
    read = {"sha256": "a" * 64, "memory": checks}
    assert memory_verdict(pair, read)["verdict"] == "proven"
    assert memory_verdict(pair, dict(read, sha256="b" * 64))["verdict"] == "unverified", "another binary"
    other_graph = dict(pair, app_bundle={"kind": "read", "binaries": [{"graph_sha256": "h"}]})
    assert memory_verdict(other_graph, read)["verdict"] == "unverified", "another bundle graph"
    assert memory_verdict(dict(pair, native={"kind": "read"}), read)["verdict"] == "unverified"
    assert memory_verdict(pair, {"sha256": "a" * 64, "memory": {}})["verdict"] == "unverified", "no checks"
    print("self-test: ok, %d broken builds all unverified, %d broken memory gates never proven, and a "
          "compressed module, a bundle and a merge" % (len(breaks), len(memory_breaks)))


def chunks(read):
    """The chunk each check found its code in, for one binary."""
    out = {k: v.get("chunk") for k, v in sorted((read.get("v") or {}).items())}
    found = (read.get("layout") or {}).get("found") or {}
    out.update({"layout." + k: (v[0]["chunk"] if v else None) for k, v in sorted(found.items())})
    return out


def binary(read):
    return {"ok": read.get("ok"), "sha256": read.get("sha256"), "graph_sha256": read.get("graph_sha256"),
            "modules": read.get("modules"), "chunks": chunks(read)}


def memory_verdict(pair, read):
    """The memory switch's verdict for a checked-in `pair`, from `read`, its npm binary's
    analysis: proven only when that binary is the evidence's (the same SHA-256), every
    memory check holds, and each other build carries the same module graph."""
    why = []
    npm = pair.get("npm") or {}
    if read.get("sha256") != npm.get("sha256"):
        why.append("the npm binary read is not the one the evidence holds")
    checks = read.get("memory") or {}
    why += ["%s: %s" % (k, v.get("why")) for k, v in sorted(checks.items())
            if not v.get("ok") and not v.get("supporting")]
    if not checks:
        why.append("no memory checks ran")
    if (pair.get("native") or {}).get("kind") != "same_file":
        why.append("the native build is not the npm file")
    bundle = pair.get("app_bundle") or {}
    if bundle.get("kind") == "read" and not all(
            b.get("graph_sha256") == npm.get("graph_sha256") for b in bundle.get("binaries") or [{}]):
        why.append("the app bundle's module graph is not the npm binary's")
    return {
        "verdict": "unverified" if why else "proven",
        "switch": SWITCH.decode() if not why else None,
        "why": why,
        "chunks": {k: v.get("chunk") for k, v in sorted(checks.items())},
    }


def memory_read(version, platform, work):
    """The npm binary of the pair, read for the memory checks alone (the manager's Q4)."""
    folder = os.path.join(work, "memory-%s-%s" % (version, platform))
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    try:
        tgz = npm_pack("@anthropic-ai/claude-code-%s@%s" % (platform, version), folder)
        with tarfile.open(tgz) as tf:
            names = [m.name for m in tf.getmembers()]
            member = next((n for n in ("package/claude", "package/claude.exe") if n in names), None)
            data = tf.extractfile(member).read() if member else b""
        if not data:
            return {"sha256": None, "memory": {}}
        read = {"sha256": hashlib.sha256(data).hexdigest()}
        try:
            read["memory"] = memory_checks(Source(data, modules(data)))
        except ValueError as e:
            read["memory"] = {"M1": {"ok": False, "why": "no Bun module graph: %s" % e}}
        return read
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def summary(document):
    """The checked-in evidence: hashes and chunks, no quoted code."""
    pairs = []
    for row in document["pairs"]:
        out = {"version": row["version"], "platform": row["platform"], "verdict": row["verdict"],
               "why": row.get("why", []), "package_tgz_sha256": row.get("tgz_sha256")}
        if "npm" in row:
            out["npm"] = binary(row["npm"])
        native = row.get("native") or {}
        out["native"] = {k: native.get(k) for k in ("kind", "checksum", "zst_sha256") if native.get(k)}
        if "read" in native:
            out["native"]["binary"] = binary(native["read"])
        bundle = row.get("app_bundle") or {}
        out["app_bundle"] = {k: bundle.get(k) for k in ("kind", "archive_sha256") if bundle.get(k)}
        if bundle.get("binaries"):
            out["app_bundle"]["binaries"] = [dict(binary(b), name=b.get("name")) for b in bundle["binaries"]]
        if bundle.get("entries"):
            out["app_bundle"]["entries"] = bundle["entries"]
        pairs.append(out)
    return {
        "about": "rlxd/tests/probes/erase_evidence.py --summary: per (Claude Code version, platform), "
        "whether every published build was read and builds no storage-v5 backend (task #58). "
        "crates/rlxd/src/runner/erase_layouts.rs's NO_BACKEND holds the absent pairs. Each pair's "
        "\"memory\" (--memory, #68) is whether CLAUDE_CODE_DISABLE_AUTO_MEMORY is proven, by the "
        "static standard, to turn Claude Code's auto-memory off in its npm binary; NO_BACKEND's "
        "memory_switch holds the proven ones. A pair read again loses it until --memory reads it.",
        "wrappers": {v: {"ok": w.get("ok"), "tgz_sha256": w.get("tgz_sha256")} for v, w in sorted(document["wrappers"].items())},
        "pairs": pairs,
    }


def merge(checked_in, document):
    """`checked_in`, a summary, with `document`'s pairs and wrappers added: a pair read again
    replaces its row; every other row stays."""
    new = summary(document)
    pairs = {(p["version"], p["platform"]): p for p in checked_in.get("pairs", [])}
    pairs.update({(p["version"], p["platform"]): p for p in new["pairs"]})
    wrappers = dict(checked_in.get("wrappers", {}))
    wrappers.update(new["wrappers"])
    order = list(PLATFORMS)
    return dict(new, wrappers=dict(sorted(wrappers.items())), pairs=[
        pairs[k] for k in sorted(pairs, key=lambda k: (tuple(int(n) for n in k[0].split(".")), order.index(k[1])))
    ])


def main():
    if sys.argv[1:] == ["--self-test"]:
        self_test()
        return
    if sys.argv[1:2] == ["--memory"] and len(sys.argv) >= 4:
        # --memory <work> <storage_v5_evidence.json> [VERSION=PLATFORM ...]: each pair (all
        # of the file's by default) gets its "memory" verdict, written back as it goes.
        work, path, wanted = sys.argv[2], sys.argv[3], sys.argv[4:]
        with open(path) as f:
            checked_in = json.load(f)
        for pair in checked_in["pairs"]:
            key = "%s=%s" % (pair["version"], pair["platform"])
            if wanted and key not in wanted:
                continue
            try:
                pair["memory"] = memory_verdict(pair, memory_read(pair["version"], pair["platform"], work))
            except Exception as e:  # one pair failing names itself, the rest go on
                pair["memory"] = {"verdict": "unverified", "switch": None, "why": [repr(e)], "chunks": {}}
            with open(path, "w") as f:
                json.dump(checked_in, f, indent=1, sort_keys=True)
                f.write("\n")
            print(key, pair["memory"]["verdict"], pair["memory"]["why"][:3], flush=True)
        return
    if sys.argv[1:2] == ["--merge"] and len(sys.argv) == 4:
        with open(sys.argv[2]) as f:
            document = json.load(f)
        with open(sys.argv[3]) as f:
            checked_in = json.load(f)
        with open(sys.argv[3], "w") as f:
            json.dump(merge(checked_in, document), f, indent=1, sort_keys=True)
            f.write("\n")
        return
    if sys.argv[1:2] == ["--summary"] and len(sys.argv) == 4:
        with open(sys.argv[2]) as f:
            document = json.load(f)
        with open(sys.argv[3], "w") as f:
            json.dump(summary(document), f, indent=1, sort_keys=True)
            f.write("\n")
        return
    args = sys.argv[1:]
    if len(args) < 3:
        raise SystemExit(__doc__)
    work, out, rest = args[0], args[1], args[2:]
    platforms, versions = [], []
    while rest:
        item = rest.pop(0)
        if item == "--platform":
            platform = rest.pop(0)
            if platform not in PLATFORMS:
                raise SystemExit("unknown platform %r: one of %s" % (platform, ", ".join(PLATFORMS)))
            platforms.append(platform)
        else:
            versions.append(item)
    platforms = platforms or ["linux-x64"]
    document = json.load(open(out)) if os.path.exists(out) else {"wrappers": {}, "pairs": []}
    done = {(r["version"], r["platform"]) for r in document["pairs"]}
    for version in versions:
        for platform in platforms:
            if (version, platform) in done:
                continue
            try:
                row = pair(version, platform, work, document["wrappers"])
            except Exception as e:  # one pair failing names itself, the rest go on
                row = {"version": version, "platform": platform, "verdict": "unverified", "why": [repr(e)]}
            row.pop("wrapper", None)
            document["pairs"].append(row)
            document["pairs"].sort(key=lambda r: (tuple(int(n) for n in r["version"].split(".")), r["platform"]))
            with open(out, "w") as f:
                json.dump(document, f, indent=1, sort_keys=True)
                f.write("\n")
            print(version, platform, row["verdict"], row["why"][:3], flush=True)


if __name__ == "__main__":
    main()
