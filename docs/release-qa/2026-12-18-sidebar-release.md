# December 18 release gate audit

**Gate blocked. Customer onboarding must wait.** Sidebar PR #862 and follow-ups
#863 and #864 merged. Railway reported SUCCESS for both web and API at
`0ffe2f6` after #864. Tests and a production Next build passed. CI regression
and Postgres jobs passed.

## Production scorecard

Measurements are single-browser samples. Document load runs from navigation to
usable data and two animation frames. Browser cache was not cleared, so fully
cold-cache performance remains unverified. Warm switches are the second pass
through all five sidebar links. The app logs timing only when
`?releaseTiming=1` is enabled. No timings are sent to the server.

| Page or workflow | Status | Cold load (s) | Cached switch (ms) | Issues and MPN evidence |
| --- | --- | ---: | ---: | --- |
| Marketing and Free Audit | ⚠️ | — | — | Synthetic two-part preview and share copy succeeded. Completed email delivery unverified. |
| Signup and login | ⚠️ | — | — | Forms loaded. Hosted SQL hook rejects Gmail and Yahoo with the requested message; Google redirect/error and consent completion unverified. |
| Sidebar and Home | ❌ | 5.763 | 59 | Accordions and footer visible. Home exceeds 1.5 s document target. |
| BOM Analyzer | ✅ | — | — | Continue review and centered preflight checked. Live progress observed during 10-part revision. |
| Saved BOM report | ✅ | — | — | All nine cards fit at 1348 × 936. Nine distinct detail views opened. |
| Component resolution and EDR | ✅ | — | — | MPU-6050 comparison and prefilled replacement handoff worked. ERJ-3GEYJ103V showed Engineer Verified, +1 more and internal record. |
| Revision creation | ⚠️ | — | — | Test revision C saved from B. Duplicate C rejected before analysis with D suggested. Two primary choices shown; persistence of a newly approved backup unverified. |
| Reports and exports | ❌ | 1.590 | 53 | Document exceeds 1.5 s. Custom PDF, three-sheet XLSX and single-header CSV downloaded. Export now defaults to open rev C. |
| Cost Optimization | ⚠️ | — | 42 | Saved simulation checkbox updated in 42 ms. Build quantity can require an API recalculation, not fully timed. |
| Supply Risk Scenario | ⚠️ | — | — | Build-quantity input paint 7 ms. New snapshot requires Simulate; test selection had no eligible mitigation checkbox. |
| Procurement Advisor | ✅ | — | 90 | Priority 27 ms, checkbox 20 ms, quantity 27 ms through two animation frames. SPY-8 PO CSV and RFQ CSV downloaded. |
| Find a replacement | ✅ | — | — | MPU-6050 and manufacturer prefilled; MPU-6050A returned to comparison. |
| Compare Parts | ✅ | — | — | Route loaded. |
| Monitoring | ❌ | — | — | 10-part refresh completed in about 10–14 s with 8 verified. 50-part refresh took about 83–86 s with 46 verified; progress and count displayed. |
| Portfolio Intelligence | ❌ | 1.729 | 49 | Unique active projects displayed. Document exceeds 1.5 s in final sample. An earlier sample was 1.375 s. |
| Admin | ✅ | — | — | Four tabs, activity/sign-in fallback and exact-filter CSV with 13 columns checked. |
| Ask Cadivor | ✅ | — | — | Route loaded. |

Status describes the checked workflow. A page with unmeasured behavior remains
partial. Full-page spinner flashes were not independently instrumented. The
five warmed switches met the 300 ms threshold after #864.

## Release blockers and reproduction

### 50-part supplier refresh

1. Open Monitoring for SPY-1 / ADFC with 50 tracked components.
2. Select Refresh supplier data and observe the progress bar and count.
3. Wait for completion. The final run started at 5:23:42 PM Eastern and the
   displayed refresh timestamp was 5:25:05 PM Eastern. Browser observation
   completed at about 86 s. The target is under 45 s.
4. The UI reported 46 verified parts and 17 parts with incomplete provider
   evidence. Provider failures are not equivalent to no matching part.

The bounded worker pool, MPN deduplication and zero bulk retry backoff did not
meet the target. Profile supplier response and persistence latency before
changing concurrency. Provider limits and exact identity checks must remain
in place. Do not mark a timed-out lookup as verified.

### Cold document loads

1. Open Home, Reports and Portfolio in fresh browser documents with
   `?releaseTiming=1`.
2. Read the `[cadivor-release-timing]` document events in the console.
3. The final samples were 5.763 s, 1.590 s and 1.729 s respectively.
   Repeat with a genuinely empty browser cache and representative load.

### Work-email and remaining checks

The hosted `public.cadivor_valid_work_email` and
`public.cadivor_before_user_created` functions exist. The
`cadivor_work_email_guard` trigger is enabled. Read-only SQL tests accepted
an example work domain and rejected Gmail, Yahoo and Mailinator. The hook
returned the friendly HTTP 400 error for Gmail and Yahoo. This does not verify
that the hosted Auth hook is selected in Dashboard or that Google OAuth
renders the same error. Complete an authorized test-account OAuth and email
confirmation journey with a controlled inbox. Confirm a newly approved AVL
backup persists in a new revision. Measure complete cost recalculation and
eligible supply mitigation toggles.

Do not start customer onboarding until all mandatory checks pass. Disable
browser timing with `?releaseTiming=0`.
