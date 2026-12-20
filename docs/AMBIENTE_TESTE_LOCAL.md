# Ambiente de Teste Local — Time de Fora

Guia do ambiente de teste local equivalente ao `.github/workflows/ci.yml`, projetado para rodar no mesmo PC de produção (Windows 11, i5-10300H, 16 GB RAM) **sem interferir na produção** e com suporte a recriação em PC novo via aplicativo **Time de Fora — Backup e Restauração** (`installer/`).

## Como executar

Sempre dentro de um **git worktree isolado** sob `E:\LocadoraOnline\_worktrees` (o script recusa rodar dentro de `E:\LocadoraOnline\locaplay`):

```powershell
# Rodar toda a suíte equivalente ao CI (prepara o que faltar automaticamente)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1

# Apenas preparar venv Python 3.12, PostgreSQL 16 portátil e manifestos (ideal em PC novo)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -SetupOnly

# Rodar apenas grupos específicos (ex.: testes afetados em card URGENTE)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -Only unit,frontend
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -Only unit,integration,spectator

# Gerar relatório JSON da execução
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -JsonReport output/ci-local-report.json
```

Também pode ser chamado diretamente via Python:

```powershell
py -3.12 scripts/ci_local.py
```

## Garantias de isolamento e proteção da produção

1. **Nunca toca a produção:** recusa rodar se a raiz do repositório for `E:\LocadoraOnline\locaplay` ou se `TDF_TEST_HOME` apontar para `%LOCALAPPDATA%\Timedefora`.
2. **Portas próprias:** sobe um cluster PostgreSQL 16 descartável em `127.0.0.1` em porta livre a partir de `55495` (recusa terminantemente `8000`, `8765`, `8770`, `5432` e `5433`).
3. **Sem segredos de produção:** nunca lê `backend/.env`, `agent/config.json`, `agent/data/*.dpapi` nem `%LOCALAPPDATA%\Timedefora\*.dpapi`; remove variáveis sensíveis herdadas do ambiente antes de iniciar qualquer subprocesso.
4. **Encerramento cirúrgico:** rastreia apenas os processos iniciados por ele mesmo (cluster temporário em `%LOCALAPPDATA%\TimedeforaTest\runs\...` e filhos de teste) e encerra somente esses PIDs/cluster ao finalizar ou em `Ctrl+C`. Nunca usa `taskkill` ou `Stop-Process` por nome de processo.
5. **Proteção de sessão de jogo ativa (somente leitura):**
   - Antes de iniciar e entre cada etapa, consulta somente por leitura: `nvidia-smi` (sessões NVENC), processos de streaming (`chiaki`, `remoteplay`, `psremote`, `ffmpeg`), sockets UDP de mídia do `consoleagent` e cauda do log mais recente em `%LOCALAPPDATA%\Timedefora\logs\agent-*.log`.
   - **Com sessão ativa:** recusa iniciar antes da primeira etapa (código de saída `20`); entre etapas, **pausa** automaticamente aguardando encerrar (ou cancela se passado `-NoPause`).
   - **Se não conseguir verificar:** avisa explicitamente e recusa prosseguir (código de saída `21`) até confirmação explícita (digitar `CONFIRMAR` em terminal interativo ou passar `-ConfirmUnverifiedSession`).

## Dependências e diretórios (`%LOCALAPPDATA%\TimedeforaTest`)

O ambiente de teste mantém sua própria árvore fora da produção (`TDF_TEST_HOME`, padrão `%LOCALAPPDATA%\TimedeforaTest`):

| Caminho | Conteúdo | Entra no backup? |
|---|---|---|
| `config.json` | Portas próprias, caminhos de Python 3.12 e PostgreSQL 16, metadados | **Sim** |
| `deps-manifest.json` | Versões de Python/Node/PostgreSQL, hashes de requirements e passos de recriação | **Sim** |
| `freeze-test.txt` | `pip freeze` sanitizado (`pacote==versão`) do venv de teste | **Sim** |
| `scripts/Rodar-CI-Local.ps1` | Atalho local remapeado automaticamente na restauração | **Sim** |
| `venv/` | Venv Python 3.12 próprio (`backend/requirements-dev.txt` + `agent/requirements.txt` sem `vgamepad`/`pycaw`, incluindo `pycryptodomex`/`Cryptodome`) | **Não** |
| `pgsql/` | Binários portáteis oficiais do PostgreSQL 16 (sem serviço Windows e sem admin) | **Não** |
| `runs/` | Clusters PostgreSQL descartáveis temporários (removidos no fim da execução) | **Não** |
| `logs/` | Logs locais de execução | **Não** |

