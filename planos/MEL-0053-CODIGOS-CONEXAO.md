# MEL-0053 — Códigos de erro de conexão Remote Play (PS5 / PS4)

Contexto: incidente no teste `PS5-0001` em 02/12 com sequência `B12`, `B26`, ocupado (`busy`) e sucesso após dar tempo entre tentativas e reiniciar o PS5.

---

## 1. Onde cada código nasce e como chega ao operador

1. **Recepção do cabeçalho HTTP `RP-Application-Reason` (conexão direta LAN / port-forward)**
   - `agent/pyremoteplay/session.py:Session._connect:528-538` envia `GET /sie/{type}/rp/sess/init` via `_send_auth_request("init", ...)` (`:531`) e chama `Session._parse_init` (`:535`).
   - `agent/pyremoteplay/session.py:Session._parse_init:384-400`: quando `response.status_code != 200` (`:387`), lê `response.headers.get("RP-Application-Reason")` (`:388`), converte os bytes hex big-endian para inteiro (`:389`) e chama `RP_ERROR(reason)` (`:390`). Grava o retorno em `self.error` (`:395`) e registra no log técnico (`:391-394`).
   - `agent/pyremoteplay/errors.py:RPErrorHandler.__call__:11-17`:
     - Códigos presentes em `RPErrorHandler.Type` (`:19-28`) viram a mensagem de `RPErrorHandler.Message` (`:30-39`):
       - `0x80108B10` (`RP_IN_USE`, `:24`) -> `"Another Remote Play session is connected to host"` (`:35`)
       - `0x80108B11` (`RP_VERSION_MISMATCH`, `:27`) -> `"Remote Play versions do not match on host and client"` (`:38`)
       - `0x80108B13` (`RP_BUSY`, `:25`) -> `"Remote Play busy on host; previous session not released"` (`:36`)
       - `0x80108B15` (`CRASH`, `:26`) -> `"RP Crashed on Host; Host needs restart"` (`:37`)
     - Códigos ausentes do enum — caso de `0x80108B12` (`2148567826`) e `0x80108B26` (`2148567846`) — caem no `except ValueError` (`:14-15`) e retornam `f"Unknown Error type: {error}"` em decimal.

2. **Tradução e propagação no agente**
   - `agent/consoleagent/links.py:DirectLink.start:568-575`: quando `dev.connect()` ou `dev.async_wait_for_session()` retorna `False`, lê `session.error` e chama `_raise_refusal(...)` (`:571`, `:575`).
   - `agent/consoleagent/links.py:_raise_refusal:1079-1083` e `_explain_refusal:1091-1095`: converte em `LinkError`, marca `err.busy_session = True` para `_BUSY_REASONS` (`:1064-1067`) e enriquece a mensagem via `agent/consoleagent/connection_errors.py:enrich_message` preservando o código original.
   - `agent/consoleagent/chiaki.py:SessionLog.poll:162-182` e `ChiakiDriver.session_hint:239-248`: quando o chiaki-ng encerra sem transmitir, `last_error` (`:180-181`) é exibido em `session_hint` (`:245-247`), também enriquecido na exibição.
   - `agent/consoleagent/runtime.py:ConsoleRuntime._start_link:976-1000`: só faz retentativa automática (até `BUSY_SESSION_WAIT_SECONDS = 20.0`, intervalo `3.0` s) quando `_is_busy_session_error` (`:967-974`) é verdadeiro fora da rota PSN.
   - `agent/consoleagent/runtime.py:ConsoleRuntime._run:781` -> `agent/consoleagent/server.py:_job:663-670` -> `backend/app/gamebridge/agent_client.py:AgentDelegatingAdapter`: repassa `j.message` ao painel admin/proprietário.

---

## 2. Significado por código (confirmado x hipótese)

> **Nota importante:** `0x80108B12` (**B12**) e `0x80108B26` (**B26**) **não são documentados** pela Sony nem pelo `pyremoteplay` (caem em `Unknown Error type: 2148567826` e `Unknown Error type: 2148567846`).

