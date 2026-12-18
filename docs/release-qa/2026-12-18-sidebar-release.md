# December 18 sidebar release gate

## Initial production checks

PR #862 deployed successfully to the Railway web service. The authenticated
workspace showed the three sidebar groups and the admin link for an administrator.
The sidebar accordion opened and remained open across navigation. The report grid
on a 1348 × 936 viewport had nine cards within the viewport, with distinct
detail views and the top-risk card opening component review.

The named test BOM `cadivor_test_bom_10_parts` created revision C from B.
The duplicate C preflight rejected the name with a suggestion for D before
analysis. The new revision took approximately 34 seconds. The report builder
produced an 11-row CSV with 85 columns and one header row. The SPY-8 decision
view showed Engineer Verified, the multi-alternate badge, and an internal
record with a print action. Its revision editor displayed both primary choices
and stated that other candidates remain linked as backups. Those decisions
belonged to a prior revision, so a new approved backup was not saved.

The public audit accepted a synthetic two-part CSV and displayed a preview.
Share-link creation displayed Copied with no raw clipboard error. Email
validation and delivery through a completed legal consent flow remain unverified.

## Release blockers and reproduction

### Live supplier refresh exceeded the gate

1. Sign in and open Monitoring for `cadivor_test_bom_10_parts`.
2. Select Refresh supplier data and observe the result and last-refresh time.
3. Repeat on SPY-1 / ADFC with 50 parts.

The 10-part refresh ran approximately 25 seconds and saved evidence for 8
parts. The 50-part refresh ran approximately 132 seconds and saved evidence for
46 parts. The latter displayed only “Checking suppliers…” during execution.
Times are calculated from browser click timestamps and the displayed completion
timestamps, which have one-second precision. The thresholds are 20 and 45 seconds.

The implementation used sequential lookups and performed synchronous work in
the async API handler. The remediation uses a bounded six-worker pool,
deduplicates MPNs, executes work in a background job, and exposes authenticated,
workspace-scoped progress. Provider pacing and identity validation remain in
place. Retest both sizes against production after deploying the API and web
services. Provider rate limits and outages can still prevent meeting the gate.

### Admin last-active display

1. Open Admin and select View profile for an account with a recent sign-in.
2. Compare the overview activity time with the account field.

A duplicate account field displayed an older timestamp. The remediation
selects the latest valid activity or sign-in timestamp and removes the
duplicate field. The CSV export uses the same fallback.

### Navigation timing evidence

Initial browser automation timings include tool transport and are unsuitable
for the 300 ms rendering gate. To measure in the application, open a workspace
page with `?releaseTiming=1` and inspect the browser console for
`[cadivor-release-timing]`. Sidebar measurements run from the link click to
two animation frames after the view has usable data. Document measurements
include navigation type and transferred document bytes. A document measurement
alone does not establish a fully cold browser cache. Disable with
`?releaseTiming=0`. No measurements are sent to a server.

## Production retest after PR #863

Both Railway services reported SUCCESS for commit `b9c6df9`. The following
results were observed in the authenticated production browser on December 18.
Document timings include app data readiness and two animation frames. Browser
cache was not cleared, so these are document-navigation samples and the fully
cold-cache gate remains unverified. Sidebar timings are the second warmed pass,
measured in the app from click to usable data and two animation frames.

| Page or workflow | Status | Document load (s) | Cached switch (ms) | Evidence and issues |
| --- | --- | ---: | ---: | --- |
| Marketing and Free Audit | Partial | — | — | Synthetic audit preview and copy succeeded; completed email confirmation and delivery unverified |
| Signup and login | Partial | — | — | Forms loaded; Google consumer rejection and completed signup unverified because consent was not submitted |
| Home | Fail | 4.449 | 64 | Document exceeds 1.5 s |
| Sidebar | Pass | — | — | Accordion groups and admin visibility checked |
| BOM Analyzer | Pass | — | — | Continue review rendered and preflight centered; revision analysis progressed |
| Saved BOM report | Pass | — | — | Nine cards fit at 1348 × 936 and distinct drawers opened |
| Component resolution and EDR | Pass | — | — | MPU-6050 comparison and replacement handoff; ERJ-3GEYJ103V showed Engineer Verified, +1 more and internal record |
| Revision creation | Pass | — | — | Test rev C saved from B; duplicate C rejected with D suggestion before analysis; multi-alternate selector verified, saved backup on a new approval unverified |
| Reports and exports | Pass | 1.763 | 60 | Document exceeds 1.5 s. Custom PDF, three-sheet XLSX and single-header CSV generated; revision picker initially selected A on a C report |
| Cost Optimization | Partial | — | 61 | Warm switch passed; simulation latency not measured reliably |
| Supply Risk Scenario | Partial | — | — | Build quantity and stress scenario updated; no eligible mitigation checkbox in test selection |
| Procurement Advisor | Fail | — | 1410 | Warm switch exceeds 300 ms; PO CSV and RFQ CSV downloaded from SPY-8 |
| Find a replacement | Pass | — | — | MPU-6050 prefilled and searched; MPU-6050A returned to comparison |
| Compare Parts | Pass | — | — | Route loaded |
| Monitoring | Fail | — | — | 10 parts took 19.674 s with 8 verified; 50 took 77.716 s with 44 verified. Progress percent was visible |
| Portfolio Intelligence | Pass | 1.375 | 53 | Unique active projects displayed |
| Admin | Pass | — | — | Four tabs, last sign-in/activity fallback and exact-filter CSV with 13 columns checked |
| Ask Cadivor | Pass | — | — | Route loaded |

Document samples for Home and Reports exceed the target, and Portfolio has only
an uncontrolled-cache sample. Status on individual functional rows describes
the checks performed; the separate release gate remains blocked.

### Reproduction and follow-up

1. Open `/?releaseTiming=1`, then visit each sidebar route twice. Inspect
   `[cadivor-release-timing]` console messages. On the second pass, Procurement
   took 1410 ms. Reports, Portfolio, Cost and Home took 60, 53, 61 and 64 ms.
   Full-page spinner flashes were not instrumented independently.
2. Open Monitoring for SPY-1 / ADFC, select Refresh supplier data and wait for
   completion. The 50-part refresh took approximately 77.7 s and displayed
   progress. Some Mouser lookups failed. A separate 10-part test took 19.7 s
   with two unverified parts.
3. Open revision C of `cadivor_test_bom_10_parts`, then Export report. The
   builder initially selected revision A. Select C explicitly to avoid exporting
   the wrong revision.

The follow-up change retains Procurement results across navigation, restores
the default Cost selection, selects the current report revision in the export
builder, and avoids per-provider retry backoff in bulk monitoring. Rate limits
and identity checks remain enforced. Retest after deployment. Provider failures
must remain visible.

## Gate status

**Blocked.** Do not start customer onboarding. Retest the 50-part refresh and
cached Procurement switch after deployment. Complete the cold-cache, spinner,
simulation timing, work-email Google rejection and confirmation-delivery checks.
Verify a newly approved AVL backup survives revision creation. Any remaining
failure or partial on a mandatory gate must be resolved before release.
