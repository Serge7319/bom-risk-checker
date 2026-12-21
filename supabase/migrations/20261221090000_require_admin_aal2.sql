-- Enroll and verify a TOTP factor for every platform administrator before applying.
-- Workspace-level roles are unaffected.
create or replace function public.cadivor_is_admin()
returns boolean
language sql
stable security definer
set search_path to 'public', 'auth'
as $function$
  select auth.uid() is not null
     and coalesce(auth.jwt() ->> 'aal', 'aal1') = 'aal2'
     and public.cadivor_current_account_is_active()
     and exists (
       select 1 from public.users user_profile
       where user_profile.id = auth.uid()
         and lower(coalesce(user_profile.role, '')) = 'admin'
     );
$function$;
