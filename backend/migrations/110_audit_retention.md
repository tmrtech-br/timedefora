# Card 421 — auditoria e retenção

A migration 110 substitui a função de auditoria pela versão da 093 com duas
exceções: somente `console_observed_at` e `agent_video_observed_at` em
`game_sessions`, e `last_heartbeat_at` em `console_agents`. Qualquer alteração
conjunta de status ou de outro campo continua auditada. Não ignora as demais
tabelas nem timestamps usados para mudanças de estado.

A retenção classifica os eventos financeiros em 90 dias, os indicados de gestão
em 7, os demais em 3, com prioridade financeira. As ações administrativas
legadas não têm uma marca única: a lista de ações em `audit_retention_days`
reflete o inventário conhecido do código. Antes da ativação, o coordenador deve
revisá-la contra ações e tabelas existentes no banco e completar a classificação
em nova migration caso necessário; novas ações administrativas também devem ser
adicionadas. Eventos antigos impossíveis de identificar como administrativos
não podem ser distinguidos por essa lista. A alteração de status da sessão é
identificada por `changed_fields` ou pela ação explícita `session.*`.

Cada ciclo executa no máximo um lote de 500 linhas, em transação própria, com
`SKIP LOCKED`, timeout de comando de 3 segundos e de trava de 500 ms. A rotina exige o índice por classe e data descrito abaixo e busca cada classe
separadamente, sem percorrer as linhas ainda retidas das outras classes. Erros
são registrados pelo worker, sem impedir as outras etapas. O timeout limita o
comando, inclusive quando há grande número de linhas bloqueadas. Exclusões não são
possíveis por um simples ajuste de variável de sessão: o trigger exige uma
permissão privada por linha, transação e processo, criada e removida pela
rotina. A rotina só pode executar a política fixa; não recebe IDs, datas nem
limites do cliente.

## Pré-requisitos de segurança e ativação pelo coordenador

A migration nasce com `audit_retention_config.enabled=false`; o worker também
nasce com `AUDIT_RETENTION_ENABLED=false`. Ambas as chaves precisam ser ligadas.
As duas tabelas de controle têm RLS habilitado sem políticas públicas. A função
de limpeza e as tabelas não concedem privilégios públicos; a migration remove
também grants explícitos derivados dos privilégios padrão. A função executa com
`row_security=off`: seu owner precisa contornar a RLS de `audit_logs` e ser
proprietário das tabelas privadas; se não puder, o comando falha em vez de
parecer ter limpado zero linhas. A conta do worker não precisa contornar RLS.
Antes da implantação, verifique os privilégios efetivos e suas heranças: o role
da aplicação não pode possuir `audit_logs`, as tabelas privadas ou as funções,
ser superusuário, herdar o owner, nem poder criar/substituir objetos nessas
áreas. Como em qualquer mecanismo PostgreSQL, um superusuário ou proprietário
pode alterar/desativar triggers e não está contido por esta proteção. Se esses
requisitos não forem verdadeiros, **não ative**: providencie separação de roles e
revise os grants primeiro. A execução da função deve ser concedida somente ao
role do worker, após a revisão (`GRANT EXECUTE ON FUNCTION
public.audit_retention_batch() TO <role_do_worker>`). Não conceda acesso às
tabelas privadas. Nunca use uma conta com privilégios de administrador para o
worker como solução alternativa.

Após o backup e antes de ativar, o coordenador deve criar o índice abaixo em
uma conexão administrativa autorizada, **fora de transação**, durante janela
planejada e após verificar espaço e carga. `CONCURRENTLY` evita bloquear escritas
durante a maior parte da construção, mas exige varreduras da tabela e pode
consumir recursos; uma falha pode deixar índice inválido. Consulte o estado em
`pg_index` e remova ou recrie o índice inválido de forma concorrente conforme o
procedimento do provedor. A função recusa execução sem o índice válido e com os
três campos esperados; a migration não o cria automaticamente:

```sql
CREATE INDEX CONCURRENTLY audit_logs_retention_idx ON public.audit_logs
  (public.audit_retention_days(table_name, action, changed_fields), occurred_at, id);
```

Se o corpo de `audit_retention_days` for modificado, planeje e faça `REINDEX
INDEX CONCURRENTLY public.audit_logs_retention_idx` antes de reativar a rotina,
pois um índice de expressão não é recalculado automaticamente nessa alteração.

Após revisão da classificação, revisão independente e aprovação humana, o
coordenador poderá conceder EXECUTE ao worker, definir
`enabled=true` em `public.audit_retention_config` e definir
`AUDIT_RETENTION_ENABLED=true` no ambiente do worker. A alteração da variável só
produz efeito quando a configuração do processo é recarregada; qualquer reinício
é decisão exclusiva do coordenador, observando sessões ativas. Desligue com
`enabled=false` para interromper novos lotes sem reinício; um lote já iniciado
pode concluir antes do commit dessa alteração. A migration não agenda tarefas nem
apaga linhas durante sua aplicação.

## Backup e recuperação de espaço

Antes de ativar, em ambiente autorizado e com uma credencial apropriada, exporte
um backup consistente da tabela com `pg_dump --format=custom --table=public.audit_logs
--file=<destino-seguro>/audit_logs.dump <dsn>`; passe a conexão por mecanismo
seguro do provedor, sem colocá-la no histórico do shell ou em logs. Proteja o
arquivo por conter dados pessoais. Confira o arquivo com `pg_restore --list` e
restaure em um banco descartável isolado com `pg_restore --dbname=<banco-isolado>
<destino-seguro>/audit_logs.dump`, verificando quantidade e conteúdo de amostras.
Um backup de uma tabela não substitui o backup completo do banco. Confirme o
procedimento de restauração junto ao provedor antes de apagar dados.

`DELETE` não devolve necessariamente espaço ao sistema operacional: `VACUUM`
normal permite reutilização interna. Para reduzir o arquivo pode ser necessário
`VACUUM FULL public.audit_logs` ou recurso equivalente do provedor; `VACUUM FULL`
requer trava exclusiva e espaço temporário, portanto planeje janela, capacidade
e impacto, com aprovação do owner e orientação do provedor. Não foi executado
backup, DELETE, VACUUM, migração ou reinício neste trabalho.
