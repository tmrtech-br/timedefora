-- Card 601: candidatura pública de streamer. Aditiva.
set local lock_timeout = '3s';

create table public.streamer_applications (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(name) between 2 and 60),
  email text not null check (email = lower(email) and length(email) <= 254),
  channel_url text not null check (length(channel_url) <= 200),
  platforms text[] not null check (cardinality(platforms) between 1 and 4
    and platforms <@ array['twitch', 'youtube', 'kick', 'tiktok', 'instagram', 'other']),
  audience text not null check (audience in ('upto_500', '500_2k', '2k_10k', '10k_50k', 'over_50k')),
  whatsapp text not null default '' check (length(whatsapp) <= 11),
  message text not null default '' check (length(message) <= 500),
  -- 'unconfirmed' espera o clique no link enviado ao e-mail e não aparece na fila.
  status text not null default 'unconfirmed'
    check (status in ('unconfirmed', 'new', 'review', 'approved', 'rejected', 'duplicate')),
  confirm_token_hash text unique,        -- HMAC do código do link
  confirm_expires_at timestamptz,
  confirmation_sent_at timestamptz,
  confirmation_attempts int not null default 0,   -- falhas de envio do link
  confirmation_retry_at timestamptz,               -- não tentar de novo antes disto
  email_confirmed_at timestamptz,
  -- Concordância no envio (o aceite formal, com senha, continua no portal).
  terms_policy_id uuid not null references public.policy_documents(id),
  terms_version text not null,
  terms_text_hash text not null,
  terms_accepted_at timestamptz not null,
  adult_declared_at timestamptz not null,   -- "Declaro ter 18 anos ou mais", marcado no envio
  ip_hash text,                          -- HMAC (o IP em claro não é guardado); apagado em 2 dias
  decided_at timestamptz,
  decided_by uuid references public.users(id),
  rejection_reason text,
  rejection_email_at timestamptz,
  -- E-mail e canal normalizados: só para reconhecer candidatura repetida.
  email_key text not null,
  channel_key text not null,
  duplicate_auto boolean not null default false,
  duplicate_of uuid references public.streamer_applications(id) on delete set null,
  duplicate_streamer_id uuid references public.streamers(id) on delete set null,
  streamer_id uuid references public.streamers(id) on delete set null,
  created_at timestamptz not null default now()
);
create index streamer_applications_created_idx on public.streamer_applications (created_at);
create index streamer_applications_status_idx on public.streamer_applications (status, created_at desc);
create index streamer_applications_email_idx on public.streamer_applications (email);
create index streamer_applications_email_key_idx on public.streamer_applications (email_key);
create index streamer_applications_channel_key_idx on public.streamer_applications (channel_key);
create index streamer_applications_streamer_idx on public.streamer_applications (streamer_id);

-- Histórico próprio: a auditoria geral é expurgada em 90 dias.
create table public.streamer_application_events (
  id bigint generated always as identity primary key,
  application_id uuid not null references public.streamer_applications(id) on delete cascade,
  at timestamptz not null,
  by_user uuid references public.users(id),
  note text not null
);
create index streamer_application_events_app_idx on public.streamer_application_events (application_id, id);

alter table public.streamer_applications enable row level security;
alter table public.streamer_application_events enable row level security;
revoke all on public.streamer_applications, public.streamer_application_events from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.streamer_applications, public.streamer_application_events from anon, authenticated;
  end if;
end $$;

-- Cadastro criado por candidatura: o código de convite só vale para a conta do mesmo e-mail.
alter table public.streamers add column invite_same_email boolean not null default false;

-- Versão que não exige novo aceite de quem já aceitou uma anterior.
alter table public.policy_documents add column requires_reacceptance boolean not null default true;

-- Política de Privacidade: versão nova = a vigente + os candidatos (texto da revisão jurídica do PR 888).
do $$
declare
  cur public.policy_documents%rowtype;
  major int;
  minor int;
  body text;
