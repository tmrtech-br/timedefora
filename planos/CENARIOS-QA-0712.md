# Cenários de Teste Manual (QA) — 07/12

> **Aviso de execução:** Documento produzido somente por leitura do código (`output/cards-qa.md` e arquivos do repositório). **Nada foi executado** (nenhum comando, teste automatizado ou alteração de configuração foi rodado).
> **Regras de segurança:** Não utilize senhas, tokens ou dados pessoais reais nos testes. Testes marcados como `[FISICO]` exigem console real, **autorização expressa do dono** e **nunca** devem restaurar ou reinicializar o console.

## Índice Geral

| Card | Título resumido | Qtd cenários | `[SITE]` | `[AGENTE]` | `[FISICO]` |
|---|---|---:|---:|---:|---:|
| [MEL-0058](#1-mel-0058--reconhecer-todos-os-jogos-do-console) | Reconhecer todos os jogos do console | 6 | 1 | 0 | 5 |
| [BUG-0042](#2-bug-0042--tempo-do-jogador-não-corre-sem-vídeo-no-aparelho) | Tempo do jogador não corre sem vídeo | 5 | 1 | 2 | 2 |
| [BUG-0056](#3-bug-0056--preparo-só-declara-pronto-após-provar-primeiro-quadro) | Preparo só declara "pronto" após 1º quadro | 6 | 1 | 3 | 2 |
| [BUG-0093](#4-bug-0093--páginas-lentas-desempenho-e-cache) | Páginas lentas (desempenho e cache) | 5 | 4 | 1 | 0 |
| [MEL-0012](#5-mel-0012--perfil-padrão-no-cadastro-do-console) | Perfil padrão no cadastro do console | 5 | 2 | 1 | 2 |
| [MEL-0045](#6-mel-0045--perfil-do-console-recusa-com-motivo-no-painel-admin) | Recusa de perfil com motivo no admin | 5 | 5 | 0 | 0 |
| [MEL-0053](#7-mel-0053--ps5-erros-de-conexão-por-estado-do-console) | PS5: erros de conexão traduzidos | 3 | 1 | 2 | 0 |
| [MEL-0070](#8-mel-0070--bloqueio-de-segurança-de-10-min-e-horário-de-término) | Bloqueio de segurança (10 min) na tela | 5 | 4 | 1 | 0 |
| [MEL-0090](#9-mel-0090--registrar-recusas-de-abertura-e-parar-após-3-pela-mesma-regra) | Registrar recusas e parar após 3 | 4 | 1 | 3 | 0 |
| [MEL-0091](#10-mel-0091--base-de-soluções-aprovadas-para-incidentes-de-abertura) | Base de soluções aprovadas (admin) | 4 | 4 | 0 | 0 |
| **Total** | | **48** | **24** | **13** | **11** |

---

## 1. MEL-0058 — Reconhecer todos os jogos do console

**Onde fica no sistema (referências no código):**
- **Proprietário:** `/proprietario` → etapa **9. Detectar jogo** (`frontend/src/components/owner/OwnerRegistration.tsx:30,303-308`).
- **Admin:** `/admin/roteiros` (**Roteiros de abertura**, `frontend/src/components/admin/AdminScripts.tsx:11-21`) e `/admin/aprovacoes` → seção **Reconhecimentos de jogos para conferir** (`frontend/src/components/admin/OwnerReviews.tsx:344-359`).
- **Controles da tela:** `frontend/src/components/LaunchScripts.tsx:454-493,639-641` e `frontend/src/lib/recognizeGames.ts:15-55`.
- **Regras no servidor:** `backend/app/routers/launch_scripts.py:128-322` (checagem de manutenção e ausência de reserva/preparo/sessão em `_recognition_idle` `:246-262`).

**Pré-condições:**
- **Usuário/Perfil:** Proprietário do console ou Admin (`operator`/`admin`).
- **Chaves:** Limite de ícones percorridos configurado em `game_detect_max_tiles` (padrão `5`, ajustável de `1` a `15` no painel admin em `/admin/params` → **Regras de agenda e limites**, `frontend/src/components/admin/Params.tsx:79`).
- **Dados necessários:** Console cadastrado com pelo menos 2 jogos vinculados e agente conectado com capacidade `linked_game_recognition_v1` (`backend/app/gamebridge/agent_client.py:130,145`).
- **Console:** Necessário console real em **manutenção** (para cenários `[FISICO]`), com autorização do dono.

### Cenários

1. **1.1 [Positivo] `[FISICO]` Reconhecer 2 ou mais jogos em lote (`Reconhecer todos`)**
   - **Onde olhar:** `/proprietario` (etapa **9. Detectar jogo**) ou `/admin/roteiros`.
   - **Passos:**
     1. Coloque o console em estado de manutenção e garanta que não há reserva, preparo ou sessão ativa.
     2. Acesse a aba de detecção de jogos do console.
     3. Clique no botão **Reconhecer todos**.
     4. Aguarde o agente abrir cada jogo vinculado, um por vez, gravar o nome exato da fileira e o código do console e fechar antes de ir para o próximo.
   - **Resultado esperado:** Pelo menos 2 jogos vinculados são reconhecidos na mesma execução, exibindo o nome da fileira e o código salvo para cada jogo.

2. **1.2 [Positivo] `[FISICO]` Abertura seguinte abre direto pelo jogo salvo e confirma código**
   - **Onde olhar:** `/proprietario` (etapa **9. Detectar jogo**) ou `/admin/roteiros`.
   - **Passos:**
     1. Após o reconhecimento do cenário 1.1, localize um jogo já reconhecido na lista.
     2. Clique em **Testar abertura**.
   - **Resultado esperado:** O agente abre diretamente o jogo salvo (sem varrer toda a fileira) e confirma o código do console com sucesso.

3. **1.3 [Negativo] `[SITE]` Tentativa de reconhecer com console fora de manutenção ou com reserva/sessão ativa**
   - **Onde olhar:** `/proprietario` (etapa **9. Detectar jogo**) ou `/admin/roteiros`.
   - **Passos:**
     1. Deixe o console fora do modo de manutenção (ou com uma reserva/preparo/sessão ativa).
     2. Tente acionar **Reconhecer todos** ou **Reconhecer jogo**.
   - **Resultado esperado:** O servidor bloqueia a ação (`_recognition_idle` em `backend/app/routers/launch_scripts.py:246-262`) e exibe mensagem impedindo o reconhecimento enquanto houver atividade ou fora de manutenção.

4. **1.4 [Negativo] `[FISICO]` Divergência de código do console bloqueia liberação e marca revisão**
   - **Onde olhar:** `/admin/aprovacoes` (seção **Reconhecimentos de jogos para conferir**) e `/admin/roteiros`.
   - **Passos:**
     1. Em um jogo reconhecido, altere manualmente o código esperado (via **Informar o código do jogo manualmente** → **Salvar código**) para um código diferente do que está no console, ou teste com outro jogo naquela posição.
     2. Acione **Testar abertura** ou a validação do reconhecimento.
   - **Resultado esperado:** O sistema não libera o jogo para venda/abertura normal e marca o item para revisão.

5. **1.5 [Alternativo] `[FISICO]` Falha em um jogo não apaga os já reconhecidos e permite repetir só os que falharam**
   - **Onde olhar:** `/proprietario` (etapa **9. Detectar jogo**) ou `/admin/roteiros`.
   - **Passos:**
     1. Inicie **Reconhecer todos** em um console com 2+ jogos onde pelo menos 1 jogo falhe no reconhecimento.
     2. Ao terminar o lote, observe o status dos jogos que passaram e dos que falharam.
     3. Clique no botão **Repetir somente os que falharam**.
   - **Resultado esperado:** Os jogos já reconhecidos permanecem salvos; apenas os jogos com falha são executados novamente.

6. **1.6 [Alternativo] `[FISICO]` Tela não reconhecida para o processo sem apertar X**
   - **Onde olhar:** Tela do console físico (autorizada pelo dono) e retorno na aba **9. Detectar jogo** / `/admin/roteiros`.
   - **Passos:**
     1. Deixe o console em uma tela desconhecida/fora do padrão esperado durante o reconhecimento ou teste.
     2. Observe o comportamento do agente na tela do console e no painel.
   - **Resultado esperado:** O agente interrompe a tentativa com segurança **sem apertar o botão X** na tela não reconhecida e reporta o erro no painel.

**Riscos / dúvidas não confirmadas no código:**
- O comportamento exato de "não apertar X em tela não reconhecida" fica no código do `ConsoleAgent` (`agent/`), não duplicado no backend web.

---

## 2. BUG-0042 — Tempo do jogador não corre sem vídeo no aparelho

**Onde fica no sistema (referências no código):**
- **Jogador:** `/jogar/[sessionId]` (`frontend/src/app/jogar/[sessionId]/page.tsx:50-350`), cronômetro `<SessionClock />` (`frontend/src/components/SessionClock.tsx:12-34`) e player `<ConsoleVideo />` (`frontend/src/components/ConsoleVideo.tsx:17-294`).
- **Servidor:** `backend/app/routers/play.py:463-549`, `backend/app/services/sessions.py:101-281,505-559`, `backend/app/services/console_reconnect.py:28,43-86,240-303,401-426` e `backend/app/services/console_error_guard.py:15-103`.

**Pré-condições:**
- **Usuário/Perfil:** Cliente com reserva paga e em horário de sessão.
- **Chaves:**
  - `console_error_guard_enabled` (padrão `False`, definida em `backend/app/services/settings_store.py:8` e `CRITICAL_SETTINGS` em `backend/app/routers/admin.py:2931`). Como o dono liga: apenas **superadministrador** pode ligar via configuração crítica do servidor (`PUT /admin/settings/console_error_guard_enabled` com `{"value": true}`), pois não aparece na tela comum de Parâmetros.
  - `join_bonus_seconds` (padrão `15`s) e `console_reconnect_timeout_seconds` (padrão `120`s) visíveis em `/admin/params` (`frontend/src/components/admin/Params.tsx:83,92`).
- **Dados necessários:** Reserva ativa; para cenário 2.5, outra reserva confirmada logo em seguida no mesmo console.
- **Console:** Necessário console/agente para cenários `[FISICO]` e `[AGENTE]`.

### Cenários

1. **2.1 [Positivo] `[FISICO]` Sessão normal com vídeo chegando no navegador conta o tempo normalmente**
   - **Onde olhar:** `/jogar/[sessionId]` (relógio da sessão no topo).
   - **Passos:**
     1. Entre na sala de espera (`/sessoes/[id]`) e clique para entrar no jogo (`/jogar/[sessionId]`).
     2. Aguarde o primeiro quadro de vídeo aparecer no navegador (o site envia confirmação `video-ready`).
     3. Observe o relógio da sessão por 1 minuto.
   - **Resultado esperado:** O tempo só começa a descontar após a chegada do vídeo no aparelho do jogador e corre normalmente segundo a segundo.

2. **2.2 [Negativo] `[AGENTE]` Vídeo nunca conecta no navegador — tempo não é descontado**
   - **Onde olhar:** `/jogar/[sessionId]` e `/sessoes/[id]`.
   - **Passos:**
     1. Entre em `/jogar/[sessionId]` com o fluxo de vídeo bloqueado (por exemplo, bloqueando WebRTC/UDP ou com o agente sem entregar o primeiro quadro dentro dos 20 segundos de `FIRST_FRAME_MS` / `PLAYER_VIDEO_GRACE`).
     2. Aguarde as tentativas automáticas falharem.
   - **Resultado esperado:** Enquanto o vídeo não chega ao navegador, o tempo do jogador não é descontado (`sessionSecondsLeft` congela em `unavailableSince`).

3. **2.3 [Alternativo] `[FISICO]` Vídeo cai no meio da sessão e volta depois**
   - **Onde olhar:** `/jogar/[sessionId]`.
   - **Passos:**
     1. Com a sessão em andamento e vídeo ao vivo, simule uma queda temporária do vídeo do console/agente (dentro do prazo de reconexão `console_reconnect_timeout_seconds`).
     2. Observe o cronômetro durante a queda.
     3. Restabeleça a conexão antes do prazo expirar.
   - **Resultado esperado:** Durante a indisponibilidade de vídeo o relógio fica congelado; quando o vídeo volta, o tempo perdido na queda não é cobrado do jogador (`used_seconds` desconta o intervalo em `session_console_outages`).

4. **2.4 [Negativo] `[SITE]` Proteção contra abuso — cliente tenta alegar falta de vídeo indevidamente**
   - **Onde olhar:** `/jogar/[sessionId]` (ferramentas de rede/console do navegador ou estado da sessão).
   - **Passos:**
     1. Com o vídeo já confirmado e rodando normalmente no navegador, tente acionar manualmente uma notificação de vídeo inconclusivo/ausente ou reenviar estado antigo de geração de vídeo.
   - **Resultado esperado:** O sistema valida o estado real da sessão e a `video_generation` atual, não permitindo que o cliente ganhe tempo extra grátis alegando falta de vídeo quando o fluxo está ativo.

5. **2.5 [Alternativo] `[AGENTE]` Próxima reserva próxima não é invadida pela compensação de tempo**
   - **Onde olhar:** `/jogar/[sessionId]` e agenda do console no admin (`/admin/sessoes`).
   - **Passos:**
     1. Crie duas reservas seguidas no mesmo console (com intervalo mínimo entre elas).
     2. Na primeira reserva, provoque uma pequena queda de vídeo e depois restabeleça o vídeo.
     3. Observe o horário limite calculado para o fim da primeira sessão.
   - **Resultado esperado:** O crédito de tempo é limitado pela fronteira da próxima reserva (`nxt - blocked_until` em `backend/app/services/console_reconnect.py:269-270`), registrando eventual saldo não creditado (`uncredited_seconds`) sem invadir o horário do próximo jogador.

**Riscos / dúvidas não confirmadas no código:**
- Se `console_error_guard_enabled` estiver desligada (`False`), a proteção de cobrança em falha inconclusiva (`console_error_guard.py`) fica desativada; confirme com o dono se o teste deve ser feito com a chave ligada ou desligada.

---

## 3. BUG-0056 — Preparo só declara "pronto" após provar primeiro quadro

**Onde fica no sistema (referências no código):**
- **Sala de espera:** `/sessoes/[id]` (`frontend/src/app/sessoes/[id]/page.tsx`).
- **Servidor e adaptador:** `backend/app/services/preparation.py:151-361,498-523`, `backend/app/gamebridge/agent_client.py:284-311`, `backend/app/services/sessions.py:169-193,268-274,305-310` e `backend/app/services/ps5_psn.py:17-104`.

**Pré-condições:**
- **Usuário/Perfil:** Cliente com reserva confirmada próxima do horário de início; Admin/Proprietário para conferir mensagens.
- **Chaves:**
  - `prewake_enabled` (padrão `True`) e `prep_lead_minutes` (padrão `5`) em `/admin/params` (`frontend/src/components/admin/Params.tsx:32,78`).
  - `ps5_psn_enabled` (padrão `False`, `backend/app/services/settings_store.py:9`) — para o cenário de PSN nativa. Como o dono liga: alteração de configuração global pelo **superadministrador** (`PUT /admin/settings/ps5_psn_enabled` com `{"value": true}`).
- **Console:** Necessário console/agente nos cenários `[AGENTE]` e `[FISICO]`.

### Cenários

1. **3.1 [Positivo] `[FISICO]` Preparo com mesmo IP e quadro confirmado fica "pronto"**
   - **Onde olhar:** `/sessoes/[id]` (sala de espera do cliente).
   - **Passos:**
     1. Com o console no mesmo IP cadastrado e ligado, aguarde o início da janela de preparo (`prep_lead_minutes` antes da reserva).
     2. Acompanhe a atualização automática da sala de espera.
   - **Resultado esperado:** O agente confirma `media_readiness_v1 = True` no preparo e no status de stream (`agent_client.py:297-303`), o preparo muda para pronto e o botão de jogar é liberado.

2. **3.2 [Negativo] `[AGENTE]` IP trocado ou sem imagem no agente — inconclusivo sem iniciar contagem**
   - **Onde olhar:** `/sessoes/[id]` e painel `/admin/sessoes`.
   - **Passos:**
     1. Aponte um console para um IP sem resposta ou sem captura de quadro no agente.
     2. Dispare o preparo da reserva.
   - **Resultado esperado:** O preparo **não** declara "pronto", **não** inicia a contagem do tempo do jogador e retorna erro claro (`Inconclusivo: sem quadro atual do console no agente. Peça ao dono para conferir a rede/IP e o registro e refazer o preparo.`).

3. **3.3 [Negativo] `[AGENTE]` MAC de registro diferente**
   - **Onde olhar:** `/admin/consoles`, `/admin/sessoes` e `/sessoes/[id]`.
   - **Passos:**
     1. Configure um console cujo MAC cadastrado/esperado no agente não corresponda ao dispositivo na rede.
     2. Dispare o preparo da reserva e observe o resultado no painel e na sala de espera.
   - **Resultado esperado:** O preparo não deve liberar a sessão como pronta sem confirmação válida do console correto.

4. **3.4 [Alternativo] `[FISICO]` Preparo com PSN nativa**
   - **Onde olhar:** `/sessoes/[id]` e `/admin/sessoes`.
   - **Passos:**
     1. Com a chave `ps5_psn_enabled` ligada pelo dono/superadmin e console PS5 configurado para PSN nativa, inicie uma reserva.
     2. Acompanhe o preparo na sala de espera.
   - **Resultado esperado:** O fluxo usa o adaptador `NativePsnOrLanRemotePlayAdapter` (`agent_client.py:354-371`) e só libera após validação da associação e disponibilidade.

5. **3.5 [Alternativo] `[AGENTE]` Reinício do agente durante preparo ou sessão**
   - **Onde olhar:** `/jogar/[sessionId]` e `/sessoes/[id]`.
   - **Passos:**
     1. Durante uma sessão ou preparo ativo, reinicie o serviço do `ConsoleAgent`.
     2. Após o agente voltar, envie um comando ou aguarde a reconexão do vídeo no navegador.
   - **Resultado esperado:** Ao receber `input_revoked`, o servidor re-associa a sessão com o agente (`sessions.py:268-274,305-310`) e recupera preparos pendentes (`operational_leases.py:103-133`).

6. **3.6 [Alternativo] `[SITE]` Aviso para orientar o proprietário a atualizar cadastro/IP**
   - **Onde olhar:** Mensagem de erro exibida no painel (`/admin/sessoes`) e notificações.
   - **Passos:**
     1. Após uma falha de preparo por falta de quadro/IP (`media_unconfirmed`), verifique a mensagem registrada no incidente/preparo.
   - **Resultado esperado:** O texto orienta claramente a pedir ao proprietário que confira a rede/IP e o registro do console antes de refazer o preparo (`agent_client.py:302-303`).

**Riscos / dúvidas não confirmadas no código:**
- No backend (`backend/app/`), **não foi encontrada** uma checagem específica de `mac_mismatch` nem uma notificação automática separada enviada direto ao proprietário só por troca de IP/MAC; o `preparation.py:517-522` notifica o cliente (`console_not_ready`) e a equipe (`staff_incident`), enquanto o texto do `agent_client.py:302-303` orienta pedir ao dono para conferir rede/IP. A validação de MAC pode estar apenas no código externo do `ConsoleAgent`.

---

## 4. BUG-0093 — Páginas lentas (desempenho e cache)

**Onde fica no sistema (referências no código):**
- **Pool de heartbeat:** `backend/app/core/db.py:46-98`, `backend/app/config.py:49-52` e `backend/app/routers/play.py:845-878`.
- **Cache de catálogo e disponibilidade:** `backend/app/services/catalog.py:15-43,155-177` e `backend/app/services/scheduling.py:903-1152`.
- **Páginas:** `/jogos` (`frontend/src/app/jogos/page.tsx`), `/jogos/[slug]` (`frontend/src/app/jogos/[slug]/page.tsx`), `/sessoes/[id]` (`frontend/src/app/sessoes/[id]/page.tsx`) e `/admin` (`/admin/overview`, `frontend/src/app/admin/page.tsx`).
- **Log de lentidão:** `backend/app/main.py:126-139` (`SLOW_REQUEST_SECONDS = 1.0`).

**Pré-condições:**
- **Usuário/Perfil:** Visitante/Cliente para catálogo, página do jogo e sala de espera; Admin para painel admin.
- **Chaves:** Nenhuma chave especial necessária.
- **Dados necessários:** Catálogo populado com jogos publicados, reservas ativas/em espera e agentes enviando heartbeat.
- **Console:** Não necessário para os testes de navegação (`[SITE]`).

### Cenários

1. **4.1 [Positivo] `[SITE]` Catálogo e filtros (`/jogos`) no computador e celular**
   - **Onde olhar:** `/jogos` (no navegador do computador e no celular).
   - **Passos:**
     1. Abra `/jogos` limpando o cache do navegador e meça o tempo até listar os cards.
     2. Aplique filtros (plataforma, categoria, busca) e recarregue a página em menos de 5 segundos (janela do cache `_card_cache` / `AVAILABILITY_CACHE_TTL_SECONDS = 5.0`).
     3. Repita no navegador do celular (ou modo responsivo).
   - **Resultado esperado:** A listagem carrega rapidamente nos dois aparelhos, sem travamentos, e recarregamentos dentro de 5 segundos respondem ainda mais rápido aproveitando o cache curto.

2. **4.2 [Positivo] `[SITE]` Página do jogo (`/jogos/[slug]`) no computador e celular**
   - **Onde olhar:** `/jogos/[slug]` (no computador e no celular).
   - **Passos:**
     1. Clique em um jogo do catálogo para abrir `/jogos/[slug]`.
     2. Troque os pacotes de minutos e alterne entre modo fila e horário fixo para disparar cotações (`/quote`).
     3. Repita no celular.
   - **Resultado esperado:** Descrição, pacotes e disponibilidade carregam de forma fluida nos dois aparelhos, sem demora perceptível ao trocar pacotes.

3. **4.3 [Positivo] `[SITE]` Sala de espera (`/sessoes/[id]`) no computador e celular**
   - **Onde olhar:** `/sessoes/[id]`.
   - **Passos:**
     1. Com uma reserva confirmada, deixe `/sessoes/[id]` aberta por 1 a 2 minutos (ela consulta o servidor a cada 2,5 segundos).
     2. Observe no computador e no celular se a tela trava ou acumula atrasos.
   - **Resultado esperado:** As atualizações periódicas ocorrem sem travar a interface e sem atrasos crescentes.

4. **4.4 [Positivo] `[SITE]` Painel Admin (`/admin/overview`, jogos e consoles)**
   - **Onde olhar:** `/admin/overview`, `/admin/jogos`, `/admin/consoles`.
   - **Passos:**
     1. Acesse o painel admin e navegue entre Visão geral, Jogos e Consoles.
     2. Compare o tempo de resposta percebido antes e depois da correção.
   - **Resultado esperado:** As telas administrativas abrem rapidamente e sem gargalo nas consultas de listagem/filtros.

5. **4.5 [Alternativo] `[AGENTE]` Heartbeat contínuo de agentes não degrada o site**
   - **Onde olhar:** `/jogos`, `/sessoes/[id]` e `/admin/consoles` enquanto agentes enviam `POST /agents/heartbeat`.
   - **Passos:**
     1. Mantenha um ou mais agentes ativos enviando heartbeats periódicos (`tx(heartbeat=True)` em `play.py:853`).
     2. Navegue simultaneamente pelo catálogo e sala de espera.
   - **Resultado esperado:** O pool dedicado de heartbeat impede que os batimentos dos agentes disputem conexão com a navegação dos usuários.

**Riscos / dúvidas não confirmadas no código:**
- Na rota `game_detail` (`backend/app/routers/catalog.py:153-184`), todas as leituras de banco ainda ocorrem dentro de `with tx() as conn:` (`:155-174`), ficando fora da transação apenas a montagem final do dicionário (`:175-184`). Não foi encontrado um isolamento explícito de leitura fora de transação nessa rota.

---

## 5. MEL-0012 — Perfil padrão no cadastro do console

**Onde fica no sistema (referências no código):**
- **Proprietário:** `/proprietario` → **Cadastro** → etapa **Configurações de uso** → seção **Perfil do console** (`frontend/src/components/owner/OwnerConsoleProfile.tsx:15-95`).
- **Admin:** `/admin/aprovacoes` → seção **Perfis para aprovação** (`frontend/src/components/admin/ConsoleProfileReviews.tsx:14-109`).
- **Jogador:** `/jogar/[sessionId]` (`frontend/src/app/jogar/[sessionId]/page.tsx:106-154,348-349`).
- **Servidor:** `backend/app/routers/console_profiles.py:36-71`, `backend/app/services/console_profiles.py:36-243`, `backend/app/services/profile_guard.py:43-215` e `backend/app/routers/admin.py:3007-3013`.

**Pré-condições:**
- **Usuário/Perfil:** Proprietário do console, Admin/Superadmin e Cliente (para sessão).
- **Chaves (atualmente DESLIGADAS por padrão):**
  - `screen_guard_enabled` (padrão `False`, `backend/app/services/settings_store.py:10`). **Como o dono liga:** somente **superadministrador** via configuração crítica (`PUT /admin/settings/screen_guard_enabled` com `{"value": true}`), e **somente quando não houver nenhuma sessão ou preparo ativo** (`admin.py:3007-3013`).
  - `profile_requirement_enabled` (por console, na tabela `physical_console_devices`). **Como o dono/admin liga:** via endpoints de adequação do console (`POST /admin/consoles/{console_id}/profile/adequacy`).
- **Console:** Necessário console real (autorizado pelo dono) para cenários `[FISICO]`.

### Cenários

1. **5.1 [Positivo] `[SITE]` Proprietário informa perfil PlayStation e envia para aprovação**
   - **Onde olhar:** `/proprietario` → etapa **Configurações de uso** → **Perfil do console**.
   - **Passos:**
     1. Clique em **Cadastrar perfil** (ou **Editar perfil**).
     2. Preencha o nome de exibição e o ID da PSN conforme orientado na tela.
     3. Clique em **Enviar perfil para aprovação**.
   - **Resultado esperado:** O perfil muda para o estado pendente de aprovação (`proposto`) e aparece na fila do admin em `/admin/aprovacoes`.

2. **5.2 [Positivo] `[FISICO]` Agente confirma perfil ativo antes de liberar comandos na sessão**
   - **Onde olhar:** `/jogar/[sessionId]` e `/admin/sessoes`.
   - **Passos:**
     1. Com `screen_guard_enabled` ligado e o perfil do console aprovado, inicie uma sessão com o console ligado no perfil aprovado.
     2. Acompanhe a liberação de vídeo e controle em `/jogar/[sessionId]`.
   - **Resultado esperado:** O agente confirma a prova de perfil (`profile_guard.py`) e libera imagem e comandos normalmente para o jogador.

3. **5.3 [Negativo] `[AGENTE]` Sem confirmação do perfil ativo, comandos não são liberados**
   - **Onde olhar:** `/jogar/[sessionId]`.
   - **Passos:**
     1. Com `screen_guard_enabled` ligado, deixe o console sem prova válida de que está no perfil aprovado (por exemplo, parado na tela de seleção de usuário ou em outro perfil).
     2. Tente entrar e enviar comandos na sessão.
   - **Resultado esperado:** O sistema não libera os comandos (`require_live` / `require_prepared` em `profile_guard.py:83-120`) e exibe aviso de interrupção/aguardando perfil.

4. **5.4 [Negativo] `[SITE]` Alteração de perfil exige nova aprovação e invalida testes/reconhecimentos dependentes**
   - **Onde olhar:** `/proprietario` (etapa **Configurações de uso** e **9. Detectar jogo**) e `/admin/aprovacoes`.
   - **Passos:**
     1. Em um console já aprovado e com jogos reconhecidos, edite o perfil em **Perfil do console** e clique em **Enviar perfil para aprovação**.
     2. Verifique o status de aprovação e dos testes/reconhecimentos do console.
   - **Resultado esperado:** O novo perfil aguarda aprovação da equipe em `/admin/aprovacoes`, invalidando a confiança anterior até nova conferência.

5. **5.5 [Alternativo] `[FISICO]` Troca de perfil pelo menu durante a sessão**
   - **Onde olhar:** `/jogar/[sessionId]`.
   - **Passos:**
     1. Com a sessão ativa e `screen_guard_enabled` ligado, troque o usuário/perfil pelo menu do PlayStation no console físico.
     2. Observe a tela do jogador em `/jogar/[sessionId]`.
     3. Volte para o perfil aprovado e clique em **Retomar imagem e controle** (se exibido).
   - **Resultado esperado:** O `profile_guard` detecta a troca (`profile_state === 'interrompida'`), revoga tokens/comandos e notifica equipe e proprietário; ao voltar para o perfil aprovado, permite retomar a sessão.

**Riscos / dúvidas não confirmadas no código:**
- Como `screen_guard_enabled` e `profile_requirement_enabled` estão desligadas por padrão, nenhum dos bloqueios de perfil acontece em produção até o dono/superadmin ligá-las.

---

## 6. MEL-0045 — Perfil do console: recusa com motivo no painel admin

**Onde fica no sistema (referências no código):**
- **Admin:** `/admin/aprovacoes` (menu **Consoles → Aprovação de consoles**), seção **Perfis para aprovação** (`frontend/src/components/admin/ConsoleProfileReviews.tsx:14-109`).
- **Proprietário:** `/proprietario#cadastro` → etapa **3. Configurações de uso** (ou **2.** se `ps5_psn_enabled` estiver ligada) → **Perfil do console** (`frontend/src/components/owner/OwnerConsoleProfile.tsx:15-95`).
- **Servidor:** `backend/app/routers/console_profiles.py:14-71`, `backend/app/services/console_profiles.py:48-120` e `backend/app/services/profile_policy.py:37-47`.

**Pré-condições:**
- **Usuário/Perfil:** Admin/Operador com permissão de aprovação; Proprietário do console; Conta sem permissão (para teste negativo).
- **Chaves:** Nenhuma chave extra obrigatória para o fluxo de cadastro/recusa na tela.
- **Dados necessários:** Pelo menos 1 perfil de console enviado pelo proprietário no estado `proposto`.
- **Console:** Não necessário (`[SITE]`).

### Cenários

1. **6.1 [Positivo] `[SITE]` Recusa com motivo válido — proprietário vê na tela e por e-mail e reenvia**
   - **Onde olhar:** `/admin/aprovacoes` (admin) e `/proprietario#cadastro` + caixa de e-mail do proprietário.
   - **Passos:**
     1. No painel admin (`/admin/aprovacoes`), localize o perfil pendente e clique em **Recusar perfil**.
     2. No campo **Motivo da recusa**, digite um texto entre 10 e 1000 caracteres explicando o ajuste.
     3. Clique em **Confirmar recusa**.
     4. Entre com a conta do proprietário em `/proprietario#cadastro` → **Perfil do console** e verifique também o e-mail recebido.
     5. Clique em **Editar perfil**, corrija os dados e clique em **Enviar perfil para aprovação**.
   - **Resultado esperado:** A recusa é salva e auditada (`profile.recusar`); o proprietário vê o alerta **Motivo da recusa:** com o texto exato na tela e recebe o e-mail transacional (`profile_rejected`); após editar, consegue reenviar uma nova proposta para a fila.

2. **6.2 [Negativo] `[SITE]` Recusa sem motivo ou com menos de 10 caracteres**
   - **Onde olhar:** `/admin/aprovacoes` (seção **Perfis para aprovação**).
   - **Passos:**
     1. Clique em **Recusar perfil**.
     2. Tente confirmar com o campo **Motivo da recusa** vazio ou com apenas 5 caracteres (ex.: `"errado"`).
   - **Resultado esperado:** O formulário/servidor bloqueia a recusa e informa a regra de **10 a 1000 caracteres** (`profile_policy.py:37-47` e `frontend/src/lib/consoleProfile.ts:12-36`).

3. **6.3 [Negativo] `[SITE]` Aprovação sem conferir os dois nomes é bloqueada**
   - **Onde olhar:** `/admin/aprovacoes` (seção **Perfis para aprovação**).
   - **Passos:**
     1. Localize um perfil pendente.
     2. Deixe desmarcada a caixa **Conferi na bancada os dois nomes e que o nome é exclusivo no console**.
     3. Observe o botão **Aprovar perfil para teste**.
   - **Resultado esperado:** O botão **Aprovar perfil para teste** permanece desabilitado enquanto a caixa de conferência não for marcada (`ConsoleProfileReviews.tsx:46-48`).

4. **6.4 [Negativo] `[SITE]` Usuário sem permissão tenta acessar ou revisar perfil**
   - **Onde olhar:** `/admin/aprovacoes`.
   - **Passos:**
     1. Entre com uma conta de cliente comum ou proprietário (sem perfil de equipe/admin).
     2. Tente acessar `/admin/aprovacoes`.
   - **Resultado esperado:** O acesso é negado e nenhuma ação de aprovação ou recusa é exibida/permitida.

5. **6.5 [Alternativo] `[SITE]` Revisão em versão antiga após o proprietário já ter reenviado**
   - **Onde olhar:** `/admin/aprovacoes`.
   - **Passos:**
     1. Abra `/admin/aprovacoes` em uma aba mostrando um perfil pendente (sem recarregar).
     2. Em outra aba (como proprietário), edite e reenvie o perfil criando uma nova versão.
     3. Na primeira aba, clique em **Recarregar fila de perfis** ou tente enviar a revisão da versão anterior.
   - **Resultado esperado:** O sistema não aplica a revisão sobre uma versão desatualizada e atualiza a fila para a versão mais recente.

**Riscos / dúvidas não confirmadas no código:**
- Nenhum risco relevante identificado na UI de recusa; os limites de 10 a 1000 caracteres também são garantidos no banco pela constraint `console_profile_rejection_ck` (`backend/migrations/072_console_profile_rejection.sql:4-55`).

---

## 7. MEL-0053 — PS5: erros de conexão por estado do console

**Onde fica no sistema (referências no código):**
- **Agente:** `agent/consoleagent/connection_errors.py:7-115` (tabela `CONNECTION_ERRORS` e função `enrich_message`), `agent/consoleagent/links.py:571,575,1064-1096` e `agent/consoleagent/runtime.py:28-29,893-1006`.
- **Admin:** `/admin/consoles` → editar console → aba **Testes e diagnóstico** (`frontend/src/components/admin/Consoles.tsx:493-607`).
- **Proprietário:** `/proprietario#cadastro` → etapa **Teste** (`frontend/src/components/OwnerReviewPanel.tsx:301-366`).

**Pré-condições:**
- **Usuário/Perfil:** Admin ou Proprietário para visualizar os resultados de diagnóstico/teste.
- **Chaves:**
  - `console_error_guard_enabled` (padrão `False`, `settings_store.py:8`) e `ps5_psn_enabled` (padrão `False`, `settings_store.py:9`) — ambas ligadas apenas por **superadministrador** via `PUT /admin/settings/<chave>`.
  - No agente: `ps5_psn_native_enabled` (`agent/consoleagent/server.py:144,241`).
- **Console:** Agente PS5 disponível para simular/reproduzir os códigos de estado (`[AGENTE]`); não requer console real se reproduzido via resposta do agente em ambiente isolado.

### Cenários

1. **7.1 [Positivo] `[AGENTE]` Códigos `B10`, `B11`, `B13`, `B15`, `0x80108B12` e `0x80108B26` são traduzidos em português**
   - **Onde olhar:** Retorno do `ConsoleAgent` e tela de diagnóstico (`/admin/consoles` → **Testes e diagnóstico**).
   - **Passos:**
     1. Provoque ou reproduza cada um dos códigos de erro de estado do PS5 (`B10`/`0x80108B10`, `B11`/`0x80108B11`, `B12`/`0x80108B12`, `B13`/`0x80108B13`, `B15`/`0x80108B15`, `0x80108B26`).
     2. Leia a mensagem devolvida pelo agente.
   - **Resultado esperado:** Cada código vem acompanhado de `— Causa provável: <explicação em português> Próximo passo: <orientação prática>` (`connection_errors.py:7-115`).

2. **7.2 [Negativo] `[AGENTE]` Sem retentativas agressivas e nunca restaura/reinicializa o console**
   - **Onde olhar:** Logs do `ConsoleAgent` e comportamento do console.
   - **Passos:**
     1. Diante de um erro de estado (ex.: `0x80108B12` ou sessão ocupada), observe as tentativas feitas pelo agente.
     2. Verifique se o agente tenta enviar comando de reset/restauração ou loop contínuo rápido.
   - **Resultado esperado:** O agente respeita os intervalos controlados (`PSN_RETRY_GAP_SECONDS = 15` na rota PSN; `BUSY_SESSION_RETRY_INTERVAL = 3.0` até `20.0`s apenas para sessão ocupada) e **nunca** executa restauração ou reinicialização automática do console (apenas instrui o operador na mensagem, se necessário).

3. **7.3 [Alternativo] `[SITE]` Exibição da mensagem traduzida para Admin e Proprietário**
   - **Onde olhar:** `/admin/consoles` (aba **Testes e diagnóstico** → **Resultado do diagnóstico** e **Histórico de testes**) e `/proprietario#cadastro` (etapa **Teste**).
   - **Passos:**
     1. Após um teste/diagnóstico com falha traduzida pelo agente, abra `/admin/consoles` → editar console → **Testes e diagnóstico**.
     2. Abra também a etapa **Teste** no cadastro do proprietário (`/proprietario#cadastro`).
   - **Resultado esperado:** Ambos exibem a mensagem completa com a causa provável e o próximo passo em português.

**Riscos / dúvidas não confirmadas no código:**
- No caminho de protótipo PSN nativa (`PsnLink.start` em `agent/consoleagent/links.py:843-852`), a falha retorna `'Falha no protótipo PS5 PSN; consulte a etapa da bancada.'` sem passar por `connection_errors.enrich_message`.

---

## 8. MEL-0070 — Bloqueio de segurança de 10 min e horário de término

**Onde fica no sistema (referências no código):**
- **Cliente (Sala de espera):** `/sessoes/[id]` (`frontend/src/app/sessoes/[id]/page.tsx:86-99,166-178`).
- **Admin:** `/admin/consoles` (componente `CloudSuspension` para superadmins em PS5, `frontend/src/components/admin/Consoles.tsx:797-851,912`).
- **Servidor e Agente:** `agent/consoleagent/cloud_launch.py:94-112,179-180,248,283-287`, `agent/consoleagent/runtime.py:1247-1308`, `backend/app/services/preparation.py:40-48,77-91,201-220,296-336`, `backend/app/routers/play.py:409-417` e `backend/app/routers/admin.py:1000-1009`.

**Pré-condições:**
- **Usuário/Perfil:** Cliente com reserva em preparo; Superadmin para testar a liberação manual no admin.
- **Chaves:** `ps5_cloud_launch_enabled` ligada no `ConsoleAgent` (`runtime.py:1247`), com `ps5_cloud_inconclusive_seconds = 600` (10 minutos).
- **Dados necessários:** Um console PS5 em pausa/suspensão de abertura pela nuvem (`state='inconclusive'`).
- **Console:** Não exige console físico para ver as telas se o estado de suspensão já estiver gravado no journal do agente (`[SITE]`/`[AGENTE]`).

### Cenários

1. **8.1 [Positivo] `[SITE]` Cliente vê mensagem simples, horário local e botão com contagem (computador e celular)**
   - **Onde olhar:** `/sessoes/[id]` (no computador e no celular).
   - **Passos:**
     1. Com o console em pausa de segurança de 10 minutos, abra `/sessoes/[id]` na conta do cliente.
     2. Observe o texto exibido e o estado do botão de entrar.
     3. Repita a verificação no celular.
   - **Resultado esperado:** A tela mostra texto simples com o horário local exato de término (`O console está em uma pausa de segurança até HH:MM. Tentar antes desse horário não funciona. O botão volta sozinho.`) e o botão fica desabilitado exibindo `Pausa de segurança até HH:MM` (ou contagem regressiva).

2. **8.2 [Positivo] `[SITE]` Botão libera sozinho ao chegar o horário de término**
   - **Onde olhar:** `/sessoes/[id]`.
   - **Passos:**
     1. Mantenha `/sessoes/[id]` aberta até ultrapassar o horário `HH:MM` indicado na mensagem.
     2. Não recarregue a página manualmente.
   - **Resultado esperado:** Ao vencer o prazo da pausa, o botão volta a habilitar automaticamente e o preparo segue normalmente.

3. **8.3 [Positivo] `[SITE]` Admin vê suspensão até o horário local e pode liberar com motivo**
   - **Onde olhar:** `/admin/consoles` (no card/detalhe do console PS5, logado como superadmin).
   - **Passos:**
     1. Acesse `/admin/consoles` com conta superadmin durante a pausa de 10 minutos.
     2. Verifique o texto `Abertura pela nuvem suspensa até <horário> (horário local).`.
     3. Clique em **Liberar suspensão**, informe um **Motivo da liberação da suspensão** (10 a 500 caracteres) e clique em **Confirmar liberação da suspensão**.
   - **Resultado esperado:** A suspensão é removida após confirmação com motivo válido e a mensagem desaparece.

4. **8.4 [Negativo] `[AGENTE]` Nenhum comando novo é enviado ao console durante o bloqueio**
   - **Onde olhar:** Logs do `ConsoleAgent` e `agent/data/cloud_launch/*.json`.
   - **Passos:**
     1. Durante os 10 minutos de pausa ativa, atualize a sala de espera ou tente acionar um novo preparo para o mesmo console.
   - **Resultado esperado:** Tanto o backend (`preparation.py` + `play.py:409-417` não enfileira `refresh_due`) quanto o agente (`_Journal.read()` em `cloud_launch.py`) bloqueiam antes de enviar qualquer comando ao console.

5. **8.5 [Alternativo] `[SITE]` Reserva termina antes da liberação da pausa**
   - **Onde olhar:** `/sessoes/[id]`.
   - **Passos:**
     1. Teste uma reserva cujo horário de término (`ends_at`) seja anterior ao fim dos 10 minutos de pausa.
     2. Abra `/sessoes/[id]`.
   - **Resultado esperado:** O cliente vê o alerta: `Sua reserva termina antes da liberação. Seu tempo não foi consumido; a equipe vai remarcar ou reembolsar.` (`frontend/src/app/sessoes/[id]/page.tsx:86-99,166-178`).

**Riscos / dúvidas não confirmadas no código:**
- **Gap no código:** O card cita que o **proprietário** também veria o bloqueio na tela, porém **não foi encontrada** nenhuma tela, banner ou endpoint de suspensão de 10 minutos na área do proprietário (`backend/app/routers/owner.py` e componentes `Owner*.tsx`).

---

## 9. MEL-0090 — Registrar recusas de abertura e parar após 3 pela mesma regra

**Onde fica no sistema (referências no código):**
- **Admin:** `/admin/sessoes` (menu **Operação → Sessões e incidentes**), seção **Incidentes de abertura cloud (PS5)** (`frontend/src/components/admin/Ops.tsx:181-204`).
- **Servidor e Agente:** `backend/app/services/preparation.py:306-333`, `backend/app/routers/admin.py:2165-2182` e `agent/consoleagent/runtime.py:1310-1324,1556-1572`.

**Pré-condições:**
- **Usuário/Perfil:** Admin/Operador para visualizar `/admin/sessoes`.
- **Chaves:** `ps5_cloud_launch_enabled` ligada no `ConsoleAgent` (`runtime.py:1247,1423`).
- **Dados necessários:** Reserva em preparo para console PS5 com ocorrência de recusa de abertura pela nuvem (`cloud_rule` com `reason` e `rule`).
- **Console:** Não exige console físico se simulado via agente (`[AGENTE]`).

### Cenários

1. **9.1 [Positivo] `[AGENTE]` Recusa de abertura registra jogo, console, regra e desfecho e avisa equipe**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)**.
   - **Passos:**
     1. Provoque uma recusa de abertura no preparo (1ª tentativa com determinada regra/motivo).
     2. Acesse `/admin/sessoes` e confira a tabela **Incidentes de abertura cloud (PS5)**.
   - **Resultado esperado:** Aparece uma linha com Data, Reserva, Console, Jogo, Motivo, Regra, Tentativa (`1`) e Desfecho (`Pausado`), e a equipe recebe notificação (`staff_incident`).

2. **9.2 [Positivo] `[AGENTE]` Após 3 recusas do mesmo preparo pela mesma regra, sistema para**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)** e status da reserva/preparo.
   - **Passos:**
     1. No mesmo preparo (`preparation_id`), provoque 3 recusas consecutivas retornando exatamente o mesmo `reason` e a mesma `rule`.
     2. Observe o desfecho da 3ª ocorrência em `/admin/sessoes` e o status do preparo.
   - **Resultado esperado:** Na 3ª recusa (`prior + 1 >= 3`), o sistema marca o desfecho como `Falhou`, interrompe o preparo (`_fail`), move a reserva para resolução e notifica cliente e equipe (`preparation.py:313-333`).

3. **9.3 [Negativo] `[SITE]` Painel e banco nunca exibem nem guardam imagem ou texto bruto da tela**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)**.
   - **Passos:**
     1. Inspecione as colunas da tabela de incidentes em `/admin/sessoes` (e os dados retornados por `GET /admin/incidents/cloud`).
   - **Resultado esperado:** São exibidos/armazenados apenas identificadores estruturados (`Data`, `Reserva`, `Console`, `Jogo`, `Motivo`, `Regra`, `Tentativa`, `Desfecho`, `Solução aprovada`), **sem** captura de imagem nem texto bruto de OCR/tela.

4. **9.4 [Alternativo] `[AGENTE]` Recusas por regras diferentes não disparam a parada por repetição**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)**.
   - **Passos:**
     1. No mesmo preparo, registre 2 recusas pela regra A e 1 recusa pela regra B.
   - **Resultado esperado:** Como cada regra tem menos de 3 ocorrências (`where preparation_id=%s and reason=%s and rule=%s`), o preparo não é encerrado pela regra de 3 repetições.

**Riscos / dúvidas não confirmadas no código:**
- A contagem de 3 recusas é feita por `preparation_id + reason + rule` (`preparation.py:313-316`), ou seja, vale dentro do mesmo preparo e não soma recusas de reservas diferentes.

---

## 10. MEL-0091 — Base de soluções aprovadas para incidentes de abertura

**Onde fica no sistema (referências no código):**
- **Admin:** `/admin/sessoes` (menu **Operação → Sessões e incidentes**), seções **Incidentes de abertura cloud (PS5)** e **Soluções para incidentes de abertura** (`frontend/src/components/admin/Ops.tsx:181-218`).
- **Servidor:** `backend/app/routers/admin.py:2165-2255`.

**Pré-condições:**
- **Usuário/Perfil:** `admin` para sugerir solução; `superadmin` para **Aprovar** e **Aposentar** soluções.
- **Chaves:** Depende de incidentes gerados pelo **MEL-0090** (com `ps5_cloud_launch_enabled` no agente).
- **Dados necessários:** Pelo menos 1 incidente listado em **Incidentes de abertura cloud (PS5)** sem solução aprovada.
- **Console:** Não necessário (`[SITE]`).

### Cenários

1. **10.1 [Positivo] `[SITE]` Admin sugere solução e superadmin aprova — passa a aparecer nos incidentes iguais**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)** e **Soluções para incidentes de abertura**.
   - **Passos:**
     1. Como `admin`, localize um incidente na tabela e clique em **Sugerir solução**.
     2. Preencha **Orientação para a equipe** e clique em **Enviar para aprovação**.
     3. Verifique na seção **Soluções para incidentes de abertura** que a solução foi criada como **Pendente**.
     4. Entre como `superadmin` e clique em **Aprovar** na linha da solução pendente.
     5. Recarregue `/admin/sessoes` e observe a coluna **Solução aprovada** no incidente correspondente.
   - **Resultado esperado:** Enquanto pendente, a orientação não aparece na tabela de incidentes; após aprovada pelo superadmin, muda para **Aprovada** e passa a ser exibida na coluna **Solução aprovada** para incidentes com o mesmo jogo, plataforma PS5, motivo e regra.

2. **10.2 [Negativo] `[SITE]` Solução pendente ou aposentada não vale como solução ativa**
   - **Onde olhar:** `/admin/sessoes`.
   - **Passos:**
     1. Crie uma solução (deixando em **Pendente**) e verifique a tabela de incidentes.
     2. Depois de aprová-la, clique em **Aposentar** (como `superadmin`) e verifique novamente a tabela de incidentes.
   - **Resultado esperado:** Nem a solução **Pendente** nem a **Aposentada** aparecem na coluna **Solução aprovada** dos incidentes.

3. **10.3 [Negativo] `[SITE]` Não generaliza para outro jogo, outro motivo/regra ou outra plataforma**
   - **Onde olhar:** `/admin/sessoes` → **Incidentes de abertura cloud (PS5)**.
   - **Passos:**
     1. Aprove uma solução para o Jogo A + Regra X.
     2. Observe na tabela um incidente do Jogo B com a mesma Regra X, ou do Jogo A com outra Regra Y.
   - **Resultado esperado:** A solução aprovada **não** é exibida para outro jogo nem para outra regra/motivo (`sol.game_id=ci.game_id and sol.platform='PS5' and sol.reason=ci.reason and sol.rule=ci.rule and sol.status='approved'` em `admin.py:2172-2174`).

4. **10.4 [Alternativo] `[SITE]` Solução aprovada nunca libera acesso sozinha nem envia comando ao console**
   - **Onde olhar:** `/admin/sessoes` e `/sessoes/[id]`.
   - **Passos:**
     1. Aprove uma solução para um incidente de um console atualmente em pausa ou com preparo falho.
     2. Verifique se o console foi desbloqueado ou se algum comando foi disparado ao aprovar a solução.
   - **Resultado esperado:** Aprovar ou consultar a solução apenas exibe a orientação textual para a equipe; o bloqueio do console permanece inalterado e nenhum comando é enviado ao agente/console.

**Riscos / dúvidas não confirmadas no código:**
- Nenhuma dúvida crítica; o vínculo exato e o caráter puramente informativo estão explicitados nas rotas de `backend/app/routers/admin.py:2165-2255`.
