"""A signed slot is meaningful only while the live database reader agrees."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import connection
from django.http import Http404


@dataclass(frozen=True)
class Asset:
    id: UUID
    digest: str
    label: str

    def load(self, scope):
        root = Path(settings.ERP_PRIVATE_ROOT) / scope["nonce"]
        path = root / (str(self.id)+".pdf")
        if root.is_symlink() or path.is_symlink():
            raise Http404
        try:
            data = path.read_bytes()
        except OSError:
            raise Http404 from None
        if not data.startswith(b"%PDF-") or sha256(data).hexdigest() != self.digest:
            raise Http404
        return data


def originals(s):
    files = {s["original"]: Asset(UUID(s["original"]), s["digest"], "أصل الفاتورة")}
    facts = s["facts"]
    if s["profile"] == "direct":
        files[facts["purchase"]] = Asset(UUID(facts["purchase"]), facts["purchase_digest"],
                                          "مستند الشراء المباشر")
    for row in facts["rows"]:
        for receipt in row["receipts"]:
            label = "نسخة اختبار من سجل القبول" if s["profile"] == "service" else "محضر"
            key = receipt["receipt"]
            files[key] = Asset(UUID(key), receipt["digest"], label+" "+receipt["reference"])
    return list(files.values())


def read(request, project_id, invoice):
    s = request.ci_scope
    if (str(project_id), str(invoice)) != (s["project"], s["invoice"]):
        raise Http404
    with connection.cursor() as cur:
        cur.execute("SELECT ci.read_scope(%s::jsonb,%s)", [json.dumps(s), request.user.pk])
        raw = cur.fetchone()[0]
    if not raw:
        raise Http404
    return json.loads(raw) if isinstance(raw, str) else raw


def verify(s):
    for asset in originals(s):
        asset.load(s)
