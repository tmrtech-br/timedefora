# Card 340 fase E: limites e decisões dos workers ociosos

## Latências e escopo dos wakes
- Os wakes (`wake_status_worker`, `wake_diagnostics`, `wake_revocations`) são `threading.Event` do **processo**. Hoje API e worker são o mesmo processo (`RUN_WORKER=true`). Se o worker rodar em processo separado (`python -m app.worker`), nenhum wake chega a ele e valem as latências máximas ociosas: acompanhamento de consoles 6 s, diagnósticos 8 s, revogações 3 s.
- A invalidação do cache de parâmetros dos workers (`invalidate_settings_snapshots`) também é local ao processo; em outro processo o atraso máximo é `WORKER_SETTINGS_CACHE_SECONDS` (10 s). Chaves internas `_...` nunca entram nesse cache (`get_internal_setting`).
- Revogações de espectador criadas pelo **trigger** `spectator_revoked` (`migrations/100_spectator_grants.sql:40`) não chamam `wake_revocations()`: com o worker ocioso a entrega espera até 3 s (antes 0,5 s). Revogações iniciadas pelo join/fim de sessão continuam acordando na hora.
- Acompanhamento de consoles: o intervalo ocioso (6 s) só vale sem nenhuma sessão ativa com mídia conectada e sem sondas pendentes (`has_active_session`); com sessão ativa o intervalo permanece 2 s, mesmo entre duas consultas vencidas.

## Rollback (exige reinício da API)
`WORKER_IDLE_BACKOFF=false` (todos os workers voltam ao intervalo base), `WORKER_IDLE_MAX_SECONDS=<n>` (reduz o teto), `WORKER_SETTINGS_CACHE_SECONDS=0`.

## Scheduler (`worker.tick`, 15 s fixo): não implementado
Responde por ~16,8% do egress estimado, mas o ciclo é a única fonte de prazos por horário: expiração de holds, `_start_due_sessions`, `_end_expired_sessions`, `_prepare_upcoming`, lembretes por minuto (`_remind_before_start`, limiares de 15/10/5/1 min), avisos de sessão, repasses, e-mails (`process_deliveries`), reembolsos e conciliação de pagamentos. Um intervalo maior mesmo "sem reservas próximas" atrasaria início/fim de sessão e lembretes, e exigiria wake em todo caminho que cria ou muda reserva, pagamento, notificação ou repasse (inclusive escritas por outros processos/SQL direto), sem garantia de cobertura. Decisão: manter 15 s. Redução segura para o scheduler é por consulta (projeção estreita de `select *` em `_remind_before_start`, `_console_health`, `_end_expired_sessions`, `_session_warnings`) e por cache de parâmetros (já feito), a tratar em PR próprio com medição.
