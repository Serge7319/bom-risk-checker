# Option B pricing rollout

New subscriptions use $39/$149/$399 monthly or $390/$1,490/$3,990 annually. The $49 report, gated $249 report, add-ons, Student, and custom Enterprise pricing remain unchanged. Existing subscriptions keep their previous prices and entitlements.

## Billing setup

Create six recurring USD Stripe Prices on the existing plan products. Configure these Supabase Edge Function secrets in both the checkout and webhook environments, retaining the original price IDs for existing subscriptions.

| Secret | Amount | Interval |
| --- | ---: | --- |
| STRIPE_STARTER_V2_PRICE_ID | 3900 cents | month |
| STRIPE_STARTER_V2_ANNUAL_PRICE_ID | 39000 cents | year |
| STRIPE_PRO_V2_PRICE_ID | 14900 cents | month |
| STRIPE_PRO_V2_ANNUAL_PRICE_ID | 149000 cents | year |
| STRIPE_BUSINESS_V2_PRICE_ID | 39900 cents | month |
| STRIPE_BUSINESS_V2_ANNUAL_PRICE_ID | 399000 cents | year |

Keep the six original STRIPE_*_PRICE_ID secrets in place. Do not change existing subscription items. Use test-mode prices in staging and live-mode prices in production.

## Deployment order

1. Apply the Option B database migration before deploying the API. It adds atomic workspace API request accounting and updates manual invoice validation.
2. Configure the six new Stripe prices, then deploy the checkout and webhook functions. Verify the public catalog returns the expected amounts and annual availability.
3. Deploy the API and web app, followed by the marketing site. Verify the pricing page, settings, and test checkout for monthly and annual plans.
4. Check that an existing subscription still receives legacy limits and a new subscription receives Option B limits. Verify API usage caps across multiple keys in the same workspace.

## Capacity

New Starter includes 5 analyses/month and 100 unique parts per BOM. Professional includes 30 analyses/month, up to 500 unique parts, 2,500 monitored parts, 500 monthly Ask credits, and a separately purchased API add-on with 10,000 monthly calls. Business includes 100 analyses/month, up to 1,000 unique parts, 10,000 monitored parts, 2,500 monthly Ask credits, 10 members, and 50,000 monthly API calls.

The effective new-plan BOM limit is capped by CADIVOR_OPTION_B_VALIDATED_BOM_PARTS on the API, defaulting to 300. Raise this setting only after the relevant benchmarks pass. The public catalog and billing settings display the effective limit. The $249 large one-time report remains independently gated.

API requests are counted per workspace per UTC calendar month after authentication and rate limiting. Failed downstream requests still consume a call. If usage accounting is unavailable, new-plan API requests fail closed with a temporary 503.
