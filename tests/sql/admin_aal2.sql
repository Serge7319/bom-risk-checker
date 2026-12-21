\set ON_ERROR_STOP on
-- Run only against a disposable PostgreSQL database.
begin;
create schema auth;
create function auth.jwt() returns jsonb language sql stable as $$
  select coalesce(nullif(current_setting('request.jwt.claims', true), ''), '{}')::jsonb
$$;
create function auth.uid() returns uuid language sql stable as $$
  select nullif(auth.jwt() ->> 'sub', '')::uuid
$$;
create table public.users (id uuid primary key, role text not null, active boolean not null);
create function public.cadivor_current_account_is_active() returns boolean language sql stable as $$
  select coalesce((select active from public.users where id = auth.uid()), false)
$$;
insert into public.users values
  ('00000000-0000-0000-0000-000000000001', 'admin', true),
  ('00000000-0000-0000-0000-000000000002', 'user', true),
  ('00000000-0000-0000-0000-000000000003', 'admin', false);
\ir ../../supabase/migrations/20261221090000_require_admin_aal2.sql

select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-000000000001","aal":"aal1"}', true);
do $$ begin
  if public.cadivor_is_admin() is distinct from false then
    raise exception 'AAL1 admin must be denied';
  end if;
end $$;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-000000000001","aal":"aal2"}', true);
do $$ begin
  if public.cadivor_is_admin() is distinct from true then
    raise exception 'Active AAL2 admin must be allowed';
  end if;
end $$;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-000000000002","aal":"aal2"}', true);
do $$ begin
  if public.cadivor_is_admin() is distinct from false then
    raise exception 'AAL2 non-admin must be denied';
  end if;
end $$;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-000000000003","aal":"aal2"}', true);
do $$ begin
  if public.cadivor_is_admin() is distinct from false then
    raise exception 'Inactive admin must be denied';
  end if;
end $$;
select set_config('request.jwt.claims', '{}', true);
do $$ begin
  if public.cadivor_is_admin() is distinct from false then
    raise exception 'Missing claims must be denied';
  end if;
end $$;
rollback;
