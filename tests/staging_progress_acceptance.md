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

## Synthetic submit → request changes extension

The earlier text describes the initial draft-only milestone. The same
commissioned profile now lets the active author submit that exact immutable
draft. An independently named reviewer, with a separate active opt-in on a
live synthetic assignment for that exact project/item, can read it after
submission and request changes with a short plain-text reason. The two
actions are append-only; stored draft content is never updated. No
resubmission, editing, approval, publication or owner access is added.
The same actor can retry an identical action only while it is still the
current state and they remain authorized.

Each restricted Staging database runtime needs separately commissioned
EXECUTE on the two new review functions; the migration does not grant
runtime access by default. The browser harness provisions that access
without direct access to draft, event, reviewer or source tables, then
checks native access, exact scope, self-review, revocation, history, and
non-effects. Disabling the opt-in is non-destructive; downgrade after
recorded review history is refused.

The synthetic acceptance uses exactly one named author and one distinct
same-item reviewer for positive requests. Named assignments are eligibility
fixtures, not a production allocation policy. Distribution to multiple
reviewers is outside this test. Do not modify a prior #68 staging role in
place: this extension requires a newly provisioned isolated fixture role
with the explicit review function grants, not an upgrade of any live access.

The native browser creates and submits three additional drafts to verify
serialized concurrent requests. The test independently observes actual
blocking sessions in PostgreSQL: revocation commits first and denies a
change request without a row; the action commits first and leaves one
event, then revocation hides access; two overlapping identical requests by
the same eligible reviewer return the same event ID and keep one row. A
conflicting reason is rejected without adding a row.

## Synthetic direct replacement after a change request

The author alone, while still assigned, may explicitly save one new DRAFT
against the original CHANGES_REQUESTED event; both the draft and its
one-to-one lineage row are saved atomically. The period, project and
execution-item snapshot come exactly from the original, not recomputed
from the current display labels. Only title and note are accepted.
Existing versions and review reasons are immutable. The replacement is
invisible to the reviewer until a new explicit submit. No approval,
publication, financial effects, or owner access is added.

Commission a fresh isolated #71 fixture runtime instead of upgrading a
previous #70 role in place: explicitly grant only the two new narrow
EXECUTE calls for replacement read/write, never direct table rights. Replaying matching normalized
title/text as the same authorized author returns the same UUID;
conflicting text returns no second draft. Each race verifies both one
lineage row and exactly one newly persisted draft UUID. The acceptance proves native
browser persistence, same-item scope, prior/changed states and actual
blocking two-connection PostgreSQL exact/conflicting races.
Disable the opt-in to preserve lineage; schema rollback with lineage
is refused. No live rollout or in-place grants.

## Synthetic technical review evidence for an exact submitted draft

SRS‑071 and SRS‑088 distinguish technical review, internal approval,
and publication. A named eligible reviewer who did not write the draft
can record one completion witness for its exact submitted UUID. This is
not a managerial or financial approval, or a prerequisite or permission
for approval/publication. Nothing appears automatically on submission.
If the existing request-for-changes operation commits first, no completion
may be recorded. If completion commits first, the unchanged
request-for-changes operation may later return the draft; the prior proof
is then historical and the current visible status is still «مطلوب تعديل».
No proof is inherited by a replacement, including after its own explicit
submission and before a reviewer records separate completion. The new scoped functions require
explicit EXECUTE on a newly commissioned isolated synthetic runtime only.
Disable the profile to preserve evidence; schema downgrade with evidence
is refused. Actual database sequencing and same-actor replay are checked
after browser-created submissions using ordinary scoped functions and
observed PostgreSQL blocking, not by concurrent browser calls.

## Synthetic internal approval of the reviewed version (S5-STAFF-PROGRESS-APPROVE-01)

SRS‑071/088 distinguish the separate technical and manager actions and the
later publication step. This demonstration uses a named active synthetic
manager grant scoped to exactly the same project/item as the immutable
submitted draft, with a person distinct from both preparer and technical
reviewer, including if either person also has an otherwise matching fixture
approval grant. The exercised slice requires present technical evidence for
this version. SUBMITTED alone is not evidence; support for cases without
technical evidence is outside the fixture, not decided as production policy.

