"""Closed content policy for C08-03. No extraction, execution or CAD dependencies."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from zipfile import ZipFile


ZIP_SHA = "080126d99ca89c9db38140bcd99014031e763d52dcd83058fed7890600f05a6f"
MANIFEST = {
    "nahda-c08-d01-a.add": "4708961eb8079e59f0668bc9e7a08580f9cd1cf337aa538af85decf4e82c930a",
    "nahda-c08-d01-b.add": "1d6d896eeba50167317f37f23e60a93b68289ecc2df263f7ec8ad528257babc7",
    "nahda-c08-d01-a.dwg": "7af5f6ed539a2abbbf23bf1046a4b17be38f8016e8bf0c58b2d40428a418584a",
    "nahda-c08-d01-b.dwg": "b92be2c779d6bea42cc4da9da62a4e9802789dcd293fdf6ca4e3d8133cf77654",
    "nahda-c08-d01-a.pdf": "8b4d5f51a4599e578b1b3886cc79ef7dae70f453dc3b6769a3f4dc9a6ed78427",
    "nahda-c08-d01-b.pdf": "a1db2ce0a2910920d27fbeb9ee8e5a8aefadade5a361314dffd5f0c977e27838",
}
HEADERS = {"dwg": b"AC1015", "pdf": b"%PDF-1.3\n"}


def filename(rev, fmt):
    if rev not in ("A", "B") or fmt not in ("dwg", "pdf"):
        raise ValueError("المراجعة أو الصيغة غير معتمدة")
    return f"nahda-c08-d01-{rev.lower()}.{fmt}"


def validate(rev, fmt, data: bytes, name=None):
    """Validate the exact buffer about to be stored or returned to an authorized user."""
    expected = filename(rev, fmt)
    if name is not None and name != expected:
        raise ValueError("اسم الملف لا يطابق المراجعة والصيغة")
    allowed = {part.strip() for part in os.environ.get("C08_TYPES", "dwg,pdf").split(",")}
    limit = int(os.environ.get("C08_MAX_BYTES", "4096"))
    if fmt not in allowed or not isinstance(data, bytes) or not 0 < len(data) <= limit:
        raise ValueError("صيغة الملف أو حجمه خارج حدود المختبر")
    if not data.startswith(HEADERS[fmt]):
        raise ValueError("ترويسة الملف لا تطابق الصيغة")
    digest = sha256(data).hexdigest()
    if digest != MANIFEST[expected]:
        raise ValueError("بصمة الملف لا تطابق أصل المراجعة")
    return digest


def samples():
    """Read the four originals only after authenticating the archive and its six entries."""
    path = Path(os.environ.get("C08_ZIP", ""))
    if not path.is_absolute() or not path.is_file():
        raise ValueError("C08_ZIP must be an absolute path to the supplied fixture archive")
    with path.open("rb") as stream:
        raw = stream.read(9134 + 1)
    if len(raw) != 9134 or sha256(raw).hexdigest() != ZIP_SHA:
        raise ValueError("Unexpected C08-03 fixture archive")
    with ZipFile(BytesIO(raw)) as archive:
        expected = "".join(f"{digest}  ./{name}\n" for name, digest in MANIFEST.items())
        if archive.read("SHA256SUMS") != expected.encode("ascii"):
            raise ValueError("Unexpected C08-03 manifest")
        for name, digest in MANIFEST.items():
            if sha256(archive.read(name)).hexdigest() != digest:
                raise ValueError("C08-03 fixture checksum mismatch")
        return {(rev, fmt): archive.read(filename(rev, fmt))
                for rev in ("A", "B") for fmt in HEADERS}
