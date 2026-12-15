# PR #460 — ajuste dos contratos de teste após #354/#355

## Diagnóstico

CI original: https://github.com/tmrtech-br/timedefora/actions/runs/49600157260,
head `35647a5442030502a0dfcfb236ed9863eb2062c5`.

- A tabela temporária de `backend/unit_tests/test_card338_publication.py` não
  tinha `detected_at`, consultado pelo indicador corrigido. A coluna existe na
  migration `040_evidencia_jogo.sql` e foi confirmada no SELECT de produção do
  coordenador (`select_launch_scripts_355.json`). A fixture agora representa
  essa coluna; um teste PostgreSQL adicional confirma que remover a observação
  zera a contagem mesmo mantendo o código cadastrado.
- Os mocks de `test_card345_installed_games_unit.py`, `test_psapp_inventory.py`
  e `test_title_metadata.py` ainda esperavam `/99/PPSA...`; agora exigem o endereço
  completo `/container/BR/pt/999/PPSA..._00`, validado na Sony durante #354.
  Continuam verificando nome, capa, cache, tempo, regiões e resposta desconhecida.
- Nos testes incrementais, `url.rsplit('/', 1)[-1]` extraía o **identificador de
  container** e o tratava como código normalizado, incorporando `_00` ao nome
  simulado e à lista de chamadas. Os mocks agora exigem `_00` e o removem ao
  construir os dados sintéticos. Os asserts dos retornos continuam exigindo
  códigos sem sufixo; não se alterou a normalização da aplicação.

Não houve alteração de código de produção, migrations ou workflows nesta
devolução. Nenhum teste foi removido, desativado ou teve seus critérios relaxados.

## Reprodução e ambiente

Antes dos ajustes: **20 falhas e 9 aprovações** no arquivo #338; **3 falhas e 10
aprovações** no arquivo unitário #345; **4 falhas** de integração nos casos
indicados pelo coordenador. Depois dos ajustes: os dois arquivos unitários
passaram com **43 aprovações**, incluindo o teste novo de observação real.

PostgreSQL 16.16 portátil, binários oficiais EDB com SHA-256 conferido, em
`output/pg16` deste worktree, escutando somente `127.0.0.1:55460`. Bancos
descartáveis `bug261_test`, `cards460_unit_test`, `cards460_integration_test` e
`cards460_integration2_test` (os dois blocos usam bancos separados);
nenhum serviço de produção utilizado ou reiniciado. Python local 3.14/Windows;
o CI executa Python 3.12/Linux. Também foi preparado Python 3.12.16 local para
repetir a suíte unitária completa. A referência opcional libJerasure não está
instalada no Windows; o CI a exige com `REQUIRE_JERASURE=1`.

A primeira execução unitária completa em Python 3.14 terminou com **4.988
aprovações, 11 skips, uma falha e um erro**, além de 81 subtestes aprovados.
Falha: `test_peer_failure_after_disposal_is_terminal_without_retry[CancelledError]`
(`agent/tests/test_bug0291_peer_cleanup.py:144`); erro de teardown:
`test_unauthorized_wrapper_keeps_warning` (`agent/consoleagent/server.py:188`,
future de outro event loop). São módulos sem diferença contra `35647a54` e
esses erros não constavam do CI Linux original. Não foram alterados para passar.

Repetição completa em Python 3.12.16/Windows: **4.967 aprovações, 11 skips e 22
falhas**, além de 81 subtestes aprovados, em 270 segundos. Os contratos corrigidos
não falharam; os casos adicionais incluem fechamento de peers, frescor de
frames cloud e métricas de tempo. Evidência local de relógio:
`time.get_clock_info('monotonic')` retorna `GetTickCount64()`, resolução
**0,015625 segundo**, e `sleep(0.001)` mediu delta zero. No Python 3.14 local,
retorna `QueryPerformanceCounter()`, resolução **1e-7 segundo**. Não foi feito
shim de relógio, alteração de timeout nem afrouxamento de teste para obter verde;
os resultados completos constam dos JUnit e logs separados `ci460-unit-312.*`.

O cluster começou com `fsync=on`. A limpeza de tabelas de integração no Windows
ficou limitada por `DataFileImmediateSync`; após verificar `data_directory`
contra o caminho absoluto deste worktree, foi ajustado **somente esse cluster
descartável** para `fsync=off`. Isolamento, locks, COMMIT e todos os asserts
permanecem ativos; esta execução não demonstra durabilidade após queda do
servidor PostgreSQL. A validação definitiva com a configuração do CI fica no
novo run Linux, sem alteração de workflow.

Bloco **1/3 completo**, 41 arquivos: **391 aprovações e 1 skip**, zero falhas,
em 1.266 segundos no Windows. Inclui o caso
`test_card345_title_metadata_resolves_by_code_and_returns_not_found_when_unknown`,
que falhava no CI anterior.

Bloco **2/3 completo**, 41 arquivos: **537 aprovações**, zero falhas, em 1.367
segundos no Windows. Inclui os três casos de inventário que falhavam: resolução
de nome/capa e as duas variantes da listagem em segundo plano.

Conjuntos completos e seleção dos blocos: os mesmos de `.github/workflows/ci.yml`,
lista ordenada de `backend/tests/test_*.py`, índices começando em 1 e seleção
`índice % 3 == bloco % 3`. Executor local: `output/run_ci460.py`; evidências
JUnit e logs em `output/ci460-unit.*`, `output/ci460-1.*`, `output/ci460-2.*`.

Comandos no worktree:

```text
.venv/Scripts/python.exe output/run_ci460.py unit
output/venv312/Scripts/python.exe output/run_ci460.py unit
.venv/Scripts/python.exe output/run_ci460.py 1
.venv/Scripts/python.exe output/run_ci460.py 2
git diff --check
```

As falhas originais foram corrigidas e não reapareceram nos conjuntos completos.
O novo CI Linux ainda precisa confirmar o resultado no ambiente oficial;
a suíte unitária local não é declarada verde por causa das falhas adicionais
descritas acima. Não houve etiqueta, aprovação própria, merge ou publicação.
