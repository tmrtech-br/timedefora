# Melhorias propostas — Site (Frontend/Backend) e Agente

Levantamento somente leitura no worktree `E:\LocadoraOnline\_worktrees\AGY-MELHORIAS` (branch `agy/MELHORIAS-0712`).
Itens ordenados por valor/risco, excluindo demandas já cobertas em cards (`MEL-0012, 0053, 0058, 0074, 0086, 0094, 0105, 0114, 0115, 0116, BUG-0093`).

Legenda de semáforo:
- **verde**: frontend/visual/doc/testes isolados de UI (executor sugerido: `AGY`)
- **amarelo**: lógica simples em backend/agente (executor sugerido: `Codex`)
- **vermelho**: regra de negócio/segurança/dados/concorrência/migração (executor sugerido: `Codex`)

---

## MELH-01 — Eliminar N+1 queries em `catalog.card()` e `game_live()`
- **Onde:** `backend/app/services/catalog.py:74-191`, `backend/app/routers/catalog.py:26,91`
- **Status:** CONFIRMADO
- **Problema observado:** `_card` e `game_live` executam consultas individuais por jogo (`eligible_consoles`, `queue_entries`, `offered_minutes`, `get_settings`, `find_slots`, `platform_labels`, `genre_labels`) dentro da list comprehension em `/catalog/home` e `/catalog/games`. Embora `ratings_by_game_owner` já faça busca em lote (`catalog.py:25-43`), o restante ainda dispara ~7+ queries por jogo a cada expiração do cache.
- **Proposta:** Pré-carregar `platform_labels`, `genre_labels`, `queue_entries`, `get_settings` e consoles elegíveis em lote (`where game_id = any(%s::uuid[])`) antes de montar a lista de cards.
- **Benefício:** Reduz drasticamente o tempo de resposta e a carga no PostgreSQL nas rotas públicas mais acessadas.
- **Esforço:** M
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-02 — Reduzir trabalho desnecessário em `GET /catalog/home` quando usado pela página inicial
- **Onde:** `backend/app/routers/catalog.py:18-81`, `frontend/src/app/page.tsx:23,49-60,92-106`
- **Status:** CONFIRMADO
- **Problema observado:** `HomePage` faz polling de `/catalog/home` a cada 15 s (`page.tsx:23`) e utiliza apenas `featured`, `featured_games`, `live_queue`, `demo_mode`, `sales_paused` e `sections.available_now`. Ainda assim, `catalog.home` executa consultas extras para `popularity`, `promo_ids`, `favorites` e `reservations` para montar 8 seções em `catalog.py:57-80`.
- **Proposta:** Aceitar parâmetro opcional (ex.: `compact=true`) em `/catalog/home` usado pela home para pular as consultas das seções não exibidas, mantendo o formato completo por padrão.
- **Benefício:** Menor latência e menos consultas repetidas no banco a cada 15 s por visitante.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-03 — Pausar polling de `/maintenance` em abas em segundo plano
- **Onde:** `frontend/src/components/MaintenanceGate.tsx:42-67`
- **Status:** CONFIRMADO
- **Problema observado:** `MaintenanceGate` agenda `setTimeout(refresh, 5000)` incondicionalmente no `finally` (`MaintenanceGate.tsx:59`), sem verificar `document.visibilityState === 'visible'` (diferente de `useApi` em `frontend/src/lib/hooks.ts:47`). Toda aba em background continua consultando `/maintenance` a cada 5 s.
- **Proposta:** Não agendar novo polling quando `document.visibilityState !== 'visible'` e escutar `visibilitychange` para retomar imediatamente ao voltar à aba.
- **Benefício:** Reduz tráfego de rede e requisições ociosas ao backend e ao banco (`maintenance.status`).
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-04 — Unificar transações sequenciais em `GET /me` (e `/me/session`)
- **Onde:** `backend/app/routers/me.py:49-62`
- **Status:** CONFIRMADO
- **Problema observado:** A função `me()` abre duas transações `with tx() as conn:` seguidas (`me.py:51` para `_profile` e `me.py:58` para contar `unread_notifications`), dobrando o número de checkouts do pool a cada carregamento de página via `AuthProvider` (`frontend/src/lib/auth.tsx:14`).
- **Proposta:** Executar `_profile` e a contagem de notificações não lidas dentro da mesma transação `with tx() as conn:`.
- **Benefício:** Reduz pela metade os round-trips transacionais na autenticação de sessão.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-05 — Proteger caches e históricos compartilhados em `agent/painel/services.py`
- **Onde:** `agent/painel/services.py:38-88,125-149`, `agent/painel/server.py:24`
- **Status:** CONFIRMADO
- **Problema observado:** O servidor do painel usa `ThreadingHTTPServer` (`server.py:24`), mas `_scan_cache` (`services.py:59-88`), `_procs` (`services.py:38-56`) e `_history` (`services.py:125-149`) são lidos e alterados concorrentemente sem `threading.Lock` (ao contrário de `_vistos` em `services.py:242`).
- **Proposta:** Proteger leitura e escrita de `_scan_cache`, `_procs` e `_history` com `threading.Lock`.
- **Benefício:** Evita condições de corrida e falhas intermitentes quando o painel recebe requisições simultâneas.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-06 — Sanitizar detalhe de erro HTTP e acelerar recuperação do `Heartbeat`
- **Onde:** `agent/consoleagent/heartbeat.py:24-30,44-53`
- **Status:** CONFIRMADO
- **Problema observado:** Em `heartbeat.py:24-28`, se a API retornar resposta não-JSON (ex.: página HTML de erro 502/503 de proxy/túnel), `detail = r.text` é registrado integralmente em `log.warning` (`heartbeat.py:51`). Além disso, em caso de falha, `Heartbeat` sempre espera `heartbeat_seconds` (30 s) fixos antes de tentar reconectar.
- **Proposta:** Limitar/sanitizar `detail` para não gravar corpos HTML extensos no log e adotar espera menor progressiva (ex.: 5 s → 15 s → `heartbeat_seconds`) enquanto `ok` for `False`.
- **Benefício:** Logs mais limpos e seguros e recuperação mais rápida após queda temporária de rede ou reinício da API.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-07 — Limpar locks de `lease_commands` em `agent/consoleagent/server.py`
- **Onde:** `agent/consoleagent/server.py:76-78,527-528`
- **Status:** CONFIRMADO
- **Problema observado:** `lease_commands.setdefault(console_id, asyncio.Lock())` cria locks em memória indefinidamente por `console_id` sem remoção após o término de `watch_lease`.
- **Proposta:** Remover entradas inativas de `lease_commands` ao finalizar `watch_lease` quando não houver mais operação pendente para o `console_id`.
- **Benefício:** Evita crescimento contínuo de memória em execuções de longa duração do agente.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-08 — Evitar busca completa de `/catalog/games/{slug}` no `HeroCarousel`
- **Onde:** `frontend/src/components/HeroCarousel.tsx:62-70`
- **Status:** CONFIRMADO
- **Problema observado:** Para cada slide sem `packages`, `HeroCarousel` chama `GET /catalog/games/${game.slug}`, disparando no servidor o cálculo completo de disponibilidade de consoles, filas e políticas apenas para ler `d.packages`.
- **Proposta:** Incluir o resumo de `packages` nos itens de destaque/disponíveis de `/catalog/home` (ou aceitar parâmetro enxuto no endpoint de jogo).
- **Benefício:** Menos requisições pesadas na página inicial durante a navegação do carrossel.
- **Esforço:** P
- **Risco:** amarelo
- **Executor sugerido:** Codex

