-- Server-only catalog and single-use report-fee credits.
create table if not exists public.cadivor_one_time_price_catalog (
  singleton boolean primary key default true check (singleton),
  small_price_id text not null, large_price_id text not null, credit_coupon_id text not null,
  updated_at timestamptz not null default now()
);
alter table public.cadivor_one_time_price_catalog enable row level security;
revoke all on public.cadivor_one_time_price_catalog from public, anon, authenticated;
grant all on public.cadivor_one_time_price_catalog to service_role;

alter table public.cadivor_one_time_bom_orders
  add column if not exists tier text not null default 'standard' check (tier in ('standard','large')),
  add column if not exists last_failed_at timestamptz,
  add column if not exists refund_requested_at timestamptz;

create table if not exists public.cadivor_report_fee_credits (
  id uuid primary key default gen_random_uuid(),
  source_order_id uuid not null unique references public.cadivor_one_time_bom_orders(id),
  user_id uuid not null,
  kind text not null check (kind in ('annual','large')),
  state text not null check (state in ('reserved','redeemed','released')),
  checkout_session_id text unique,
  created_at timestamptz not null default now(),
  redeemed_at timestamptz
);
alter table public.cadivor_report_fee_credits enable row level security;
revoke all on public.cadivor_report_fee_credits from public, anon, authenticated;
grant all on public.cadivor_report_fee_credits to service_role;

create or replace function public.cadivor_reserve_report_fee_credit(p_user_id uuid, p_kind text)
returns uuid language plpgsql security definer set search_path = '' as $$
declare v_order uuid; v_credit uuid; v_price text;
begin
  if p_kind not in ('annual','large') then raise exception 'Invalid credit kind'; end if;
  select small_price_id into v_price from public.cadivor_one_time_price_catalog where singleton;
  if v_price is null then return null; end if;
  select o.id into v_order from public.cadivor_one_time_bom_orders o
    where o.user_id=p_user_id and o.price_id=v_price and o.tier='standard'
      and o.refund_requested_at is null and (p_kind='large' or o.paid_at >= now() - interval '30 days')
      and (o.status='paid' or (p_kind='annual' and o.status='consumed'))
      and not exists (select 1 from public.cadivor_report_fee_credits c
        where c.source_order_id=o.id and c.state <> 'released')
    order by o.paid_at desc for update of o skip locked limit 1;
  if v_order is null then return null; end if;
  insert into public.cadivor_report_fee_credits(source_order_id,user_id,kind,state)
    values (v_order,p_user_id,p_kind,'reserved')
    on conflict (source_order_id) do update set kind=excluded.kind, state='reserved',
      checkout_session_id=null, created_at=now(), redeemed_at=null
    where cadivor_report_fee_credits.state='released' returning id into v_credit;
  return v_credit;
end $$;

create or replace function public.cadivor_finish_report_fee_credit(
  p_credit_id uuid, p_user_id uuid, p_session_id text, p_redeem boolean
) returns boolean language plpgsql security definer set search_path = '' as $$
declare c public.cadivor_report_fee_credits%rowtype;
begin
  select * into c from public.cadivor_report_fee_credits where id=p_credit_id and user_id=p_user_id for update;
  if not found then return false; end if;
  if c.state='redeemed' then return p_redeem and c.checkout_session_id=p_session_id; end if;
  if c.state='released' then return not p_redeem; end if;
  if c.checkout_session_id is distinct from p_session_id then return false; end if;
  if p_redeem then
    if c.kind='large' then
      update public.cadivor_one_time_bom_orders set status='consumed', consumed_at=now()
        where id=c.source_order_id and user_id=p_user_id and status='paid' and refund_requested_at is null;
      if not found then raise exception 'Source report credit unavailable'; end if;
    end if;
    update public.cadivor_report_fee_credits set state='redeemed', redeemed_at=now() where id=c.id;
  else
    update public.cadivor_report_fee_credits set state='released' where id=c.id;
  end if;
  return true;
end $$;

-- Enforce the tier and block concurrent upgrade/refund of the source order.
create or replace function public.cadivor_reserve_one_time_bom_order_v3(p_user_id uuid, p_analysis_id uuid, p_unique_count integer)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare o public.cadivor_one_time_bom_orders%rowtype;
begin
  if p_unique_count is null or p_unique_count < 1 or p_unique_count > 1000 then return null; end if;
  update public.cadivor_one_time_bom_orders set status='paid', reserved_at=null
    where user_id=p_user_id and status='reserved' and analysis_id is null and reserved_at < now() - interval '4 hours';
  select * into o from public.cadivor_one_time_bom_orders b
    where b.user_id=p_user_id and b.status='paid' and b.refund_requested_at is null
      and (p_unique_count <= 100 or b.tier='large')
      and not exists (select 1 from public.cadivor_report_fee_credits c
        where c.source_order_id=b.id and c.kind='large' and c.state in ('reserved','redeemed'))
    order by case when b.tier='standard' then 0 else 1 end, b.paid_at
    for update of b skip locked limit 1;
  if not found then return null; end if;
  update public.cadivor_one_time_bom_orders set status='reserved', reserved_at=now(), analysis_id=p_analysis_id where id=o.id;
  return jsonb_build_object('order_id',o.id,'tier',o.tier);
end $$;

revoke all on function public.cadivor_reserve_report_fee_credit(uuid,text) from public,anon,authenticated;
revoke all on function public.cadivor_finish_report_fee_credit(uuid,uuid,text,boolean) from public,anon,authenticated;
revoke all on function public.cadivor_reserve_one_time_bom_order_v3(uuid,uuid,integer) from public,anon,authenticated;
grant execute on function public.cadivor_reserve_report_fee_credit(uuid,text) to service_role;
grant execute on function public.cadivor_finish_report_fee_credit(uuid,uuid,text,boolean) to service_role;
grant execute on function public.cadivor_reserve_one_time_bom_order_v3(uuid,uuid,integer) to service_role;

create or replace function public.cadivor_claim_failed_report_refund(p_user_id uuid, p_order_id uuid)
returns text language plpgsql security definer set search_path = '' as $$
declare o public.cadivor_one_time_bom_orders%rowtype;
begin
  select * into o from public.cadivor_one_time_bom_orders
    where id=p_order_id and user_id=p_user_id for update;
  if not found or o.status <> 'paid' or o.last_failed_at is null or o.payment_intent_id is null then return null; end if;
  if exists (select 1 from public.cadivor_report_fee_credits c
             where c.source_order_id=o.id and c.state in ('reserved','redeemed')) then return null; end if;
  update public.cadivor_one_time_bom_orders set refund_requested_at=coalesce(refund_requested_at,now()) where id=o.id;
  return o.payment_intent_id;
end $$;
revoke all on function public.cadivor_claim_failed_report_refund(uuid,uuid) from public,anon,authenticated;
grant execute on function public.cadivor_claim_failed_report_refund(uuid,uuid) to service_role;
