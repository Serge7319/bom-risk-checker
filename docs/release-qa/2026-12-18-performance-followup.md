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
