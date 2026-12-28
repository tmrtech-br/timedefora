-- 132: Card 582 — cria a nova versão MEL-0015-v3 dos requisitos de sessão/conexão no checkout
-- (conta PSN exclusiva do proprietário + jogos não ficam salvos entre sessões).
-- Preserva integralmente MEL-0015-v1-minuta, MEL-0015-v2, cancellation 2.0 (is_current=true)
-- e todos os aceites históricos em policy_acceptances.
-- Define checkout_connection_policy_version='MEL-0015-v3' sem ligar checkout_connection_consent_enabled.

set local lock_timeout = '3s';

do $$
declare
  v_consent_enabled boolean := false;
begin
  perform pg_advisory_xact_lock(390021);

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'cancellation',
    'MEL-0015-v3',
    'Regras da Sessão, Conexão e Pagamento',
    $conn_v3$
Estas regras integram a contratação realizada na plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco}, e devem ser lidas junto com os Termos de Uso e a Política de Agendamento, Cancelamento e Reembolso. Contato: {canal_suporte} e {email_suporte}.

## 1. Conta PSN do proprietário e progresso dos jogos
A sessão é executada exclusivamente na conta PlayStation Network (PSN) do proprietário do console. Você não pode fazer login, vincular ou utilizar sua própria conta PSN, trocar de perfil no console, acessar dados da conta do proprietário nem realizar compras ou resgates.

Os jogos não ficam salvos para você: o progresso, saves, configurações e demais dados gerados durante a sessão não são mantidos entre sessões e não são salvos nem transferidos para a sua conta. Ao encerrar o tempo contratado, o progresso pode ser sobrescrito, apagado ou reiniciado por sessões seguintes ou rotinas de limpeza do console.

## 2. Requisitos de conexão e teste de rede
Para melhor experiência, recomendamos download de {min_download_mbps} Mbps ou mais, latência de até {max_rtt_ms} ms e variação de até {max_jitter_ms} ms no teste de conexão da plataforma. Esses valores são referências e não garantem desempenho: a rota de rede, o dispositivo, o servidor e o console também influenciam a sessão.

O teste de velocidade e latência é opcional e apenas indicativo: resultados elevados, inconclusivos ou ausentes não impedem a contratação nem retiram direitos de cancelamento, arrependimento ou atendimento.

Quando o limite mensal de retransmissão (relé/TURN) estiver esgotado para o período, o checkout poderá exigir a confirmação prévia do teste de conexão direta com o console antes de liberar o pagamento. Se a conexão direta não for confirmada nessa situação, o pagamento não é liberado e nenhuma cobrança é feita. Se a venda ocorrer com conexão direta confirmada e o vídeo não chegar ao jogador na sessão, o caso será tratado como falha da operação com devolução integral.

## 3. Pagamento, cancelamento e reembolso
O pagamento por Pix ocorre pelo intermediador identificado no checkout (Mercado Pago). A reserva fica provisória por até {tempo_pagamento} minutos e depende da confirmação da transação. Confira jogo, duração, horário e valor antes de pagar.

Cancelamentos com pelo menos {antecedencia_reembolso} minutos de antecedência têm reembolso integral automático. Pedidos com menor antecedência ou após o início são analisados individualmente, preservado o direito legal de arrependimento (art. 49 do CDC) e demais direitos previstos na Política de Agendamento, Cancelamento e Reembolso.

## 4. Registro de ciência
Ao pagar, registramos a versão deste texto, o hash do conteúdo exibido, data e hora do servidor, identificador da conta e da reserva e a categoria do resultado do teste de conexão (ok, alto, inconclusivo ou não feito). A ciência destas regras não implica renúncia a direitos previstos em lei.
$conn_v3$,
    false,
    false,
    now()
  )
  on conflict (kind, version) do nothing;

  -- Proteção contra troca silenciosa em produção: só atualiza checkout_connection_policy_version
  -- para MEL-0015-v3 se checkout_connection_consent_enabled ainda NÃO estiver ligado (true).
  select exists (
    select 1
      from public.global_settings
     where key = 'checkout_connection_consent_enabled'
       and value = 'true'::jsonb
  ) into v_consent_enabled;

  if not v_consent_enabled then
    insert into public.global_settings(key, value)
    values ('checkout_connection_policy_version', '"MEL-0015-v3"'::jsonb)
    on conflict (key) do update
       set value      = excluded.value,
           updated_at = now();
  end if;

  -- Mantém o consentimento no checkout desligado; ativação posterior cabe somente a superadmin.
  insert into public.global_settings(key, value)
  values ('checkout_connection_consent_enabled', 'false'::jsonb)
  on conflict (key) do nothing;
end $$;
