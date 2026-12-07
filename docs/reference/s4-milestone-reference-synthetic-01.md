# S4-MILESTONE-REFERENCE-SYNTHETIC-01

A separate opt-in synthetic S4 lane for a predefined lump-sum subcontract
stage, G2 / SRS-030–033. A setup-only assignment pins one named synthetic
stage code and version, one active leaf ITEM and one project, and separately
names a project OPERATOR and an engineer with active underlying VIEWER
access. A generic role has no access to this action. There is no operational
assignment, stage creation, financial approval, valuation, payment, cost,
stock, material settlement, owner claim or recognized completion.

The only business input from the named recorder is an existing documentary
reference. The app preserves the reference, authenticated recorder and time,
and its snapshot UUID. The named engineer can review that exact immutable
UUID and version. The resulting status is «تمت مراجعة مرجع دليل المرحلة فنيًا»,
not confirmation that the document is authentic, work done, or money due.
The UI and database do not calculate any amount, quantity, percent, weight or
commercial status. Exact retries of either action refer to the original UUID;
differently keyed or altered requests cannot overwrite the witnesses.

Use a dedicated local PostgreSQL 18 loopback cluster. Seed only through the
script below in a fresh `erp_milestone_ref_<12 lowercase hex>` database.
Install repo dependencies plus Playwright/Chromium; use `FLOW_CHROMIUM`
to point at the browser executable if needed. Run the migrations, then:

```sh
MILESTONE_REFERENCE_CASE=save python -m tests.milestone_reference_browser
```

Repeat with `MILESTONE_REFERENCE_CASE=concurrent` in a separate fresh database.
The harness exercises blank-form record, real browser review, deliberately
overlapping requests observed at PostgreSQL for both actions, renamed/wrong
version, wrong UUID and wrong scope/actor, reference changes, and zero
financial, stock, or measurement side effects.

Keep the isolated service off to disable the feature. Migration 0004 may be
removed only with empty history and refuses to remove saved references. Do not
use either the test runtime or fixture on an office/shared database.
