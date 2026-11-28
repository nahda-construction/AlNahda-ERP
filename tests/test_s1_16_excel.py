from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.access_control.models import ProjectAccess
from apps.access_control.services import grant_project_access, revoke_project_access
from apps.projects.models import Project, WorkNode
from apps.test_transactions import excel
from apps.test_transactions.models import Attachment, TestTransaction, TestTransactionLine
from apps.test_transactions.services import approve_transaction

from .test_s1_05_http import PDF_A, TEST_HASHERS, access_permission, make_employee, make_grantor, transaction_url


TYPE_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
INTERNAL_HOST = "staff.s116.test"
OWNER_HOST = "owner.s116.test"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


class Workbook:
    def __init__(self, content):
        with ZipFile(BytesIO(content)) as archive:
            self.names = archive.namelist()
            self.book = ElementTree.fromstring(archive.read("xl/workbook.xml"))
            self.sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            styles = ElementTree.fromstring(archive.read("xl/styles.xml"))
            self.relations = [
                relation
                for name in self.names if name.endswith(".rels")
                for relation in ElementTree.fromstring(archive.read(name))
            ]
            self.strings = []
            if "xl/sharedStrings.xml" in self.names:
                strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
                self.strings = [self.text_nodes(item) for item in strings]
        self.cells = {cell.attrib["r"]: cell for cell in self.sheet.findall("m:sheetData/m:row/m:c", NS)}
        self.formats = {
            "0": "General", "2": "0.00",
            **{fmt.attrib["numFmtId"]: fmt.attrib["formatCode"] for fmt in styles.findall("m:numFmts/m:numFmt", NS)},
        }
        self.cell_styles = styles.findall("m:cellXfs/m:xf", NS)

    @staticmethod
    def text_nodes(node):
        return "".join(text.text or "" for text in node.findall(".//m:t", NS))

    def value(self, reference):
        cell = self.cells[reference]
        kind = cell.get("t", "n")
        value = cell.findtext("m:v", namespaces=NS)
        if kind == "s":
            return "text", self.strings[int(value)]
        if kind == "inlineStr":
            return "text", self.text_nodes(cell)
        if kind == "n":
            return "number", Decimal(value)
        return kind, value

    def cell_style(self, reference):
        return self.cell_styles[int(self.cells[reference].get("s", "0"))]

    def display_format(self, reference):
        return self.formats[self.cell_style(reference).attrib["numFmtId"]]


