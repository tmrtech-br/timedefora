-- Card 597 (Portal do Streamer, S1): vínculo por convite, termos do streamer e autorização de proprietário.
set local lock_timeout = '3s';

alter table public.streamers
  add column user_id uuid references public.users(id),
  add column linked_at timestamptz,
  add column linked_via text check (linked_via in ('invite', 'migration')),
  add column owner_authorized boolean not null default false,
  add column payout_blocked_at timestamptz;   -- vínculo desfeito: Pix manual parado até novo vínculo ou nova chave
alter table public.streamers add constraint streamers_link_ck
  check ((user_id is null) = (linked_at is null) and (user_id is null) = (linked_via is null));
-- Um usuário, um cadastro ativo. Arquivado guarda o vínculo (histórico e valor ainda devido) sem ocupar a vaga.
create unique index streamers_user_uidx on public.streamers (user_id) where user_id is not null and status <> 'archived';

-- E-mail novo desfaz o vínculo em QUALQUER versão da API (a antiga continua no ar entre a migração e a publicação).
create function public.streamers_email_unlink() returns trigger language plpgsql set search_path = public as $$
begin
  if lower(coalesce(new.email, '')) is distinct from lower(coalesce(old.email, '')) and old.user_id is not null then
    new.user_id := null;
    new.linked_at := null;
    new.linked_via := null;
    if new.destination_enc is not distinct from old.destination_enc then
      new.payout_blocked_at := now();
    end if;
  end if;
  return new;
end $$;
create trigger streamers_email_unlink before update of email on public.streamers
  for each row execute function public.streamers_email_unlink();

-- Convite: o código vai só no e-mail. `selector` localiza o cadastro (para contar tentativas por cadastro) e não
-- é segredo; a parte secreta do código é guardada apenas como HMAC.
create table public.streamer_invites (
  id uuid primary key default gen_random_uuid(),
  streamer_id uuid not null references public.streamers(id) on delete cascade,
  selector text not null unique check (length(selector) = 6),
  code_hash text not null,
  email text not null,
  expires_at timestamptz not null,
  used_at timestamptz,
  used_by uuid references public.users(id),
  invalidated_at timestamptz,
  attempts integer not null default 0 check (attempts >= 0),
  locked_until timestamptz,
  created_by uuid references public.users(id),
  created_at timestamptz not null default now()
);
create index streamer_invites_streamer_idx on public.streamer_invites (streamer_id, created_at desc);
alter table public.streamer_invites enable row level security;
revoke all on table public.streamer_invites from public;
do $$ declare role_name text; begin
  foreach role_name in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('revoke all on table public.streamer_invites from %I', role_name);
    end if;
  end loop;
end $$;

-- Preenche os vínculos atuais com a regra de recebedor que valia até aqui (conta de proprietário escolhida ou,
-- sem ela, e-mail confirmado). Ficam sem vínculo, para o dono resolver: pessoa da equipe, conta excluída e a mesma
-- conta em mais de um cadastro não arquivado. Conferir com scripts/sql/streamer_vinculos_conferencia.sql.
-- BACKFILL-INICIO
with wanted as (
  select s.id, s.status, coalesce(s.owner_user_id, (select u.id from public.users u
      where lower(u.email) = lower(s.email) and u.email_verified_at is not null and u.status <> 'deleted' limit 1)) user_id
  from public.streamers s where s.user_id is null
)
update public.streamers s set user_id = w.user_id, linked_at = now(), linked_via = 'migration'
from wanted w join public.users u on u.id = w.user_id
where s.id = w.id and u.deleted_at is null and u.status <> 'deleted'
  and not exists (select 1 from public.role_assignments ra join public.roles r on r.id = ra.role_id
                  where ra.user_id = w.user_id and ra.revoked_at is null and r.code in ('operator', 'admin', 'superadmin'))
  and (w.status = 'archived'
       or (select count(*) from wanted o where o.user_id = w.user_id and o.status <> 'archived') = 1);
-- BACKFILL-FIM

