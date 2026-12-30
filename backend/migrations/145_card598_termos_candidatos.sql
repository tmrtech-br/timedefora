-- Card 598: candidatas para revisão, sem publicar ou determinar vigência.
-- A ativação depende da decisão sobre o aviso contratual e de novo aceite.
insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
select kind, '2.4', title,
       replace(body,
         'O repasse é apurado após o encerramento da sessão concluída sem pendências, agendado após o intervalo técnico de {prazo_repasse} e processado pela Plataforma exclusivamente por Pix para chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ). O cadastro de uma chave Pix válida no portal é obrigatório para publicar ou republicar consoles. Não há garantia de envio imediato em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.',
         'O repasse é liberado {prazo_repasse_novo}. O envio pode ser realizado por Pix ou Stripe, conforme o meio disponível. O cadastro de uma chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ) é obrigatório para publicar ou republicar consoles. Repasses pendentes são recalculados quando o prazo for alterado.'),
       false, true, null
from public.policy_documents where kind='owner_terms' and version='2.3';

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
select kind, 'card598-v1', title, body, false, true, null
from public.policy_documents where kind='streamer_terms' and is_current;
