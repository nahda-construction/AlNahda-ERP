# S2-PURCH-SERVICE-RECEIPT-INVOICE-READINESS-01

Synthetic integration test only. The service acceptance recorder from #46 and the
invoice workflow from #44 remain separate applications. No route, grant,
migration, or business rule changes are required. This does not test live
operation, certification or signature validation, multiple receipts, or posting.

## Result matrix

| Scenario | Purchased | Received | Accepted | Rejected | Received/pending | Billed | Saved status | Allocated |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| cap | 100 | 50 | 40 | 10 | 0 | 40 | READY / MATCHED | 40 against original receipt line |
| over | 100 | 50 | 40 | 10 | 0 | 41 | HOLD / ACCEPTED_QUANTITY | 0 |
| pending | 100 | 50 | 30 | 10 | 10 | 31 | HOLD / ACCEPTED_QUANTITY | 0 |

Each row starts in a separate, fresh database with no receipt or invoice.
All three start in the real Chromium recorder as the named project operator.
After saving, its process and database sessions are closed and its role dropped.
The harness verifies ownership, loopback endpoint and database OID, renames
the **same** disposable database to the invoice policy prefix, and verifies that
the original receipt, line, recorder witness, timestamp, request key and digest
are unchanged. It does not copy or reissue any receipt. A new restricted login
and signed manifest activate one synthetic project policy in the invoice app.

The operator then fills a blank invoice and selects the sole offered receipt.
READY/HOLD is shown to the operator and in the manager's review queue. The
manager has no accounting posting entitlement; the runtime lacks PostgreSQL
posting, legacy approve-only, and recorder execution rights. No posting is
invoked. A positive readiness evaluation writes the normal nonfinancial
matching allocation; for both HOLDs it writes only the rejection decision, not
an allocation. The harness asserts zero approval, journal, ledger, AP movement,
posting receipt/intent, service-accrual, stock and costing effects.

## Reproduce

Use only a dedicated disposable PostgreSQL 18 cluster on 127.0.0.1 with the
repository dependencies plus Playwright/Chromium. Configure the local database
owner credentials/port as in the other synthetic browser harnesses. For each
scenario, create a **new** database named `erp_service_receipt_<12 lowercase hex>`,
then run from the repository root:

```sh
export POSTGRES_HOST=127.0.0.1
export POSTGRES_DB=erp_service_receipt_<12 lowercase hex>
python manage.py migrate --noinput
RECEIPT_READINESS_CASE=cap python -m tests.service_receipt_invoice_readiness_browser
```

Replace the placeholder with a concrete name; repeat with a different suffix
and `RECEIPT_READINESS_CASE=over` or `pending`. Optionally set `FLOW_CHROMIUM` to
the test Chromium executable. The successful run prints the database OID and
receipt/line/witness identifiers for the two-phase assertion. The renamed
database and phase-two role exist only in the disposable local cluster;
destroy that cluster after the run. Never point this test at an office or
shared database.
