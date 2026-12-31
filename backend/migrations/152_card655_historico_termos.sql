-- Card 655: arquivo de versões dos documentos legais. Aditiva: não muda versão vigente nem aceite.
set local lock_timeout = '3s';

alter table public.policy_documents
  add column change_summary text,    -- "o que mudou", uma linha por item, escrito na publicação
  add column archived_body text;     -- texto como foi exibido ao entrar em vigor (parâmetros já resolvidos)

alter table public.policy_documents add constraint policy_documents_change_summary_ck
  check (change_summary is null or char_length(change_summary) <= 2000);
