# S4-TECHNICAL-HISTORY-SYNTHETIC-01

A separate opt-in sandbox for G2 S4 / SRS-030–034. It uses the commissioned
synthetic labor-only unit-price assignment's active leaf ITEM, project,
named workers, unit and 100 m² cap. The older single-measurement UI and its
assumed prior scalar are unchanged; the new lane never reads that scalar as
history. There is no real subcontract award or valuation, price, correction,
payment, financial approval, material, stock, payable or other accounting effect.

An operator records actual synthetic technical measurements and a separately
named engineer with active fixture VIEWER access checks exact snapshot IDs.
A generic role is insufficient. Quantities are Decimal, and the measured and
checked rows are immutable. One next snapshot may be outstanding; there is
no overwrite. The second snapshot must name the previously checked first
snapshot; old exact requests replay against their own original ID even
after advancing. A new or changed request cannot adopt a reference or
replace a witness.

| State | Newly measured | Technically checked cumulative |
| --- | ---: | ---: |
| Blank fixture | — | 0 m² |
| First waiting | 20 m² | 0 m² |
| First checked | 20 m² checked | 20 m² |
| Second waiting | 15 m² | 20 m² |
| Second checked | 15 m² checked | 35 m² |

Use a fresh dedicated PostgreSQL 18 loopback cluster and a new
`erp_technical_history_<12 lowercase hex>` database for each case. Use owner
credentials only for isolated setup, run `python manage.py migrate --noinput`,
then run `TECH_HISTORY_CASE=save python -m tests.technical_history_browser`.
Repeat on a new database with `TECH_HISTORY_CASE=concurrent` for overlapping
same-request recording/checking. Set `FLOW_CHROMIUM` if using a specific browser.
The test checks both forms, pending and cumulative displays, wrong or unreviewed
predecessor, limit, prior reference, stale exact snapshot, wrong-role/outside
project and absence of any financial/stock or legacy #50 measurement writes.

Shut down the isolated runtime to disable it. Schema removal is permitted
only with empty synthetic history and refuses any existing measurement record.
Never point this synthetic test at an office or shared database.
