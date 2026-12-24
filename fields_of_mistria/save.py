# SPDX-License-Identifier: AGPL-3.0-only
# Adapted from HozBlic and contributors, ported to Python on 2026-12-23.
"""Python port of HozBlic's save_file.js container reader."""

import json
import re
import struct
import zlib
from typing import Any

# Leave room for large farms without allocating unlimited memory from a save file.
MAX_SAVE_BYTES = 64 * 1024 * 1024
MAX_DECODED_BYTES = 256 * 1024 * 1024
RECORD_NAME = re.compile(rb"[A-Za-z0-9_-]+")


class SaveError(ValueError):
    """The save is incomplete, unreadable, or in an unsupported format."""


class SaveReader:
    def __init__(self, data: bytes):
        self.data = memoryview(data)
        self.offset = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.offset

    def read(self, size: int, label: str) -> memoryview:
        if size > self.remaining:
            raise SaveError(f"truncated {label}")
        start = self.offset
        self.offset += size
        return self.data[start:self.offset]

    def u64(self, label: str) -> int:
        return struct.unpack("<Q", self.read(8, label))[0]

    def name(self, label: str) -> str:
        raw = self.read(self.u64(f"{label} name length"), f"{label} name")
        if not RECORD_NAME.fullmatch(raw) or raw == b"checksums":
            raise SaveError(f"invalid {label} name")
        return bytes(raw).decode("ascii")

    def count(self, label: str) -> int:
        size = self.u64(label)
        if size > self.remaining // 16:
            raise SaveError(f"invalid {label}: {size}")
        return size


def decode_save(data: bytes) -> dict[str, Any]:
    """Read a zlib-compressed .sav; skip farm terrain and check record sizes."""
    if len(data) > MAX_SAVE_BYTES:
        raise SaveError("save exceeds the compressed size limit")
    inflater = zlib.decompressobj()
    try:
        decoded = inflater.decompress(data, MAX_DECODED_BYTES + 1)
    except zlib.error as exc:
        raise SaveError(f"invalid zlib stream: {exc}") from exc
    if len(decoded) > MAX_DECODED_BYTES or inflater.unconsumed_tail:
        raise SaveError("save exceeds the decoded size limit")
    if not inflater.eof:
        raise SaveError("incomplete zlib stream")
    if inflater.unused_data:
        raise SaveError("unexpected bytes after the zlib stream")

    reader = SaveReader(decoded)
    records = {}
    sizes = {}
    for i in range(reader.count("record count")):
        name = reader.name(f"record {i}")
        if name in sizes:
            raise SaveError(f"duplicate record {name}")
        size = reader.u64(f"{name} payload length")
        raw = reader.read(size, f"{name} payload")
        try:
            records[name] = json.loads(bytes(raw).decode("utf-8-sig"))
        except (ValueError, RecursionError) as exc:
            raise SaveError(f"invalid JSON record {name}") from exc
        sizes[name] = size

    if reader.read(1, "farm marker")[0] != 0:
        raise SaveError("unsupported farm marker")
    reader.read(reader.u64("farm length"), "farm data")
    checksums = {}
    for i in range(reader.count("checksum count")):
        name = reader.name(f"checksum {i}")
        if name in checksums:
            raise SaveError(f"duplicate checksum for {name}")
        checksums[name] = reader.u64(f"{name} checksum")
    if reader.remaining:
        raise SaveError("unexpected bytes after the decoded save")
    if sizes != checksums:
        raise SaveError("checksum names or record sizes do not match")
    return records
