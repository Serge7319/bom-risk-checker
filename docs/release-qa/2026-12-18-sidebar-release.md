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

## Gate status

Blocked pending production retest of the refresh and timing thresholds,
completed work-email enforcement and delivery checks, and remaining export
and simulation checks. Do not begin customer onboarding until the required
checks have passed.
