-- Option B invoice prices and workspace API usage limits.
-- Existing subscriptions and invoice records are unchanged.
create or replace function public.cadivor_admin_reserve_manual_plan_invoice(
  p_invoice_id uuid,
  p_actor_user_id uuid,
  p_target_user_id uuid,
  p_customer_email text,
  p_plan text,
  p_billing_interval text,
  p_price_id text,
  p_amount_minor integer,
  p_currency text,
  p_due_days integer,
  p_stripe_customer_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public, auth
as $$
declare
  actor_ok boolean;
  target public.users%rowtype;
  control_status text;
  existing public.cadivor_manual_plan_invoices%rowtype;
  expected_monthly integer;
begin
  select exists (
    select 1 from public.users actor
    left join public.admin_user_controls controls on controls.user_id = actor.id
    where actor.id = p_actor_user_id
      and lower(coalesce(actor.role, '')) = 'admin'
      and coalesce(controls.account_status, 'active') = 'active'
      and not exists (select 1 from public.admin_account_deletion_pending pending where pending.user_id = actor.id)
      and exists (select 1 from auth.users auth_actor where auth_actor.id = actor.id)
  ) into actor_ok;
  if not actor_ok then
    return jsonb_build_object('ok', false, 'code', 'admin_required');
  end if;
  if p_invoice_id is null or p_target_user_id is null or p_actor_user_id = p_target_user_id then
    return jsonb_build_object('ok', false, 'code', 'invalid_target');
  end if;

  select * into target from public.users where id = p_target_user_id for update;
  if not found or not exists (select 1 from auth.users auth_target where auth_target.id = p_target_user_id) then
    return jsonb_build_object('ok', false, 'code', 'account_not_found');
  end if;
  if lower(coalesce(target.role, 'user')) = 'admin' then
    return jsonb_build_object('ok', false, 'code', 'admin_target');
  end if;
  select coalesce(account_status, 'active') into control_status
    from public.admin_user_controls where user_id = p_target_user_id;
  if coalesce(control_status, 'active') <> 'active'
     or exists (select 1 from public.admin_account_deletion_pending where user_id = p_target_user_id) then
    return jsonb_build_object('ok', false, 'code', 'account_unavailable');
  end if;
  if lower(coalesce(target.stripe_subscription_status, '')) in ('active', 'trialing')
     and (target.stripe_current_period_end is null or target.stripe_current_period_end > now()) then
    return jsonb_build_object('ok', false, 'code', 'stripe_subscription_active');
  end if;

  expected_monthly := case p_plan
    when 'Starter' then 3900
    when 'Professional' then 14900
    when 'Business' then 39900
    else null
  end;
  if expected_monthly is null or p_billing_interval not in ('month', 'year')
     or p_price_id is null or length(btrim(p_price_id)) < 8
     or p_currency <> 'usd' or p_due_days < 1 or p_due_days > 90
     or p_amount_minor is null or p_amount_minor <= 0
     or (p_billing_interval = 'month' and p_amount_minor <> expected_monthly)
     or (p_billing_interval = 'year' and p_amount_minor >= expected_monthly * 12)
     or p_stripe_customer_id is null or p_customer_email is null then
    return jsonb_build_object('ok', false, 'code', 'invalid_price_configuration');
  end if;

  perform pg_advisory_xact_lock(hashtextextended('cadivor.manual-plan-invoice:' || p_target_user_id::text, 0));
  select * into existing from public.cadivor_manual_plan_invoices
   where user_id = p_target_user_id and status in ('creating', 'open', 'payment_recorded')
   order by created_at desc limit 1 for update;
  if found then
    if existing.status = 'creating'
       and existing.plan = p_plan
       and existing.billing_interval = p_billing_interval
       and existing.price_id = p_price_id
       and existing.amount_minor = p_amount_minor
       and existing.stripe_customer_id = p_stripe_customer_id then
      return jsonb_build_object('ok', true, 'resumed', true, 'invoice', to_jsonb(existing));
    end if;
    return jsonb_build_object('ok', false, 'code', 'invoice_pending');
  end if;

  insert into public.cadivor_manual_plan_invoices (
    id, user_id, customer_email_snapshot, plan, billing_interval, price_id,
    amount_minor, currency, due_days, stripe_customer_id, created_by
  ) values (
    p_invoice_id, p_target_user_id, lower(btrim(p_customer_email)), p_plan,
    p_billing_interval, p_price_id, p_amount_minor, lower(p_currency),
    p_due_days, p_stripe_customer_id, p_actor_user_id
  ) returning * into existing;
  insert into public.admin_audit_events (actor_id, action, target_user_id, metadata)
  values (
    p_actor_user_id,
    'manual_plan_invoice_created',
    p_target_user_id,
    jsonb_build_object(
      'invoice_id', existing.id,
      'plan', existing.plan,
      'billing_interval', existing.billing_interval,
      'amount_minor', existing.amount_minor,
      'currency', existing.currency,
      'due_days', existing.due_days
    )
  );
  return jsonb_build_object('ok', true, 'resumed', false, 'invoice', to_jsonb(existing));
exception
  when unique_violation then
    return jsonb_build_object('ok', false, 'code', 'invoice_pending');
end;
$$;


create table if not exists public.cadivor_developer_api_monthly_usage (
  workspace_id uuid not null,
  usage_month date not null,
  request_count bigint not null default 0 check (request_count >= 0),
  primary key (workspace_id, usage_month)
);
alter table public.cadivor_developer_api_monthly_usage enable row level security;
revoke all on public.cadivor_developer_api_monthly_usage from public, anon, authenticated;
grant select, insert, update on public.cadivor_developer_api_monthly_usage to service_role;

create or replace function public.cadivor_consume_developer_api_request(
  p_workspace_id uuid, p_limit integer
) returns boolean
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_month date := date_trunc('month', clock_timestamp() at time zone 'UTC')::date;
  v_count bigint;
begin
  if p_workspace_id is null or p_limit is null or p_limit < 1 or p_limit > 1000000 then
    raise exception 'Invalid API usage allowance';
  end if;
  insert into public.cadivor_developer_api_monthly_usage as u
    (workspace_id, usage_month, request_count)
  values (p_workspace_id, v_month, 1)
  on conflict (workspace_id, usage_month) do update
    set request_count = u.request_count + 1
    where u.request_count < p_limit
  returning request_count into v_count;
  return v_count is not null;
end;
$$;
revoke all on function public.cadivor_consume_developer_api_request(uuid, integer) from public, anon, authenticated;
grant execute on function public.cadivor_consume_developer_api_request(uuid, integer) to service_role;
notify pgrst, 'reload schema';
revoke all on function public.cadivor_admin_reserve_manual_plan_invoice(uuid, uuid, uuid, text, text, text, text, integer, text, integer, text) from public, anon, authenticated;
grant execute on function public.cadivor_admin_reserve_manual_plan_invoice(uuid, uuid, uuid, text, text, text, text, integer, text, integer, text) to service_role;
