# Work email and admin activity

Apply the Supabase migration before deploying the API and web services. The
workspace Postgres schema is updated by the API's existing schema initialization.
The Auth users trigger enforces the work-email policy for new accounts and email
changes, including Google and magic-link signups. Enable the Before User Created
hook in hosted Supabase Auth and select `public.cadivor_before_user_created`.
The local Supabase configuration already enables it.

Configure exceptions as a database operator. The list is stored centrally so the
browser, API and Auth use the same policy.

```sql
update public.cadivor_email_policy
set allowed_personal_emails = array['consultant@example.com']
where key = 'ALLOWED_PERSONAL_EMAILS';
```

The migration grants `super_admin` to the existing platform administrator only
when exactly one exists. With multiple administrators, a database operator must
insert the chosen user's ID into `public.cadivor_platform_roles` with role
`super_admin`. The user must also be an active platform administrator. Remove
that row to revoke access. History reads and exports are logged in
`public.admin_audit_events`.

Enable Google in Supabase Auth and allow the production
`/signup/google-callback` redirect URL. Configure Google OAuth credentials in
Supabase and the provider console before using the button.

Activity is recorded from authenticated sessions going forward. Older
single-member workspace analyses can be associated with their current owner.
Older shared-workspace analyses without uploader attribution remain unassigned.
Completed free audit summaries survive report retention, but expired component
details cannot be recovered. Free audit health scores are unavailable when the
original audit did not store one. Supplier lookup totals cover the recorded
supplier lookup endpoint, and export and checkout counts begin at instrumentation.
