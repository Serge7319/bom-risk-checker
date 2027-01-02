# Procurement server-rendered workspace

The main Procurement page can render its authorized summary and initial 25 rows
in the document. It uses the existing compact workspace API, which checks
session, MFA, revocation, account state and workspace visibility on each read.
The full interactive summary, filtering, pagination, quotes and buying workspace
remain available after hydration. Analyses requiring the full workspace use
the existing client path.

A host-only, HttpOnly, SameSite=Strict session cookie is established in the
background after a signed-in user opens Procurement. Production requires
HTTPS. The session endpoint verifies the existing bearer through the API.
Signing out clears both current and legacy cookies. The browser checks a
non-credential fingerprint before reusing server data in the interactive
workspace. The bearer is never included in the HTML or React payload.

The first visit without a cookie, an expired session, an unavailable upstream,
or a failed fingerprint check falls back to the existing authenticated client
request. An account-scoped preference cookie carries the last selected analysis
for server rendering. The API independently authorizes that selection.

The former preview URL redirects to the main workspace. The existing opt-in
`?releaseTiming=1` diagnostics remain available. No auth policy, database,
region or load-test configuration is changed.
