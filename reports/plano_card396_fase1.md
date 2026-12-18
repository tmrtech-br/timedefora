# Plano — Card 396, Fase 1 (backend: rascunho do proprietário e agente)

## Veredito: NÃO exige migração de banco

Evidência (arquivo:linha):

- `check_psn_console_binding` (`backend/migrations/037_psn_libera_console_excluido.sql:4`) só dispara em
  `console_connection_configs` com `method='remote_play_native'` e `network_route='internet_psn'`.
  O rascunho do proprietário **não grava essa tabela**: `put_connection_settings` (`routers/owner.py:1325`)
  grava só a proposta em `consoles.owner_pending['connection']`. A linha de config só vira
  `remote_play_native` em "Aplicar e testar" (`owner_run_diagnostics`), depois da aprovação do admin — quando o
  agente já existe (`approve_owner_console`, `routers/admin.py:3489-3498`). O gatilho continua intacto e correto.
- `consoles.owner_onboarding_agent_id` e `psn_accounts.agent_id` já são nulos-permitidos. O gatilho
  `ps5_guard_selection` (`075_ps5_private_selection.sql:77`) só rejeita quando a conta TEM agente e o console tem
  outro/nenhum. Conta sem agente + console sem agente passa.
- O login Sony já funciona sem agente (credenciais cifradas no servidor; `tests/test_owner.py:290`).
- O que realmente trava sem agente: PlayStation App (`psapp_flow._transport` -> `psn_accounts._agent_target`,
  `psn_accounts.py:64-69`) e o inventário/vínculo que dependem do agente. A causa-raiz é de **regra de
  aplicação**: ninguém associa agente ao console/conta do proprietário (a tela não tem seletor; só o admin
  atribui), então a conta fica sem agente e o `agent_required` aparece.

## Mudanças (somente código, sem migração)

1. **Auto-associação de agente (`routers/owner.py`)** — helper `_resolve_owner_agent(conn, console_id)`:
   - console já tem agente -> usa;
   - console sem agente, não aprovado e **exatamente 1** agente `available_to_owners` real
     (não simulado) -> grava `consoles.owner_onboarding_agent_id` e audita `owner.agent_auto_assigned`;
   - 0 agentes liberados -> estado `pending_team`; 2+ agentes -> `choice_required` (escolha explícita via
     `PATCH /owner/consoles/{id}` com `agent_id`, como hoje; nunca escolhe sozinho).
   - Nunca troca agente já definido, nunca mexe em console aprovado (troca só pela equipe).
2. **Conta PSN herda o agente do console**: `_inherit_account_agent` define `psn_accounts.agent_id` =
   agente do console quando a conta (do próprio proprietário) não tem agente. Se a conta já tem outro agente,
   mantém o conflito atual (`account_not_ready`/`psn_agent_mismatch`) — sem sobrescrever.
3. **Pontos de chamada**: `POST /owner/consoles` (criação), `POST /owner/psn-accounts`,
   `PUT /owner/psn-accounts/{id}/agent`, `PUT /owner/consoles/{id}/connection`, `app-link/start|identify|confirm|revoke`,
   `games` e `games/refresh` da conta, `ps5-options`, `ps5-cloud-options`. Todas resolvem o agente antes de agir e, sem
   agente, devolvem 409 `agent_pending_team` ("A equipe precisa liberar o agente.") ou `agent_choice_required`
   em vez do genérico `agent_required`.
4. **Pendente até haver agente (não bloqueia o cadastro)**: dados do console, login Sony, teste do vínculo Sony,
   conta PSN do console, tarifa, jogos, horários e proposta de conexão LAN seguem salvando. Ficam pendentes:
   PlayStation App, inventário de jogos pelo agente e a aplicação/testes de conexão. Ao liberar o agente, a
   próxima ação do proprietário retoma sozinha (auto-associação) ou o admin atribui.
5. **Estado para a tela (fase 2)**: `GET /owner/consoles` e `GET /owner/consoles/{id}/review` passam a trazer
   `agent_state` = `assigned | pending_team | choice_required` e `available_agents` (contagem). Somente leitura,
   sem efeito colateral.
6. **Alerta à equipe**: quando o proprietário esbarra sem agente liberado, `notify_staff` (link `/admin/aprovacoes`,
   dedupe por console por dia, transação própria para não sumir no rollback). Tela de alerta é fase 3.

## Publicação continua exigindo aprovação e validação completa (inalterado)

