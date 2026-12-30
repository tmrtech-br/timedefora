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

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
select kind, '1.3', title,
       replace(body, '{prazo_streamer}', '{prazo_streamer}' || E'\n\nEste prazo se aplica a novas vendas após o aceite deste termo. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores não modificam vendas já realizadas.'),
       false, true, null
from public.policy_documents where kind='streamer_terms' and is_current
on conflict (kind, version) do nothing;

do $$
declare
  owner_source text; owner_expected text; owner_actual text;
  streamer_source text; streamer_expected text; streamer_actual text;
begin
  select body into owner_source from public.policy_documents where kind='owner_terms' and version='2.3';
  owner_expected := replace(owner_source,
    'O repasse é apurado após o encerramento da sessão concluída sem pendências, agendado após o intervalo técnico de {prazo_repasse} e processado pela Plataforma exclusivamente por Pix para chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ). O cadastro de uma chave Pix válida no portal é obrigatório para publicar ou republicar consoles. Não há garantia de envio imediato em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.',
    'Para vendas realizadas após o aceite deste termo, o repasse é liberado {prazo_repasse_novo}. O envio segue os meios de recebimento disponíveis na Plataforma. O cadastro de chave Pix válida de titularidade do Proprietário é obrigatório para publicar ou republicar consoles. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores do parâmetro valem somente para novas vendas. Cupons integrais sem pagamento no intermediador mantêm a conferência humana antes da liberação.');
  select body into owner_actual from public.policy_documents where kind='owner_terms' and version='2.4';
  if owner_expected is null or owner_expected=owner_source or owner_actual is distinct from owner_expected then
    raise exception 'Card 598: conferir corpo da candidata 2.4';
  end if;
  select body into streamer_source from public.policy_documents where kind='streamer_terms' and is_current;
  streamer_expected := replace(streamer_source, '{prazo_streamer}', '{prazo_streamer}' || E'\n\nEste prazo se aplica a novas vendas após o aceite deste termo. Vendas anteriores mantêm o prazo aplicável quando foram feitas; alterações posteriores não modificam vendas já realizadas.');
  select body into streamer_actual from public.policy_documents where kind='streamer_terms' and version='1.3';
  if streamer_expected is null or streamer_expected=streamer_source or streamer_actual is distinct from streamer_expected then
    raise exception 'Card 598: conferir corpo da candidata 1.3';
  end if;
end $$;
