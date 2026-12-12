# MEL-0133 — rascunho de descrição para o coordenador

Modo Espectador com opt-out por reserva/sessão, autorização de fila no servidor,
vídeo exclusivo do receiver PS5, guard obrigatório e fallback público. R3 troca
o lease por duração relativa, negociação sem mídia com teto de 10 s e autorizações
de mídia de no máximo 2 s. Owner autorizou os gates ligados; não houve deploy nem
aplicação das migrations em produção pelo executor.

Validação e limitações: ver `output/mel0133_implementacao.md`. QA sintético não
substitui prova de OCR/PS5 real, medição de performance ou validação jurídica.

## Rollback (plano manual; NÃO executado)

Preferir rollback funcional: superadmin desliga `spectator_mode_enabled`, esvazia
allowlist e confirma corte/expiração dos peers, preservando jogador e schema aditivo.
Coordenador pode voltar os dois `REVIEW_APPROVED` para False na versão do código
preparada para publicação. Não reiniciar serviços durante sessões reais sem owner.

Rollback estrutural abaixo é destrutivo para preferências/metadados de espectadores:
somente com aprovação específica, backup e código antigo já restaurado, sem peers
e sem requisições usando os campos. Não é uma migration automática de down.

```sql
begin;
set local lock_timeout = '3s';
drop trigger if exists spectator_guard_disabled on public.global_settings;
drop trigger if exists spectator_user_changed on public.users;
drop trigger if exists spectator_reservation_changed on public.reservations;
drop trigger if exists spectator_session_changed on public.game_sessions;
drop trigger if exists spectator_settings_changed on public.global_settings;
drop trigger if exists spectator_preparation_changed on public.console_preparations;
drop trigger if exists spectator_console_changed on public.consoles;
drop table public.spectator_revocations;
drop table public.spectator_grants; -- includes its spectator_revoked trigger/indexes
drop table public.spectator_attempts;
drop function public.spectator_guard_disabled();
drop function public.spectator_authority_changed();
drop function public.spectator_revoked();
alter table public.game_sessions drop column spectator_broadcast_allowed;
alter table public.reservations drop column spectator_broadcast_allowed;
commit;
```

Após rollback estrutural, reconciliar o histórico 099–102 de `schema_migrations`
com plano explícito do coordenador, sem editar checksums silenciosamente. R3 alterou
099–102 conforme pedido (timeouts, grants e DELETE). Se algum ambiente já aplicou
as versões anteriores, o migrator recusará checksum divergente: parar e usar plano
de migração forward/reconciliação autorizado, nunca contornar a verificação.

Nenhum PR foi aberto pelo executor; este arquivo apenas prepara o conteúdo solicitado.
