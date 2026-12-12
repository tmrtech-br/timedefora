# SEC-297 — EXECUTE da auditoria

A migration SQL 103 revoga EXECUTE de PUBLIC e, quando presentes, anon e
authenticated. Preserva owner, corpo da funcao, triggers e grants privados.
Os triggers existentes continuam disparando a funcao SECURITY DEFINER; a
aplicacao nao precisa de EXECUTE direto para realizar DML nessas tabelas.
Roles com outros caminhos de heranca ou superusuario precisam de avaliacao
separada: REVOKE nao e uma negacao de privilegios herdados.

## Rollback manual

```sql
GRANT EXECUTE ON FUNCTION public.audit_row_change() TO PUBLIC;
```

Restaura o acesso efetivo anterior via PUBLIC, inclusive para anon/authenticated.
Nao reconstrui a forma exata de eventuais ACLs explicitas anteriores.
Rollback e reaplicacao foram validados em cluster temporario local; nenhuma
operacao foi realizada em producao.

## Inventario SECURITY DEFINER

Busca estatica em todos os arquivos SQL versionados: somente
`public.audit_row_change()`, definida inicialmente em 001_base_auditoria.sql,
substituida em 036_psn_login_pelo_proprietario.sql, 080_ai_provider_config.sql e
093_account_deletion.sql (definicao mais recente). Nenhuma outra funcao
SECURITY DEFINER foi encontrada no repositorio. Isso nao comprova ausencia de
objetos criados fora das migrations no banco implantado.

Consulta somente leitura para o coordenador validar o inventario implantado:

```sql
SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) AS args,
       pg_get_userbyid(p.proowner) AS owner, p.proacl
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.prosecdef
ORDER BY p.proname, args;
```

## Evidencia local

```powershell
$env:PG_BIN = 'C:/Program Files/PostgreSQL/18/bin'
python -m unittest discover -s backend/unit_tests -p test_sec297_audit_privileges.py -v
```

PostgreSQL 18.4: teste de banco e teste de descoberta aprovados, sem PG_BIN.
PostgreSQL e descoberto por PG_BIN opcional, PATH ou diretorios usuais de
instalacao (incluindo /usr/lib/postgresql/*/bin no Ubuntu do CI).
Sem instalacao local, ha skip explicito apenas fora do CI; no CI a ausencia
dos binarios falha, garantindo que a validacao nao seja silenciosamente ignorada.
O teste de descoberta cobre ausencia de binarios, CI e PG_BIN invalido.
O teste de banco inicia um cluster exclusivo em
diretorio temporario e porta livre de loopback, sem aceitar DSN externo.
Verifica roles ausentes/presentes, grants diretos, heranca de PUBLIC,
idempotencia, chamadas negadas com permission denied, auditoria INSERT/UPDATE/DELETE
sem acesso direto a audit_logs, rollback e reaplicacao. O mesmo teste com SQL
de revogacao vazio falhou em has_function_privilege (t em vez de f), comprovando
a deteccao da exposicao anterior. Usa o corpo real da funcao da migration 093.
