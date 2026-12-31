# Supplier capacity controls

Postgres coordinates admissions across API replicas. Each supplier has an
internal UTC-day budget, a shared pacing interval, and a waiting list that
prefers the least recently served workspace. Interactive and background
lookups stop at 90% of the daily budget. Scheduled monitoring can use the
remaining 10%. Reservations are counted before HTTP, so a process crash can
make the admission count slightly higher than actual requests.

## Configuration

The default UTC-day budgets are 20,000 admissions for Mouser and 1,000 each
for DigiKey and Newark. Mouser has approved 100 Search API calls per minute.
The shared pacer limits Mouser to 1.5 calls per second, or 90 per minute.
Set
`CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET`,
`CADIVOR_MOUSER_DAILY_REQUEST_BUDGET`, and
`CADIVOR_NEWARK_DAILY_REQUEST_BUDGET` to approved allowances when confirmed.
Use lower values if required by your agreements. Admin overrides can only
reduce these server limits. Provider pacing and cooldowns remain in force.

Provider quota headers add a conservative ceiling when available. The
application never increases the configured budget from a response header.
The admin page shows both actual HTTP telemetry and admissions. A quota
observation may be stale.

## Evidence and recovery

Successful evidence is cached for 12 hours within the workspace by default.
Manual refresh bypasses the cache. Cross-workspace reuse is disabled unless
the appropriate `CADIVOR_<PROVIDER>_CROSS_WORKSPACE_CACHE_APPROVED=1` is set
after confirming the supplier agreement permits it. Unscoped production
lookups bypass caching.

A request that cannot obtain capacity within its bounded wait is recorded as
deferred. Saved reports show the recovery status. A durable background job
retries deferred primary identities after capacity returns and saves a linked
revision, preserving the original report. Completed identities are reused.
Alternate discovery also checkpoints and reschedules locally deferred work.
Unexpected provider failures remain visible for review.

Mouser primary exact searches can coalesce up to ten MPNs per HTTP call.
Responses are matched to the exact MPN and manufacturer. A full, potentially
truncated response falls back to an individual exact query for missing matches.
Set `CADIVOR_MOUSER_BATCH_ENABLED=0` to use individual exact requests.
Supplier pacing, budgets and cooldowns continue to apply to each HTTP call.
The BOM workflow finishes the Mouser pass before checking fallback sources.
DigiKey is used for missing identities, unknown or conflicting lifecycles,
and explicit quote refreshes. Known obsolete parts do not require a DigiKey
call solely because of their lifecycle or stock level.

The shared coordinator requires `CADIVOR_MIGRATION_DATABASE_URL` in Railway.
Do not clear provider cooldowns or increase pacing to bypass vendor limits.
