-- Only the server's service role may consume or inspect rate-limit buckets.
create table if not exists public.cadivor_security_rate_limits (
  bucket text not null,
  identity_hash text not null,
  window_start timestamptz not null,
  expires_at timestamptz not null,
  hits integer not null,
  primary key (bucket, identity_hash)
);
alter table public.cadivor_security_rate_limits enable row level security;
revoke all on public.cadivor_security_rate_limits from public, anon, authenticated;
grant select, insert, update, delete on public.cadivor_security_rate_limits to service_role;
create index if not exists cadivor_security_rate_limits_expiry_idx
  on public.cadivor_security_rate_limits (expires_at);

create or replace function public.cadivor_rate_limit_hit(
  p_bucket text, p_identity_hash text, p_limit integer, p_window integer
) returns boolean
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_now timestamptz := clock_timestamp();
  v_start timestamptz;
  v_hits integer;
begin
  if p_bucket !~ '^[a-z0-9_-]{1,64}$' or p_identity_hash !~ '^[0-9a-f]{64}$'
     or p_limit not between 1 and 1000 or p_window not between 1 and 86400
     or p_bucket is null or p_identity_hash is null or p_limit is null or p_window is null then
    raise exception 'Invalid rate limit parameters';
  end if;
  v_start := to_timestamp(floor(extract(epoch from v_now) / p_window) * p_window);
  insert into public.cadivor_security_rate_limits as r
    (bucket, identity_hash, window_start, expires_at, hits)
  values (p_bucket, p_identity_hash, v_start, v_start + make_interval(secs => p_window), 1)
  on conflict (bucket, identity_hash) do update set
    hits = case when r.window_start = excluded.window_start then least(r.hits + 1, 1001) else 1 end,
    window_start = excluded.window_start,
    expires_at = excluded.expires_at
  returning hits into v_hits;
  if random() < 0.01 then
    delete from public.cadivor_security_rate_limits where ctid in (
      select ctid from public.cadivor_security_rate_limits
      where expires_at < v_now - interval '1 hour' limit 500
    );
  end if;
  return v_hits <= p_limit;
end;
$$;
revoke all on function public.cadivor_rate_limit_hit(text,text,integer,integer) from public, anon, authenticated;
grant execute on function public.cadivor_rate_limit_hit(text,text,integer,integer) to service_role;
notify pgrst, 'reload schema';
