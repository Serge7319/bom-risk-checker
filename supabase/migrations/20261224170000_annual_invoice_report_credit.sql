-- Reserve a report fee for an already-paid annual subscription invoice.
-- Invoice IDs share the credit's unique checkout reference for replay safety.
create or replace function public.cadivor_reserve_invoice_report_credit(
  p_user_id uuid, p_invoice_id text, p_paid_at timestamptz
) returns uuid language plpgsql security definer set search_path = '' as $$
declare v_credit uuid; v_order uuid; v_price text;
begin
  if p_invoice_id is null or p_invoice_id !~ '^in_[A-Za-z0-9]+$' or p_paid_at is null then return null; end if;
  select id into v_credit from public.cadivor_report_fee_credits
    where user_id=p_user_id and kind='annual' and checkout_session_id=p_invoice_id
      and state in ('reserved','redeemed') for update;
  if found then return v_credit; end if;
  select small_price_id into v_price from public.cadivor_one_time_price_catalog where singleton;
  if v_price is null then return null; end if;
  select o.id into v_order from public.cadivor_one_time_bom_orders o
    where o.user_id=p_user_id and o.price_id=v_price and o.tier='standard'
      and o.status in ('paid','consumed') and o.refund_requested_at is null
      and o.paid_at between p_paid_at - interval '30 days' and p_paid_at
      and not exists (select 1 from public.cadivor_report_fee_credits c
        where c.source_order_id=o.id and c.state <> 'released')
    order by o.paid_at desc for update of o skip locked limit 1;
  if v_order is null then return null; end if;
  insert into public.cadivor_report_fee_credits(source_order_id,user_id,kind,state,checkout_session_id)
    values (v_order,p_user_id,'annual','reserved',p_invoice_id)
    on conflict (source_order_id) do update set kind='annual',state='reserved',
      checkout_session_id=excluded.checkout_session_id,created_at=now(),redeemed_at=null
      where cadivor_report_fee_credits.state='released' returning id into v_credit;
  return v_credit;
end $$;
revoke all on function public.cadivor_reserve_invoice_report_credit(uuid,text,timestamptz) from public,anon,authenticated;
grant execute on function public.cadivor_reserve_invoice_report_credit(uuid,text,timestamptz) to service_role;
