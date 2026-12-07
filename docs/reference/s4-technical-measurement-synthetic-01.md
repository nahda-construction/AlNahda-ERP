# S4-TECHNICAL-MEASUREMENT-SYNTHETIC-01

Bounded technical precursor for G2 S4 / SRS-030–034. This is neither a
subcontract module nor a financial certificate: the synthetic assignment is
commissioned as labor-only unit-price, but there is no price, commercial
approval, claim, payable, disbursement, material, stock, or cost effect.
No real subcontract assignment or business role is issued.

The dedicated signed app is absent from ordinary ERP routes. The named
fixture project OPERATOR records one blank source-reference and measured
quantity; the independently named engineer must also hold active access
to that same project (VIEWER in this fixture). A generic VIEWER or OPERATOR
alone cannot access or act. The measurement row is immutable. A different
snapshot cannot accept an older check; the engineer checks the specific
displayed UUID and the witness binds that UUID, actor and time. No values
from a second snapshot, no correction/return policy and no new authorization
exist elsewhere in the application.

The fixture maximum is 100 m². Its prior 20 m² is an immutable assumed input,
not a separate recorded or reviewed measurement in this test. The engineer
verifies only the new 15 m² snapshot; the UI then shows the computed technical
35 m² cumulative on that assumed prior basis. Source is an external reference,
not a file upload or certification check. The browser labels the distinction
from financial acceptance throughout.

Use only a fresh dedicated PostgreSQL 18 loopback cluster and distinct
`erp_technical_measure_<12 lowercase hex>` database per scenario. Install
the project dependencies plus Playwright/Chromium. Provide owner credentials
for disposable setup, migrate, and run:

```sh
TECH_MEASURE_CASE=save python -m tests.technical_measure_browser
```

Repeat on a fresh database with `TECH_MEASURE_CASE=concurrent` for overlapping
same-request browser recording and checking. Set `FLOW_CHROMIUM` to a Chromium executable
if needed. Tests exercise exact replay of both stage actions, stale/wrong ID,
invalid amount and precision, denied writes including opposite role and
outside project, persistent witnesses and zero downstream rows. Shut down
the isolated service to deactivate it; the migration refuses to remove
recorded history. Do not use an office or shared database.
