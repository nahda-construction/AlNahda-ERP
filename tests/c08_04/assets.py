"""Closed C08-04 fixture set. No real documents, test results or approvals."""
from hashlib import sha256
from struct import pack
from zlib import compress, crc32


_REPORTS = {
    "lab": ("Laboratory report", "Material sample submitted for testing."),
    "safety": ("General safety report", "Site access and protective equipment briefing."),
    "certificate": ("Material certificate", "Traceability copy for the handover file."),
}


def _chunk(tag, payload):
    return pack(">I", len(payload)) + tag + payload + pack(">I", crc32(tag + payload))


def _picture(reference):
    # A synthetic tile swatch with joints and a repeatable lot-specific grain.
    grain = sha256(reference.encode("ascii")).digest()
    rows = bytearray()
    for y in range(64):
        rows.append(0)  # PNG filter: none
        for x in range(96):
            joint = y % 32 < 2 or (x + 24 * (y // 32)) % 48 < 2
            shade = grain[(x * 7 + y * 13) % 32] % 18
            rows.extend((228, 227, 219) if joint else (157 + shade, 122 + shade, 88 + shade))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", pack(">IIBBBBB", 96, 64, 8, 2, 0, 0, 0))
        + _chunk(b"tEXt", b"Description\0Synthetic sample " + reference.encode("ascii"))
        + _chunk(b"IDAT", compress(rows, level=0))
        + _chunk(b"IEND", b"")
    )


def _pdf(reference, title, detail):
    # All text comes from the closed fixture set and uses plain ASCII.
    stream = (
        f"BT /F 12 Tf 54 754 Td (SYNTHETIC DOCUMENT) Tj\n"
        f"/F 20 Tf 0 -48 Td ({title}) Tj\n"
        f"/F 12 Tf 0 -34 Td ({reference}) Tj\n"
        f"0 -28 Td ({detail}) Tj ET\n"
    ).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    xref = len(data)
    count = len(objects) + 1
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % count)
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % count)
    data.extend(b"startxref\n%d\n" % xref + b"%%EOF\n")
    return bytes(data)


def assets(lot):
    if lot not in ("L1", "L2", "R"):
        raise ValueError("دفعة غير معروفة")
    reference = f"Project P / Item W2 / Lot {lot}"
    prefix = f"P-W2-{lot}-"
    files = {"sample": (prefix + "sample.png", _picture(reference))}
    for kind, report in _REPORTS.items():
        files[kind] = (prefix + kind + ".pdf", _pdf(reference, *report))
    return files


def validate(lot, kind, name, data):
    if kind not in ("sample", "lab", "safety", "certificate"):
        raise ValueError("نوع مرفق غير معروف")
    expected_name, expected_data = assets(lot)[kind]
    if name != expected_name or not isinstance(data, bytes) or data != expected_data:
        raise ValueError("المرفق لا يطابق نوعه ودفعة العمل")
    return sha256(data).hexdigest()
