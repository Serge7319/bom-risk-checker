# Supplier evidence and licensing

## Current policy

Mouser lookups bypass the shared evidence cache by default. Workspace-scoped
saved workflows also omit Mouser evidence until written report retention and
export rights have been confirmed. This avoids retaining normalized Mouser
fields in reports, monitoring snapshots or exports. Existing saved reports
are preserved; review them separately against the applicable agreement.
Mouser can still be queried through the authenticated Monitoring live preview.
The preview bypasses all evidence caches and returns a non-cacheable response.
Do not enable either approval flag without documented rights for that use.

- `CADIVOR_MOUSER_CACHE_APPROVED=1` permits the standard 12-hour cache only
  when the agreement explicitly allows caching.
- `CADIVOR_MOUSER_REPORT_RETENTION_APPROVED=1` permits saved workflow use
  only when retention, display and exports are authorized. This does not
  enable caching.
- Newark cache entries use a new namespace and a 12-hour TTL, within the
  48-hour maximum. Workspace isolation remains the default. Cross-workspace
  caching requires separate approval.
- Source labels and supplier URLs should remain visible in reports, quotes
  and exports. Unknown lifecycle remains unknown until explicit evidence
  establishes a status.

## Nexar commercial review

Before enabling `CADIVOR_NEXAR_SAAS_LICENSE_APPROVED`, obtain written terms
covering multi-tenant commercial use, permitted distributors and fields,
display and export rights, retention and refresh limits, attribution, and
billing for `supMultiMatch`. Confirm the actual batch size, rate limits and
usage costs with Nexar. Existing credentials alone do not establish rights.

## Future enterprise BYOK

BYOK is not enabled. Design it with workspace-admin authorization, encrypted
credentials using managed key rotation, masked responses, revocation and
auditable access. Bind every lookup and cache to the originating workspace
and credential identity. Never share tenant evidence or credentials. Confirm
each distributor permits delegated customer credentials and SaaS usage
before implementation. Keep provider limits and monitoring budgets enforced.
