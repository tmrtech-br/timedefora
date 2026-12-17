-- 108 - Card 387: o vínculo Sony só vale após teste bem-sucedido.
-- Aditiva e reversível (rollback: alter table public.psn_accounts drop column sony_tested_at).
-- Preenchida somente pelo backend quando o teste do login Sony passa; zerada em novo login/expiração.
alter table public.psn_accounts add column if not exists sony_tested_at timestamptz;

-- Contas já vinculadas não são invalidadas: o último momento em que o servidor as viu "linked" vale como teste
-- (cobre o aceite atual); novas contas passam a exigir o teste explícito.
update public.psn_accounts
   set sony_tested_at = coalesce(last_check_at, updated_at, created_at)
 where status = 'linked' and sony_tested_at is null;
