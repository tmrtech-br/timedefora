# QA Card #255 — Investigação `ArgsKwargs` (Python) e Testes Pendentes `AUD-0017`

- **Data:** 2026-12-11
- **Card Trello:** `#255` (`https://trello.com/c/2we4yLI0`) — relacionado `AUD-0017` (`https://trello.com/c/v5es0bJC`)
- **Worktree / Branch:** `E:\LocadoraOnline\_worktrees\qa-255-argskwargs` (`orca/qa-255-argskwargs`)
- **Escopo:** Investigação somente leitura dos ambientes Python na máquina + execução dos 5 payloads inválidos pendentes do `AUD-0017` em ambiente QA isolado (sem alterar código de produto, sem alterar `E:\LocadoraOnline\locaplay`, sem reiniciar serviços).

---

## Parte 1 — Investigação do Ambiente Python e `ImportError: ArgsKwargs`

### 1.1 Causa raiz comprovada

O erro ocorrido em `E:\LocadoraOnline\locaplay\backend\.venv`:

```text
ImportError: cannot import name 'ArgsKwargs' from 'pydantic_core._pydantic_core' (unknown location)
```

**não** é incompatibilidade de versões entre `pydantic` (`2.14.4`) e `pydantic_core` (`2.50.5`) — ambos têm exatamente as mesmas versões em todos os venvs funcionais.

A causa exata é **corrupção por incompatibilidade de ABI Python (`cp314` vs `cp311`) dentro de `E:\LocadoraOnline\locaplay\backend\.venv`**:

1. O venv foi originalmente criado em **`2026-11-22 17:07:12`** com **Python 3.11**, instalando 47 extensões nativas `.pyd` com tag **`cp311-win_amd64`** — incluindo `pydantic_core/_pydantic_core.cp311-win_amd64.pyd` (`WHEEL` tag `cp311-cp311-win_amd64`), `_cffi_backend.cp311-win_amd64.pyd` e `psycopg_binary`.
2. Em **`2026-11-27 10:42:02`**, `E:\LocadoraOnline\locaplay\backend\.venv` foi sobrescrito **in-place** com Python **3.14.2** sem `--clear` e sem reinstalar `Lib\site-packages`:
   - `pyvenv.cfg`: `CreationTime = 22/11/2026 17:07:12`, `LastWriteTime = 27/11/2026 10:42:02`, `version = 3.14.2`, `command = C:\Users\macie\AppData\Local\Programs\Python\Python314\python.exe -m venv E:\LocadoraOnline\locaplay\backend\.venv`.
   - `Scripts/pip3.14.exe` criado em `27/11/2026 10:42:18`.
   - `.req_hash` permaneceu de `26/11/2026 09:50:13`, e toda a `Lib\site-packages` manteve os 47 binários `cp311` de `22–23/11/2026`.
3. Ao importar `pydantic_core/__init__.py` (linha 8: `from ._pydantic_core import (ArgsKwargs, ...)`), o Python 3.14 **ignora** `_pydantic_core.cp311-win_amd64.pyd` (ABI incompatível; espera `cp314-win_amd64.pyd`) e resolve o diretório `_pydantic_core/` (que contém apenas stubs `.pyi`: `__init__.pyi`, `_schema_gather.pyi`) como um **namespace package vazio** (`(unknown location)`), falhando no primeiro símbolo (`ArgsKwargs`).
4. Consequentemente, no mesmo venv quebrado também falham outras extensões `cp311`:
   - `argon2` → `ModuleNotFoundError: No module named '_cffi_backend'`
   - `psycopg` → `ImportError: no pq wrapper available` (`cannot import name 'pq' from 'psycopg_binary'`)

### 1.2 Inventário dos ambientes Python inspecionados (somente leitura)

