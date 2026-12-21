# Security hardening rollout

## Platform administrator MFA

Before applying `20261221090000_require_admin_aal2.sql` and deploying the API change, have each platform administrator enroll a verified authenticator in Settings → Security. Sign out and back in with the authenticator, then confirm the session can access the admin page. Keep a tested second administrator and a documented Supabase operator recovery path. The migration changes platform admin RPC access only. Workspace roles remain unchanged.

Apply the migration through the normal Supabase migration process, then deploy the API and web changes. Verify an AAL1 admin session receives 403 from admin endpoints and `cadivor_is_admin()` returns false, an AAL2 admin succeeds, and a non-admin AAL2 session remains denied. Check Settings remains accessible for enrollment. Never share access tokens or authenticator secrets in logs.

## Security scans

The GitHub workflow scans new commits for secrets and produces Python and web dependency audit artifacts. Dependency audit failures are surfaced in the job summary for triage while existing findings are reviewed. Scan failures can also indicate a resolver or network error. Rotate any exposed credentials immediately and remove them from history through the incident process.

## AI data handling

Responses requests set `store: false`. Provider abuse-monitoring retention and contractual data controls still depend on the provider account and agreement. Verify those settings separately.

## Verification still needed

Run cross-tenant access tests using two dedicated test accounts, verify backup restoration, review staff MFA in each provider dashboard, and confirm production security headers after deployment. Record evidence without storing credentials.

## Tenant isolation check

Use two dedicated accounts in different workspaces and an existing test report owned by the first account. Set `CADIVOR_SECURITY_TEST_API_URL`, `CADIVOR_SECURITY_TEST_REPORT_ID`, `CADIVOR_SECURITY_TEST_OWNER_TOKEN` and `CADIVOR_SECURITY_TEST_OTHER_TOKEN` in a secure local environment, then run `python -m pytest -q tests/test_tenant_isolation_live.py`. The test performs read-only requests and checks the owner succeeds while the other workspace is denied. Clear the tokens afterward. Without these variables the test is skipped.