@override_settings(
    PASSWORD_HASHERS=TEST_HASHERS,
    ALLOWED_HOSTS=[INTERNAL_HOST, OWNER_HOST],
    ERP_INTERNAL_HOSTS=(INTERNAL_HOST,),
    ERP_OWNER_HOSTS=(OWNER_HOST,),
)
class ExcelExportTests(TestCase):
    fixtures = ["s1_03_demo"]

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.get(code="DEMO-A")
        cls.other_project = Project.objects.get(code="DEMO-B")
        cls.node = WorkNode.objects.get(project=cls.project, code="A-ITEM")
        cls.operator = make_employee("excel-operator")
        cls.reader = make_employee("excel-reader")
        cls.print_reader = make_employee("excel-print-reader")
        cls.other_operator = make_employee("excel-other-operator")
        cls.manager = make_employee("excel-manager")
        cls.outsider = get_user_model().objects.create_user("excel-simulated-owner")
        cls.grantor = make_grantor()
        cls.print_reader.user_permissions.add(access_permission("print_test_document"))
        cls.operator_membership = grant_project_access(
            actor=cls.grantor, user=cls.operator, project=cls.project, role=ProjectAccess.Role.OPERATOR,
        )
        for actor, project, role in (
            (cls.reader, cls.project, ProjectAccess.Role.VIEWER),
            (cls.print_reader, cls.project, ProjectAccess.Role.VIEWER),
            (cls.other_operator, cls.other_project, ProjectAccess.Role.OPERATOR),
            (cls.manager, cls.project, ProjectAccess.Role.MANAGER),
        ):
            grant_project_access(actor=cls.grantor, user=actor, project=project, role=role)

        cls.literal_title = "=1+2"
        cls.descriptions = ("+1+2", "-3+8", "@SUM(1,2)", "https://outside.invalid/مرجع-عربي")
        cls.draft = TestTransaction.objects.create(project=cls.project, created_by=cls.operator, title=cls.literal_title)
        cls.attachment = Attachment.objects.create(
            project=cls.project, transaction=cls.draft, uploaded_by=cls.operator,
            storage_key=f"{uuid4().hex}.pdf", original_name="unlisted-synthetic-attachment.pdf",
            media_type="application/pdf", size_bytes=len(PDF_A), sha256=sha256(PDF_A).hexdigest(),
        )
        entries = (
            ("1.0000", "1.0050", "1.01"),
            ("1.0000", "1.0050", "1.01"),
            ("1.2345", "2.3456", "2.90"),
            ("0.0001", "0.0000", "0.00"),
        )
        # Persist the rows in a different order to exercise the stored line numbering.
        for index in (3, 1, 4, 2):
            qty, price, amount = entries[index - 1]
            TestTransactionLine.objects.create(
                transaction=cls.draft, project=cls.project, work_node=cls.node, line_no=index,
                description=cls.descriptions[index - 1], qty=Decimal(qty),
                unit_price=Decimal(price), amount=Decimal(amount),
            )

        approved = TestTransaction.objects.create(
            project=cls.project, created_by=cls.operator, title="عينة معتمدة",
        )
        TestTransactionLine.objects.create(
            transaction=approved, project=cls.project, work_node=cls.node, line_no=1,
            description="سطر معتمد", qty=Decimal("1"), unit_price=Decimal("9.50"), amount=Decimal("9.50"),
        )
        cls.approved = approve_transaction(actor=cls.manager, project_id=cls.project.pk, transaction_id=approved.pk)
        cls.cancelled = TestTransaction.objects.create(
            project=cls.project, created_by=cls.operator, title="عينة ملغاة",
            status=TestTransaction.Status.CANCELLED, cancelled_by=cls.manager,
            cancelled_at=timezone.now(), cancel_reason="إلغاء اصطناعي للاختبار",
        )

    def browser(self, actor=None, *, host=INTERNAL_HOST):
        client = Client(HTTP_HOST=host)
        if actor is not None:
            client.force_login(actor)
        return client

    def export_url(self, document, *, project=None):
        return transaction_url("export_excel", (project or self.project).pk, document.pk)

    def assert_workbook(self, response, document):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], TYPE_XLSX)
        self.assertEqual(response.headers["Content-Disposition"], f'attachment; filename="{document.document_no}.xlsx"')
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        return Workbook(response.content)

    def assert_no_file(self, response, expected_status, *, export_route=True):
        self.assertEqual(response.status_code, expected_status)
        if export_route:
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertNotIn("Content-Disposition", response.headers)
        self.assertNotEqual(response.headers.get("Content-Type"), TYPE_XLSX)
        self.assertFalse(response.content.startswith(b"PK"))
        self.assertNotIn(self.draft.document_no.encode(), response.content)
        self.assertNotIn(self.attachment.storage_key.encode(), response.content)

    def new_amounts(self, *amounts, unit_price="1.0000"):
        document = TestTransaction.objects.create(
            project=self.project, created_by=self.operator, title="معاملة دقة اختبارية",
        )
        for index, amount in enumerate(amounts, start=1):
            TestTransactionLine.objects.create(
                transaction=document, project=self.project, work_node=self.node, line_no=index,
                description="قيمة اصطناعية مخزّنة", qty=Decimal("2.0000"),
                unit_price=Decimal(unit_price), amount=Decimal(amount),
            )
        return document

    def test_workbook_has_single_rtl_sheet_frozen_arabic_headings_and_numeric_amounts(self):
        browser = self.browser(self.operator)
        url = self.export_url(self.draft)
        detail = transaction_url("detail", self.project.pk, self.draft.pk)
        self.assertContains(browser.get(detail), url)
        workbook = self.assert_workbook(browser.get(url, {"status": "APPROVED", "total": "999.99"}), self.draft)

        self.assertEqual([sheet.attrib["name"] for sheet in workbook.book.findall("m:sheets/m:sheet", NS)], [
            "معاملة اختبار",
        ])
        view = workbook.sheet.find("m:sheetViews/m:sheetView", NS)
        self.assertEqual(view.attrib["rightToLeft"], "1")
        self.assertEqual(view.attrib["workbookViewId"], "0")
        for reference in ("A1", "B1", "A6", "E6", "A7", "B7", "D11"):
            alignment = workbook.cell_style(reference).find("m:alignment", NS)
            self.assertEqual((alignment.get("horizontal"), alignment.get("readingOrder")), ("right", "2"))
        reference_alignment = workbook.cell_style("B2").find("m:alignment", NS)
        self.assertEqual(
            (reference_alignment.get("horizontal"), reference_alignment.get("readingOrder")), ("right", "1"),
        )
        self.assertIsNone(workbook.cell_style("E7").find("m:alignment", NS))
        pane = view.find("m:pane", NS)
        self.assertEqual((pane.get("state"), pane.get("ySplit")), ("frozen", "6"))
        columns = workbook.sheet.findall("m:cols/m:col", NS)
        self.assertGreaterEqual(len(columns), 1)
        self.assertEqual(
            {index for column in columns for index in range(int(column.attrib["min"]), int(column.attrib["max"]) + 1)},
            {1, 2, 3, 4, 5},
        )
        for index, (heading, text) in enumerate((
            ("العنوان", self.literal_title), ("المرجع", self.draft.document_no),
            ("المشروع", self.project.name), ("الحالة", "مسودة"),
        ), start=1):
            self.assertEqual(workbook.value(f"A{index}"), ("text", heading))
            self.assertEqual(workbook.value(f"B{index}"), ("text", text))
        for column, heading in zip("ABCDE", ("البند أو النشاط", "الوصف", "الكمية", "سعر الوحدة", "المبلغ"), strict=True):
            self.assertEqual(workbook.value(f"{column}6"), ("text", heading))

        entries = (
            ("1.0000", "1.0050", "1.01"), ("1.0000", "1.0050", "1.01"),
            ("1.2345", "2.3456", "2.90"), ("0.0001", "0.0000", "0.00"),
        )
        for row, (description, numbers) in enumerate(zip(self.descriptions, entries, strict=True), start=7):
            self.assertEqual(workbook.value(f"A{row}"), ("text", self.node.name))
            self.assertEqual(workbook.value(f"B{row}"), ("text", description))
            for column, number in zip("CDE", numbers, strict=True):
                reference = f"{column}{row}"
                self.assertEqual(workbook.value(reference), ("number", Decimal(number)))
                self.assertEqual(workbook.display_format(reference), "0.00" if column == "E" else "0.0000")
        self.assertEqual(workbook.value("D11"), ("text", "الإجمالي"))
        self.assertEqual(workbook.value("E11"), ("number", Decimal("4.92")))
        self.assertEqual(workbook.display_format("E11"), "0.00")
        self.assertEqual(sum(workbook.value(f"E{row}")[1] for row in range(7, 11)), Decimal("4.92"))

        self.assertIsNone(workbook.sheet.find(".//m:f", NS))
        self.assertIsNone(workbook.sheet.find("m:hyperlinks", NS))
        self.assertFalse(any(relation.get("TargetMode") == "External" for relation in workbook.relations))
        self.assertFalse(any("vbaproject" in name.lower() or "externallinks/" in name.lower() for name in workbook.names))
        values = [str(workbook.value(reference)[1]) for reference in workbook.cells]
        for private_value in (
            str(self.project.pk), str(self.node.pk), self.operator.username, self.attachment.storage_key,
            self.attachment.original_name, self.attachment.sha256,
        ):
            self.assertFalse(any(private_value in value for value in values), private_value)

    def test_exports_stored_amount_and_fifteen_significant_digit_boundary(self):
        document = self.new_amounts("9999999999999.99")
        workbook = self.assert_workbook(self.browser(self.operator).get(self.export_url(document)), document)
        self.assertEqual(workbook.value("C7"), ("number", Decimal("2.0000")))
        self.assertEqual(workbook.value("D7"), ("number", Decimal("1.0000")))
        self.assertEqual(workbook.value("E7"), ("number", Decimal("9999999999999.99")))
        self.assertEqual(workbook.value("E8"), ("number", Decimal("9999999999999.99")))

    def test_non_significant_formatting_zeros_do_not_cause_false_rejection(self):
        document = self.new_amounts("10000000000000.00", unit_price="999999999999.0000")
        workbook = self.assert_workbook(self.browser(self.operator).get(self.export_url(document)), document)
        self.assertEqual(workbook.value("D7"), ("number", Decimal("999999999999.0000")))
        self.assertEqual(workbook.value("E7"), ("number", Decimal("10000000000000.00")))
        self.assertEqual(workbook.value("E8"), ("number", Decimal("10000000000000.00")))

    @patch("apps.test_transactions.services.print_client.render_pdf", return_value=PDF_A)
    def test_unrepresentable_cells_and_total_return_422_without_affecting_detail_or_pdf(self, render_pdf):
        browser = self.browser(self.operator)
        for reason, document in (
            ("one cell exceeds fifteen digits", self.new_amounts("99999999999999.99")),
            ("total alone exceeds fifteen digits", self.new_amounts("9999999999999.99", "0.02")),
            ("binary64 changes a fifteen-digit price at four places", self.new_amounts("1.00", unit_price="999999999999.0080")),
        ):
            with self.subTest(reason=reason):
                response = browser.get(self.export_url(document))
                self.assert_no_file(response, 422)
                self.assertRegex(response.content.decode(), r"[\u0600-\u06ff]")
                self.assertEqual(browser.get(transaction_url("detail", self.project.pk, document.pk)).status_code, 200)
                self.assertEqual(
                    browser.get(transaction_url("print", self.project.pk, document.pk)).content, PDF_A,
                )
        self.assertEqual(render_pdf.call_count, 3)

    def test_unsuitable_stored_reference_uses_fixed_safe_download_name(self):
        document = self.new_amounts("1.00")
        for reference in ("../legacy-workbook", 'legacy"\r\nX-Extra: value', "CON"):
            with self.subTest(reference=reference):
                TestTransaction.objects.filter(pk=document.pk).update(document_no=reference)
                response = self.browser(self.operator).get(self.export_url(document))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Content-Disposition"], 'attachment; filename="test-transaction.xlsx"')
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(Workbook(response.content).value("E7"), ("number", Decimal("1.00")))

    def test_workbook_close_failure_returns_plain_error_and_never_starts_download(self):
        browser = self.browser(self.operator)
        url = self.export_url(self.draft)
        with patch.object(excel.xlsxwriter.Workbook, "close", side_effect=OSError("synthetic storage error")):
            response = browser.get(url)
        self.assert_no_file(response, 500)
        self.assertRegex(response.content.decode(), r"[\u0600-\u06ff]")
        self.assertNotIn(b"synthetic storage error", response.content)
        self.assert_workbook(browser.get(url), self.draft)

    def test_print_permission_controls_link_and_approved_download(self):
        detail = transaction_url("detail", self.project.pk, self.approved.pk)
        url = self.export_url(self.approved)
        employee = self.browser(self.reader)
        self.assertNotContains(employee.get(detail), url)
        self.assert_no_file(employee.get(url), 403)

        permitted = self.browser(self.print_reader)
        self.assertContains(permitted.get(detail), url)
        workbook = self.assert_workbook(permitted.get(url, {"status": "DRAFT"}), self.approved)
        self.assertEqual(workbook.value("B4"), ("text", "معتمدة"))
        self.assertEqual(workbook.value("E7"), ("number", Decimal("9.50")))

    def test_scope_host_status_session_and_method_rejections_never_return_workbook(self):
        url = self.export_url(self.draft)
        self.assert_no_file(self.browser().get(url), 302)
        self.assert_no_file(self.browser(self.outsider).get(url), 403)
        self.assert_no_file(self.browser(self.operator, host=OWNER_HOST).get(url), 404, export_route=False)

        other = self.browser(self.other_operator)
        outside = other.get(url)
        wrong_project = other.get(self.export_url(self.draft, project=self.other_project))
        missing = other.get(transaction_url("export_excel", self.project.pk, uuid4()))
        for response in (outside, wrong_project, missing):
            self.assert_no_file(response, 404)
            self.assertEqual(response.content, missing.content)

        operator = self.browser(self.operator)
        cancelled = self.export_url(self.cancelled)
        self.assertNotContains(operator.get(transaction_url("detail", self.project.pk, self.cancelled.pk)), cancelled)
        self.assert_no_file(operator.get(cancelled, {"status": "APPROVED"}), 404)
        self.assert_no_file(operator.head(url), 405)
        self.assert_no_file(operator.post(url), 405)

    def test_permission_is_rechecked_after_employee_loads_detail_link(self):
        operator = self.browser(self.operator)
        detail = transaction_url("detail", self.project.pk, self.draft.pk)
        url = self.export_url(self.draft)
        self.assertContains(operator.get(detail), url)
        revoke_project_access(actor=self.grantor, membership_id=self.operator_membership.pk)
        self.assert_no_file(operator.get(url), 404)



