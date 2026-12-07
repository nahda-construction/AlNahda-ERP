# Integrated synthetic staging progress drafts

The real Django staging app exposes «مسوداتي», creation and detail under
`/employees/progress/`, but only in an explicitly commissioned synthetic
profile. The feature is off in ordinary settings and staging defaults.
The separate owner URLConf is unchanged and never includes these routes.
No release or production operations, review, submission, publication,
attachments, money or claim generation are authorized here.

Use the regular employee login/logout, not the #66 fixture session. A named
active assignment alongside an active employee and leaf execution item
is required for all reads/writes; general employee/OPERATOR does not grant
this lane. The limited role cannot directly read/write any source or draft
table. Saving records the selected project/item labels as an immutable
snapshot with date range and plain-text content. 'DRAFT' is the only state.
There is no update/delete/approval/publication path and no automated
relationship to technical measurements or #61. Separately submitted
valid saves can create separate drafts even with the same reporting period.

To reproduce use a fresh PostgreSQL 18 loopback database
`erp_progress_stage_<12 lowercase hex>` in a disposable local cluster on
5432, with the project's Python dependencies, Playwright Chromium and
OpenSSL. Provide that database's fixture owner credentials only to the test
runner; run ordinary migrations, then:

```sh
FLOW_CHROMIUM=/path/to/chromium python -m tests.staging_progress_browser
```

The harness creates random synthetic credentials/fixtures, then a distinct
restricted runtime role and signed database OID scope. The local TLS front
end runs Django's actual `config.staging_settings` and original URLs. It
simulates the trusted reverse proxy on loopback while never trusting
forwarding headers from the browser. This checks the ordinary login, native
logout and relogin, restored detail/identity, protected project/item/actor,
revocation, owner/default-off routes, and unchanged existing technical
evidence and financial/stock counts. Do not use this for a live staging
deployment or on an office/shared database.

The additive migration installs inactive tables and scoped SQL even when the
route is off; it does not give the normal runtime access or activate any
route. The safe functional rollback is disabling the staging opt-in, which
preserves those draft rows. Removing the new schema is refused if recorded
draft history would be erased. No prior migration or role policy is modified.