No publishing, publication entitlement, or financial action is provided.
The existing request-for-changes operation is unchanged: a prior return
prevents approval; a subsequent return takes precedence in the UI, while
the existing internal approval remains historical only. A replacement
inherits neither technical proof nor approval; even following its own
technical review it is not internally approved without a new manager action.
The integration checks these outcomes and same-actor replay using observed
overlapping PostgreSQL transactions after real browser submissions.
The synthetic manager grants no real role. Commission a new isolated
runtime with two scoped EXECUTE grants, not broader table rights or an
in-place existing role update. Turn OFF to preserve history; rollback
is refused when a recorded approval would be lost.

## Synthetic text-only internal publication registration

SRS‑071/088 and the owner workflow's publication contract inform this
internal-only slice. A separate currently active, named publisher grant
for the exact project/item is required and is never inherited from
approval. The positive fixture uses separate accounts to demonstrate that
separation of permission; the system does not require another person.
A manager receiving both explicit grants can hold both permissions. Only an exact submitted, internally approved, not currently
returned version is eligible. The append-only snapshot is constructed
on the server from the explicitly included title and plain-text note;
the separately stored attachment manifest is exactly empty and enforced
by the database. There are no attachment selection, download, owner
paths, external publish commands, visibility/version-policy decisions,
or financial operations. Identical authorized retries reuse the record.
If changes are requested later via the existing action, display any
record as internal history only and preserve it. The fixture tests both
observed PostgreSQL orderings plus overlapping exact requests, and
native browser scope and revocation. No old grant or existing role is
expanded; commission a fresh synthetic runtime with the two explicit
functions only. Disable the synthetic profile to retain the history;
destructive downgrade after registration is refused.

## Synthetic owner-safe first-version text projection

OP-01 and OP-04, and text-only portions of OP-02/OP-06: an already
internally approved and internally recorded draft remains invisible
until the authorized synthetic publisher explicitly selects the two
owner text fields on a blank Staff form. Either field rejects an exact
match to the internal title or note. Neither is auto-copied. Staff must
select safe wording; this does not scan for sensitive content, detect
paraphrases, or establish that a manually redacted summary is safe. The two
owner-only native Django accounts can read only their own allowed
project's safe title/summary, with a separate projection UUID. The
restricted SQL contract sends only positive fields; no outside data,
financial or workflow fields, attachment links, share or download.
Matched owner-list/detail denials are generic and non-cacheable. No
claim is made about arbitrary unmatched 404s elsewhere in the application.

Requires the existing signed isolated PostgreSQL/Staging profile and a
second opt-in on the exact loopback synthetic owner host. The #68
owner URLConf was unchanged; the present slice mounts its own narrow
path in that URLConf only for isolated processing. Ordinary owner routes
remain empty. Create a fresh restricted fixture role, not an
operational grant. One first original projection per synthetic project
only. The fixture covers an unexposed replacement but does not cover
published alternatives, prior versions after V2, or automatic owner
withdrawal after return. The synthetic query conservatively excludes an
unsupported later-return state, not as a general withdrawal policy; no
post-release return case is claimed verified. Unsupported returned,
multiple or replacement cases fail closed in this fixture only; that is not a lifecycle policy
nor full OP-07/SEC acceptance. Turning off the flag preserves records;
schema removal with recorded projections is refused.

## Private synthetic PNG attachments

Only explicit selections made when creating an owner projection are
bound by this migration. The sidecar and positive text commit or roll
back together; a saved projection cannot gain or replace images later.
The prior internal record and its empty manifest are unchanged. The
fixture database accepts only three immutable checksum-pinned PNGs.
A newly scoped isolated runtime receives the selection wrapper, not direct
EXECUTE for the older text writer or table privileges. Nothing is served
from STATIC, MEDIA or an external address; there is
no file upload, general storage, or change to historical visibility.

In the opt-in local Staging browser, the owner downloads selected A-01
and B-01 from each corresponding projection and the downloaded bytes
match their fixed SHA-256. OP-03 covers an unselected A-02 known to the
test; OP-05 covers reciprocal cross-project requests and substitution
of a foreign image UUID on one's own projection. Anonymous or newly
logged-out and revoked same-session requests never receive a filename
or bytes. Denials on matched image routes are generic and non-cacheable.
OP-06 for published/unpublished V2 attachments and OP-07 remain outside
this fixture. Disabling preserves rows; rollback with bound images
refuses to remove the history. No owner/financial live effects.

## Limited OP-06: existing private PNG on an unreleased genuine V2