| Ambiente | Python | `pydantic` / `pydantic_core` | Binários `.pyd` | `pytest` / `psycopg` | `ArgsKwargs` | Papel / Status |
|---|---|---|---|---|---|---|
| `E:\LocadoraOnline\locaplay\backend\.venv` | `3.14.2` | `2.14.4` / `2.50.5` | `144` (`cp311=47`, untagged=`97`) | `9.2.0` / `3.3.9` (quebrado) | **FALHA (`ImportError`)** | **QUEBRADO** (ABI `cp314` vs `cp311`, pasta de produção — não usar) |
| `C:\Users\macie\AppData\Local\Timedefora\api-venv` | `3.14.2` | `2.14.4` / `2.50.5` | `19` (`cp314=16`, untagged=`3`) | `None` / `3.3.9` | **OK** (`cp314`) | **API de produção** (`uvicorn`, porta 8000) — saudável, sem `pytest` |
| `C:\Users\macie\AppData\Local\Timedefora\agent-venv` | `3.11.9` | `2.14.4` / `2.50.5` | `137` (`cp311=42`, untagged=`95`) | `None` / `None` | **OK** (`cp311`) | **ConsoleAgent + Painel** — saudável |
| `E:\LocadoraOnline\_envs\agent-win313` | `3.13.5` | `2.14.4` / `2.50.5` | `146` (`cp313=48`, untagged=`98`) | `9.2.0` / `3.3.9` | **OK** (`cp313`) | **Ambiente correto para QA / Backend / ChatGPT** |
| `%LOCALAPPDATA%\LocadoraOnline-qa\venv313` | `3.13.5` | `2.14.4` / `2.50.5` | `cp313` | `9.2.0` / `3.3.10` | **OK** (`cp313`) | Alternativa QA isolada (Card #260) |
| Sistema global `Python314` | `3.14.2` | `2.13.4` / `2.46.4` | `cp314` | `9.0.3` / `None` | **OK** | Incompleto (falta `psycopg`, `argon2-cffi`) |
| Sistema global `Python313` | `3.13.5` | `2.10.4` / `2.27.2` | `cp313` | `None` / `None` | **OK** | Incompleto (falta `pytest`, `psycopg`) |
| Sistema global `Python311` | `3.11.9` | `None` / `None` | — | `None` / `None` | `ModuleNotFoundError` | Base limpa sem dependências |

### 1.3 Impacto em produção vs QA

- **Produção: ZERO impacto.**
  - Verificação somente leitura dos processos ativos (`Win32_Process`) e de `C:\Users\macie\AppData\Local\Timedefora\Iniciar-Api.ps1` (linha 6):
    - A API em execução (`uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`, PID `20904` / `18800`) usa **`C:\Users\macie\AppData\Local\Timedefora\api-venv\Scripts\python.exe`** (`Python 3.14.2`, `cp314`).
    - `GET http://127.0.0.1:8000/health` retornou `HTTP 200` (`{"status":"ok","database":true,...}`).
    - `consoleagent` (PID `17540`) e `painel` (PID `14408`) usam **`C:\Users\macie\AppData\Local\Timedefora\agent-venv\Scripts\python.exe`** (`Python 3.11.9`, `cp311`).
    - Observação técnica: `api-venv\pyvenv.cfg` registra `command = E:\LocadoraOnline\locaplay\backend\.venv\Scripts\python.exe -m venv ...` apenas como metadado histórico de criação; seu `home` aponta diretamente para `C:\Users\macie\AppData\Local\Programs\Python\Python314` com `include-system-site-packages = false`, logo não depende em runtime de `E:\LocadoraOnline\locaplay\backend\.venv`.
- **QA / Testes:** Apenas quem invoca manualmente `E:\LocadoraOnline\locaplay\backend\.venv` (o que já viola a regra de isolamento da pasta de produção) sofre o `ImportError`.

### 1.4 Ambiente recomendado e solução proposta (não aplicada)

- **Para QA, backend local em worktrees e ChatGPT:** usar **`E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe`** (com `PYTHONPATH=backend` para testes de backend). Em CI (`.github/workflows/ci.yml:17`), a versão oficial é Python `3.12`.
- **Solução proposta para o `.venv` quebrado (executar somente com autorização do owner, fora de sessões ativas, se desejar manter esse diretório):**
  - Opção A (recomendada): remover `E:\LocadoraOnline\locaplay\backend\.venv` (já que produção usa `Timedefora\api-venv` e QA usa `_envs\agent-win313`), eliminando o risco de confusão.
  - Opção B (se `dev.py` precisar de `.venv` local): recriar limpo com `py -3.13 -m venv --clear <worktree>\backend\.venv` e `pip install -r backend/requirements-dev.txt`.
  - Melhoria preventiva futura (fora do escopo deste card): incluir `sys.version_info[:2]` no `.req_hash` em `dev.py:ensure_venv` (`dev.py:278-288`) para detectar troca de versão do Python e recriar o venv com `--clear`.

---

## Parte 2 — Execução dos Testes Pendentes do `AUD-0017` em QA Isolado

- **Endpoint testado:** `PUT /owner/consoles/{console_id}/hours` (`backend/app/routers/owner.py:1055-1106`)
- **Python utilizado:** `E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe` (`Python 3.13.5`, `pytest 9.2.0`, `fastapi 0.165.0`, `pydantic 2.14.4`, `pydantic_core 2.50.5`, `psycopg 3.3.9`)
- **Ambientes de execução:**
  1. Unitário + HTTP `TestClient`: `backend/unit_tests/test_aud0017_hours.py` — **24 passed in 1.10s**
  2. Integração completa (`app.main.app`, autenticação real de proprietário habilitado, CSRF real, PostgreSQL 18.4 descartável em `127.0.0.1:5439`, banco `locaplay_qa255_test` sob guarda fail-closed `assert_safe_test_database`, encerrado e apagado ao final): `backend/tests/test_aud0017_hours.py` — **5 passed in 7.68s**

### Resultados individuais dos 5 payloads inválidos

Controle positivo prévio em cada caso (integração): `opens_at="09:00"`, `closes_at="18:00"` → **HTTP 200**, persistido em `console_operating_hours`.

| # | Payload inválido | `opens_at` (HTTP / body) | `closes_at` (HTTP / body) | Banco `console_operating_hours` após rejeição | Resultado |
|---|---|---|---|---|---|
| 1 | `10:00+03:00` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | Intacto (`09:00`–`18:00`) | **PASSOU** |
| 2 | `10:00:30` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | Intacto (`09:00`–`18:00`) | **PASSOU** |
| 3 | `25:00` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | Intacto (`09:00`–`18:00`) | **PASSOU** |
| 4 | `10:75` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | Intacto (`09:00`–`18:00`) | **PASSOU** |
| 5 | `abc` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | **422** `{"detail":"Horário inválido (use HH:MM).","code":"validation_error"}` | Intacto (`09:00`–`18:00`) | **PASSOU** |

Nenhum dos 5 payloads retornou HTTP `500`.

---

## Comentário pronto para o card #255 no Trello (não postado)

> **QA concluído — Card #255 (`ArgsKwargs` + testes pendentes `AUD-0017`)**
>
> **1. Causa raiz do `ImportError: ArgsKwargs` (inspeção somente leitura):**
> - O erro em `E:\LocadoraOnline\locaplay\backend\.venv` não é mismatch de versão (`pydantic 2.14.4` e `pydantic_core 2.50.5` são idênticos aos venvs saudáveis), mas **corrupção de ABI Python (`cp314` vs `cp311`)**: o venv criado em `22/11/2026` com Python 3.11 (47 `.pyd` `cp311`) foi sobrescrito in-place em `27/11/2026 10:42` com Python `3.14.2` sem `--clear`. O Python 3.14 ignora `_pydantic_core.cp311-win_amd64.pyd` e importa a pasta `_pydantic_core/` (só stubs `.pyi`) como namespace package vazio `(unknown location)`. O mesmo venv também quebra `argon2` (`_cffi_backend`) e `psycopg` (`psycopg_binary`).
> - **Produção sem impacto:** a API em produção (`127.0.0.1:8000`, `/health` 200) roda em `C:\Users\macie\AppData\Local\Timedefora\api-venv` (Python `3.14.2`, 16 `.pyd` `cp314` íntegros) e ConsoleAgent/Painel rodam em `Timedefora\agent-venv` (Python `3.11.9`, `cp311`).
> - **Ambiente correto para QA/backend/ChatGPT:** `E:\LocadoraOnline\_envs\agent-win313\Scripts\python.exe` (Python `3.13.5`, `cp313`, `pytest 9.2.0`, `psycopg 3.3.9`, `fastapi 0.165.0`, `pydantic 2.14.4`, `pydantic_core 2.50.5`).
> - **Solução proposta (não aplicada em produção):** remover `E:\LocadoraOnline\locaplay\backend\.venv` (legado não usado pela API) ou recriá-lo limpo com `--clear`, além de incluir `Python major.minor` no `.req_hash` de `dev.py:ensure_venv`.
>
> **2. Testes pendentes do `AUD-0017` (`PUT /owner/consoles/{console_id}/hours`) em QA isolado (`agent-win313` + PostgreSQL 18 descartável `127.0.0.1:5439`):**
> - Controle positivo (`09:00`–`18:00`): **HTTP 200** (persistido).
> - `10:00+03:00`: **HTTP 422** (`validation_error`, `opens_at` e `closes_at`) — **PASSOU**
> - `10:00:30`: **HTTP 422** (`validation_error`, `opens_at` e `closes_at`) — **PASSOU**
> - `25:00`: **HTTP 422** (`validation_error`, `opens_at` e `closes_at`) — **PASSOU**
> - `10:75`: **HTTP 422** (`validation_error`, `opens_at` e `closes_at`) — **PASSOU**
> - `abc`: **HTTP 422** (`validation_error`, `opens_at` e `closes_at`) — **PASSOU**
> - Evidências automatizadas registradas em `backend/unit_tests/test_aud0017_hours.py` (24/24), `backend/tests/test_aud0017_hours.py` (5/5) e `docs/qa/QA_255_ARGSKWARGS_AUD0017.md`.