begin
  select * into cur from public.policy_documents where kind = 'privacy' and is_current for update;
  if not found then return; end if;
  major := coalesce(substring(cur.version from '^(\d+)')::int, 1);
  minor := coalesce(substring(cur.version from '^\d+\.(\d+)')::int, 0) + 1;
  while exists (select 1 from public.policy_documents where kind = 'privacy' and version = major || '.' || minor) loop
    minor := minor + 1;
  end loop;
  -- Abertura e tabela de retenção (seção 6) passam a citar os candidatos. Se o texto vigente mudou e um trecho não
  -- for encontrado, a migração falha (e nada é aplicado) em vez de publicar a Política pela metade.
  body := replace(cur.body, 'de jogadores, proprietários e pessoas que procuram o suporte',
    'de jogadores, proprietários, parceiros streamers, candidatos à parceria e pessoas que procuram o suporte');
  body := regexp_replace(body, '(\r?\n\r?\nApós o encerramento da conta)',
    E'\n| Candidaturas de streamer | Sem confirmação: até 48 horas; código do IP: cerca de 2 dias; sem decisão: 30 dias após o envio; aprovadas: 6 meses após a aprovação; recusadas e duplicadas: 90 dias | Apagadas quando o e-mail da conta é confirmado |\\1');
  if strpos(body, 'parceiros streamers, candidatos à parceria') = 0 then
    raise exception 'Migração 146: a abertura da Política de Privacidade % não tem o trecho esperado', cur.version;
  end if;
  if strpos(body, '| Candidaturas de streamer |') = 0 then
    raise exception 'Migração 146: a tabela de retenção da Política de Privacidade % não foi encontrada', cur.version;
  end if;
  update public.policy_documents set is_current = false, updated_at = now() where id = cur.id;
  insert into public.policy_documents
    (kind, version, title, body, is_current, requires_legal_review, requires_reacceptance, published_at)
  values ('privacy', major || '.' || minor, cur.title, rtrim(body, E' \r\n') || E'\n\n' || $candidates$## 12. Candidatura a parceiro streamer
Quem se candidata à parceria de streamer pelo formulário do site informa nome, e-mail, link do canal, plataformas, tamanho da audiência e, se quiser, WhatsApp e uma mensagem. Registramos também a versão dos Termos do Streamer com que a pessoa concordou, a data, a hora e, por cerca de 2 dias, um código derivado do endereço IP. Não envie na mensagem documentos, dados bancários ou informações sensíveis.

A candidatura só é analisada depois que o e-mail é confirmado pelo link enviado. Sem a confirmação, os dados são apagados em até 48 horas.

Usamos esses dados para avaliar a candidatura, responder à pessoa e, se aprovada, criar o cadastro da parceria, como procedimento preliminar a um contrato a pedido do titular (art. 7º, V, da LGPD). Para prevenir abuso e fraude, limitamos envios, identificamos candidaturas repetidas e conferimos se o e-mail coincide com o de um proprietário de console cadastrado (art. 7º, IX). Se o e-mail for o de uma conta que registrou interesse em alugar um console, a equipe vê essa indicação.

O WhatsApp é opcional e usado para contato sobre a candidatura. Se ela for aprovada, o número passa a constar no cadastro da parceria para contato sobre ela.

Candidaturas recusadas são apagadas 90 dias depois da recusa, e as duplicadas, até 90 dias depois do envio ou da marcação, para permitir conferência e contestação. Candidaturas sem decisão são apagadas 30 dias após o envio. As aprovadas são apagadas 6 meses após a aprovação; o cadastro da parceria continua guardado, até pedido de exclusão ou exclusão da conta. Quem é recusado pode se candidatar de novo depois de 3 dias; tentativas antes disso são descartadas, ficando no registro de segurança apenas um código derivado do e-mail.

Os e-mails são enviados pelo provedor indicado na seção 4. O titular pode pedir acesso, correção ou exclusão dos dados, mesmo sem ter conta, pelo e-mail {email_privacidade}.$candidates$,
    true, cur.requires_legal_review, false, now());
end $$;

-- Motivos de recusa prontos: a equipe escolhe um; o texto é o que o candidato recebe. Não se apaga, desativa.
create table public.streamer_rejection_reasons (
  id uuid primary key default gen_random_uuid(),
  title text not null check (length(title) between 2 and 80),
  text text not null check (length(text) between 10 and 500),
  active boolean not null default true,
  position int not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
alter table public.streamer_rejection_reasons enable row level security;
revoke all on public.streamer_rejection_reasons from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.streamer_rejection_reasons from anon, authenticated;
  end if;
end $$;
insert into public.streamer_rejection_reasons (title, text, position) values
  ('Perfil do canal', 'O canal ainda não se encaixa no perfil que buscamos agora.', 10),
  ('Informações insuficientes', 'As informações enviadas não foram suficientes para avaliar a parceria.', 20),
  ('Audiência abaixo do mínimo', 'A audiência do canal está abaixo do mínimo que buscamos no momento.', 30),
  ('Parceria já existente', 'Já temos uma parceria para este canal.', 40),
  ('Link do canal inválido', 'Não conseguimos abrir o link do canal informado.', 50);

-- Termos do Streamer: versão nova (novo aceite) = a vigente + a regra dos 18 anos, antes da primeira seção.
do $$
declare
  cur public.policy_documents%rowtype;
  major int;
  minor int;
  clause text := 'A parceria é exclusiva para pessoas com 18 anos ou mais.';
begin
  -- Candidata do card 598 (copiada do texto vigente): recebe a frase para não apagá-la se for publicada depois.
  update public.policy_documents
    set body = regexp_replace(body, '(## 1\.)', clause || E'\n\n\\1'), updated_at = now()
    where kind = 'streamer_terms' and version = 'card598-v1' and not is_current
      and strpos(body, clause) = 0 and strpos(body, '## 1.') > 0;
  select * into cur from public.policy_documents where kind = 'streamer_terms' and is_current for update;
  if not found or strpos(cur.body, clause) > 0 then return; end if;
  if strpos(cur.body, '## 1.') = 0 then
    raise exception 'Migração 146: os Termos do Streamer % não têm a primeira seção esperada', cur.version;
  end if;
  major := coalesce(substring(cur.version from '^(\d+)')::int, 1);
  minor := coalesce(substring(cur.version from '^\d+\.(\d+)')::int, 0) + 1;
  while exists (select 1 from public.policy_documents where kind = 'streamer_terms' and version = major || '.' || minor) loop
    minor := minor + 1;
  end loop;
  update public.policy_documents set is_current = false, updated_at = now() where id = cur.id;
  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values ('streamer_terms', major || '.' || minor, cur.title,
    regexp_replace(cur.body, '(## 1\.)', clause || E'\n\n\\1'), true, cur.requires_legal_review, now());
end $$;
