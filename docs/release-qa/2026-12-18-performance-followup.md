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