In the same synthetic project, the application creates a real replacement
using its existing lineage, submits it, records its own technical review
and exact internal approval, and writes its existing text-only internal
registration. A **separate restricted PostgreSQL fixture runtime** binds
one checksum-pinned fourth image to that exact internal record and verifies
actual bytes and identity. This role is never supplied to the owner/staff
web server; it cannot read the tables or the owner functions. The ordinary
Django fixture runtime has no access to these private witness operations
or bytes. There is no new route and no public/owner projection for V2.
The fourth image is never inserted into the eligible image store or the
prior internal text-only manifest. A failed binding/lookup cannot expose it.

In actual Chromium, the owner continues to see and download the correct
published **independent** V1 control in project A. The extant private image
is denied on the actual download URL for that allowed V1 projection. The
known database UUID of V2 is also denied by the existing owner detail and
download routes, but it is not a valid owner projection UUID: no positive
public identifier for V2 exists and no such identifier is fabricated.
No proof or policy is claimed about V1 from V2's own lineage after return,
about release of V2 or supersession after V2, or OP-07. No production,
external visibility, or financial effect. Populated private witness history
prevents schema rollback.

## Synthetic owner text-only Arabic PDF

The existing Staging-local owner scope authorizes an exact display UUID
before any printer request and again after rendering just before delivery.
It uses a separate RTL template populated only from the safe title and
summary, the existing isolated printing client/worker and local Arabic
font. It reads no original or worker-transaction document, includes no
images/history/finance metadata, uses no external fallback and saves no
public file. The named PDF requires the same active owner permission as
the HTML projection. Owner project mismatch, unauthenticated/revoked
and known unreleased V2 are denied without a PDF or filename. All matched
responses are non-cacheable, and printer busy/failure use the existing
429/Retry-After and 503 contract without worker details.

The fixture uses a separate loopback HTTP process for the unchanged printer
handler and renderer (not production deployment), Chromium and locally
installed Noto Naskh Arabic. It requires Poppler's pdftotext/pdfinfo/
pdffonts/pdfimages for binary assertions; an unavailable renderer or font
fails the acceptance rather than calling another service. It holds the
real worker lock for the busy case, injects a controlled worker render
timeout for 503, and revokes the owner grant while the successfully
generated bytes are held by a fixture barrier. The latter must discard
those bytes and respond with the same generic owner denial; no direct
owner-delivery or financial effects are claimed beyond this synthetic fixture.

## Synthetic owner text-only Excel export

Within the same signed localhost owner fixture, a GET for an authorized
exact projection delivers an in-memory XLSX using the existing pinned
XlsxWriter dependency. It is not a staff or finance workbook: one RTL
worksheet, the title/summary headers and the selected two text values
only. Nothing reads the source or includes images, numbers, external
links, formulas, history or internal metadata. All four cells are
explicit strings; automatic formula/URL/number recognition is disabled.
The handcrafted test values beginning with =, +, - and @ are verified
as exact stored text, not only as visible display. No URL or file remains
available outside the signed owner session.

The native browser authenticates two owners, verifies actual downloads
and denies wrong project, unpublished V2, anonymous, logout and revoked
access in the same session. A controlled before/after read fixture verifies
that the completed workbook is discarded if authorization fails on the
second read, and that a writer error yields a generic no-store failure.
No full production owner policy, version-history decision, financial
export, deployment or SEC acceptance is asserted.

### S5-OWNER-COMMENT-RECEIPT — synthetic owner note intake only

SRS‑058/089, workflows §5.3 and the audit annex support owner feedback
on an exact published report without changing the report, amounts, or ledger.
This fixture records only the owner's bounded plain text and returns an
independent UUID, immutable published-projection UUID, and receipt time in the
POST response (no status/assignee, history, acknowledgement of the original
report, financial objection, response, notification, or staff screen). It
does not select a policy for historical versions or invite external accounts.

Use the existing isolated PostgreSQL 18 runtime, explicit owner feature flag
and HTTPS loopback. Re-provision the synthetic runtime role with only the new
`EXECUTE` in the harness, not table access, and run
`python -m tests.staging_progress_browser`. An issued form UUID is scoped to
the actor and projection; an identical normalized payload with that UUID
returns the stored receipt, while changing the payload under the same UUID
fails. A new form key intentionally means a new submission, even for identical
text. The SQL transaction locks the existing authorization/draft and grant and
rechecks the published projection. No direct protected table grants or writes
to the report, review history, stock, or ledger.

With two real browser-backed synthetic identities, verify legitimate form
submission, scoped receipt/time, exact replay without duplicate, and denied
cross-project/unreleased/anonymous/already-revoked submission, missing CSRF,
invalid length/text, and changed replay data. The original report detail stays
GET/HEAD-only. The fixture's revocation outcome is a new request with the same
session after revocation, not a browser concurrency test.

