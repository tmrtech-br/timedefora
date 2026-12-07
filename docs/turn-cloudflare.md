# TURN Cloudflare — BUG-0029

Configuração exclusivamente no ambiente privado do backend: `TURN_ENABLED` (false),
`CLOUDFLARE_TURN_KEY_ID`, `CLOUDFLARE_TURN_API_TOKEN` (sem padrões),
`TURN_CREDENTIAL_TTL_S` (300 s, limitado a 60..3600), `TURN_MONTHLY_LIMIT_GB`
(800 GB decimais) e `TURN_CRED_RATE_PER_MIN` (30 por minuto, por sessão e usuário) e
`TURN_RESERVE_GB_PER_HOUR` (6, limitado a 1..48).
Desligar: `TURN_ENABLED=false`. Ausência de qualquer chave mantém exatamente o
`WEBRTC_ICE_SERVERS` atual. Preparar a migration 082 antes de habilitar; este card não a aplica.

O backend faz uma tentativa HTTP com timeout de 3 s; falhas retornam o ICE padrão.
A resposta tem `Cache-Control: no-store`. O navegador devolve `turn_ticket` dentro
da oferta: envelope AES-GCM efêmero, vinculado à sessão e validade, para a API
encaminhar os mesmos `ice_servers` ao agente, inclusive entre workers diferentes.
Não registrar respostas, ofertas completas ou tickets. O agente usa a configuração
somente no peer; ofertas sem esse campo usam seu config estático. Nenhuma
credencial TURN é persistida no banco ou em disco.

O navegador amostra o par selecionado a cada 2 s e envia deltas de bytes de vídeo
recebidos via relay a cada 60 s, na falha e na desmontagem. POST autenticado
`/sessions/{sid}/turn-usage`: corpo `{via_relay, bytes}` e UUID no header
`X-Turn-Report-ID`. Repetições mantêm o ID; a chave sessão/relatório impede soma
duplicada inclusive após a virada do mês. Resposta só contém `via_relay`.
Falha de envio, encerramento abrupto e amostragem durante troca de rota podem
subestimar o tráfego: relatórios do navegador não são uma medição de faturamento.

Por isso a API reserva **6 GB/h** (`TURN_RESERVE_GB_PER_HOUR`) desde a emissão até o fim contratado + TTL,
separado por mês UTC, mesmo se o navegador não reportar ou disser que usa STUN.
Renovações cobrem apenas tempo adicional. O total efetivo é a soma, por sessão,
do **maior** entre bytes reportados e reserva; relatórios nunca liberam reserva.
Locks mensais serializam reservas e relatórios entre workers. Reservas permanecem
no mês mesmo após encerramento; o mês seguinte começa com seu próprio contador.
Emissões que ultrapassariam o teto caem para STUN; atingir o teto também impede
novas emissões. Não há contador nem orçamento numérico na resposta ao jogador.

É um teto conservador de **emissão de credenciais**, não um hard cap da Cloudflare:
a API não enxerga áudio/overhead/retransmissões nem encerra allocations já abertas.
TTL de credencial não garante interrupção de uma allocation existente. Monitorar
também o consumo na Cloudflare; para interrupção imediata, o operador deve revogar
a chave no provedor. Não há validação real em 5G nem uso de chave real neste card.

Verificado por conversão local de configuração (sem rede): aiortc 1.17.0 / aioice
0.15.1 aceitam TURN UDP/TCP 3478 e TLS 443/5349 com username/password. O aiortc
usa somente o primeiro servidor TURN da lista; failover entre URLs e conexão
com relay real não foram confirmados. Ambos os peers ainda recebem a lista completa.

Referência do contrato: [Cloudflare Generate Credentials](https://developers.cloudflare.com/realtime/turn/generate-credentials/).
