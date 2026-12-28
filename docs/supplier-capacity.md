# Supplier capacity controls

Postgres coordinates admissions across API replicas. Each supplier has an
internal UTC-day budget, a shared pacing interval, and a waiting list that
prefers the least recently served workspace. Interactive and background
lookups stop at 90% of the daily budget. Scheduled monitoring can use the
remaining 10%. Reservations are counted before HTTP, so a process crash can
make the admission count slightly higher than actual requests.

## Configuration

The conservative internal default is 1,000 admissions per provider per UTC
day for DigiKey, Mouser, and Newark. This is a safety setting and does not
represent a vendor entitlement. Set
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
deferred. Saved reports show a warning and can be re-verified after capacity
returns. Existing alternate discovery jobs retain their checkpoints and
recovery behavior. Primary checks do not automatically resume after a daily
budget is exhausted. Monitor the admin counters and use Re-verify when needed.

The shared coordinator requires `CADIVOR_MIGRATION_DATABASE_URL` in Railway.
Do not clear provider cooldowns or increase pacing to bypass vendor limits.
