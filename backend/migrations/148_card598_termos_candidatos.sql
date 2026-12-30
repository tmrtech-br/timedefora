-- Card 598: candidatas para revisão, sem publicar nem determinar vigência.
set local lock_timeout = '3s';
insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
select kind, '2.4', title,
       replace(body,
         'O repasse é apurado após o encerramento da sessão concluída sem pendências, agendado após o intervalo técnico de {prazo_repasse} e processado pela Plataforma exclusivamente por Pix para chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ). O cadastro de uma chave Pix válida no portal é obrigatório para publicar ou republicar consoles. Não há garantia de envio imediato em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.',
         'Para vendas realizadas após o aceite deste termo, o repasse é liberado {prazo_repasse_novo}. O envio segue os meios de recebimento disponíveis na Plataforma. O cadastro de chave Pix válida de titularidade do Proprietário é obrigatório para publicar ou republicar consoles. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores do parâmetro valem somente para novas vendas. Cupons integrais sem pagamento no intermediador mantêm a conferência humana antes da liberação.'),
       false, true, null
from public.policy_documents where kind='owner_terms' and version='2.3'
on conflict (kind, version) do nothing;

-- A candidata herda o termo vigente, inclusive a cláusula de maioridade da migração 146.
do $$
declare
  cur public.policy_documents%rowtype; major integer; minor integer;
  candidate_body text; created_id uuid;
  clause constant text := 'Este prazo se aplica a novas vendas após o aceite deste termo.';
begin
  select * into cur from public.policy_documents where kind='streamer_terms' and is_current for update;
  if not found or cur.version !~ '^\d+\.\d+$' then
    raise exception 'Card 598: termo vigente do streamer sem versão numérica';
  end if;
  if position('A parceria é exclusiva para pessoas com 18 anos ou mais.' in cur.body)=0
     or position('{prazo_streamer}' in cur.body)=0 or position(clause in cur.body)>0 then
    raise exception 'Card 598: conferir maioridade e cláusula de prazo do termo vigente';
  end if;
  candidate_body := replace(cur.body, '{prazo_streamer}', '{prazo_streamer}' ||
    E'\n\nEste prazo se aplica a novas vendas após o aceite deste termo. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores não modificam vendas já realizadas.');
  if candidate_body=cur.body then
    raise exception 'Card 598: a candidata do streamer não foi alterada';
  end if;
  if exists (select 1 from public.policy_documents where kind='streamer_terms' and not is_current
             and requires_legal_review and requires_reacceptance and published_at is null and body=candidate_body) then
    return;
  end if;
  major := split_part(cur.version, '.', 1)::integer;
  minor := split_part(cur.version, '.', 2)::integer + 1;
  while exists (select 1 from public.policy_documents where kind='streamer_terms' and version=major || '.' || minor) loop
    minor := minor + 1;
  end loop;
  insert into public.policy_documents (kind,version,title,body,is_current,requires_legal_review,requires_reacceptance,published_at)
  values ('streamer_terms', major || '.' || minor, cur.title, candidate_body, false, true, true, null)
  on conflict (kind,version) do nothing returning id into created_id;
  if created_id is null or not exists (select 1 from public.policy_documents where id=created_id and body=candidate_body) then
    raise exception 'Card 598: conferir criação da candidata do streamer';
  end if;
end $$;

do $$
declare
  owner_source text; owner_expected text; owner_actual text;
begin
  select body into owner_source from public.policy_documents where kind='owner_terms' and version='2.3';
  owner_expected := replace(owner_source,
    'O repasse é apurado após o encerramento da sessão concluída sem pendências, agendado após o intervalo técnico de {prazo_repasse} e processado pela Plataforma exclusivamente por Pix para chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ). O cadastro de uma chave Pix válida no portal é obrigatório para publicar ou republicar consoles. Não há garantia de envio imediato em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.',
    'Para vendas realizadas após o aceite deste termo, o repasse é liberado {prazo_repasse_novo}. O envio segue os meios de recebimento disponíveis na Plataforma. O cadastro de chave Pix válida de titularidade do Proprietário é obrigatório para publicar ou republicar consoles. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores do parâmetro valem somente para novas vendas. Cupons integrais sem pagamento no intermediador mantêm a conferência humana antes da liberação.');
  select body into owner_actual from public.policy_documents where kind='owner_terms' and version='2.4';
  if owner_expected is null or owner_expected=owner_source or owner_actual is distinct from owner_expected then
    raise exception 'Card 598: conferir corpo da candidata 2.4';
  end if;

end $$;