@override_settings(PASSWORD_HASHERS=TEST_HASHERS, ALLOWED_HOSTS=[INTERNAL_HOST], ERP_INTERNAL_HOSTS=(INTERNAL_HOST,))
class ExcelExportSnapshotTests(TransactionTestCase):
    fixtures = ["s1_03_demo"]

    def test_export_reads_one_statement_snapshot_when_approval_commits_during_export(self):
        project = Project.objects.get(code="DEMO-A")
        node = WorkNode.objects.get(project=project, code="A-ITEM")
        manager = make_employee("excel-snapshot-manager")
        operator = make_employee("excel-snapshot-operator")
        grantor = make_grantor()
        grant_project_access(actor=grantor, user=manager, project=project, role=ProjectAccess.Role.MANAGER)
        grant_project_access(actor=grantor, user=operator, project=project, role=ProjectAccess.Role.OPERATOR)
        document = TestTransaction.objects.create(project=project, created_by=operator, title="عنوان قبل الاعتماد")
        line = TestTransactionLine.objects.create(
            transaction=document, project=project, work_node=node, line_no=1,
            description="سطر قبل الاعتماد", qty=Decimal("1.0000"),
            unit_price=Decimal("2.0000"), amount=Decimal("2.00"),
        )
        browser = Client(HTTP_HOST=INTERNAL_HOST)
        browser.force_login(operator)

        def approval_on_own_connection():
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout TO '4s'")
                        cursor.execute("SELECT pg_backend_pid()")
                        approval_pid = cursor.fetchone()[0]
                    TestTransaction.objects.filter(pk=document.pk).update(title="عنوان بعد الاعتماد")
                    TestTransactionLine.objects.filter(pk=line.pk).update(
                        description="سطر بعد الاعتماد", unit_price=Decimal("7.50"), amount=Decimal("7.50"),
                    )
                    approve_transaction(actor=manager, project_id=project.pk, transaction_id=document.pk)
                return approval_pid
            finally:
                connections.close_all()

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            export_pid = cursor.fetchone()[0]

        document_table = TestTransaction._meta.db_table
        line_table = TestTransactionLine._meta.db_table
        data_reads = []
        interleave = []
        with ThreadPoolExecutor(max_workers=1) as executor:
            def approve_after_first_document_read(execute, statement, params, many, context):
                result = execute(statement, params, many, context)
                fields = statement.partition(" FROM ")[0]
                if statement.startswith("SELECT") and line_table in fields and '"amount"' in fields:
                    data_reads.append(statement)
                if (
                    statement.startswith("SELECT")
                    and document_table in fields
                    and '"title"' in fields
                    and not interleave
                ):
                    # The first result is already materialized on one backend.
                    # Commit on the second backend before any subsequent SELECT.
                    approval_pid = executor.submit(approval_on_own_connection).result(timeout=6)
                    interleave.append((approval_pid, line_table in fields))
                return result

            with connection.execute_wrapper(approve_after_first_document_read):
                response = browser.get(transaction_url("export_excel", project.pk, document.pk))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(interleave), 1)
        approval_pid, data_read_before_commit = interleave[0]
        self.assertNotEqual(approval_pid, export_pid)
        self.assertEqual(len(data_reads), 1)
        self.assertNotIn("FOR UPDATE", data_reads[0])
        selected = data_reads[0].partition(" FROM ")[0]
        for field in ("document_no", "title", "status", "description", "line_no", "qty", "unit_price", "amount"):
            self.assertIn(f'"{field}"', selected)
        for table in (document_table, line_table, Project._meta.db_table):
            self.assertIn(table, selected)

        workbook = Workbook(response.content)
        names = ("B2", "B1", "B4", "B7", "D7", "E7", "E8")
        actual = tuple(workbook.value(cell)[1] for cell in names)
        before = (
            document.document_no, "عنوان قبل الاعتماد", "مسودة", "سطر قبل الاعتماد",
            Decimal("2.0000"), Decimal("2.00"), Decimal("2.00"),
        )
        after = (
            document.document_no, "عنوان بعد الاعتماد", "معتمدة", "سطر بعد الاعتماد",
            Decimal("7.5000"), Decimal("7.50"), Decimal("7.50"),
        )
        self.assertEqual(actual, before if data_read_before_commit else after)
        document.refresh_from_db()
        self.assertEqual(document.status, TestTransaction.Status.APPROVED)
        self.assertEqual(document.title, after[1])


class ExcelRepresentationTests(SimpleTestCase):
    def test_exporter_rejects_text_beyond_excel_limit_instead_of_truncating(self):
        with self.assertRaises(excel.ExcelRepresentationError):
            excel.build_workbook(
                reference="SYNTHETIC", title="س" * 32_768, project="مشروع", status="مسودة",
                lines=[], total=Decimal("0.00"),
            )
