# Supplier request coordination

The API uses `CADIVOR_MIGRATION_DATABASE_URL` to coordinate provider pacing,
in-flight exact lookups and 15-minute validated evidence across Railway replicas.
The database role needs permission to create and access
`cadivor_supplier_cache` and `cadivor_supplier_pacing` and use advisory locks. Use a direct Postgres connection or session pooling
for the API connection string. Transaction pooling does not preserve the
session advisory locks used for in-flight deduplication.
When running outside Railway without a database, coordination is process-local.
On Railway a missing database configuration fails closed.

Rates default to 2 requests per second per provider. Configure
`CADIVOR_DIGIKEY_REQUESTS_PER_SECOND`, `CADIVOR_MOUSER_REQUESTS_PER_SECOND`,
`CADIVOR_NEWARK_REQUESTS_PER_SECOND`, and
`CADIVOR_NEXARSUPPLY_REQUESTS_PER_SECOND` to match the actual account quotas.
HTTP calls, including catalog and token requests, share the provider's pacing.
A long Retry-After is recorded centrally and surfaced to callers. Provider
errors, timeouts, missing stock and identity mismatches are never cached as
verified evidence. A verified zero-stock observation can be cached.

Supply Risk checks exact evidence first and then searches for mitigations on
the affected lines. The report is updated in batches. Provider failures remain
visible as unverified evidence. A successful exact lookup can be reused during
mitigation discovery and by other workbenches.

The isolated tests in `tests/test_supplier_request_manager.py` cover synthetic
36-, 50-, and 100-part baskets. Set
`CADIVOR_TEST_SUPPLIER_POSTGRES_URL` to a disposable Postgres database to run
the cross-connection and cross-process tests. Real SPY BOM coverage and
provider latency require authenticated access to the saved BOMs and supplier
accounts in the target environment.
