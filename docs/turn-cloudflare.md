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
Renovações cobrem apenas tempo adicional. O total efetivo é a soma das **reservas**.
Os bytes reportados pelo navegador são guardados só para consulta e **nunca** aumentam
o total (card 422: um único relatório esgotava o mês), nem liberam reserva. O
acumulado informado de cada sessão também não passa da reserva dela.

**Mudança sem chave da Cloudflare:** antes valia o maior entre informado e reservado;
agora vale só o reservado. Se o uso real de uma sessão passar da reserva
(`TURN_RESERVE_GB_PER_HOUR`), o teto não enxerga o excedente: conferir o painel da
Cloudflare ou configurar a chave de leitura.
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


## Uso real e avisos — card #422

Com `CLOUDFLARE_ACCOUNT_ID` e `CLOUDFLARE_ANALYTICS_API_TOKEN`, o worker consulta a
cada 15 min a soma `egressBytes` do mês (GraphQL `callsTurnUsageAdaptiveGroups`,
conta inteira) e o teto passa a valer: **medido + 10% + reservas ainda abertas ou
encerradas há menos de 2 h**. Se a consulta falhar, a última medição boa vale por até
6 h; depois disso, ou sem chave, volta o cálculo por reserva. Resposta vazia, formato
estranho ou zero havendo sessões que usaram o relé contam como falha. Os 10% e as 2 h
são margens escolhidas sem dado de atraso da Cloudflare: comparar com o painel dela
na primeira semana.

Administradores recebem aviso (sino + e-mail) em 70% e no esgotamento (quando não cabe
mais 1 h), um de cada por mês, e no máximo um por dia se a medição parar. O painel
`/admin` mostra o cartão "Relé de vídeo — mês atual". O mês é UTC (zera às 21h de
Brasília do último dia).

### Como o owner cria a chave só de leitura

1. Entrar em <https://dash.cloudflare.com/profile/api-tokens> → **Create Token** →
   **Create Custom Token** → **Get started**.
2. Nome: `timedefora-turn-leitura`. Em **Permissions**: `Account` →
   `Account Analytics` → `Read`. Não adicionar mais nenhuma permissão.
3. Em **Account Resources**: `Include` → somente a conta do relé.
4. **Continue to summary** → **Create Token**. A chave aparece uma única vez.
5. O **Account ID** está na página inicial da conta (também aparece na URL:
   `dash.cloudflare.com/<account-id>`).
6. No PC da API, no **mesmo usuário do Windows que roda a API** (a proteção DPAPI é
   por usuário), na pasta onde está o `Iniciar-Api.ps1`:

   ```powershell
   Read-Host 'Account ID' | Set-Content cloudflare-account-id.txt
   Read-Host 'Token' -AsSecureString | ConvertFrom-SecureString | Set-Content turn-analytics-token.dpapi
   ```

Nunca enviar a chave por chat, e-mail ou commit. Antes de reiniciar a API com a chave,
aplicar a **migration 111** (autorização do owner); reiniciar só sem sessões ativas.
Para desligar, apagar os dois arquivos e reiniciar.

## Venda só com conexão direta — card #422, parte 2

Exigido no checkout apenas quando o relé está ligado e o saldo livre do mês não cobre as
sessões confirmadas que ainda vão acontecer mais a reserva atual. O navegador abre um
canal de dados só com STUN até o PC do agente (`/v1/direct-probe/*`, sem tocar no vídeo
de quem está jogando); a API pergunta ao agente se recebeu o código e emite um
comprovante de 10 min preso à reserva, ao usuário e ao IP. Agente antigo (sem
`direct_probe_v1`) ou fora do ar: não há venda nesse modo.

Venda feita assim em que o jogador tenta entrar e nenhum quadro chega ao navegador é
falha da plataforma: estorno automático. "Tentou entrar" é a entrada registrada ou um
pedido de entrada do próprio dono da reserva dentro do horário pago, mesmo recusado.
Quem não fez nenhum pedido continua como ausência, sem devolução automática; isso inclui
quem não conseguiu nem alcançar o site (o servidor não tem como distinguir: tratar pelo
suporte). O aviso de primeiro quadro só conta se for da geração de vídeo atual. Limites: passar no teste não garante a rede no
horário; o canal é leve e não mede qualidade.

