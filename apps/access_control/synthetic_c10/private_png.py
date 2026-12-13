"""Positive content policy for a single known synthetic fixture, never a general scanner."""
import hashlib
import os
import struct
import zlib
from pathlib import Path

from django.conf import settings

TRUSTED = "8150348a35cbc35efd2c225146764ad6d4a2dfbd6321134b934f7ed0c66753b4"


def inspect_png(data, mime):
    if mime not in settings.C03_TYPES or not 0 < len(data) <= settings.C03_MAX_BYTES:
        return "format"
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "format"
    offset = 8
    for name, length in ((b"IHDR", 13), (b"IDAT", 12), (b"IEND", 0)):
        chunk = data[offset:offset + length + 12]
        if (len(chunk) != length + 12 or chunk[:8] != struct.pack(">I", length) + name
                or chunk[-4:] != struct.pack(">I", zlib.crc32(chunk[4:-4]))):
            return "structure"
        payload = chunk[8:-4]
        if name == b"IHDR" and payload != struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0):
            return "dimensions"
        if name == b"IDAT":
            decoder = zlib.decompressobj()
            try:
                pixel = decoder.decompress(payload, 5)
            except zlib.error:
                return "encoding"
            if len(pixel) != 4 or pixel[0] > 4 or not decoder.eof or decoder.unused_data:
                return "encoding"
        offset += len(chunk)
    if offset != len(data):
        return "structure"
    return "safe" if hashlib.sha256(data).hexdigest() == TRUSTED else "unlisted"


def private_path(file_id):
    return Path(os.environ["C03_DIR"]) / "private" / str(int(file_id))


def verified(file_id):
    try:
        with private_path(file_id).open("rb") as source:
            data = source.read(settings.C03_MAX_BYTES + 1)
    except OSError:
        return None
    return data if inspect_png(data, "image/png") == "safe" else None