- `owner_publish` (`owner.py:944`) segue exigindo `owner_approved_at`, `review_status='approved'`, teste de conexão
  e teste de rede. `approve_owner_console` segue exigindo agente, capacidade (`agent_capacity.validate`), login Sony
  e checklist. O auto-agente é só rascunho: a aprovação do admin revalida agente + capacidade + conta.
- Gatilhos/constraints de banco ficam como estão (defesa em profundidade). Nenhum parâmetro novo aceito do cliente
  além do `agent_id` que já existia (e continua validado por `_owner_agent`).

## Segurança

- Backend valida tudo; auto-associação só para consoles do próprio proprietário (`owned_console`) e contas do
  próprio proprietário; agente só se `available_to_owners` e não simulado; console aprovado nunca é alterado;
  `for update` na linha do console contra corrida; auditoria em cada associação.
- Sem bypass: o 409 sem agente é mantido; nada marca console como aprovado/publicado.

## Testes

- Unitário/integração (`backend/tests/test_owner_agent_draft.py`): auto-associa com 1 agente; não associa com 0
  (409 `agent_pending_team` + notificação à equipe) nem com 2+ (`agent_choice_required`); conta herda agente;
  não sobrescreve agente existente; não mexe em console aprovado; agente simulado/não liberado ignorado;
  isolamento entre proprietários; publicação segue 409 sem aprovação; `agent_state` nas respostas.

---

# Adendo — card 387 junto com o 396 (decisão do owner)

Regra unificada: **o rascunho sempre salva**; os bloqueios do 387 controlam *avanço* (`can_continue`), *envio* e *publicação*,
nunca o salvamento de campos/rascunho.

## Backend da Fase 1 que cobre o 387

`GET /owner/consoles/{id}/review` (e `/owner/consoles`) passa a devolver `step2` calculado no servidor (fonte única da tela
e do envio): `sony_linked`, `sony_tested`, `psapp_linked`, `ps5_queried`, `account_selected`, `profile_complete`, `can_continue`
(= todos). Cada gate é imposto no backend, sem confiar na tela:

| Regra 387 | Imposição backend | Migração? |
|---|---|---|
| PlayStation App só após login Sony validado | `app-link/start|identify|confirm` exigem conta `linked` (+ `sony_tested`) | não (linked); sim para "testado" (ver 1B) |
| Consultar PS5 só após PlayStation App vinculado | `ps5-options` / `ps5-cloud-options` exigem `psapp_links.state='active'` | não |
| Perfil do console só após Sony + PlayStation App | gravar o perfil exige os dois | não |
| Salvar e continuar só com tudo validado | `can_continue` no servidor; `submit` (`_setup_issues`) passa a exigir os 5 itens; o admin `approve` reaproveita o mesmo checklist | não |
| Rascunho nunca barrado | campos do console/tarifa/jogos/horários/proposta LAN seguem salvando; só o *avanço* e o *envio* checam | não |

## Item que EXIGE migração (Fase 1B — só com ok do owner)

"Aceitar vínculo Sony somente após teste bem-sucedido": hoje `finish_login` e `test_account_login` gravam o mesmo
`status='linked'` e `last_check_at` (`psn_accounts.py:430` e `:526`), então não dá para distinguir *logou* de *testou*.
Proposta: migração **aditiva e não destrutiva** `psn_accounts.sony_tested_at timestamptz null` (preenchida pelo teste
bem-sucedido, zerada em novo login/expiração), sem tocar gatilho/constraint. Sem ela, só dá para impor "login Sony concluído".
Esta parte NÃO está no PR; aguarda ok do owner.

## Como as Fases 2 e 3 absorvem o 387

- **Fase 2 (telas do proprietário)**: etapa 2 reordenada (Fazer login Sony antes de Vincular PlayStation App); botão
  **Testar dentro da tela de login Sony**; PlayStation App desabilitado até `step2.sony_*`; **Consultar PS5** habilitado só com
  `psapp_linked`; Perfil do console (tutorial ilustrado: Nome na barra do console e Nome na PSN) habilitado após Sony+App;
  **Salvar e continuar** abaixo do Perfil, habilitado só com `step2.can_continue`; sem agente: faixa "A equipe precisa liberar o
  agente" sem desabilitar campos independentes de agente; seletor de agente quando `agent_state=choice_required`.
- **Fase 3 (admin)**: /admin/consoles somente leitura para console de proprietário (exceto agente e manutenção) e alerta de
  "console sem agente liberado" em /admin/aprovacoes/consoles, consumindo a notificação criada na Fase 1; mesmo `step2` exibido ao
  admin para consistência.
