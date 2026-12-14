import json
import os
from pathlib import Path

import django

if __name__ == "__main__":
    assert os.environ["DJANGO_SETTINGS_MODULE"] == "tests.c05_03.settings"
    django.setup()
    from apps.projects.models import WorkNode

    node = WorkNode.objects.get(code="CR-A")
    Path(os.environ["VALUATION_DIR"], "node").write_text(
        json.dumps(
            [
                str(node.pk),
                str(node.project_id),
                str(node.parent_id),
                node.code,
                node.name,
            ]
        )
    )
