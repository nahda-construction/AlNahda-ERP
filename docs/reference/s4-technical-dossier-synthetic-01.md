# S4-TECHNICAL-DOSSIER-SYNTHETIC-01

Read-only internal S4 trial. It explicitly pairs one synthetic #51 quantity
assignment and one unrelated #53 stage-reference assignment in the same
project, using the named engineer present on both assignments plus their
active underlying project access. The sources may point to different
execution items. The report does not imply the sources correspond, merge
records, check a document's authenticity, or claim completion, a percentage,
valuation, approval, payment, publication or any owner-facing feature.

Only the dedicated signed loopback reader offers the dossier. The manifest
binds the exact project, assignment pair, named employee, PostgreSQL database
OID/name, port and restricted runtime role. The route is GET/HEAD only;
the SQL reader independently checks entitlement and returns no other project.
The test runtime has no table grants for sources and no writer function
grants. Ordinary and owner routes are unchanged.

For the reproducible browser test use a new uniquely named
`erp_technical_history_<12 lowercase hex>` database in a dedicated disposable
PostgreSQL 18 loopback cluster. Use the local database owner only for setup,
install project dependencies/Playwright and run migrations. Then run:

```sh
python -m tests.technical_dossier_browser
```

Set `FLOW_CHROMIUM` to use a supplied Chromium binary. The harness creates #51
and #53 sources through their real browser forms, with separate signed roles
and guarded disposable database name rotations preserving the OID and original
source rows. It checks the read-only report with 20 m² verified and 15 m²
pending, then 35 m² after the new quantity check. The stage's definitive
fact is only «تمت مراجعة مرجع دليل المرحلة فنيًا». Scope and cross-project
negative tests return no source details. Reloads neither modify any technical
source nor create financial or stock data.

There is no stored dossier history to backfill or unwind. Disable by shutting
down the dedicated opt-in reader; migration 0005 removes only that reader
function. Never run this test on an office, shared, or live database.