## Equivalência com `.github/workflows/ci.yml` e o que NÃO é coberto localmente

| Etapa do CI (`ci.yml`) | No ambiente local (Windows 11) | Observação |
|---|---|---|
| `unit` (`backend/unit_tests`, `agent/tests`, `installer/tests/test_media_requirements.py`) | **Coberta** (inclui `bug261_test` e `SEC-297` com `PG_BIN`) | Roda em Python 3.12 com `Cryptodome` (`pycryptodomex`) |
| `unit` → referência independente FEC (`libjerasure-dev`, `REQUIRE_JERASURE=1`) | **NAO COBERTA** (nunca aparece como `PASSOU`) | `libjerasure-dev` é biblioteca nativa Linux (`apt-get`); `test_ctypes_jerasure` e `test_ctypes_jerasure_stream` são validados pelo CI Linux no GitHub Actions |
| `integration` (blocos 1/3, 2/3, 3/3 de `backend/tests/test_*.py`) | **Coberta** (sequencial em 3 bancos descartáveis `locaplay_test_s1..3`, `PGTZ=America/Fortaleza`) | Mesma divisão por módulo 3 do `ci.yml` |
| `spectator-database` (`tests/test_mel0133_database.py`) | **Coberta** (banco descartável `mel0133_local_test` em porta != 5432) | Valida autoridade distribuída de espectadores |
| `frontend` (`npm ci`, `npm run lint`, `npm run test:features`, `node --test tests/spectator-session.test.cjs`, `npm run build`) | **Coberta** (instala `node_modules` apenas no worktree atual) | Não toca `E:\LocadoraOnline\locaplay\frontend` |

### Diferenças Windows × Linux observadas na prova real (i5-10300H, 16 GB, Windows 11)

- **Não coberto localmente (`NAO COBERTA`):** `libjerasure-dev` (`agent/tests/test_fec.py`: `test_ctypes_jerasure` e `test_ctypes_jerasure_stream`) — biblioteca nativa Linux, validada pelo CI Linux no GitHub Actions.
- **Sensibilidade à granularidade do relógio do Windows (`15,625 ms`):** na execução completa local, `time.monotonic()` no Windows (`GetTickCount64`) tem passo de `15,625 ms` (contra nanossegundos no Linux). Em 6.312 testes unitários executados em 20/12/2026, 24 testes em `agent/tests/` (`test_cloud_launch.py` ×11, `test_ps5_prepare_f2e8.py` ×2, `test_bug0291_peer_cleanup.py` ×4, `test_perf_diagnostics.py` ×4, `test_painel.py` ×1, `test_bug003_controls.py` ×1, `test_f11_controls.py` ×1) falharam exclusivamente por esse passo de relógio/temporizador do Windows; todos os 1.578 testes de integração (blocos 1/3, 2/3 e 3/3), `spectator-database` e toda a etapa `frontend` (`lint`, `test:features`, `spectator-session.test.cjs`, `build`) passaram 100%.
- **Tempos medidos (execução completa, ~50 min):**
  - Preparo inicial (`-SetupOnly`, uma única vez): ~2m46s (venv Python 3.12 + 74 pacotes + download/extração PostgreSQL 16.11 portátil)
  - `unit`: ~7m49s | `integration 1/3`: ~11m26s | `integration 2/3`: ~13m07s | `integration 3/3`: ~15m10s | `spectator-database`: ~23s | `frontend` (`lint` + `test` + `build`): ~44s | **Total:** ~50m10s.

## Backup e recriação em um PC novo

O aplicativo **Time de Fora — Backup e Restauração** (`installer/`) inclui automaticamente `%LOCALAPPDATA%\TimedeforaTest` (`config.json`, `deps-manifest.json`, `freeze-test.txt` e `scripts/`) nos backups **Sistema** e **Full**, excluindo bancos descartáveis (`runs/`, `pgdata*`), `venv/`, `pgsql/`, `node_modules/` e logs.

Para recriar o ambiente de teste em um PC novo após restaurar o backup:

1. Instalar Python 3.12 sem alterar o `PATH` de produção (o instalador também oferece via `winget`):
   ```powershell
   winget install --id Python.Python.3.12 -e --silent --override "/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 Include_test=0"
   ```
2. Garantir Node.js 20+ (LTS) instalado.
3. Dentro de um worktree isolado, preparar venv e PostgreSQL 16 portátil:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -SetupOnly
   ```
4. Conferir executando a suíte completa (sem sessão de jogo ativa):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1
   ```
