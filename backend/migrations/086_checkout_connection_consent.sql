-- MEL-0015: somente estrutura e minuta inativa. Não substitui documentos/aceites anteriores.
alter table public.policy_acceptances add column if not exists connection_evidence jsonb;

insert into public.global_settings(key, value) values ('checkout_connection_consent_enabled', 'false'::jsonb)
on conflict (key) do nothing;

-- Única fonte editável da MINUTA. Depois de ativada/aceita, publicar outra versão para mudar o texto.
insert into public.policy_documents(kind, version, title, body, is_current, requires_legal_review)
values ('cancellation', 'MEL-0015-v1-minuta', 'Requisitos de conexão e pagamento', $draft$
MINUTA — sujeita à revisão jurídica do responsável pela timedefora.

## 1. Requisitos de conexão
Para a qualidade recomendada, sua conexão deve ter pelo menos {min_download_mbps} Mbps de download, até {max_rtt_ms} ms de tempo de resposta e até {max_jitter_ms} ms de variação. São os mesmos parâmetros do teste de conexão da plataforma.
O teste é indicativo, inclui o servidor e a rota até ele e não comprova, isoladamente, a origem de uma falha. Você pode reservar e pagar mesmo com resultado alto, inconclusivo ou sem realizar o teste.

## 2. Atendimento e ressarcimento
A ausência de ressarcimento por falha de conexão somente poderá ser considerada quando houver comprovação de que a causa foi exclusivamente a conexão do usuário, respeitados o Código de Defesa do Consumidor e os direitos legais aplicáveis, inclusive o direito de arrependimento quando cabível.
O resultado do teste não nega estorno automaticamente. Sem comprovação, permanece a política atual de cancelamento e reembolso. Em caso de dúvida ou causas compartilhadas, o caso será encaminhado à análise humana pelo suporte.

## 3. Registro do aceite
Ao aceitar, registramos esta versão, a data e hora do servidor e uma referência ao resultado do teste (ok, alto, inconclusivo ou não feito), sem IP, medições individuais ou outros dados pessoais no resultado. Os aceites anteriores permanecem preservados.
$draft$, false, true)
on conflict (kind, version) do nothing;
