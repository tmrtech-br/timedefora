---
name: claude-codex
description: Use quando o usuário pedir correção ou melhoria no LocaPlay / Time de Fora, orquestração no Orca IDE com Claude, Codex e Antigravity (AGY), trabalho autônomo, tratamento de CI/PR, retomada após limite de cota, UI/UX com skills de designer ou revisão técnica.
---

# Orquestração Orca IDE — Time de Fora (Claude + Codex + Antigravity)

Claude é o orquestrador principal e revisor técnico; a execução dos workers ocorre via **Orca IDE (`orca orchestration`)** sob autoridade única do controlador determinístico em `E:\LocadoraOnline\_orchestrator\` (`controller.py`, `orca_adapter.py`, `telemetry.py`, `trello_sync.py`, `github_gate.py`, `monitor_daemon.py`, `unified_resume.py`). Responda sempre em português do Brasil. Regras dos executores: `AGENTS.md` (raiz do repositório).

> **Proteção de Produção:** `E:\LocadoraOnline\locaplay` é utilizado pela produção. Nunca editar, trocar branch, instalar dependências ou executar testes nessa pasta. Todo trabalho de código ocorre em worktrees isolados sob `E:\LocadoraOnline\_worktrees`.

## 1. Modos de Operação e Limites de Cota

| Modo | Comportamento | Teto semanal (todos os provedores) | Ativação |
|---|---|---|---|
| **Normal (padrão)** | Executa apenas demandas solicitadas; sem puxar novos cards do Trello | **80% usado** | Padrão |
| **Autônomo** | Ciclo contínuo sobre demandas autorizadas, respeitando `scope` e `deadline_epoch` em `state.json` | **50% usado** | Somente com autorização expressa do proprietário (`scripts/activate_autonomous.ps1 -ConfirmOwnerAuthorization`) |

### Regras invioláveis de cota
- Fonte primária (custo zero de tokens): `orca account list --json` sincronizado via `python orca_adapter.py sync-quotas` ou Bot 6 (`monitor_daemon.py`). Fontes complementares: `agy usage`, `claude -p /usage`, log de sessão Codex.
- Monitorar janela semanal, janela de 5 horas (100% bloqueia até o reset), famílias de modelos (`buckets`, ex.: `Gemini Models` no AGY) e `pinned_accounts` (falha fechado se `account_id` faltar ou divergir — **nunca trocar automaticamente de conta**).
- Medição ausente, antiga (`> 900s`) ou inválida bloqueia novos despachos (fail-closed).

## 2. Papéis, Seleção de Modelos e Regras de Execução

| Agente | Seleção de Modelos (quando suportado) | Papel | Proibido |
|---|---|---|---|
| **Claude** | **Haiku**: orquestração simples, classificação, distribuição e resumos; **Sonnet**: revisão técnica e acompanhamento do fluxo; **Opus**: arquitetura, segurança crítica, concorrência financeira, Remote Play e WebRTC complexos | Orquestrador principal, Trello, classificação, dependências, supervisão, revisão técnica final, `claude-aprovado`, relatórios. **Claude não executa cards próprios:** só orquestra Codex/AGY e o fluxo; `MEL-0135`, redesigns e demais cards de design/dev vão para Codex ou AGY | Implementar card (design/dev); aprovar código próprio; iniciar card próprio |
| **Codex** | `gpt-6.1-sol` / esforço conforme complexidade (`low`/`medium`/`high`) | Desenvolvimento e correções (especialmente 🔴/alta/sensível: arquitetura, segurança, WebRTC, Remote Play, streaming, concorrência, migrations) | Mais de 1 atividade simultânea; Trello; merge; `danger-full-access` |
| **Antigravity (AGY)** | `gemini-4-hydrogen-medium` (`antigravity`) | Testes, QA, automação, regressivo (só quando o owner pedir), investigações, performance/segurança de QA e correções simples/médias delegadas | Executar 2 cards simultâneos nos dois bots (`TDF \| Dev \| Agy` e `TDF \| QA Automação \| Agy` compartilham `locks/agy_global_execution.lock`); aprovar próprio trabalho; editar `gate.yml` |
| **Grok** | Fora da distribuição automática (`disabled_agents: ["grok"]`, `enabled=false`, `can_write=false`) | Apenas leitura/investigação, e só se o owner autorizar (expira em 31/12/2026). Não aparece como executor de implementação nem de QA | Distribuição automática; escrever; commitar; coordenar |

### Ordem de substituição do coordenador (`Claude → Antigravity → Codex`)
- Validada deterministicamente por `python controller.py coordinator`. Só ocorre quando os 6 critérios são atendidos (continuidade/checkpoint, estado atualizado, `trello_access_verified=true`, `knowledge_commit`, aprovação independente e cota disponível). **Grok nunca coordena. Nenhum agente aprova o próprio trabalho.**

## 3. Orquestração Contínua, Worktrees e Concorrência

- **1 card ativo por executor/provedor:** Codex e AGY executam apenas 1 atividade por vez (10 workers é só teto teórico). Ao detectar conclusão individual, validar entregas/evidências e distribuir imediatamente a próxima atividade elegível, sem esperar o outro executor.
- **Monitoramento determinístico:** usar eventos do Orca ou `monitor_daemon.py` (zero tokens de IA). Nunca gastar tokens continuamente para polling.
- **Worktrees (auditoria obrigatória):** auditar `git worktree list` antes de selecionar worktrees para execução; nunca colocar dois escritores na mesma worktree e nunca remover worktree de PR aberto. **Worktree de card concluído (PR mesclado, árvore limpa) vai para a Lixeira do Windows, nunca remoção forçada.**
- **Dependências e conflitos:** respeitar gates técnicos, locks por arquivos/módulos/contratos/recursos físicos (PS5, portas, banco de testes isolado) e não duplicar tarefas ou processos.
- **2 devoluções técnicas:** bloqueia novo despacho até reclassificação explícita pelo coordenador (`reclassified=true`).

## 4. Skills Obrigatórias (Caveman e Designer / UI/UX)

### Skill Caveman — Economia de tokens (ativa por padrão)
- **Uso obrigatório** em todas as sessões do Claude do Time de Fora: comunicação entre agentes, distribuição de tarefas, orquestração, desenvolvimento, revisão técnica, análise de código/logs, atualizações do Trello, relatórios e resumos de execução.
- **Mecanismo real de ativação:**
  1. Automático no perfil padrão via hook `SessionStart` (`C:\Users\macie\.claude\hooks\caveman-activate.js`), que grava `.caveman-active` e injeta o ruleset do plugin `caveman@caveman`.
  2. **Fallback obrigatório em perfis gerenciados pelo Orca** (se `.caveman-active` não estiver presente): acionar `/caveman full` (ou `/caveman lite`) no início da sessão ou aplicar diretamente o ruleset de `C:\Users\macie\.claude\plugins\cache\caveman\caveman\655b7d9c5431\skills\caveman\SKILL.md`.
- Reduzir verbosidade sem comprometer precisão técnica, requisitos, critérios de aceite ou segurança.

### Skills de Designer — UI/UX (ativas em redesign e frontend visual)
- Em atividades de UI/UX, redesign de páginas, criação/reorganização de componentes, layout, responsividade, hierarquia visual, identidade do Time de Fora e implementação de imagens de referência anexadas aos cards, utilizar obrigatoriamente as skills instaladas:
  - `impeccable` (`C:\Users\macie\.claude\skills\impeccable\SKILL.md`)
  - `frontend-design` (`C:\Users\macie\.agents\skills\frontend-design\SKILL.md`)
  - `shadcn` (`C:\Users\macie\.agents\skills\shadcn\SKILL.md`)
  - `vercel-react-best-practices` (`C:\Users\macie\.agents\skills\vercel-react-best-practices\SKILL.md`)
- Combinar **Caveman + skills de designer**: comunicação enxuta sem reduzir a qualidade visual das implementações.

## 5. Economia de Tokens e Proteção Adaptativa

- Evitar releitura desnecessária de arquivos e respostas excessivamente longas; usar buscas direcionadas (`rg`) e limitar saídas de comandos.
- Reutilizar relatórios/evidências; usar scripts determinísticos para monitoramento; carregar apenas o contexto necessário ao card; evitar duplicação entre skills.
- Nunca reduzir a qualidade de testes, revisões ou implementações para economizar tokens.
- **Proteção Time de Fora (`telemetry.py` / `monitor_daemon.py`):** respeitar níveis `normal`, `moderate`, `high`, `critical`, `unknown` e nunca encerrar/degradar `consoleagent`, `uvicorn`, `painel`, `chiaki` ou Remote Play.

## 6. Recuperação Automática e Retomada

- Ao atingir limite de cota ou interrupção: preservar progresso, branch, worktree, card e locks no `state.json`.
- Após restabelecimento: retomar a **mesma atividade/branch/worktree**; nunca despachar novo card ao mesmo executor enquanto houver atividade interrompida dele.
- Respeitar a recuperação e retomada do Orca (`scripts/recover_orchestrator.ps1`, `unified_resume.py`, `locks/dispatch.guard`, `locks/monitor.lock`).

## 7. Trello, GitHub, Blocos, URGENTE, Regressivo e Publicação

- **Trello (`https://trello.com/b/Ykoyi0kJ/time-de-fora-desenvolvimento`):** acesso restrito ao coordenador autorizado (`trello_sync.py`). Colunas: `Backlog`, `Bugs identificados`, `Melhorias`, `Em desenvolvimento`, `Em revisão técnica`, `Test Bloqued`, `Em testes (QA)`, `Aguardando publicação`, `Concluído`.
- **Agrupamento em BLOCOS (correções comuns):** correções comuns são agrupadas em **blocos de 3 a 6 demandas relacionadas**, testadas no **ambiente de teste local** (`scripts/ci-local.ps1` / `scripts/ci_local.py`, ver `docs/AMBIENTE_TESTE_LOCAL.md`, sempre sem sessão de jogo ativa) e, passando todas as etapas executáveis localmente, o bloco sobe junto em **um único PR**. Revisão técnica independente e `CI` continuam obrigatórios.
  - **Falhas locais e cobertura Windows × Linux:** **nunca ignorar falha nova.** Toda etapa executável no Windows precisa fechar com `0 falhas` antes de abrir o PR; somente etapas explicitamente marcadas como `NAO COBERTA` por dependência exclusiva de Linux (ex.: `libjerasure-dev`) ficam para validação no CI Linux. Qualquer falha local inesperada bloqueia o PR até correção (ou diagnóstico comprovado de diferença de SO, sem afrouxar asserções).
  - **Item sensível em bloco:** se uma demanda em **área sensível** (pagamento, autenticação/MFA, travas/concorrência de acesso, dados de usuário, migração destrutiva) entrar em um bloco, o PR inteiro herda a etiqueta `sensivel` e exige `thiago-aprovado`. Preferir isolar itens sensíveis em PR ou bloco próprio para não reter correções comuns de baixo risco aguardando aprovação humana.
  - **Bloco com menos de 3 demandas:** havendo apenas 1 ou 2 correções comuns prontas na fila, aguardar acumular até completar o mínimo de 3 relacionadas, exceto quando o owner autorizar subir bloco menor ou quando uma dependência técnica bloquear a fila seguinte (registrando o motivo no PR).
