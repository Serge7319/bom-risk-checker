# Procurement projections

The API persists the Procurement Advisor response per workspace and saved analysis. PostgreSQL triggers advance the analysis generation when its report payload or procurement quotes change. Supplier evidence refreshes update the report payload and therefore invalidate the projection as well.

The projection expires at the next possible supplier evidence transition. This includes future-dated observations becoming eligible and stock, price, lead-time, or lifecycle evidence reaching its age limit. Cached evidence ages are updated when the response is read. The projection version in `apps/api/procurement_projection.py` must be incremented when scoring, evidence policy, or the response contract changes.

Each rebuild also saves a compact workspace payload and one-build catalog plans
in the same generation-checked write. Workspace reads fetch only that payload.
The full Procurement endpoint retains detailed evidence. The browser validates
saved offer selections before using them and calculates plans locally for
custom quantities, saved quotes, engineering decisions, or unsupported cases.

An API background worker leases one rebuild at a time and waits ten seconds between attempts. Existing reports are queued by the schema migration. Failed attempts retry after one minute. A request for a missing or expired projection rebuilds it on demand. Generation checks prevent an older build from being served after a concurrent evidence change.

## Verification

Server-Timing exposes `procurement_cache_read`, `procurement_cache_hit` or `procurement_cache_miss`, and `procurement_build` for the request path. Check these alongside database checkout and SQL timings after deployment. Measure the full page separately with paced samples.

Run the focused tests with a dedicated local PostgreSQL database:

```sh
CADIVOR_TEST_BENTO_POSTGRES_URL=postgresql://agent@127.0.0.1:55439/cadivor_test \
  python -m pytest -q tests/test_procurement_projection.py tests/test_bento_summary.py
```
