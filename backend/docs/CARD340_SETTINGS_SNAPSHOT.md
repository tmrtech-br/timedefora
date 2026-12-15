# Card 340 — PR B: reaproveitamento de settings em leituras

Branch independente a partir de origin/main (`91100300728cd3acc5a690252fd5779954b26ed1`),
sem depender do PR A #454 e sem alterar db.py. Nenhum trabalho C/D/E/F.

## Escopo e comportamento

O snapshot existente já reduzia leituras em home/listagem do catálogo. Este PR:

- Reaproveita o snapshot externo em blocos de leitura aninhados.
- Vincula o conteúdo à identidade da conexão: outra conexão/visão transacional
  não recebe os dados da anterior. Mantém apenas uma conexão por snapshot, sem mapa
  global de resultados ou crescimento por usuário.
- Copia profundamente configurações e defaults, evitando que listas/JSON alterados
  pelo chamador contaminem leituras posteriores ou outros usuários.
- Estende o bloco explícito de leitura para o detalhe público do jogo
  (`routers/catalog.py`, `game_detail`). Dependências de autenticação executam antes
  do bloco. Cotação, checkout, filas, sessões e controles não recebem cache novo.
- Executa `PUT /admin/settings/{key}` sem snapshot, inclusive todas as validações
  anteriores/posteriores à escrita. Só após a saída bem-sucedida da transação
  invalida os snapshots locais ainda ativos por uma geração numérica. Rollback
  não invalida nem publica dados não confirmados.
- `settings_store.require_enabled` ignora snapshots existentes: feature gates
  continuam consultando o estado atual da própria transação. Não há cache novo
  de Principal, permissões, MFA, revogação, autenticação ou autorização.

Não há cache de valores global, TTL, polling, query extra, mudança de schema,
variável de ambiente, dependência, endpoint ou canal de invalidação remota.
RLock protege um snapshot compartilhado por um contexto propagado a threadpool.
A geração global é só um contador de invalidação, não guarda configurações.
Se o salvamento ocorrer durante o SELECT, o resultado antigo não ganha a geração
nova: a leitura seguinte recarrega. Operações usam a visibilidade transacional
existente, sem alterar isolamento do PostgreSQL.

## Limites de atualização e workers

Uma nova requisição/bloco sempre começa vazio. Após um PUT concluído, snapshots
ativos **no mesmo processo** recarregam na próxima leitura; outros processos
também leem de novo na próxima requisição/tick, pois não guardam cache entre
operações. Um bloco de leitura já em andamento em outro processo conserva a
visão do próprio bloco; não foi criada promessa de invalidação distribuída de
operações em andamento nem alterado o isolamento de transações.

Não se envolve o tick inteiro em snapshot: ele contém mutações, travas e decisões
de ações operacionais. Todos esses caminhos continuam sem cache novo. O teste
invoca `_session_warnings` em dois ciclos ociosos e verifica configuração nova
no segundo ciclo, com duas consultas totais. **Redução de consultas por tick de
worker: não obtida nem alegada neste PR.** A redução implementada é nas leituras
da requisição pública e na composição de blocos de leitura aninhados.

Caches existentes de card/disponibilidade possuem TTL de 5 s e não fazem parte
deste PR (catalog.py:card, scheduling.py:availability_summary). A invalidação aqui
se refere a settings_snapshot. Não alterar esses caches sem o escopo C; mudanças
de configurações que influenciem payloads desses caches seguem os contratos
preexistentes. Autorizações e escritas não passam por eles.

## Medição e testes

Reprodução antes da implementação: sete testes novos falharam, incluindo snapshot
de outra conexão, mutação de listas, leitura obsoleta em feature gate e salvamento
administrativo com snapshot ativo. Dois testes de isolamento/boundary já passavam.

Cenário sintético controlado de `game_detail`, com a mesma conexão, configurações,
retorno dos colaboradores e payload: **6 SELECTs de global_settings antes → 1 depois
(83,3% a menos)**. O controle desativa somente o bloco novo com nullcontext; os
colaboradores simulam leituras repetidas e não acessam banco/rede. Saídas idênticas
foram verificadas. Blocos aninhados: 2 → 1. Esses números não representam a economia
global nem a taxa real de produção, e não permitem projetar o ciclo abaixo de 5 GB.

Execução local: **53 testes afetados passaram, mais 4 subtests**, com Python 3.11,
PYTHONPATH=backend;agent, APP_ENV=test e DSN sentinela de loopback/porta 1:

```text
python -m pytest -q backend/unit_tests/test_card340_settings_snapshot.py backend/unit_tests/test_card330_spectator_settings.py backend/unit_tests/test_bug0069.py backend/unit_tests/test_owner_terms_rollout.py backend/unit_tests/test_profile_worker_c1.py backend/unit_tests/test_aud0030_worker.py backend/unit_tests/test_maintenance_probe.py
```

Há cobertura de concorrência entre contextos, múltiplas conexões, cópias de listas,
defaults, invalidação durante SELECT, invalidação com snapshot aninhado, validações
sem cache no PUT, rollback e atualização no próximo ciclo do worker.

Três testes adicionais em `backend/tests/test_card340_settings_driver.py` usam o
PostgreSQL descartável protegido pelo conftest no CI: PUT real com leitor ativo
em outra conexão, validação rejeitada sem invalidação e comparação do detalhe de
jogo real com/sem snapshot, payload idêntico e contagem antes/depois no JUnit.
Não foram executados localmente por ausência de PostgreSQL isolado disponível.

Não houve teste/coleta funcional de produção, escrita no Supabase ou rollout.
Após aprovação e publicação pelo coordenador, comparar no PR A calls por rota e
capturas manuais do Usage sob carga equivalente; não atribuir a este PR redução
dos 6,068 GB já consumidos. Revisão independente e do owner obrigatórias.

## Rollback

Reverter o commit do PR B. Não há dados/schema a restaurar; novos blocos voltam
às leituras anteriores. Não desativar testes nem alterar contratos de autorização.
Qualquer rollout/reinício permanece com o coordenador/owner.
