# S5-OWNER-CLAIM-EVIDENCE-01 — staff Staging only

Workflow §§5.2–5.3 and CTR‑D03 distinguish potential source evidence from
entitlement, amount, approval and disclosure. The sole action in this
fixture records a previously registered synthetic source as **قيد مراجعة
الأدلة**. It is not a claim draft, movement of entitlement, financial review
or evidence approval. The project / owner contract / commissioned component /
exact configured revision are existing references. "APPROVED" on the fixture
revision is test setup, not a rule for proving enforceability, signature,
contract version at the document date, or holder authority in production.
A cost-type source in one synthetic project and a measurement-type source in
the unit-price component of a mixed synthetic contract exercise independent
scopes. No pricing, quantity, fee rate, tax, amount, monetary calculation,
owner serialization, notification, or change to existing enums is involved.

Opt-in through `ERP_STAGING_CLAIM_EVIDENCE=1` in Django's Staging profile only:
literal staff-progress.localhost HTTPS and PostgreSQL 18 on loopback,
manifest signed for exact disposable database OID, name and restricted role.
That role gets auth/session access and EXECUTE of only two evidence routines,
no contract/source/evidence table access. A source is listed or allowed only
when its explicit registered project/revision/component tuple matches a named
active employee scope, current underlying project access, and existing
commissioned contract identities. The SQL write locks the entitlement and
relevant referenced rows before rechecking. One record per source and named
scope retains an allowlisted identity snapshot, source type/date, recorder via
the immutable scope and recorded time. Replaying the identical selection
returns the original UUID, not another record.

Run `python -m tests.staging_claim_evidence_browser` against a clean migrated
`erp_claim_stage_<12 hex>` database on loopback, using the same local
Chromium binary convention as the Staging progress harness. The fixture
creates both source rows without pre-seeding any evidence, and proves
staff browser record/reload/fresh-login and zero original/stock/ledger
changes. It includes other project, wrong or ungranted component, wrong
and uncommissioned revisions, absent source, ordinary project-only operator,
owner host/account, CSRF, same-session scope revocation, and disabled profile.
The retry exercised is sequential, not a measured browser race.

Rollback: turn off the Staging opt-in and keep the recorded rows. The
protective SQL migration can be downgraded/reapplied while empty only; it
refuses downgrade when evidence exists. Do not infer live configuration or
enrollment procedures from this QA harness.