Antes de publicar a API: aplicar a **migration 112** (autorização do owner). Depois,
atualizar e reiniciar o ConsoleAgent (sem sessões ativas) e testar em 4G e Wi-Fi.

## Espectador — card #360

O grant autenticado recebe credenciais efêmeras somente após a admissão pela
`spectator_authority`. A migration **107**
cria `turn_spectator_usage`, necessária porque a 082 vincula o contador de jogo a
`game_sessions`. Aplicação da 107 depende de autorização; este card somente a cria.
Não reaplicar a 082 já existente em produção. `TURN_ENABLED` permanece **false**
até autorização explícita do owner após o merge.

Cada grant reserva **1 GB/h** até seu vencimento, sem reduzir a reserva do jogador.
O lock de `turn_usage` mantém o teto mensal compartilhado de **800 GB**. Emissões
repetidas para o mesmo período não duplicam reserva. Não há contador no cliente.
O TTL é o tempo restante do grant (hoje até 60 s), menos 4 s de margem para a
chamada externa de timeout 3 s; nenhuma alteração amplia a duração do grant.
A API revalida o grant após a Cloudflare responder. Grants vencidos ou revogados
não recebem ticket. O ticket AES-GCM distingue o espectador pelo campo spectator_grant e seu ID;
a oferta autentica novamente o grant e nunca encaminha credenciais injetadas
pelo cliente. Falhas do provedor/teto/desligamento preservam o ICE padrão STUN.

O agente recebe as credenciais apenas na oferta autenticada pela API e usa
`connection_ice_servers` por peer. O fallback compartilhado não é alterado.
O aiortc usa **somente o primeiro TURN** da lista: a ordem do provedor é mantida,
sem prometer failover UDP/TCP/TLS automático. Configurar os fallbacks do backend
e agente somente com STUN público; nunca adicionar TURN estático ao frontend,
env público ou `config.json`. Logs de aioice/aiortc são omitidos no contexto TURN.

O frontend consulta `getStats` ao conectar e registra `espectador_relay` com um
booleano do par selecionado, sem IP, SDP ou credenciais. Reteste manual pendente:
com autorização do owner para habilitar TURN, abrir espectador em 5G/CGNAT,
confirmar ICE `connected` e `espectador_relay: { relay: true }`, assistir até o
vencimento do grant e repetir com TURN desligado. Validar renovação da allocation,
banda real e comportamento ao vencer; TTL não implica corte imediato no provedor.
Nenhum teste real, restart, deploy ou migração em produção foi executado.


### Rollout obrigatório e compatibilidade — ressalvas R1/R2

1. Atualizar primeiro o **ConsoleAgent em todos os consoles** e confirmar o anúncio
   `spectator_turn_v1` em suas capacidades; o backend consulta o anúncio autenticado.
2. Com autorização do owner, aplicar a **migration 107**. Não reaplicar a 082.
3. Somente com novo **ok explícito do owner**, habilitar `TURN_ENABLED` e realizar
   o reteste autorizado em 5G/CGNAT. A entrega deste PR não liga a flag.

O backend pode ser atualizado com a flag desligada. Agente antigo ou sem anúncio
explícito de `spectator_turn_v1` recebe o fluxo STUN: não são emitidos ticket/
credenciais de TURN nem reservados bytes para ele. Na oferta, o adaptador verifica
novamente a capacidade antes de encaminhar `ice_servers`, protegendo também um
rollback do agente entre a emissão do grant e a negociação. Sem capacidade ou em
falha da consulta, a descrição enviada contém somente `type` e `sdp`; nenhum
`turn_ticket` é encaminhado ao agente. Agente novo mantém compatibilidade com
o backend antigo, que envia apenas a descrição SDP.

O grant é confirmado em transação própria antes de qualquer trabalho opcional
TURN. Preparação/reserva usa outra transação: tabela 107 ausente, erro de banco,
falha de rede, consulta de capacidade ou criptografia não desfazem a admissão e
retornam o ICE padrão STUN com aviso genérico, sem exceção/payload/credenciais.
Negativa efetiva da autoridade do grant continua recusando acesso; os caminhos
de oferta e renovação mantêm todas as verificações existentes.
