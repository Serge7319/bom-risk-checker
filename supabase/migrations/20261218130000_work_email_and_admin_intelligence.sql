-- Configure exceptions by updating allowed_personal_emails as a database operator.
create table if not exists public.cadivor_email_policy (
  key text primary key check (key = 'ALLOWED_PERSONAL_EMAILS'),
  allowed_personal_emails text[] not null default '{}'
);
alter table public.cadivor_email_policy enable row level security;
revoke all on public.cadivor_email_policy from public, anon, authenticated;
grant all on public.cadivor_email_policy to service_role;
insert into public.cadivor_email_policy(key) values ('ALLOWED_PERSONAL_EMAILS')
on conflict do nothing;

create or replace function public.cadivor_valid_work_email(address text)
returns boolean language sql stable security definer set search_path = '' as $$
  with normalized as (select lower(btrim(coalesce(address, ''))) as email),
  parts as (select email, split_part(email, '@', 2) as domain from normalized)
  select coalesce(length(email) <= 254
    and email ~ '^[a-z0-9.!#$%&''*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:[.][a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$'
    and (
      exists (select 1 from public.cadivor_email_policy p,
        unnest(p.allowed_personal_emails) as allowed(value)
        where p.key = 'ALLOWED_PERSONAL_EMAILS' and lower(btrim(allowed.value)) = email)
      or not exists (
        select 1 from unnest(array[
          'gmail.com','googlemail.com','yahoo.com','yahoo.co.uk','ymail.com',
          'hotmail.com','outlook.com','live.com','msn.com','aol.com','icloud.com',
          'me.com','mac.com','proton.me','protonmail.com','pm.me','mail.ru',
          'yandex.ru','yandex.com','gmx.com','gmx.net','gmx.de','zoho.com',
          'mailinator.com','guerrillamail.com','guerrillamail.net','10minutemail.com',
          '10minutemail.net','tempmail.com','temp-mail.org','temp-mail.io',
          'throwawaymail.com','yopmail.com','getnada.com','maildrop.cc',
          'dispostable.com','trashmail.com','sharklasers.com','fakeinbox.com',
          'mintemail.com','emailondeck.com','mohmal.com','discard.email'
        ]) as blocked(value)
        where domain = blocked.value or right(domain, length(blocked.value) + 1) = '.' || blocked.value
      )
    ), false) from parts;
$$;
revoke all on function public.cadivor_valid_work_email(text) from public;
grant execute on function public.cadivor_valid_work_email(text) to anon, authenticated, service_role, supabase_auth_admin;

create or replace function public.cadivor_before_user_created(event jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
begin
  if not public.cadivor_valid_work_email(event->'user'->>'email') then
    return jsonb_build_object('error', jsonb_build_object('http_code', 400,
      'message', 'Please enter a valid work email address to unlock full audit details or create a workspace.'));
  end if;
  return '{}'::jsonb;
end;
$$;
revoke all on function public.cadivor_before_user_created(jsonb) from public, anon, authenticated;
grant execute on function public.cadivor_before_user_created(jsonb) to supabase_auth_admin;

-- Also enforce the policy at insertion, including OAuth and magic-link signup,
-- even if the hosted Auth hook has not yet been enabled.
create or replace function public.cadivor_enforce_auth_email()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  if tg_op = 'UPDATE' and new.email is not distinct from old.email then
    return new;
  end if;
  if not public.cadivor_valid_work_email(new.email) then
    raise exception 'Please enter a valid work email address to unlock full audit details or create a workspace.';
  end if;
  return new;
end;
$$;
revoke all on function public.cadivor_enforce_auth_email() from public, anon, authenticated;
drop trigger if exists cadivor_work_email_guard on auth.users;
create trigger cadivor_work_email_guard before insert or update of email on auth.users
for each row execute function public.cadivor_enforce_auth_email();

-- Bootstrap only when there is exactly one existing platform administrator.
-- With multiple administrators, a database operator must choose the grant.
create table if not exists public.cadivor_platform_roles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  role text not null check (role = 'super_admin')
);
alter table public.cadivor_platform_roles enable row level security;
revoke all on public.cadivor_platform_roles from public, anon, authenticated;
grant all on public.cadivor_platform_roles to service_role;
insert into public.cadivor_platform_roles(user_id, role)
select u.id, 'super_admin' from public.users u join auth.users a on a.id = u.id
where lower(coalesce(u.role, '')) = 'admin'
  and (select count(*) from public.users x join auth.users y on y.id = x.id
       where lower(coalesce(x.role, '')) = 'admin') = 1
on conflict do nothing;

create or replace function public.cadivor_super_admin_authorize(action_name text, target_id uuid default null)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
  if not public.cadivor_is_admin() or not exists (
    select 1 from public.cadivor_platform_roles r
    where r.user_id = auth.uid() and r.role = 'super_admin'
  ) then return false; end if;
  if action_name not in ('profile_history', 'report_inspection', 'lead_export') then
    return false;
  end if;
  insert into public.admin_audit_events(actor_id, action, target_user_id, metadata)
  values (auth.uid(), action_name,
    (select id from auth.users where id = target_id),
    jsonb_build_object('requested_target', target_id));
  return true;
end;
$$;
revoke all on function public.cadivor_super_admin_authorize(text, uuid) from public, anon;
grant execute on function public.cadivor_super_admin_authorize(text, uuid) to authenticated;

create table if not exists public.cadivor_signup_attribution (
  user_id uuid primary key references auth.users(id) on delete cascade,
  source text not null,
  utm jsonb not null default '{}'::jsonb
);
alter table public.cadivor_signup_attribution enable row level security;
revoke all on public.cadivor_signup_attribution from public, anon, authenticated;
grant all on public.cadivor_signup_attribution to service_role;

-- Server-only batch lookup for the authorized lead export.
create or replace function public.cadivor_lead_identities(ids uuid[])
returns table (id uuid, email text, provider text, signup_at timestamptz, source text, utm jsonb)
language sql stable security definer set search_path = '' as $$
  select a.id, lower(a.email), a.raw_app_meta_data->>'provider', a.created_at,
    s.source, coalesce(s.utm, a.raw_user_meta_data->'cadivor_marketing_attribution', '{}'::jsonb)
  from auth.users a left join public.cadivor_signup_attribution s on s.user_id = a.id
  where a.id = any(ids);
$$;
revoke all on function public.cadivor_lead_identities(uuid[]) from public, anon, authenticated;
grant execute on function public.cadivor_lead_identities(uuid[]) to service_role;

alter table public.cadivor_public_bom_leads add column if not exists filename text;
update public.cadivor_public_bom_leads l set filename = r.filename
from public.cadivor_public_bom_stress_tests r where l.report_id = r.id and l.filename is null;
