"""Read the scoped, approved progress feed before the time cluster is destroyed."""

import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from tests.c08_02.browser import login, click, checked
from tests.c08_02.domain import raw, seal, sha


def capture(browser):
    manager = login(browser, "manager")
    manager.fill("[name=reason]", "مطابقة نطاق القراءة")
    click(manager)
    engineer = login(browser, "planner")
    for k, v in dict(
        day="2026-12-13",
        quantity="50",
        work="تنفيذ",
        crew="فريق",
        plant="رافعة",
        delivery="تأخير",
        weather="رياح",
        obstacle="تأخر النقل",
    ).items():
        engineer.fill(f"[name={k}]", v)
    click(engineer)
    reviewer = login(browser, "reviewer")
    reviewer.fill("[name=reason]", "مراجعة الأداء")
    click(reviewer)
    engineer.reload()
    for code in ("daily", "weekly", "monthly"):
        engineer.fill(f"[name={code}]", "مراجعة " + code)
    click(engineer)
    reviewer.reload()
    reviewer.fill("[name=reason]", "مراجعة المسودات")
    click(reviewer)
    manager.reload()
    manager.fill("[name=reason]", "اعتماد داخلي")
    receipt = click(manager)
    event = checked(manager, "/P/feed/").json()
    b = event["body"]
    assert event["receipt"] == receipt and event["stamp"] == seal(b)
    assert b["source"] == checked(manager, "/P/basis/").json()
    out = raw(event)
    path = Path(os.environ["DASH_DIR"], "progress")
    path.write_bytes(out)
    path.with_suffix(".sha").write_text(sha(out))
    print("Progress approval", receipt, sha(out))


if __name__ == "__main__" and __debug__:
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            executable_path=os.environ["FLOW_CHROMIUM"], args=["--no-proxy-server"]
        ) as browser,
    ):
        capture(browser)
