#!/usr/bin/env python3
"""erase_evidence.py: the evidence behind space.erase's session paths (task #50,
crates/rlxd/src/runner/erase_layouts.rs). See README.md beside it.

For each Claude Code version named, it fetches @anthropic-ai/claude-code-linux-x64@<version>
from npm (`npm pack`, which runs no install script), reads the Bun single-file binary inside
as bytes, and NEVER runs it. It finds, in the binary's own module table, the chunk of each
function that writes a per-session path, checks that no code joins a path into todos/, and
records the package's SHA-256. Each package is deleted as soon as it is read.

    rlxd/tests/probes/erase_evidence.py <workdir> <out.json> 2.1.318 2.1.319 ...

A version becomes a row of erase_layouts.rs's ROWS only when every pattern here finds its
function, todos_writers is 0, and the paths hold as the module's doc says.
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

NAME = rb"[\w$]+"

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


def modules(data):
    """The modules of a Bun single-file binary: (name, start, end) in the file.

    The trailer "\\n---- Bun! ----\\n" follows an Offsets struct (byte_count: u64, then the
    module table's StringPointer {offset: u32, length: u32}, ...). The embedded blob starts
    32 bytes before byte_count's span. Each record of the table starts with its name's
    StringPointer, then its contents'; its size is whichever divides the table and yields
    names under /$bunfs/.
    """
    trailer = data.rfind(b"\n---- Bun! ----\n")
    (byte_count,) = struct.unpack_from("<Q", data, trailer - 32)
    table_offset, table_length = struct.unpack_from("<II", data, trailer - 24)
    start = trailer - 32 - byte_count
    for size in range(32, 80, 4):
        if table_length % size:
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
    raise SystemExit("no Bun module table found")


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


def read(version, work):
    folder = os.path.join(work, f"v{version}")
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    package = f"@anthropic-ai/claude-code-linux-x64@{version}"
    subprocess.run(["npm", "pack", "--silent", package], cwd=folder, check=True, capture_output=True)
    tgz = next(f for f in os.listdir(folder) if f.endswith(".tgz"))
    with open(os.path.join(folder, tgz), "rb") as f:
        sha256 = hashlib.sha256(f.read()).hexdigest()
    with tarfile.open(os.path.join(folder, tgz)) as tf:
        data = tf.extractfile(tf.getmember("package/claude")).read()
    shutil.rmtree(folder, ignore_errors=True)
    mods = modules(data)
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
    return {
        "version": version,
        "package": package,
        "tgz": tgz,
        "tgz_sha256": sha256,
        "binary_bytes": len(data),
        "modules": len(mods),
        "found": found,
        "todos_literal_count": data.count(b'"todos"'),
        "todos_writers": sum(len(named(p).findall(data)) for p in TODOS_WRITERS),
        "version_string_present": version.encode() in data,
    }


def main():
    work, out, versions = sys.argv[1], sys.argv[2], sys.argv[3:]
    rows = json.load(open(out)) if os.path.exists(out) else []
    done = {r["version"] for r in rows}
    for version in versions:
        if version in done:
            continue
        try:
            rows.append(read(version, work))
        except Exception as e:  # one version failing names itself, the rest go on
            rows.append({"version": version, "error": repr(e)})
        with open(out, "w") as f:
            json.dump(rows, f, indent=1)
        row = rows[-1]
        summary = "error" if "error" in row else {k: len(v) for k, v in row["found"].items()}
        print(version, summary, "todos_writers:", row.get("todos_writers"), flush=True)


if __name__ == "__main__":
    main()