Rollback: switch the current owner Staging feature off to hide the surface and
retain history. On disposable PostgreSQL, apply 0010, unapply to 0009 only
when empty, and reapply. Once a receipt exists the downgrade refuses to drop
the table; do not delete records to force a rollback.

### S5 owner current-report guard — slice A

Approved policy: the owner sees only the current published projection of a
report series. An internal request for changes does not change that pointer.
A subsequent authorized replacement or explicit withdrawal will be a separate
operation, not implemented or exposed here. Existing private drafts, approvals,
publications, images and receipts are not edited. The previous original-only
release restriction (including its unique project constraint) is unchanged.

Migration 0011 adds a series anchored to the immutable V1 projection and a
version membership table. Composite foreign keys bind root, parent, version
and current pointer to exact same series/project membership; NULL means no
current report. Existing V1 rows are backfilled without changing any UUID or
content; inconsistent project or replacement ancestry aborts migration. A
new original V1 creates its series/pointer in the same transaction. The tested
web runtime cannot manipulate either table or call a pointer operation.
Backfill is only a Staging procedure, not deployment approval.

The same SQL read contract gates the owner list, detail, attachment metadata
and bytes, PDF/XLSX before and after generation, and note receipt. Note writes
lock and recheck the current membership in the same transaction as the note,
also on replay. Existing default-off signed loopback restrictions still apply.
The application has no new owner-path, role or V2 publish/withdrawal operation.

Standard native Chromium harness proves two V1 originals. A real internal
request for modification leaves the exact V1 authorized across the above
surfaces; a privileged **fixture-only** NULL test against that real projection
blocks all matched routes and leaves the other project positive. This NULL is
not product withdrawal, and there is no V2 publication/current replacement
claim. Cross-project pointer assignment must fail at the FK. For the backfill
test, use a fresh disposable database, migrate progress_reports to 0010
before running `FLOW_OWNER_CURRENT_BACKFILL=1 python -m tests.staging_progress_browser`;
the harness creates originals through the prior schema, then applies 0011 (and 0012 when present) and
checks no profile, document or selected image changed.

Rollback: disable the owner Staging surface without deleting history. Empty
0011 down/up is safe; once any original exists, the downgrade intentionally
refuses to re-enable the prior hide-on-return semantics. No live exposure.

### S5 owner replacement and explicit withdrawal — integrated lifecycle

The approved 7 December policy is current-only, not "show all releases".
Internal edits/return, even after V1 was published, do not change what the
owner sees. The bounded V2 must derive from the exact changes-request witness
of the current published V1 and share its project and work item. It must be
submitted, technically checked, internally approved, independently sealed,
and not returned. The authorized publisher chooses external-safe text and,
in this synthetic fixture, optionally the exact existing version-bound
private PNG. This does not validate user-selected text sensitivity or offer a
general asset uploader. The transaction records a distinct projection with
version ancestry and attachment and updates the current pointer together;
before that commit V1 remains available. V1 and its artifacts stay internal,
never served through historical links after the switch.

A separately entitled staff manager may withdraw an exact current publication,
even if the same person also holds another separately assigned function.
The withdrawal requires a plain-text reason and creates a protected receipt.
The pointer becomes NULL without a fallback or edit to either version, private
image or owner notes. Existing V1 cannot be restored by retrying V2. No new
grants on shared tables/roles, owner routes, public site, upload/secrets, real
data, visibility windows, or financial effects are introduced. Only this
synthetic V1→V2 lifecycle is implemented; V3/history reactivation is outside
this fixture.

Run `python -m tests.staging_progress_browser` with the signed staging fixture
and native Chromium/PG18, as above. The actual managed sessions prove same
lineage before and after release, PNG hashes and no cross-project/ineligible
binding, unchanged historical snapshots, denied replaced and withdrawn
page/image/PDF/XLSX/note endpoints, empty-current no fallback, independent
withdrawal and revoked scope. Test-only delivery barriers suspend genuine
PDF and XLSX bytes after rendering in isolated test services only. Releasing
them after a published switch or withdrawal must produce a no-store denial.
Two restricted connections verify observable lock waits on explicit equivalent
replays. The covered race is replay on a committed operation, not every
unrelated write ordering. The transaction rollback control performs the real
replacement write then rolls it back before any observer can see V2.

Rollback: turn off owner Staging to retain immutable data. Migration 0012 can
be reversed without lifecycle history; once a replacement or withdrawal has
been recorded it refuses loss of the new history and semantics.