## MELH-09 — Isolar `useServerClock` para evitar re-renderização a cada 1 s em páginas inteiras
- **Onde:** `frontend/src/lib/hooks.ts:59-69`, `frontend/src/app/jogos/[slug]/page.tsx:66`, `frontend/src/app/sessoes/[id]/page.tsx:32`, `frontend/src/app/checkout/[id]/page.tsx:26`
- **Status:** CONFIRMADO
- **Problema observado:** `useServerClock` executa `setInterval(() => tick((x) => x + 1), 1000)` (`hooks.ts:66`), forçando a re-renderização completa de componentes grandes como `GamePage` (320 linhas), `Room` e `Checkout` a cada segundo.
- **Proposta:** Mover o relógio/contagem regressiva para subcomponentes folha dedicados (no padrão de `SessionClock`), preservando o restante da tela estável.
- **Benefício:** Melhora fluidez de digitação/interação e reduz trabalho de renderização no navegador, especialmente em celulares.
- **Esforço:** M
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-10 — Tratar erro e falha de favorito em `/favoritos` e `/jogos/[slug]`
- **Onde:** `frontend/src/app/favoritos/page.tsx:14,23`, `frontend/src/app/jogos/[slug]/page.tsx:145-149`
- **Status:** CONFIRMADO
- **Problema observado:** Em `favoritos/page.tsx:14`, se `games.error` ou `favs.error` ocorrer, a página permanece presa no `<Skeleton h={200} />` sem `<ErrorBox>`. Além disso, `onFavorite` (`favoritos/page.tsx:23`) e `toggleFav` (`jogos/[slug]/page.tsx:145-149`) não têm `try/catch` nem feedback por `toast`, diferente de `jogos/page.tsx:49-59`.
- **Proposta:** Renderizar `<ErrorBox>` em `/favoritos` e envolver `toggleFav`/`onFavorite` em `try/catch` com `toast`.
- **Benefício:** Elimina carregamento infinito em caso de falha de rede e informa o usuário quando a ação falha.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-11 — Corrigir grade fixa de 6 colunas em `/favoritos` para mobile (320–430 px)
- **Onde:** `frontend/src/app/favoritos/page.tsx:21-24`
- **Status:** CONFIRMADO
- **Problema observado:** A página agrupa os cards em blocos fixos de 6 itens (`list.slice(row * 6, row * 6 + 6)`) dentro de `.favorites-row`, em vez de usar `.games-grid` responsivo que adapta para 2 colunas no mobile (`design.css:175`).
- **Proposta:** Substituir o fatiamento fixo por `.games-grid` responsivo.
- **Benefício:** Garante leitura e alinhamento corretos em telas de 320–430 px e tablets.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-12 — Corrigir ícone e rótulo de som no `TouchGamepad`
- **Onde:** `frontend/src/components/TouchGamepad.tsx:266-275`, `frontend/src/components/ConsoleVideo.tsx:414-415`
- **Status:** CONFIRMADO
- **Problema observado:** O botão de `TouchGamepad` que chama `onToggleSound` (áudio da transmissão do console) exibe os ícones `<MicOff>`/`<Mic>` e `aria-label="Ativar microfone/áudio"` / `"Silenciar microfone/áudio"`, enquanto `ConsoleVideo` usa `VolumeX`/`Volume2` e `"Ativar som"` / `"Silenciar"`.
- **Proposta:** Trocar para os ícones `VolumeX`/`Volume2` e `aria-label` `"Ativar som"` / `"Silenciar som"`.
- **Benefício:** Evita que o jogador ache que o botão controla microfone de voz.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-13 — Adicionar estado de carregamento e erro em `/configuracoes` e `/perfil`
- **Onde:** `frontend/src/app/configuracoes/page.tsx:103-117`, `frontend/src/app/perfil/page.tsx:81-116`
- **Status:** CONFIRMADO
- **Problema observado:** Em `configuracoes/page.tsx:106`, enquanto `prefs.loading` está ativo, o card "Notificações" fica vazio sem `<Skeleton>` ou `<Loading>`. Em `perfil/page.tsx:81-107`, `stats` e `links` não exibem `<Skeleton>` nem `<ErrorBox>`.
- **Proposta:** Exibir `<Skeleton>` durante o carregamento inicial e `<ErrorBox>` com `onRetry` em caso de erro.
- **Benefício:** Consistência visual e clareza quando a API está lenta ou indisponível.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-14 — Padronizar campo de URL de perfil público em `/perfil`
- **Onde:** `frontend/src/app/perfil/page.tsx:109-114`
- **Status:** CONFIRMADO
- **Problema observado:** O `<input>` de URL usa `className="btn"` (`perfil/page.tsx:112`) fora de `<Field>`, ficando sem aparência padrão de campo, sem contador e sem validação visual; além disso, o botão "Adicionar" (`perfil/page.tsx:113`) fica habilitado mesmo com o campo vazio.
- **Proposta:** Envolver em `<Field label="URL do perfil público" ...>` com estilo de input padrão e desabilitar o botão quando `profile.public_url.trim()` estiver vazio.
- **Benefício:** Melhora consistência visual e evita envios vazios desnecessários.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-15 — Alinhar `maxLength` de "Nome completo" entre frontend e backend
- **Onde:** `frontend/src/components/ui.tsx:45,87`, `frontend/src/app/perfil/page.tsx:67`, `frontend/src/app/cadastrar/page.tsx:53`, `backend/app/routers/me.py:71`
- **Status:** CONFIRMADO
- **Problema observado:** `Field` aplica `TEXT_MAX = 50` quando `maxLength` não é informado no `<input>`, limitando "Nome completo" a 50 caracteres no cadastro e no perfil, embora o backend aceite até 120 (`me.py:71`).
- **Proposta:** Passar `maxLength={120}` explicitamente nos inputs de nome completo em `cadastrar/page.tsx:53` e `perfil/page.tsx:67`.
- **Benefício:** Permite nomes completos com mais de 50 caracteres, alinhado ao contrato da API.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-16 — Desabilitar botão "Confirmar" do MFA quando o código estiver incompleto
- **Onde:** `frontend/src/app/configuracoes/page.tsx:147`
- **Status:** CONFIRMADO
- **Problema observado:** O botão `Confirmar` da ativação do TOTP (`configuracoes/page.tsx:147`) não possui `disabled={code.length !== 6}`, permitindo submissão com código incompleto (ao contrário do botão `Desativar` na linha 131).
- **Proposta:** Adicionar `disabled={code.length !== 6}` no botão `Confirmar`.
- **Benefício:** Evita requisições inválidas e melhora a consistência do formulário de MFA.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-17 — Preservar anel de foco `:focus-visible` nos botões de compartilhamento
- **Onde:** `frontend/src/app/globals.css:579`
- **Status:** CONFIRMADO
- **Problema observado:** `.share-ico:hover, .share-ico:focus-visible { ... outline: none; }` (`globals.css:579`) suprime o contorno global `:focus-visible` (`outline: 2px solid var(--cyan)`), reduzindo a visibilidade do foco via teclado.
- **Proposta:** Remover `outline: none;` da regra `.share-ico:focus-visible` para manter o indicador de foco padrão do sistema.
- **Benefício:** Melhora acessibilidade por teclado em conformidade com o restante da interface.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-18 — Ajustar contraste da variável `--dim` no tema escuro base e no painel local
- **Onde:** `frontend/src/app/globals.css:5`, `agent/painel/static/index.html:13`
- **Status:** CONFIRMADO
- **Problema observado:** `globals.css:5` define `--dim: #7d7699` e `agent/painel/static/index.html:13` define `--dim: #8a83a6` sobre fundos escuros (`#0b0918` / `#141127`), resultando em baixo contraste em textos auxiliares e contadores; `design.css:11` já corrigiu para `#a8a6b9`.
- **Proposta:** Atualizar `--dim` em `globals.css:5` e `agent/painel/static/index.html:13` para `#a8a6b9` (contraste >= 4.5:1).
- **Benefício:** Melhor legibilidade em tema escuro para textos secundários e contadores.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-19 — Corrigir semântica ARIA dos analógicos virtuais em `TouchGamepad`
- **Onde:** `frontend/src/components/TouchGamepad.tsx:190-191`
- **Status:** CONFIRMADO
- **Problema observado:** O componente `Stick` declara `role="slider"`, `aria-valuemin={-1}`, `aria-valuemax={1}` e `aria-valuenow={0}` fixo, sem atualizar `aria-valuenow` nem oferecer controle por setas do teclado.
- **Proposta:** Substituir `role="slider"` e `aria-value*` estáticos por `role="group"` / `aria-roledescription="analógico virtual"` (já que o controle por teclado possui mapeamento próprio).
- **Benefício:** Evita anúncios incorretos de controle deslizante estático em leitores de tela.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-20 — Reutilizar `PLATFORM_SHORT` em `GameCard` (cobrindo `XBOX_ONE`)
- **Onde:** `frontend/src/components/GameCard.tsx:12-14`, `frontend/src/lib/format.ts:113`
- **Status:** CONFIRMADO
- **Problema observado:** `platformLabel` em `GameCard.tsx:13` mapeia manualmente apenas `SWITCH` e `XBOX_SERIES`, exibindo `XBOX_ONE` cru e duplicando `PLATFORM_SHORT` definido em `format.ts:113`.
- **Proposta:** Substituir a lógica manual por `PLATFORM_SHORT[p.code] || p.code`.
- **Benefício:** Remove duplicação e garante rótulo amigável consistente para todas as plataformas.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-21 — Remover bloco CSS duplicado no painel do agente
- **Onde:** `agent/painel/static/index.html:104-110,141-148`
- **Status:** CONFIRMADO
- **Problema observado:** As regras de `.shell`, `.side`, `.nav-item`, `.nav-item:hover`, `.nav-item[aria-current='page']`, `.nav-item .nm` e `.nav-item .mini` estão duplicadas nas linhas 104–110 e 141–148.
- **Proposta:** Remover o primeiro bloco duplicado (linhas 104–110), mantendo apenas a definição completa a partir da linha 141.
- **Benefício:** Reduz ruído de manutenção no CSS embutido do painel.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-22 — Consolidar breakpoints conflitantes de `.games-grid` em `design.css`
- **Onde:** `frontend/src/app/design.css:118,157,175,188-193`
- **Status:** CONFIRMADO
- **Problema observado:** `.games-grid` possui múltiplas regras sobrepostas entre `globals.css:131` e `design.css:118,157,175,189-192` com seletores de especificidade distinta (`.games-grid` vs `.content > .games-grid`), dificultando previsibilidade em larguras intermediárias.
- **Proposta:** Consolidar a grade de jogos em um único bloco de media queries claro em `design.css`.
- **Benefício:** Facilita manutenção de layout responsivo entre mobile, tablet e desktop.
- **Esforço:** P
- **Risco:** verde
- **Executor sugerido:** AGY

## MELH-23 — Cobrir estados de erro de `/favoritos` e `/perfil` com testes automatizados de UI
- **Onde:** `frontend/src/app/favoritos/page.tsx:14,23`, `frontend/src/app/perfil/page.tsx:81-116`, `frontend/playwright.config.ts`
- **Status:** CONFIRMADO
- **Problema observado:** Regressões como `<Skeleton>` infinito em caso de erro de API (`/favoritos`) e falhas silenciosas em botões de favorito não são exercitadas pela suíte E2E atual.
- **Proposta:** Adicionar casos de teste Playwright simulando resposta 500/erro em `/me/favorites` e `/me/stats` para validar exibição de `<ErrorBox>` e toasts de erro.
- **Benefício:** Previne regressões silenciosas em telas autenticadas do jogador.
- **Esforço:** M
- **Risco:** verde
- **Executor sugerido:** AGY
