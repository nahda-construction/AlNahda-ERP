# S2-PURCH-DIRECT-SERVICE-PROOF-01

Isolated browser recording of one existing external direct-service purchase
document. This is **not** creating or approving a purchase, an order, a quote,
a supplier, or a document upload or authenticity check. Normal ERP settings
and URL trees do not expose it. No office entitlement is provided.

The named fixture operator fills a blank document reference, quantity, and
unit price. Company, project, existing supplier, active true leaf execution item (no child, including archived child),
unit, one-line SERVICE kind, DIRECT route and EGP are server-fixed. Positive
amounts with at most four decimal places bound this synthetic test; they do not
set production zero-price or currency policy. Header, line and immutable
recorder/time/request witness commit together. Existing scope-specific exact
document references are held rather than adopted; outer ASCII spaces are
stripped, not case folded or compared for similarity. The source identity keys
on the resulting exact reference in the existing project/supplier identity
namespace; the replay key cannot make a new source. This does not impose a new
document-reference rule on historical/other write paths.

Reproduce with a fresh PostgreSQL 18 disposable loopback database per scenario,
named `erp_direct_purchase_<12 lowercase hex>`. Configure its owner credentials
for the test, run `python manage.py migrate --noinput`, then run:

```sh
DIRECT_PROOF_CASE=save python -m tests.direct_purchase_proof_browser
```

Repeat from clean databases for `concurrent` (two real browser requests observed
waiting on the PostgreSQL project row, then one source) and `prior` (same reference
on a pre-existing source is refused without mutation), or `nonleaf` (an
archived child makes the planned item ineligible at the next request). Set `FLOW_CHROMIUM` to
the browser binary if not using Playwright's default. The harness verifies
same-project unentitled and other-project browser writes are denied, validates
invalid amounts and unexpected inputs without writes, proves immutable retry,
and checks no receipt, invoice, match, stock, service effect, approval, or
accounting rows are generated.

Switch off the isolated service for rollback. Migration 0014 may be removed
in empty synthetic history only; it refuses to drop recorded provenance.
Never run on an office or shared database.
