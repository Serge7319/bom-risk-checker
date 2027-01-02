# Procurement server-rendered preview

The isolated preview is available at `/procurement/ssr-preview`. The existing
Procurement page remains unchanged. This is a read-only prototype with links to
the full interactive workspace.

## Session and authorization

Sign in normally, open the preview, then select **Open preview**. This exchanges
the current bearer for a host-only, HttpOnly, SameSite=Strict cookie after the
existing API verifies the session. Production cookies require HTTPS. Each
preview document independently calls the existing workspace-authorized API,
including its MFA, revocation and account checks. No bearer is included in the
HTML. Responses are dynamic and must remain private and non-cacheable. Signing
out clears the preview cookie. If a token expires or changes, open the preview
again and enable the current session.

The prototype reads the existing summary projection and renders only the first
25 rows. Filtering, quote editing and additional rows remain in the full
workspace. The preview cookie is opt-in and scoped to the web host. It is a
short-lived browser-session cookie containing the existing access token.

## Comparing timings

Open `/procurement?releaseTiming=1` for the standard page. The console records
`cadivor-release-timing` and `cadivor-workspace-waterfall`. Use
`?releaseTiming=0` to turn diagnostics off. Open the preview in the same browser
and expand **Preview timing details** or inspect the
`cadivor-ssr-waterfall` console record. The trace contains timing and size
measurements without tokens, report IDs or query strings.

For both paths, collect separate cold and warm document loads with the same
account, analysis, browser, connection and cache settings. Record median and P95
over at least 50 loads per condition, plus first contentful paint, document
response time and hydrated readiness. The preview's HTML is usable before its
timing component hydrates. Compare the actual content and interactions as well
as the timing markers.

Server timings overlap. `proxy_upstream` includes API processing until
headers, while the loader's `bodyReadMs` and `parseMs` cover subsequent body
handling. The standard browser request also includes transport, response body
and browser scheduling. Do not add overlapping auth and proxy durations or
attribute their remainder entirely to network transit.

No database or region configuration is changed by this spike.