| Código (hex / curto) | Mensagem original no agente | Status | Significado / Causa |
| --- | --- | --- | --- |
| `0x80108B10` (`B10`) | `Another Remote Play session is connected to host` | **CONFIRMADO** | Já existe outra sessão de Uso Remoto conectada ou não encerrada no console (`RPErrorHandler.Type.RP_IN_USE`, `errors.py:24,35`). |
| `0x80108B11` (`B11`) | `Remote Play versions do not match on host and client` | **CONFIRMADO** | Divergência de versão do protocolo Remote Play entre cliente e console (`RPErrorHandler.Type.RP_VERSION_MISMATCH`, `errors.py:27,38`). |
| `0x80108B12` (`B12`) | `Unknown Error type: 2148567826` | **PROVAVEL** (não documentado) | Recusa do PS5 na inicialização `/sess/init` ligada a estado transitório do console, sessão ou perfil ainda não liberado. No incidente `PS5-0001` (02/12), precedeu `B26` e `busy`, sendo resolvido com espera e ação manual no console. |
| `0x80108B13` (`B13`) | `Remote Play busy on host; previous session not released` | **CONFIRMADO** | Console ocupado liberando sessão de Uso Remoto anterior (`RPErrorHandler.Type.RP_BUSY`, observado também em PS4 real conforme `errors.py:25,36`). |
| `0x80108B15` (`B15`) | `RP Crashed on Host; Host needs restart` | **CONFIRMADO** | Serviço de Uso Remoto travou no console (`RPErrorHandler.Type.CRASH`, `errors.py:26,37`). |
| `0x80108B26` (`B26`) | `Unknown Error type: 2148567846` | **NAO VALIDADO** (não documentado) | Recusa do PS5 após tentativa anterior em estado pendente/incompatível. Observado em sequência após `B12` no `PS5-0001`; causa interna exata no firmware do PS5 não é pública nem confirmada em bancada isolada. |

---

## 3. Proposta (não implementada) — intervalo mínimo e retentativa segura

> Escopo: proposta apenas documental. Não alterar retentativas atuais, bloqueio de 10 min do MEL-0070, nem propor restaurar ou reinicializar o console pelo agente.

### 3.1. Intervalo mínimo entre tentativas imposto pelo agente (cooldown por console)
- **Objetivo:** impedir rajadas de cliques/chamadas consecutivas quando o PS5 acabou de recusar por estado transitório (`B10`, `B12`, `B13`, `B26`), pois novas chamadas imediatas mantêm o serviço ocupado.
- **Mecanismo proposto:**
  - Guardar em memória no `ConsoleRuntime` (por `console_id`) `cooldown_until` e `cooldown_reason` sempre que uma tentativa falhar com código transitório (`B10`, `B12`, `B13`, `B26`).
  - Janela sugerida: **60 s** após `B12`/`B26` e **90–120 s** após `B10`/`B13` repetido (sem sobrepor nem alterar o bloqueio de 10 min do MEL-0070).
  - Se chegar novo `connect`/`prepare` antes de `cooldown_until` (sem `force` ou dentro da janela), o agente **não abre nova conexão ao console** e retorna imediatamente estado de espera com mensagem clara para o operador:
    `"Aguarde X s antes de tentar novamente: o console ainda está liberando a tentativa anterior (<código>). Não clique novamente."`

### 3.2. Retentativa automática segura com espera
- **Objetivo:** absorver falhas transitórias de liberação de sessão sem exigir novo clique imediato do operador e sem gerar tempestade de conexões.
- **Critérios de segurança propostos:**
  - Aplicar **somente** para códigos transitórios/ocupados (`0x80108B13` / `busy` e, opcionalmente sob validação em bancada, `0x80108B12`), **nunca** para `0x80108B15` (crash) ou `0x80108B11` (versão incompatível).
  - Máximo de **1 a 2 retentativas** dentro do mesmo job, com espera cooperativa (`self._sleep`) de **30 s a 60 s** (não agressiva, diferente de polling curto), checando `cancelled` / `operational_lease` antes e depois da espera.
  - Durante a espera, atualizar `j.step` para informar o painel que o agente está aguardando a liberação do console antes da próxima tentativa.
  - Se esgotar as tentativas, encerrar `link.stop()` com limpeza e devolver a mensagem enriquecida ao operador (orientando aguardar ~2 min, trocar de perfil ou desligar/ligar o PS5 manualmente se persistir — nunca automatizando reinicialização ou restauração do console).
