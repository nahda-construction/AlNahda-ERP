# S2-FIN-EXPENSE-EVIDENCE-01 — synthetic administrative evidence only

G2 2A Sprint 2, SRS‑045 and FIN‑3 support testing this internal document,
justification and administrative approval. SRS‑047 and FIN‑4 govern the
separate future cheque/cash movement lane. This is not full UAT‑REC‑09
(advance, evidence, settlement/refund); it tests only the document/control
component. A fictional supporting reference is not a real uploaded
attachment, authentication or tax proof. No paid/unpaid classification,
tax, cash/bank, ledger, payment, claim or supplier balance behavior.

Native staff creates a draft from blank with EGP exactly at two decimals or
fewer, date, synthetic project, plain reason and a fictional reference. The
explicit submission and separate named manager approval store one event each
on the unchanged version. A fresh session recovers the same UUID and fields.
The fixture separates memberships and scoped grants; it does not decide
company-wide role overlap. Exact sequential replays reuse the stored draft
or event. A new request key is not an assertion about business deduplication
of document references.

Run tests.staging_expense_evidence_browser with the signed, disposable
erp_expense_stage PostgreSQL 18 fixture and the local Staging Chromium.
Negative tests include precision (restricted DB and real browser),
foreign scope, invalid body/CSRF, revoked current session, ordinary and
inactive employee, owner host, manager before submission, and default OFF.
Database observations prove unchanged ledger, stock and payable records.
Disabling the Staging flag retains the evidence. An empty migration downgrade
is supported and populated vouchers forbid loss. No operation uses real data.
