# S2-DIRECT-SERVICE-SOURCE-CHAIN-01

Test and runbook only. Prove in real Chromium that the original browser-recorded
direct purchase proof survives through the service acceptance recorder and into
invoice readiness. This does not join production apps or widen grants. It does
not approve, post, create a real order, attest a source document's authenticity,
or cover multiple receipts.

The tests start with an empty disposable PostgreSQL 18 database and seed only
the synthetic project's dictionary, participants, fixture entitlements and finance
configuration. The operator records an existing purchase reference from a blank
screen (100 service units at EGP 12.5000). The same purchase header, line and
original immutable actor/time/request witness are retained in later phases. Three
separate restricted logins and signed manifests are used; the previous app and
sessions stop and its role is retired before changing the test database name.
The database OID does not change. No purchase or receipt is copied or recreated.

Next a blank service recorder form records 50 received, 40 accepted, 10 rejected.
The invoice operator selects that specific original receipt in a blank invoice;
the reviewer observes READY or HOLD in its queue without an approval/posting
function grant or button. Results expected:

| Case | Invoiced | Result | Matching allocation |
| --- | ---: | --- | --- |
| cap | 40 | READY / MATCHED | 40 tied to the preserved receipt line |
| over | 41 | HOLD / ACCEPTED_QUANTITY | none |

Each case uses its own fresh database. No approval, journal, ledger/AP, posting
intent/receipt, stock, service-accrual or cost effect occurs. The READY allocation
is a normal **nonfinancial** write.

Reproduce with the project's dependencies plus Playwright/Chromium and a
dedicated PostgreSQL 18 cluster on 127.0.0.1. For each case create a fresh
`erp_direct_purchase_<12 lowercase hex>` database, configure the local owner
credentials, and run (with the real name in place of the placeholder):

```sh
export POSTGRES_HOST=127.0.0.1
export POSTGRES_DB=erp_direct_purchase_<12 lowercase hex>
python manage.py migrate --noinput
PURCHASE_TO_INVOICE_CASE=cap python -m tests.direct_service_source_chain_browser
```

Repeat independently with `PURCHASE_TO_INVOICE_CASE=over`. Optionally set
`FLOW_CHROMIUM` to the test executable. Printed proof includes the retained
database OID and source witness identities. Destroy the disposable cluster
after the tests. Do not use an office or shared database.