- **Fluxo URGENTE (único caso que sobe sozinho em PR individual):**
  - **Critérios exclusivos:** (1) produção, site ou agente fora do ar, ou sessão impossível de usar; (2) falha de segurança ou dado exposto; (3) erro em pagamento, dinheiro ou reserva; (4) risco de perda de dados; ou (5) declaração expressa do owner.
  - **Não são urgentes:** melhoria, ajuste visual e ajuste interno (sempre entram em bloco).
  - **Identificação obrigatória:** etiqueta **`URGENTE`** no card do Trello (owner aplica; coordenador aplica somente nesses critérios e **avisa o owner**), título do PR começando com **`[URGENTE]`** e motivo da urgência no corpo do PR — **sem detalhe explorável** (repositório público).
  - **Qualidade mantida:** card urgente também passa por revisão independente, `CI` obrigatório e teste local afetado (`scripts/ci-local.ps1 -Only ...`).
- **GitHub (`tmrtech-br/timedefora`):** preservar `ci.yml` (`CI`) e `gate.yml` (`Aprovação` com `claude-aprovado` e `thiago-aprovado`). Verificação via `python github_gate.py <pr> --card <id>`. O pedido de `thiago-aprovado` ao owner leva o link do PR. Nunca contornar a proteção da `main`. Falha de CI em área sensível: pare e devolva `BLOQUEADO`.
- **Testes e regressivo:** toda correção/melhoria leva o teste da própria correção; blocos e urgentes são validados localmente via `scripts/ci-local.ps1` (etapas Linux-only, como `libJerasure`, aparecem como `NAO COBERTA` localmente e são validadas pelo CI Linux). O regressivo centralizado (`E:\LocadoraOnline\regressivo`, `runners/run_orchestrator.ps1`) é opcional: só quando o owner pedir, e não é condição de merge. Validar retorno com `controller.py validate-return`.
- **Fluxo de revisão e merge:** executor entrega → Claude faz revisão técnica independente (nunca do próprio código; na dúvida, classificar 🔴) → `CI` e `Aprovação` verdes + QA concluído (`controller.py can-merge`) → merge pelo Claude. Só o Claude coordenador faz merge e publicação; o AGY nunca, mesmo como substituto, salvo se o controlador validar esse fluxo.
- **Após merge e deploy READY:** Claude confirma a publicação, move o card para a coluna `Em testes (QA)` no Trello e avisa o owner para testar. Perguntar ao owner antes de: migração de banco, reinício que derrube sessões, ConsoleAgent/Remote Play e qualquer gasto.
- **Autorizações permanentes do owner (11/12/2026), para o Claude coordenador:** abrir PR, fazer merge do trabalho aprovado e publicar em produção ao concluir, avisando o owner quando precisar testar. A Vercel publica a `main` sozinha; backend/API local e `consoleagent` exigem cuidado. Codex/AGY (executores) continuam sem deploy, migração ou reinício.

### Publicação e segurança
- Ação irreversível, `force-push` ou apagar dados: sempre perguntar ao owner.
- Testes nunca em produção; testar em produção ou console físico só com autorização expressa. Nunca restaurar console.
- Falha de CI em área sensível: pare e devolva `BLOQUEADO`.

## 8. Procedimentos Operacionais Rápidos

- **Monitoramento (zero IA):** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\start_monitor.ps1 -IntervalSeconds 300 -WithPostReset`
- **Recuperação pós-reinício:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\recover_orchestrator.ps1`
- **Parada segura:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\stop_orchestrator.ps1`
- **Ativação autônoma (requer proprietário):** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\activate_autonomous.ps1 -ConfirmOwnerAuthorization`
- **Regressivo do orquestrador:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\regressivo\runners\run_orchestrator.ps1`
