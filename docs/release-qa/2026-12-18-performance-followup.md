# Performance follow-up

Release gate remains open pending production verification.

## Changes

- Render a data-free workspace shell and skeleton in the initial document for Home, Reports, Portfolio Intelligence and Monitoring. Hydrate dashboard data using account-scoped React Query caches.
- Preserve the existing workspace and creation indexes and add a workspace/project/revision index to the Railway migration store. Its tables are named `migration_analyses` and `migration_revisions`. The Supabase auth project has no `bom_analyses` table.
- Increase bounded monitoring and supply refresh concurrency while preserving shared provider pacing. Publish completed monitoring rows and supply refresh checkpoints incrementally. Limit bulk alternate discovery to one catalog query per blocker with a four-second deadline.
- Persist approved AVL backup references with source decision provenance in new revisions. Show the dual-source badge only with verified stock for both the primary and an approved backup.
- Recalculate cost and supply scenarios automatically when inputs change. Keep evidence and approval checks in place.

## Local checks

- Production Next build and TypeScript passed.
- Targeted Python tests passed, including 50-row streaming, approved backup metadata and bounded discovery. One PostgreSQL integration test requires a disposable database.
- Local production server document requests returned 200 with the shell present. One run measured Home 0.086 s, Reports 0.006 s, Portfolio 0.005 s and Monitoring 0.005 s. These are local document timings, without browser hydration or production network latency.

## Production verification

The existing production Monitoring page rendered successfully during a signed-in visit. No Cadivor console errors were observed in that visit. The earlier failure was a latency failure in the QA scorecard.

Re-run the 10- and 50-part refreshes after deployment, recording elapsed time, verified counts and provider errors. Provider rate limits can prevent a fully uncached 50-part refresh from meeting 45 seconds. Test the newly created revision's saved AVL metadata and both sourcing views with a controlled multi-alternate EDR. Verify Google signup with an eligible new test account and a blocked consumer account, and confirm delivery using a controlled work inbox. Measure production document, navigation and simulation latency before opening onboarding.

## First production follow-up

PR #866 deployed successfully. A signed-in production check showed Monitoring
rendering. Reports and Portfolio navigation registered 84 ms and 75 ms,
respectively. A Home return registered 359 ms and the first Home readiness
event registered 4,349 ms. These events measure application readiness, not
HTML response time. Supply scenario build quantity and one mitigation toggle
registered 158 ms and 289 ms to the second animation frame. A second toggle
registered 73 ms. A Cost Optimization checkbox registered 51 ms.

The 50-line ADFC report automatically requested 35 distinct unresolved parts.
The job reported 30 verified readings and queued throttled lines for retry.
This is a partial result and does not meet the release gate. Follow-up changes
allow bounded waiting for paced provider slots, reconnect automatically to
queued retries, reuse risk assessments, retain session state across navigation,
and memoize unchanged supply rows. Actual provider cooldowns remain binding.

The requested ERJ approval is recorded on Rev D as a prior decision in the
current PDU Rev E view. Rev E already exists. Creating another Rev E from
that prior approval would violate the revision and approval guardrails.
The new revision persistence path is covered by automated tests. A controlled
current-revision approval and unused revision label are needed for a live
creation test.

## Production follow-up on #867

The signed-in production checks below are individual browser samples. Document
response time measures receipt of the HTML, while readiness includes client
rendering and data hydration. Browser cache state was not forcibly cleared.

| Page | Document response | Readiness | Warm sidebar switch |
| --- | ---: | ---: | ---: |
| Home | 785 ms | 4,475 ms | 74–113 ms |
| Reports | 609 ms | 1,695 ms | 76 ms |
| Portfolio Intelligence | 231 ms | 1,414 ms | 256 ms |
| Monitoring | 243 ms | 1,463 ms | 294 ms |
| Procurement Advisor | — | — | 70 ms |
| Cost Optimization | — | — | 116 ms |

