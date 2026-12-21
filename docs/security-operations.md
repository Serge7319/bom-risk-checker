# Security operations

## Data flow

Cadivor's web app calls the Railway API. The API uses Supabase Auth for identities and MFA, Supabase for platform data, and Railway Postgres for workspace analyses and decisions. Supplier requests go to configured distributors. Ask Cadivor sends scoped engineering context to the configured AI provider. Billing uses Stripe; email delivery uses the configured mail provider. Verify the deployed provider settings and contracts before making retention or certification claims.

New passwords entered through Cadivor are checked against the Pwned Passwords range service. Only a five-character SHA-1 prefix is sent, with response padding. Screening failures temporarily block password creation and changes. Direct Supabase Auth calls can bypass the Cadivor application check. Supabase's native leaked-password protection requires a paid plan, so full provider-side enforcement remains open.

## Incident response

1. The founder or on-call operator records the time, affected systems and observed symptoms in a restricted incident record.
2. Contain exposure by revoking affected sessions or rotating the affected credentials. Preserve relevant logs without copying secrets or customer BOMs into tickets.
3. Assess affected data and customers. The founder coordinates notification with the responsible privacy or legal contact according to applicable obligations and agreements.
4. Restore service, verify access boundaries, and document the cause and follow-up actions.

## Recovery

Railway volume backups and Supabase backups cover different systems. Check both dashboards and record the latest successful backup time and retention. Railway's production Postgres had one manual backup dated 2026-12-12 and no schedule when checked on 2026-12-21. Backup storage is billed by usage.

For a restore drill, obtain approval for any temporary hosting cost, restore a backup into an isolated service or environment, disable outbound jobs, and verify schema, row counts and tenant boundaries. Never restore over production for a drill. Record the backup date, restore time, checks and cleanup. Repeat separately for Supabase using its supported restore process. Keep credentials and customer content out of the evidence.

## Staff access review

For each staff member with production access, record MFA status and recovery methods in GitHub, Railway, Supabase, Stripe, email and the DNS registrar. Review access to each system and remove stale accounts through the normal access process. Record the reviewer and date. Provider dashboards or administrator evidence are needed to verify these settings.

## Rate limits

The API uses shared Supabase counters for login, signup, invitations, password reset/change and developer API keys. Counters contain keyed hashes of identities. The Railway public edge supplies X-Real-IP; do not expose the service through an untrusted proxy that can spoof it. Security checks fail closed when the counter service is unavailable. Supabase Auth's own rate limits still cover direct Auth calls and should be reviewed in the dashboard.

## Verification

Run the focused security tests and disposable PostgreSQL migration tests in CI. The read-only SQL in `tests/sql/live_workspace_rls.sql` simulates authenticated claims against live Supabase rows and checks own-workspace visibility and cross-workspace denial. It does not validate Railway's application API or real login tokens. For that, run `tests/test_tenant_isolation_live.py` with two dedicated accounts and a test report in separate workspaces.

Record evidence without access tokens, MFA secrets, passwords or customer BOM contents. Review dependency audit artifacts and remediate findings. This runbook is an operational starting point and does not establish compliance certification.
