\set ON_ERROR_STOP on
-- Run only in a disposable PostgreSQL database.
begin;
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
\ir ../../supabase/migrations/20261221160445_security_rate_limits.sql
do $$ begin
  if has_function_privilege('anon', 'public.cadivor_rate_limit_hit(text,text,integer,integer)', 'execute')
     or has_function_privilege('authenticated', 'public.cadivor_rate_limit_hit(text,text,integer,integer)', 'execute')
     or not has_function_privilege('service_role', 'public.cadivor_rate_limit_hit(text,text,integer,integer)', 'execute') then
    raise exception 'Unexpected rate limit permissions';
  end if;
end $$;
set local role service_role;
do $$
declare first_hit boolean; second_hit boolean; third_hit boolean;
begin
  first_hit := public.cadivor_rate_limit_hit('test', repeat('a', 64), 2, 86400);
  second_hit := public.cadivor_rate_limit_hit('test', repeat('a', 64), 2, 86400);
  third_hit := public.cadivor_rate_limit_hit('test', repeat('a', 64), 2, 86400);
  if not first_hit or not second_hit or third_hit then
    raise exception 'Rate limit did not enforce the configured count';
  end if;
  if not public.cadivor_rate_limit_hit('test', repeat('b', 64), 2, 86400) then
    raise exception 'Independent identities must have separate buckets';
  end if;
end $$;
reset role;
rollback;
