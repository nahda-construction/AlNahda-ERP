"""Synthetic database commissioning and native checks for exact current guard."""
from playwright.sync_api import expect
from psycopg import Error


def verify_pointer_permissions(runtime_connection, db, role, password, key_a, key_b):
    with runtime_connection(db, role, password) as runtime:
        assert runtime.execute("""
            SELECT has_table_privilege(current_user,'public.progress_owner_series','SELECT,INSERT,UPDATE,DELETE'),
                   has_table_privilege(current_user,'public.progress_owner_series_version','SELECT,INSERT,UPDATE,DELETE'),
                   has_function_privilege(current_user,'public.progress_owner_anchor_original()','EXECUTE')
        """).fetchone() == (False, False, False)
    try:
        with runtime_connection(db, db["USER"], db["PASSWORD"]) as setup:
            setup.execute("UPDATE public.progress_owner_series SET current_projection_id=%s WHERE id=%s", (key_b,key_a))
    except Error as exc:
        assert exc.sqlstate=="23503" and exc.diag.constraint_name=="progress_owner_current_exact_series"
    else:
        raise AssertionError("Cross-series pointer should be rejected")


def fetch(page, path):
    return page.evaluate("""async path => {
        const r = await fetch(path);
        return [r.status,r.headers.get('cache-control'),r.headers.get('content-disposition'),
                r.headers.get('content-type')];
    }""", path)


def verify_current(browser_page, other_page, origin, own, other, image_path, post_note, payload,
                   set_current, receipt_id, expected_title):
    assert browser_page.goto(origin + "/reports/").status == 200
    expect(browser_page.get_by_role("link",name=expected_title)).to_be_visible()
    assert browser_page.goto(origin + own).status == 200
    expect(browser_page.locator("#report_attachments a")).to_have_attribute("href",image_path)
    for route, mimetype in (
        (image_path,"image/png"), (own+"pdf/","application/pdf"),
        (own+"xlsx/","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ):
        status,cache,filename,content_type = fetch(browser_page,route)
        assert status==200 and "no-store" in cache and filename and content_type==mimetype
    result=post_note(browser_page,own+"note/",payload)
    assert result[0]==200 and result[2]==receipt_id

    # Privileged fixture commissioning only: no app operation can clear this pointer.
    set_current(False)
    try:
        assert browser_page.goto(origin + "/reports/").status==200
        assert expected_title not in browser_page.content() and own not in browser_page.content()
        assert other_page.goto(origin+other).status==200
        for route in (own, image_path, own+"pdf/", own+"xlsx/"):
            status,cache,filename,_=fetch(browser_page,route)
            assert status==404 and "no-store" in cache and filename is None
        failure=post_note(browser_page,own+"note/",payload)
        assert failure[0]==404 and "no-store" in failure[1] and failure[2] is None
    finally:
        set_current(True)
    assert browser_page.goto(origin+own).status==200
