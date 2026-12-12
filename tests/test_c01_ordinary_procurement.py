from uuid import uuid4

from django.db import connection, connections
from django.test import TestCase
from django.urls import Resolver404, resolve

from apps.purchasing.staging_procurement.views import presentation


class OrdinarySettings(TestCase):
    def test_no_writer_installation(self):
        self.assertNotIn("procurement", connections)
        with connection.cursor() as cur:
            cur.execute("SELECT to_regnamespace('p11'),to_regrole('p11_web')")
            self.assertEqual(cur.fetchone(), (None, None))
        with self.assertRaises(Resolver404):
            resolve(f"/employees/projects/{uuid4()}/procurement/{uuid4()}/")

    def test_old_offers_do_not_count_after_return(self):
        doc = dict(id=str(uuid4()), route="FORMAL", actions=["approve"], version=str(uuid4()),
                   supplier1="a", vendor1="One", vendor2="Two",
                   events=[dict(action="submit",data={"quantity":"100"}),
                           dict(action="quote",data={"supplier":"a","price":"5"}),
                           dict(action="quote",data={"supplier":"b","price":"6"}),
                           dict(action="return",data={"reason":"change"}),
                           dict(action="submit",data={"quantity":"90"})])
        view = presentation(doc, 1)
        self.assertFalse(view["offers"])
        self.assertNotIn("approve", view["commands"])
