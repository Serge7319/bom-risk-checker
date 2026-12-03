-- Keep a minimal, service-role-only record of successfully completed free audits.
-- Email is already stored in this table when a visitor requests the verified full report.
alter table public.cadivor_public_bom_leads
    add column if not exists completed_at timestamptz,
    add column if not exists qa_mode boolean not null default false;

comment on column public.cadivor_public_bom_leads.completed_at is
    'Set only after the visitor confirms their email and the full free audit completes.';
comment on column public.cadivor_public_bom_leads.qa_mode is
    'True for server-verified QA audits; exclude these from prospect lists.';

-- Backfill still-retained reports before their larger audit records are cleaned up.
update public.cadivor_public_bom_leads as lead
set completed_at = report.full_enriched_at,
    qa_mode = coalesce(report.qa_mode, false)
from public.cadivor_public_bom_stress_tests as report
where lead.report_id = report.id
  and report.full_enriched_at is not null;

create index if not exists cadivor_public_bom_leads_completed_at_idx
    on public.cadivor_public_bom_leads (completed_at desc)
    where completed_at is not null and qa_mode = false;

-- RLS and grants are unchanged: this table remains inaccessible to anon/authenticated
-- and can only be read by the trusted server-side service role.