Monitoring rendered tracked components without a visible error. Home and
Reports still missed the 1.5 s full-readiness target in this sample. Home and
Reports also missed the 500 ms document goal. First visits to uncached tool
routes took longer than warm switches. Simulation paint samples were 22–66 ms
for cost selection, build quantity and mitigation selection.

### Remaining release blockers and reproduction

- Open Supply Risk Scenario, select SPY-1 — ADFC (rev A), and click Refresh
  Live Quotes & Stock. The full 50-distinct-part refresh returned 41 verified
  stock readings, with 50.1 s exact and 15.3 s mitigation stages. The combined
  65.4 s exceeds the 45 s gate. Check progress and provider diagnostics on
  subsequent runs. An earlier automatic refresh covered only 35 unresolved
  lines and is not a valid full-basket benchmark.
- Create a new revision from a current, multi-alternate approved decision,
  choose a primary and inspect the saved approved_alternates and both sourcing
  views. The specified ERJ decision belongs to a prior revision and Rev E
  already exists. Do not overwrite it to run the test.
- Use a new Google consumer account to verify the blocked signup message and
  submit a free audit to a controlled work inbox to verify actual delivery.
  Database checks confirmed the configured work-email guard and domain
  validation, but do not establish end-to-end OAuth or email delivery.

The pacing follow-up uses 1.8 requests/s as the DigiKey ceiling, below the
published standard Product Information quota of 120/minute. Lower configured
limits and provider cooldown headers remain effective. See
https://developer.digikey.com/tutorials-and-resources/shared-concepts .
Short coordination queries reuse bounded Postgres connections, and discovery
uses a bounded 24-worker pool. Re-run the full production benchmark after
deployment. The release gate remains closed until the remaining checks pass.

## Production follow-up on #868

The SPY-1 ADFC rev A full 50-part refresh returned 41 verified stock
readings. The displayed exact and mitigation stages took 38.3 s and 6.5 s,
respectively. Their 44.8 s sum excludes queue and persistence overhead, so
this sample cannot establish an end-to-end pass. The next deployment adds
server elapsed time from enqueue through completion to the result. Repeat
the benchmark and record the server total, provider diagnostics and cache
state. The skipped existing account cannot verify new-account email delivery.

## Production follow-up on #869

The full 50-part ADFC run returned 41 verified readings in 51.4 s server
elapsed time. Exact lookups took 41.3 s and mitigation discovery took 8.2 s.
A separate automatic 39-part run took 67.9 s. A 10-line test BOM's automatic
eight-distinct-part run took 43.7 s. These runs miss their respective gates.
Selecting another analysis during a background refresh also left the refresh
control disabled until reload in one observed session.

The follow-up overlaps bounded discovery with exact lookups as blockers
complete, retaining the four-second discovery budget and shared provider
pacing. Stage timings can overlap. Recheck the server total on the full
50-part BOM and a 10-part BOM after deployment. Provider limits and failures
can still affect completion. Keep onboarding gated until verified.

## Production follow-up on #871

The full SPY-1 ADFC rev A 50-part refresh completed in 30.2 s server elapsed
with 41 verified exact-MPN readings and no deferred searches. The 10-line
Drone_02 rev C manual refresh completed in 12.6 s with 8 verified readings
and no deferred searches. These are individual samples on an already exercised
workspace with warm supplier caches. They do not establish uncached throughput
or complete supplier coverage. Earlier runs exceeded the 45 s gate.

Cost Optimization quantity changes still took about 4.6 s to complete in one
browser automation sample. The follow-up projects supported saved-price
baselines locally, checking that the recorded baseline is reproducible.
Complex or user-entered quotes remain on the server calculation. Detailed
opportunities and exports wait for authoritative repricing. Supply mitigation
selections can use the current local evidence while the server snapshot
updates. Saving and exporting still require a matching server snapshot.

Google OAuth rejection, fresh inbox delivery, and a new controlled AVL revision
remain unverified. The existing requested inbox was skipped. The release gate
remains closed pending these checks and representative cold-cache benchmarks.
