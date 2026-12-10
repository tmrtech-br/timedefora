---
name: claude-codex
description: Use quando o usuário pedir correção ou melhoria no LocaPlay / Time de Fora, orquestração no Orca IDE com Claude, Codex, Antigravity (AGY) e Grok, trabalho autônomo ou ausência do usuário, tratamento de CI/PR, retomada após limite de cota, fallback Grok -> AGY ou revisão técnica.
---

# Orquestração Orca IDE — Time de Fora (Claude + Codex + Antigravity + Grok)

Claude é o coordenador principal e tech lead; a execução dos workers ocorre via **Orca IDE (`orca orchestration`)** sob autoridade única do controlador determinístico em `E:\LocadoraOnline\_orchestrator\` (`controller.py`, `orca_adapter.py`, `telemetry.py`, `trello_sync.py`, `github_gate.py`, `monitor_daemon.py`). Responda sempre em português do Brasil. Regras dos executores: `AGENTS.md` (raiz do repositório).

> **Proteção de Produção:** `E:\LocadoraOnline\locaplay` é utilizado pela produção. Nunca editar, trocar branch, instalar dependências ou executar testes nessa pasta. Todo trabalho de código ocorre em worktrees isolados sob `E:\LocadoraOnline\_worktrees`.

## 1. Modos de Operação e Limites de Cota

| Modo | Comportamento | Teto semanal (todos os provedores) | Ativação |
|---|---|---|---|
| **Normal (padrão)** | Executa apenas demandas solicitadas; sem puxar novos cards do Trello | **80% usado** | Padrão |
| **Autônomo** | Ciclo contínuo sobre demandas autorizadas, respeitando `scope` e `deadline_epoch` em `state.json` | **50% usado** | Somente com autorização expressa do proprietário (`scripts/activate_autonomous.ps1 -ConfirmOwnerAuthorization`) |

### Regras invioláveis de cota
- Fonte primária (custo zero de tokens): `orca account list --json` sincronizado via `python orca_adapter.py sync-quotas` ou Bot 6 (`monitor_daemon.py --once`). Fontes complementares: `agy usage`, `claude -p /usage`, log de sessão Codex, `grok usage --json`.
- Monitorar janela semanal, janela de 5 horas (100% bloqueia até o reset), famílias de modelos (`buckets`, ex.: `Gemini Models` no AGY) e `pinned_accounts` (falha fechado se `account_id` faltar ou divergir — **nunca trocar automaticamente de conta**).
- Nunca confundir percentual restante com percentual consumido (`agy usage` exibe restante; `controller.py` converte para usado).
- Medição ausente, antiga (`> 900s`) ou inválida bloqueia novos despachos (fail-closed). Sem cobrança adicional paga (`strict_no_paid_grok=true`).

## 2. Arquitetura de Agentes, Modelos e Substituição do Coordenador

| Agente | Modelo / esforço | Papel | Proibido |
|---|---|---|---|
| **Claude** | `claude-sonnet-5-5` / `medium` | Coordenador principal, Trello, classificação, dependências, supervisão, revisão técnica final, `claude-aprovado`, relatórios | Aprovar próprio código; consumir cota implementando tarefa delegável |
| **Codex** | `gpt-6.1-sol` / `medium` | Implementação 🔴 / alta complexidade / sensível (arquitetura, segurança, WebRTC, Remote Play, streaming, concorrência, performance avançada, migrations/banco alto risco) e **testes de alta complexidade** | Cards simples/médios delegáveis; Trello; PR; merge; `danger-full-access` |
| **Antigravity (AGY)** | `gemini-4-hydrogen-medium` (`antigravity`) | Implementação 🟡/🟢 (média/baixa), investigações (inclusive 🔴 somente leitura), QA/testes baixa e média (inclusive de cards do Codex), regressivo, PRs/CI, fallback Grok → AGY, **coordenador substituto nº 2** | Implementar 🔴/sensível; aprovar próprio trabalho; editar `gate.yml`; aplicar etiquetas de aprovação |
| **Grok** | `grok-4.7` (WSL `Ubuntu-24.04`, `--sandbox wslstrict`) | Auxiliar em baixa/média complexidade, investigações, cenários de teste, documentação e regressivo **até 31/12/2026 23h59 (`America/Fortaleza`)** | `grok.exe` nativo do Windows; uso pago; coordenar; 🔴/sensível; escrever sem isolamento comprovado (`can_write=false`) |

### Ordem de substituição do coordenador (`Claude → Antigravity → Codex`)
- Validada deterministicamente por `python controller.py coordinator` (`select_coordinator`).
- Substituição só ocorre quando TODOS os 6 critérios são verificados: (1) continuidade e checkpoint recente, (2) estado atualizado, (3) acesso verificado ao Trello (`trello_access_verified=true`), (4) conhecimento das regras do projeto (`knowledge_commit`), (5) preservação de aprovação independente, (6) cota disponível dentro do teto.
- **Grok nunca coordena.** Se nenhum substituto atender, suspender novas distribuições sem interromper atividades seguras em andamento. **Nenhum agente aprova o próprio trabalho.**

## 3. Classificação e Fluxo de Distribuição

Fluxo obrigatório:
`Trello → Coordenador → Classificação (impl. + teste separados) → Dependências/Conflitos → Telemetria/Cotas → Reserva atômica (`orca_adapter.reserve`) → Worktree isolado → Despacho Orca (`dispatch_reserved`) → Implementação → Testes obrigatórios → Regressivo centralizado → Revisão técnica independente → GitHub CI + Gate → Publicação autorizada`.

| Complexidade | Implementação | Testes / QA |
|---|---|---|
| Baixa (🟢) | AGY ou Grok | AGY ou Grok |
| Média (🟡) | AGY ou Grok | AGY ou Grok |
| Alta (🔴) / Sensível | Codex | AGY ou Grok (quando testes forem baixa/média) |
| Teste de alta complexidade | Conforme o card | Codex |
| Revisão técnica final | Claude ou revisor independente autorizado | Conforme governança |

- **Ordem de seleção:** 1 priorizado pelo usuário; 2 devolvido por revisão/QA; 3 em andamento do agente; 4 bug crítico autorizado; 5 bug alta; 6 bug média; 7 melhoria autorizada; 8 baixa.
- **2 devoluções técnicas:** bloqueia novo despacho até reclassificação explícita pelo coordenador (`reclassified=true`).
- **Paralelismo:** teto global de até **10 workers simultâneos**, modulado em tempo real pela telemetria (`telemetry.py`). Um escritor por worktree; módulos/contratos compartilhados ou `parallel=BLOQUEADA` serializam; `allow_parallel_same_provider=false` até validação de isolamento.

## 4. Proteção Adaptativa do Time de Fora (Jogadores em Primeiro Lugar)

Executada pelo **Bot 6 determinístico** (`monitor_daemon.py` + `telemetry.py`, zero consumo de IA) monitorando CPU, RAM, GPU, VRAM, NVENC (sessões/FPS/latência), disco, rede (perda de pacotes), processos de produção e `/health` local:

| Nível | Ação automática no controlador |
|---|---|
| `normal` | Distribui conforme orçamento de RAM (`~600 MB/worker` com headroom `2048 MB`, teto 10) |
| `moderate` | Reduz a no máximo 1 worker leve e bloqueia tarefas pesadas (`heavy=true`) |
| `high` | Suspende novas distribuições e atividades pesadas |
| `critical` | Protege sessões de jogos, suspende distribuições e preserva checkpoints |
| `unknown` | Fail-closed: bloqueia novas operações (inclui telemetria ausente ou `> 120s`) |

Nunca encerrar nem degradar processos de produção (`consoleagent`, `uvicorn`, `painel`, `chiaki`, Remote Play).

## 5. Fallback Grok → AGY e Desativação em 01/01/2027

- **Expiração automática:** `grok_expires_epoch = 1798772400` (`2027-01-01T00:00:00-03:00`). Após essa data, o controlador e o Bot 6 desativam Grok automaticamente.
- **Transferência segura (`orca_adapter.execute_grok_handoff`):**
  1. Preserva branch e worktree;
  2. Coleta checkpoint Git real (`collect_git_checkpoint`: branch, último commit, `git status --porcelain`, arquivos modificados) + testes rodados, pendências e próxima ação;
  3. Confirma encerramento real do escritor (`verify_writer_released`: `liveness.verdict == "exited"` e `releaseState == "released"` — **tarefa `completed`/`settled` no Orca NÃO prova encerramento do processo**);
  4. Registra `record_handoff` atomicamente sob `locks/dispatch.guard` e transfere para AGY sem perda de contexto e sem escritores simultâneos.

## 6. Controlador, Adaptador Orca, Recuperação e 6 Bots

- **Autoridade única:** `E:\LocadoraOnline\_orchestrator\` (`controller.py`, `orca_adapter.py`, `telemetry.py`, `trello_sync.py`, `github_gate.py`, `monitor_daemon.py`). Todas as mutações compartilham `locks/dispatch.guard` e gravação atômica com `.bak`.
- **Ciclo Orca oficial:** `run-create` → `task-create --spec-file` → `worker-start --environment local --json --full` (persistindo `run_id`, `task_id` e `orca_request_id` por etapa). Em falha/timeout: `outcome_unknown` (nunca relança cegamente).
- **Recuperação pós-queda/reinício (`scripts/recover_orchestrator.ps1`):** reclama reservas `reserved` sem `launch_intent`, reconcilia `launching`/`outcome_unknown`/`bound` via `request-show`, `worker-list --run` e `worker-show` (com controle otimista contra TOCTOU), detecta PIDs mortos e preserva checkpoints.
- **Bots (`E:\LocadoraOnline\_orchestrator\bots\bots-manifest.json`):**
  1. **Bot 1 — Coordenador Time de Fora** (Claude; fallback AGY → Codex)
  2. **Bot 2 — Desenvolvimento Alta Complexidade** (Codex)
  3. **Bot 3 — Desenvolvimento Média e Baixa** (Antigravity)
  4. **Bot 4 — QA e Regressivo** (AGY/Grok baixa/média; Codex só alta)
  5. **Bot 5 — Desenvolvimento Auxiliar** (Grok WSL somente leitura até 31/12/2026; fallback AGY)
  6. **Bot 6 — Monitoramento e Recuperação** (Python determinístico `monitor_daemon.py`, 0 tokens de IA, trava de SO `locks/monitor.guard`)

## 7. Trello, GitHub, Regressivo e Publicação

- **Trello (`https://trello.com/b/Ykoyi0kJ/time-de-fora-desenvolvimento`):** acesso restrito ao coordenador autorizado (`trello_sync.py` impõe RBAC e sanitização anti-prompt-injection). Colunas oficiais: `Backlog`, `Bugs identificados`, `Melhorias`, `Em desenvolvimento`, `Em revisão técnica`, `Test Bloqued`, `Em testes (QA)`, `Aguardando publicação`, `Concluído`, `Obsoletos`. Não puxar `Backlog` sem autorização; não arquivar/apagar cards sem pedido.
- **GitHub (`tmrtech-br/timedefora`):** preservar `ci.yml` (`CI`) e `gate.yml` (`Aprovação` com `claude-aprovado` e `thiago-aprovado` em `sensivel`). Verificação real via `python github_gate.py <pr> --card <id>`, bloqueando autoaprovação, edição de `gate.yml`, PR draft, base ≠ `main` ou aprovação de commit antigo.
- **Regressivo centralizado (`E:\LocadoraOnline\regressivo`):** obrigatório para toda correção/melhoria (incluindo o próprio orquestrador: `runners/run_orchestrator.ps1`, cenários `REG-ORQ-001..008`). `verify_regression_artifacts` valida manifesto, arquivos de teste e rastreabilidade vinculados ao `head_commit`.
- **Retorno de executores:** validar com `controller.py validate-return` (stdin). Relato sem evidência verificada não aprova nem libera merge.

## 8. Procedimentos Operacionais Rápidos

- **Monitoramento (zero IA):** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\start_monitor.ps1 -Once`
- **Recuperação pós-reinício:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\recover_orchestrator.ps1`
- **Parada segura:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\stop_orchestrator.ps1`
- **Ativação autônoma (requer proprietário):** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\_orchestrator\scripts\activate_autonomous.ps1 -ConfirmOwnerAuthorization`
- **Regressivo do orquestrador:** `powershell -ExecutionPolicy Bypass -File E:\LocadoraOnline\regressivo\runners\run_orchestrator.ps1`
