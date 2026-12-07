# S5 owner published report: isolated browser evidence

This is the test-only implementation of OPR-01–05 in design #60,
`c9998c5fc5804f8f5cada102387817dcd7f541fc`. It is not a deployment,
owner portal, publication, live entitlement policy, or acceptance of
FIN/SEC. No project/owner data or production access is used.

The ordinary application and owner URLConf are unmodified. The harness first
runs the existing app on loopback and checks the actual Chromium employee/
owner host separation. A different loopback process then uses only
`tests.owner_probe_settings` and the synthetic owner URLConf. Test accounts
are not production or employee-role users, and each authorized synthetic
owner has exactly their own project's per-version grants. Disabled and
employee-type synthetic accounts cannot use those test grants even when
fixture grant rows exist. Login uses a test-only signed session, and
the enabled owner account and project authorization are checked on every read.

The reader opens the fixture snapshot database through SQLite URI
`mode=ro` with `query_only`, and never receives the separate mutable source
database. Dynamic fixture preparation and grant changes happen in the
offline harness, never in a browser request. Byte digests are checked
before and after grouped reads, rejected writes and denied/corrected paths.
Preparation validates one same-report/same-project predecessor, uniqueness,
and immutable snapshots; V1 and V2 deliberately have the same timestamp.
The report current and history use the linear fixture chain and explicit
per-version visibility; the independent report does not expose its hidden V1.

Run from the repository root with its Python dependencies plus Playwright
and a disposable browser:

```sh
FLOW_CHROMIUM=/path/to/chromium python -m tests.owner_probe_browser
```

Omit the environment variable if using Playwright's installed Chromium.
The harness creates/removes local disposable fixtures and controls its own web
processes. A PostgreSQL connection is not required for this experiment.
Never run the probe on an office or shared service, or use actual reports,
credentials, publication or owner details in its fixture.
