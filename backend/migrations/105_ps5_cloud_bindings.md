# Card #337 — Vínculo Cloud do PS5 (`105_ps5_cloud_bindings.sql`)

A migração SQL `105_ps5_cloud_bindings.sql` é **estritamente aditiva e idempotente**:
cria a tabela privada `public.ps5_cloud_bindings`, adiciona duas colunas anuláveis
(`console_connection_configs.ps5_cloud_binding_id` e `consoles.owner_ps5_cloud_binding_id`)
com `ON DELETE SET NULL`, ativa RLS com `REVOKE ALL` de `PUBLIC`/`anon`/`authenticated`
(sem policy pública e sem `audit_row_change`), e cria as funções/triggers de guarda e
invalidação contextual.

Não altera, migra nem apaga dados existentes e não faz backfill automático. O DUID Cloud
é cifrado na aplicação com `security.encrypt` (`cloud_duid_enc`) e autenticado com HMAC
dedicado (`ps5-cloud-device-v1` em `cloud_duid_hmac`), seguindo o padrão da `075_ps5_private_selection.sql`
e mantendo separação estrita em relação ao DUID Remote Play (`ps5_console_selections`).

> **Estado de produção:** esta migração **NÃO** foi aplicada em produção neste PR.
> Foi validada exclusivamente em PostgreSQL descartável no CI (`backend/tests/test_ps5_cloud_bindings.py`
> e `backend/tests/test_physical_console.py`) e nos testes unitários.

## Plano de aplicação em produção

Somente executar **após o merge do PR #444** e com **autorização expressa do owner**:

1. **Conferência prévia somente leitura em `schema_migrations`** (confirmar que a 105 ainda não foi aplicada e que as pré-condições `062`, `075` e `084` existem):

```sql
SELECT version, applied_at
FROM public.schema_migrations
WHERE version LIKE '062%' OR version LIKE '075%' OR version LIKE '084%' OR version LIKE '105%'
ORDER BY version;
```

2. **Confirmar janela operacional segura** (sem sessões críticas em mudança de esquema; apesar de aditiva, aplicar em janela aprovada pelo owner).
3. **Aplicar a migração** pelo fluxo padrão (`backend/app/migrate.py` ou aplicação controlada do arquivo `backend/migrations/105_ps5_cloud_bindings.sql` com registro em `schema_migrations`).
4. **Verificação pós-aplicação (somente leitura):**

```sql
SELECT relname, relrowsecurity
FROM pg_class
WHERE relnamespace = 'public'::regnamespace
  AND relname = 'ps5_cloud_bindings';

SELECT tgname, tgrelid::regclass AS tabela
FROM pg_trigger
WHERE NOT tgisinternal
  AND tgname LIKE 'ps5_cloud_%'
ORDER BY tgname;

SELECT count(*) AS total_vinculos FROM public.ps5_cloud_bindings;
```

Resultado esperado imediatamente após a aplicação: `relrowsecurity = true`, 8 triggers `ps5_cloud_*`
(nas tabelas `ps5_cloud_bindings`, `console_connection_configs`, `consoles`, `psn_accounts` e `psapp_links`)
e `total_vinculos = 0`.

## Rollback normal (recomendado — sem perda de diagnóstico)

Retornar o código da aplicação (backend, agente e frontend) para o commit anterior ao merge.

- As colunas `console_connection_configs.ps5_cloud_binding_id` e `consoles.owner_ps5_cloud_binding_id` são anuláveis com `ON DELETE SET NULL`; o código anterior ignora a tabela e as colunas sem erro.
- O ConsoleAgent volta a operar normalmente usando o fallback de `config.json` para `ps5_cloud_duid`.
- A tabela `public.ps5_cloud_bindings` permanece preservada para diagnóstico e reativação posterior.

## Rollback estrutural completo (manual — somente em janela aprovada)

Executar **somente** depois que nenhum backend ou agente estiver consumindo `ps5_cloud_bindings`,
com autorização expressa do owner. **Nunca** remove nem altera `consoles`, `psn_accounts`,
`psapp_links`, `ps5_console_selections` ou `physical_console_devices`:

```sql
BEGIN;

DROP TRIGGER IF EXISTS ps5_cloud_psapp_context ON public.psapp_links;
DROP TRIGGER IF EXISTS ps5_cloud_account_context ON public.psn_accounts;
DROP TRIGGER IF EXISTS ps5_cloud_config_context ON public.console_connection_configs;
DROP TRIGGER IF EXISTS ps5_cloud_console_context ON public.consoles;
DROP TRIGGER IF EXISTS ps5_cloud_proposal_reference ON public.consoles;
DROP TRIGGER IF EXISTS ps5_cloud_config_reference ON public.console_connection_configs;
DROP TRIGGER IF EXISTS ps5_cloud_binding_clear ON public.ps5_cloud_bindings;
DROP TRIGGER IF EXISTS ps5_cloud_binding_guard ON public.ps5_cloud_bindings;

DROP FUNCTION IF EXISTS public.ps5_cloud_invalidate_context();
DROP FUNCTION IF EXISTS public.ps5_cloud_validate_reference();
DROP FUNCTION IF EXISTS public.ps5_cloud_clear_references();
DROP FUNCTION IF EXISTS public.ps5_cloud_guard_binding();

ALTER TABLE public.consoles DROP COLUMN IF EXISTS owner_ps5_cloud_binding_id;
ALTER TABLE public.console_connection_configs DROP COLUMN IF EXISTS ps5_cloud_binding_id;

DROP TABLE IF EXISTS public.ps5_cloud_bindings;

-- Opcional: remover o registro apenas se for necessário permitir reaplicação futura pelo migrator.
-- DELETE FROM public.schema_migrations WHERE version = '105_ps5_cloud_bindings.sql';

COMMIT;
```
