# S2-FIN-STMT-PREVIEW-01 — read-only fictitious statement preview

This is arithmetic on two bundled synthetic CSV strings, not bank
integration, reconciliation, opening balance import, payment or posting.
SRS‑047/051 and the accounting/treasury gates remain separate. The opening
and declared closing labels refer only to the source fixture, not an ERP
account/balance. A discrepancy is not an imported value and creates no record.
There are no bank/account/IBAN data, file chooser, upload or mutable sample.

The feature is off normally and only available on the signed HTTPS loopback
staff Staging profile with exact disposable PostgreSQL 18 database name,
OID and restricted role. Explicit short-lived server-signed fixture
admission names one Django account and DEMO-A's exact synthetic project UUID;
both are matched on each request, and the account must currently be an active
employee. This is not general accountant RBAC or a real account/project
mapping. Generic project access (even a same-project manager) is insufficient.
The runtime needs only the fixture's normal login/session reads/writes and a
database identity read, not any project/financial table privilege. Removing
the employer group denies the existing same session. No shared permissions or
schema are changed.

For each whitelisted fixture, validate the exact header/shape, exact statement
and project identity, inclusive ISO date window and row dates, EGP on the
statement and each movement, unique canonical row identifier, allowed
direction, and exact two-digit cents. Positive CREDIT values add, positive
DEBIT amounts subtract; pre-signed/zero/ambiguous movements and duplicate,
malformed, mixed-currency or out-of-window rows hold the complete preview.
The view preserves source order, does not sort by date, and labels the two
samples as arithmetically consistent or mismatched. Controlled malformed
inputs are exercised only directly by unit tests, not published as app data.

On an empty disposable PG18 loopback database named erp_stmt_stage with its
12-hex fixture suffix, run tests.staging_statement_preview_browser via
Python's module runner and the local Chromium. Run
tests.test_s2_fin_statement_preview with unittest for strict parser tests.
Browser proves exact 1000.20 + 40.00 - 10.25 = 1029.95, original order,
declared 1029.96 mismatch, absent form/file input, rejection of POST, unknown
sample, wrong request scope/owner/peer/anonymous/revoked and default OFF.
PG observations verify unchanged GL/AP/cost/stock data. No financial
acceptance, FIN completion or live eligibility is implied.