-- Termos do streamer: mesmo mecanismo dos termos do proprietário (documento versionado + aceite).
alter table public.policy_documents drop constraint policy_documents_kind_check;
alter table public.policy_documents add constraint policy_documents_kind_check
  check (kind in ('terms', 'privacy', 'cancellation', 'owner_terms', 'streamer_terms'));
alter table public.policy_acceptances drop constraint policy_acceptances_context_check;
alter table public.policy_acceptances add constraint policy_acceptances_context_check
  check (context in ('signup', 'checkout', 'update', 'owner_enrollment', 'streamer_enrollment'));
create unique index policy_acceptances_streamer_uq
  on public.policy_acceptances (user_id, policy_id) where context = 'streamer_enrollment';

-- Texto aprovado pelo dono em 29/12/2026. Para trocar o texto, publique uma versão nova em
-- Parâmetros > Documentos legais (tipo "Termos do streamer"); quem aceitou a anterior aceita de novo.
insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values ('streamer_terms', '1.1', 'Termos do Streamer', $streamer$
Este termo regula a parceria de divulgação por cupom entre você ("Streamer") e a plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). O aceite é registrado com a sua conta, a versão deste texto, data, hora e IP. Dúvidas: {email_suporte}.

## 1. Quando a comissão é devida
A comissão é calculada sobre o preço cheio da venda feita com o seu cupom, antes do desconto, e só é devida sobre sessão realizada sem pendência. Enquanto houver incidente aberto ou sem responsabilidade definida, cancelamento ou estorno em andamento, contestação do pagamento, estorno recusado ou sessão encerrada fora do normal, o valor fica retido até a análise da equipe, que pode liberá-lo ou rejeitá-lo.

Não há comissão quando o jogador não comparece sem ter usado a compra, quando recebe o valor de volta por inteiro ou quando o incidente é de responsabilidade do próprio jogador. Falha do console compensada reduz a comissão na mesma proporção.

## 2. Percentual e reembolso
Vale o percentual do seu cadastro no momento da compra: mudanças posteriores não alcançam vendas já feitas. Reembolso parcial reduz a comissão na mesma proporção do valor devolvido.

## 3. Cupom em console próprio
O cupom não vale em console que seja seu, identificado pela conta, pelo e-mail ou pela chave Pix em comum.

## 4. Prazo de liberação
{prazo_streamer}

O envio é registrado pela Plataforma. Valores podem ser descontados para compensar dívidas ou reversões de repasses anteriores. A Plataforma pode alterar o dia e a hora do repasse.

## 5. Para receber
A chave Pix é exigida para o repasse por Pix: informe a chave ao suporte para registrá-la no seu cadastro de streamer. Quando o repasse pelo Stripe estiver ativo para a sua conta, é preciso ter a conta Stripe vinculada e ativa. Sem o dado exigido pela via usada, o valor fica retido, sem juros ou correção, e não é perdido; é enviado depois que o cadastro estiver completo.

## 6. Ambiente de teste do Stripe
Tudo o que aparecer marcado como teste do Stripe não move dinheiro real e não substitui o repasse por Pix.

## 7. Dados pessoais (LGPD) e contato
Usamos seu nome, e-mail, canais informados, chave Pix (guardada cifrada), cupons, vendas, comissões, repasses e os registros de aceite (data, hora e IP) para operar a parceria, pagar, prevenir fraude e cumprir obrigações legais. Os dados de pagamento podem ser tratados pelo provedor de pagamento. Você não recebe dados que identifiquem os jogadores. Para exercer seus direitos ou tirar dúvidas, escreva para {email_privacidade} ou use o suporte do site.

## 8. Vigência e encerramento
A parceria pode ser encerrada por qualquer das partes. O cupom é desativado no encerramento e o vínculo da conta pode ser desfeito pela equipe, com motivo registrado e aviso a você. Comissões já devidas continuam sujeitas a estas regras.
$streamer$, true, false, now())
on conflict (kind, version) do nothing;
