# S5 synthetic staff progress draft

Test-only D01–D04 acceptance of design #62 at
`3840c9d0685613be30522976a9c4ceab46c7ee7b`. The probe runs an opt-in Django
URLConf in a dedicated loopback process. No existing ordinary, owner or
#61 trial route/settings, application models, migrations or grants change.
No office or real account/data may be used.

The PostgreSQL fixture script sets up isolated actors, projects, items,
named assignments, demo source evidence and its own drafts. A restricted
login gets only three explicit fixture operations, never a source or draft
table grant. The login is bound to the disposable database, name, OID,
and loopback role; the test web process creates signed fixture sessions.
On each read or write, the current named assignment, active engineer and
open item must match the URL project/item; details also match the author
and same draft identity. Writes lock the fixture eligibility before saving.
The server captures project/item labels at creation; reference labels are
not read back dynamically from later item edits.

The blank Arabic RTL form accepts date interval, title (1–120 characters)
and plain note (1–2000); date bounds are not financial periods. The work
exists only as DRAFT, with no review, publication, estimates, owners,
uploads, effects, stock or financial path. Same-period drafts are allowed.
The probe uses redirect-after-create and does not claim request idempotency:
a successful separately submitted valid POST creates a new draft.
No release or acceptance of FIN/SEC is part of this test.

Use a freshly created empty `erp_staff_draft_<12 lowercase hex>` database
in a disposable dedicated PostgreSQL 18 cluster on 127.0.0.1:5432. Provide its
local fixture owner's credentials (not the web runtime’s credentials), the
project Python dependencies and Playwright Chromium:

```sh
STAFF_DRAFT_QA_DB=<fresh fixture name> STAFF_DRAFT_SETUP_USER=<fixture owner> \
STAFF_DRAFT_SETUP_PASSWORD=<fixture password> FLOW_CHROMIUM=/path/to/chromium \
python -m tests.staff_progress_browser
```

The test creates the fixture tables and temporary role, and shuts down
its web processes. Destroy the entire disposable cluster afterward. The
existing application is only started to check its unchanged host boundaries;
no PostgreSQL backend is provided to that baseline launch.
