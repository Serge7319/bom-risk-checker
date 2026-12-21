-- Run as the Supabase database operator. Read-only data access.
-- Simulate authenticated JWT claims, without retrieving customer content.
do $test$
declare
  t record;
  n_own bigint;
  n_other bigint;
  checked integer := 0;
  original_role text := current_user;
begin
  for t in
    select m.user_id, a.id as own_id, b.id as other_id
    from public.workspace_members m
    join public.analyses a on a.workspace_id = m.workspace_id
    join public.analyses b on b.workspace_id <> m.workspace_id
    where lower(coalesce(m.status, 'active')) = 'active'
      and not exists (
        select 1 from public.workspace_members other_m
        where other_m.user_id = m.user_id and other_m.workspace_id = b.workspace_id
          and lower(coalesce(other_m.status, 'active')) = 'active'
      )
    limit 20
  loop
    perform set_config('request.jwt.claim.sub', t.user_id::text, true);
    perform set_config('request.jwt.claims',
      jsonb_build_object('sub', t.user_id, 'role', 'authenticated', 'aal', 'aal1')::text, true);
    perform set_config('role', 'authenticated', true);
    execute 'select count(*) from public.analyses where id=$1' into n_own using t.own_id;
    execute 'select count(*) from public.analyses where id=$1' into n_other using t.other_id;
    perform set_config('role', original_role, true);
    if n_own <> 1 or n_other <> 0 then
      raise exception 'Workspace RLS isolation failed (own %, other %)', n_own, n_other;
    end if;
    checked := checked + 1;
  end loop;
  if checked = 0 then raise exception 'No eligible cross-workspace fixtures'; end if;
  raise notice 'Workspace RLS isolation passed for % pairs', checked;
end $test$;
