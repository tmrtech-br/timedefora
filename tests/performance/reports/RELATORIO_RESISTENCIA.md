# Relatório de Teste de Resistência Progressivo (`Soak Testing` — Card #265)

- **Card Trello:** `#265` — [https://trello.com/c/Z8GSu2Y2](https://trello.com/c/Z8GSu2Y2)
- **Referência `BUG-0093`:** [https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5) — **PERMANECE ABERTO** *(tanto a execução de `30m` quanto a de `2h` usaram `ramp_up_s=2` nas janelas sustentadas `W1–W12` — com exceção de `recovery_post_soak`, que roda com `ramp_up_s=0` e apenas `5 VUs`, abaixo do pool de `10` —, o que suaviza rajadas simultâneas de abertura de conexão; portanto, **não** servem como evidência de "sem problema" de contenção de pool — ver Seções 4 e 7)*
- **Autorização do owner para a janela de `2h`:** **O owner autorizou explicitamente a execução da janela de `2h` por mensagem em `11/12/2026`** (via Coordenador Claude, gate fail-closed `PERF_SOAK_LONG_AUTH=owner-20261211-2h`).
- **Data/Hora das execuções concluídas:**
  - **Janela `30m` (inicial):** `2026-12-11T20:24` – `2026-12-11T20:55:31-0300` (duração total `31m25s`, `exit_code=0`, `ESTAVEL` — workload predominantemente de leitura)
  - **Janela `2h` (intermediária — ativa nos artefatos):** `2026-12-11T22:56:55-0300` – `2026-12-12T00:59:30-0300` (duração total `2h02m35s`, `exit_code=0`, `ESTAVEL_COM_OBSERVACOES` — leitura + escrita autenticada `PUT /me/favorites/{id}` e `POST /agents/heartbeat`)
- **Ambiente QA isolado da janela `2h` (descartável, fail-closed):**
  - API: `http://127.0.0.1:8031` (Uvicorn 1 processo, `PID=<PID_API_QA>`, `APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=true`, `--no-access-log --log-level warning`)
  - Banco: PostgreSQL 18.4 local descartável `127.0.0.1:5451/locaplay_soak_2h_test` (`max_connections=150`, pool API `10+2=12`)
  - Host pré-soak / pós-soak: CPU `1–24%`, RAM `70,5% → 59,1%` (`4,8–6,6 GB` livres), GPU GTX 1650 `0%` / `0` sessões NVENC / `0` processos de streaming ativos
  - Worktree isolada: `E:\LocadoraOnline\_worktrees\qa-265-soak` (produção `E:\LocadoraOnline\locaplay` intocada; processos isolados encerrados e diretório temporário `<qa_dir>` removido após o teste)
- **Artefatos gerados (janela `2h`):**
  - Dados brutos: [`soak_report.json`](./soak_report.json)
  - Gráficos: [`soak_latency.svg`](./soak_latency.svg) | [`soak_throughput.svg`](./soak_throughput.svg) | [`soak_memory.svg`](./soak_memory.svg) | [`soak_resources.svg`](./soak_resources.svg)

---

## 1. Cronograma Progressivo de Janelas (`30m` / `2h` / `4h`)

> **Regra de governança:** Janelas não executadas **nunca** são marcadas como aprovadas. A janela de **`2h`** foi executada mediante autorização explícita do owner por mensagem em `11/12/2026` (`PERF_SOAK_LONG_AUTH=owner-20261211-2h`). A janela de **`4h`** permanece **não executada** (`approved=false`), aguardando disparo separado com nova autorização explícita do owner. *(Nota sobre `soak_report.json: progressive_schedule`: o artefato ativo reflete apenas a invocação única da janela de `2h`, por isso `30m` aparece no JSON com `evaluation_status: "not_executed"` / `PENDENTE` — embora a janela de `30m` tenha sido executada em rodada anterior — assim como `4h` segue pendente; o histórico consolidado de `30m` + `2h` está registrado na tabela abaixo.)*

| Janela Progressiva | Perfil CLI | Composição | Carga Alvo | Status | Classificação / Aprovação |
|---|---|---|---|---|---|
| **30 minutos** *(inicial)* | `--profile 30m` | `6 × 300s` + `10s` cooldown + `60s` recovery | `15 VUs` (< limite estável `25 VUs`), teto `35 RPS` | **EXECUTADO** (`11/12/2026 20:24–20:55`, `exit_code=0`) | **`ESTAVEL` (APROVADO — workload predominantemente de leitura)** |
| **2 horas** *(intermediária)* | `--profile 2h` | `12 × 600s` + `15s` cooldown + `120s` recovery | `15 VUs` (< limite estável `25 VUs`), teto `35 RPS` | **EXECUTADO** (`11/12/2026 22:56 – 12/12 00:59`, `exit_code=0`, `PERF_SOAK_LONG_AUTH=owner-20261211-2h`) | **`ESTAVEL_COM_OBSERVACOES` (APROVADO — `0` critérios de parada, `NO_LEAK` com poder estatístico adequado; `WATCH` apenas em outliers `max_ms` sem travamento)** |
| **4 horas** *(estendida)* | `--profile 4h` | `16 × 885s` + `20s` cooldown + `240s` recovery | `15 VUs`, teto `30 RPS` | **PENDENTE / AGUARDANDO JANELA AUTORIZADA** *(tecnicamente apta após `2h` sem disparo de critério de parada)* | Não executado (`approved=false`) |

---

## 2. Orçamento Pré-Execução, Parada de Emergência vs Classificador Fino Pós-Execução

Antes de iniciar qualquer tráfego, `run_soak.py` valida `PERF_QA_OPT_IN=1`, gate `PERF_SOAK_LONG_AUTH`, isolamento local loopback, processo alvo, `/health`, identidade do banco descartável e o orçamento explícito abaixo:

- **Orçamento (`2h`):** `profile = "2h"`, `long_soak_auth_id = "owner-20261211-2h"`, `peak_vus = 15 / 20`, `total_duration_s = 7.320s / 7.320s`, `VU*s = 108.600 / 120.000`, `req_estimadas = 256.200 / 300.000`, `custo_máx = R$ 0,00`, `carga < limite estável medido (25 VUs)` = **`true`**.
- **Orçamento (`30m`, histórico):** `peak_vus = 15 / 20`, `total_duration_s = 1.860s / 1.860s`, `VU*s = 27.300 / 30.000`, `req_estimadas = 65.100 / 80.000`, `custo_máx = R$ 0,00`.

> **Separação em duas camadas (Circuit Breaker vs Classificador Fino):**
> 1. **Parada de emergência (`early-stop` intra-janela / fim de janela → `exit_code = 2`):** usa limiares propositalmente amplos (como `P95 > 250 ms` **e** `>= 2,5× W1` e `RSS +50 MB/janela`) exclusivamente para **abortar falhas catastróficas** sem falso-aborto por oscilação transitória. Esses cortes **não** são critérios de aprovação.
> 2. **Classificador fino pós-execução (`analyze_soak_report` + `evaluate_suite_report` → `exit_code = 1`):** detecta degradação progressiva, vazamento suspeito/confirmado, falha de recuperação, integridade ou telemetria ausente (`INCONCLUSIVO` em perfis `--profile`), bloqueando aprovação com `exit_code != 0` mesmo quando nenhum circuit breaker de emergência disparou.

### 2.1 Camada 1 — Critérios de Parada de Emergência (`Circuit Breaker` → `exit_code = 2`)

**Resultado na janela `2h`:** **NENHUM critério de parada disparou** (`aborted = false`, `aborted_reasons = []`, `early_stop_reasons = []` em todos os 13 estágios).

| Dimensão | Critério de Parada de Emergência (`early-stop` / fim de janela) | Medido na Janela `2h` (`W1–W12` + `recovery`) | Status |
|---|---|---|---|
| **Taxa de erro inesperado** | `> 1,0%` ou `HTTP 5xx > 5` por janela | `0,0%` (`0` erros, `0` HTTP 5xx em `219.399` reqs) | OK |
| **Degradação P95 / P99** | `P95 > 5.000 ms` ou `>= 2,5× W1` (piso `250 ms`); `P99 > 5.000 ms` ou `>= 3,0× W1` (piso `600 ms`) | P95 máx `33,01 ms` em W6 (`W12/W1 = 1,003×`); P99 máx `62,68 ms` em W6 (`W12/W1 = 0,98×`) | OK |
| **RSS / Heap (Private)** | `> +50 MB/janela`, `> +250 MB` acumulado ou pico `> 1.024 MB` | RSS `82,77 → 84,77 MB` (`Δ = +2,00 MB`, pico `85,77 MB`); Private `67,92 → 70,30 MB` (`Δ = +2,38 MB`) | OK |
| **Pool / Conexões DB** | Utilização `>= 95%`, `stuck_idle_in_tx (>5s) > 3`, `waiting_lock > 5`, `deadlocks > 0`, `max_active_query > 10.000 ms` | DB pico `10/150` (`6,7%`), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0`, `max_active_query = 294,33 ms` | OK |
| **Fila / Event Loop Lag** | Runner `lag P95 > 250 ms` (`> 375 ms` live), `/net/ping P95 > 500 ms`, `CLOSE_WAIT > 50` | `lag P95` `13,02–13,46 ms`, `/net/ping P95` `5,80–9,33 ms`, `CLOSE_WAIT = 0` | OK |
| **Requisições Penduradas** | `max_ms > 10.000 ms`, `in_flight_max_age > 10.000 ms`, `timeouts >= 3` ou acúmulo crescente de `in_flight` (`WATCH` se `max_ms > 1.500 ms`) | `timeouts = 0`, `in_flight_avg = 0,65–0,71` (`slope = -0,0004`, pico `10–11`); outliers pontuais `max_ms` de `1,78–2,25 s` documentados na Seção 3.3 | WATCH *(sem travamento crítico)* |
| **Disco e Logs** | Disco `> 92%`, espaço livre `< 2,0 GB`, logs/pgdata `> 200 MB/janela` ou `> 500 MB` total | Disco `13,9%` (`714,63 GB` livres), `api.log = 0 B`, crescimento total `api.log + pgdata = +7,928 MB` (`+0,117 MB` na recovery) | OK |
| **Pressão Host CPU / RAM** | CPU média `> 88%`, CPU pico `> 95%` (3 amostras live), RAM pico `> 92%` (3 amostras live) | CPU média `12,25–24,99%` (pico pontual `91,0%` em W3 sem 3 amostras consecutivas acima de 95%), RAM host `62,4–77,4%` | OK |

### 2.2 Camada 2 — Critérios do Classificador Fino Pós-Execução (`exit_code = 1` em falha/inconclusivo)

| Dimensão | Observação (`WATCH` / `DRIFT_WATCH`, `exit_code = 0`) | Falha / Reprovação (`exit_code = 1`, fail-closed) |
|---|---|---|
| **Memória (RSS / Private)** | `Δ >= +5 MB` ou (`slope >= 0,5 MB/janela` e `Δ >= +3 MB`) | `SUSPECTED_LEAK` (`slope >= 2 MB/janela` e `Δ >= 15 MB`) → `DEGRADACAO_DETECTADA`; `CONFIRMED_LEAK` (`slope >= 5 MB/janela`, `Δ >= 30 MB` ou `+25%`, monotonicidade `>= 75%`) → `VAZAMENTO_CONFIRMADO` |
| **Latência e Vazão** | `P95 >= 1,25× W1` e `+30 ms`, ou `P99 >= 1,5× W1` e `+100 ms` | `DEGRADED`: `P95 > 500 ms`, `P99 > 1.000 ms`, `P95 >= 1,5× W1` com `P95 > 150 ms` e `slope > 0`, ou queda de `RPS <= -20%` |
| **Requisições Penduradas** | `max_ms > 1.500 ms` ou `timeouts > 0` | `DEGRADED`: `max_ms > 10.000 ms`, `in_flight_max_age > 10.000 ms`, `timeouts >= 3`, `in_flight_end > 0` ou `in_flight_avg` crescente (`>= 2×` e `+2` em `>= 75%` das transições) |
| **DB / Handles / Loop / Disco** | `CLOSE_WAIT > 0`, `handles Δ >= 50`, `lag P95 > 50 ms`, `logs > 50 MB` | `SUSPECTED_LEAK` / `CONFIRMED_LEAK` DB ou handles, `loop DEGRADED`, `disk EXCESSIVE_GROWTH` |
| **Recuperação e Integridade** | — | `recovery FAILED` (`P95 > 500 ms`, `P99 > 1.000 ms`, erro `> 0,1%`, `idle_in_tx > 0` ou `RSS Δ > +15 MB`) ou `integrity FAILED` → `DEGRADACAO_DETECTADA` |
| **Telemetria em `--profile`** | — | Qualquer `mem`/`db`/`res`/`recovery`/`integrity` como `NOT_MEASURED` ou `NOT_EXECUTED` → `INCONCLUSIVO` (`status = inconclusive`, `exit_code = 1`) |

---

## 3. Resultados por Janela Temporal — Execução `2h` (15 VUs Sustentados + Recuperação)

**Comando executado (janela autorizada pelo owner por mensagem em `11/12/2026`):**
```powershell
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8031"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3031"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5451/locaplay_soak_2h_test"
$env:PERF_SOAK_LONG_AUTH="owner-20261211-2h"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="7320"
$env:PERF_MAX_VU_SECONDS="120000"; $env:PERF_MAX_REQUESTS="300000"
python -u tests/performance/soak/run_soak.py --profile 2h --target-pid <PID_API_QA> --watch-path "<qa_dir>\api.log" --watch-path "<qa_dir>\pgdata"
```

### 3.1 Latência, Vazão, Erros, Fila / Event Loop e Escrita `PUT /me/favorites/{id}`

| Janela | Papel | VUs | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Máx (ms) | Erros / 5xx | Loop Lag P95 (ms) | In-Flight Pico | `/net/ping` P95 (ms) | `PUT /me/favorites` (2xx) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | nominal | 15 | 602,15s | 18.082 | 30,03 | 13,33 | 23,31 | 46,85 | 1.821,68 | 0,0% / 0 | 13,44 | 10 | 6,00 | 350 / 350 |
| `soak_window_2` | nominal | 15 | 601,89s | 18.138 | 30,13 | 13,23 | 22,92 | 43,98 | 2.209,95 | 0,0% / 0 | 13,27 | 11 | 5,93 | 346 / 346 |
| `soak_window_3` | nominal | 15 | 601,44s | 18.172 | 30,21 | 13,33 | 23,90 | 45,38 | 1.799,19 | 0,0% / 0 | 13,13 | 10 | 6,02 | 350 / 350 |
| `soak_window_4` | nominal | 15 | 601,40s | 18.182 | 30,23 | 13,85 | 26,70 | 46,28 | 1.893,91 | 0,0% / 0 | 13,10 | 10 | 7,14 | 343 / 343 |
| `soak_window_5` | nominal | 15 | 601,37s | 18.256 | 30,36 | 13,62 | 26,20 | 44,74 | 1.874,86 | 0,0% / 0 | 13,23 | 10 | 7,02 | 380 / 380 |
| `soak_window_6` | nominal | 15 | 600,60s | 18.088 | 30,12 | 14,61 | 33,01 | 62,68 | 2.001,08 | 0,0% / 0 | 13,46 | 10 | 9,33 | 362 / 362 |
| `soak_window_7` | nominal | 15 | 601,25s | 18.182 | 30,24 | 13,76 | 28,19 | 49,19 | 2.245,08 | 0,0% / 0 | 13,43 | 11 | 7,76 | 345 / 345 |
| `soak_window_8` | nominal | 15 | 601,22s | 18.124 | 30,15 | 13,62 | 26,14 | 47,65 | 2.120,44 | 0,0% / 0 | 13,30 | 11 | 6,60 | 372 / 372 |
| `soak_window_9` | nominal | 15 | 600,69s | 18.168 | 30,25 | 13,22 | 23,69 | 42,51 | 1.844,73 | 0,0% / 0 | 13,41 | 10 | 6,06 | 340 / 340 |
| `soak_window_10` | nominal | 15 | 601,49s | 18.142 | 30,16 | 13,19 | 23,36 | 42,60 | 1.850,94 | 0,0% / 0 | 13,32 | 10 | 5,86 | 360 / 360 |
| `soak_window_11` | nominal | 15 | 600,99s | 18.141 | 30,19 | 13,11 | 23,14 | 44,26 | 1.801,66 | 0,0% / 0 | 13,07 | 10 | 5,80 | 339 / 339 |
| `soak_window_12` | nominal | 15 | 600,99s | 18.264 | 30,39 | 13,18 | 23,38 | 45,92 | 1.784,42 | 0,0% / 0 | 13,02 | 10 | 5,88 | 376 / 376 |
| `recovery_post_soak` *(após 15s cooldown)* | recovery | 5 | 120,35s | 1.460 | 12,13 | 13,40 | 29,99 | 85,55 | 1.101,37 | 0,0% / 0 | 14,35 | 6 | 5,32 | 28 / 28 |
| **Total (`13` estágios)** | — | — | **7.335,83s** | **219.399** | **~30,2 nominal** | — | — | — | **2.245,08** | **0,0% / 0** | — | — | — | **4.291 / 4.291** |

### 3.2 Memória (RSS/Private), Threads/Handles, DB Pool, CPU e Disco/Logs

| Janela | CPU Host Méd / Pico | RAM Host Pico | RSS Alvo (MB) | Private/Heap (MB) | Threads Fim (Pico) | Handles Fim | `CLOSE_WAIT` | DB Conn Pico | DB Ativas Méd/Pico | `stuck_idle_tx` / Deadlocks | Commits (`Δ`) | DB Size (MB) | Log+PGData (`Δ MB`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | 12,72% / 52,5% | 70,0% | 82,77 → 83,54 *(pk 83,63)* | 67,92 → 68,75 | 16 (23) | 349 | 0 | 8 | 0,26 / 2 | 0 / 0 | 54.569 | 15,56 → 16,73 | +1,172 |
| `soak_window_2` | 12,47% / 50,1% | 67,4% | 84,82 → 83,99 *(pk 84,85)* | 70,01 → 69,53 | 14 (24) | 352 | 0 | 8 | 0,19 / 1 | 0 / 0 | 54.788 | 16,74 → 17,39 | +0,640 |
| `soak_window_3` | 13,64% / 91,0% | 64,7% | 84,68 → 83,41 *(pk 84,89)* | 69,96 → 68,77 | 15 (21) | 359 | 0 | 10 | 0,16 / 4 | 0 / 0 | 54.794 | 17,39 → 18,07 | +0,688 |
| `soak_window_4` | 18,26% / 60,5% | 67,2% | 84,57 → 83,73 *(pk 84,62)* | 70,18 → 69,86 | 14 (20) | 353 | 0 | 9 | 0,23 / 1 | 0 / 0 | 54.858 | 18,07 → 18,78 | +0,711 |
| `soak_window_5` | 18,03% / 69,5% | 77,4% | 84,75 → 84,22 *(pk 84,75)* | 70,90 → 69,99 | 14 (17) | 351 | 0 | 9 | 0,16 / 1 | 0 / 0 | 55.030 | 18,79 → 19,48 | +0,695 |
| `soak_window_6` | 24,99% / 74,4% | 73,8% | 84,73 → 83,90 *(pk 85,09)* | 70,45 → 68,89 | 15 (19) | 352 | 0 | 9 | 0,20 / 2 | 0 / 0 | 54.467 | 19,48 → 19,91 | +0,430 |
| `soak_window_7` | 18,85% / 71,6% | 73,0% | 85,17 → 84,65 *(pk 85,30)* | 70,33 → 69,70 | 15 (22) | 355 | 0 | 9 | 0,21 / 1 | 0 / 0 | 54.910 | 19,91 → 20,55 | +0,640 |
| `soak_window_8` | 16,67% / 69,3% | 73,6% | 85,29 → 84,32 *(pk 85,50)* | 70,16 → 69,32 | 15 (21) | 355 | 0 | 9 | 0,16 / 2 | 0 / 0 | 54.371 | 20,56 → 21,17 | +0,601 |
| `soak_window_9` | 12,67% / 52,5% | 71,0% | 85,14 → 84,55 *(pk 85,50)* | 70,04 → 69,43 | 14 (21) | 363 | 0 | 9 | 0,16 / 1 | 0 / 0 | 54.786 | 21,18 → 21,80 | +0,633 |
| `soak_window_10` | 12,49% / 54,3% | 67,4% | 85,22 → 84,66 *(pk 85,57)* | 70,46 → 70,31 | 14 (19) | 350 | 0 | 9 | 0,21 / 1 | 0 / 0 | 54.775 | 21,81 → 22,39 | +0,578 |
| `soak_window_11` | 12,30% / 42,6% | 64,6% | 84,53 → 84,96 *(pk 85,09)* | 69,51 → 70,74 | 14 (21) | 358 | 0 | 10 | 0,17 / 1 | 0 / 0 | 54.411 | 22,40 → 22,93 | +0,531 |
| `soak_window_12` | 12,25% / 44,1% | 62,4% | 85,50 → 84,77 *(pk 85,77)* | 71,16 → 70,30 | 15 (20) | 355 | 0 | 9 | 0,17 / 2 | 0 / 0 | 54.937 | 22,93 → 23,54 | +0,609 |
| `recovery_post_soak` | 6,77% / 10,6% | 59,3% | 84,88 → 85,18 *(pk 85,18)* | 70,52 → 70,86 | 15 (19) | 353 | 0 | 9 | 0,06 / 1 | 0 / 0 | 4.621 | 23,55 → 23,67 | +0,117 |

### 3.3 Análise dos Outliers Recorrentes de `max_ms` (`1,78–2,25 s`) e Oscilação Transitória em `W4–W8`

- **Outliers pontuais de `max_ms` (`hung_request_stability = WATCH`):** em todas as 12 janelas sustentadas (`W1–W12`), `overall.max_ms` ficou entre **`1.784,42 ms` e `2.245,08 ms`** (`1.101,37 ms` em `recovery_post_soak`), mesmo com `P99` estável em `42,51–62,68 ms`:
  - Os picos atingiram rotas leves sem SQL pesado, como `GET /ai/status` (`2.245,08 ms`), `GET /catalog/filters` (`2.209,95 ms`) e `GET /net/ping` (`1.305,47 ms` em W8, `1.441,34 ms` em W9).
  - Não houve travamento nem acúmulo de fila: `timeouts = 0`, `network_errors = {}`, `in_flight_peak = 10–11`, `in_flight_avg = 0,65–0,71` (`in_flight_avg_slope = -0,0004`), `in_flight_end = 0`.
  - No runner, `event_loop_lag_max_ms` variou entre **`687,27 ms` e `1.049,72 ms`** em `W1–W12` (vs `29,50 ms` em `recovery_post_soak` com 5 VUs). **Hipótese (não isolada por medição server-side):** esses picos podem estar associados à co-localização de runner + `SysMonitor` (`psutil.net_connections` + `os.walk` em `pgdata`) + Uvicorn 1 processo + PostgreSQL no mesmo host Windows, somada à reabertura de clientes HTTP a cada transição de janela; porém, sem medição de latência server-side na API que separe atraso do runner/host vs tempo efetivo de processamento no servidor, essa atribuição permanece como hipótese (não comprovada como fato).
- **Elevação transitória de latência em `W4–W8`:** entre `W4` e `W8`, a CPU média do host subiu de `~12,5%` para `18,0–24,99%` (pico `W6 = 24,99%`, `RAM pico 77,4%` em W5), acompanhada por elevação temporária de P95 (`23,31 → 33,01 ms` em W6) e `/net/ping P95` (`6,00 → 9,33 ms` em W6), além de duas consultas pontuais no PostgreSQL de `224,44 ms` (W6) e `294,33 ms` (W11). Em `W9–W12`, a CPU média do host voltou a `12,25–12,67%` e P95/P99 retornaram ao patamar inicial (`W12: P95 = 23,38 ms`, `P99 = 45,92 ms`), indicando ausência de degradação cumulativa persistente ao final das 2h. **Hipótese (não isolada por medição server-side nem por telemetria de processos externos):** a correlação temporal entre CPU do host e latência em `W4–W8` sugere possível contenção transitória no host, mas sem coleta de processos externos nem latência server-side separada não é possível afirmar origem externa ao stack do teste.

---

## 4. Estabilidade por Endpoint e Correlação com `BUG-0093` (Janela `2h`)

| Endpoint | Total Req. (`2h`) | `W1` P50 / P95 / P99 (ms) | `W12` P50 / P95 / P99 (ms) | `Recovery` P95 (ms) | Deriva (`W12 - W1` P95) | Máx (ms) |
|---|---:|---:|---:|---:|---:|---:|
| `GET /catalog/home` | 53.898 | 18,41 / 27,72 / 60,89 | 18,36 / 28,91 / 52,31 | 45,25 | +1,19 ms | 2.005,81 |
| `GET /catalog/games` | 43.623 | 13,18 / 23,42 / 63,88 | 13,03 / 23,09 / 45,71 | 37,86 | -0,33 ms | 1.850,94 |
| `GET /catalog/games/{slug}` | 32.278 | 15,29 / 41,58 / 48,62 | 15,16 / 40,60 / 47,84 | 41,39 | -0,98 ms | 2.120,44 |
| `GET /catalog/filters` | 17.229 | 9,08 / 11,54 / 15,25 | 9,02 / 11,18 / 14,64 | 11,53 | -0,36 ms | 2.209,95 |
| `GET /me/reservations` | 13.021 | 9,07 / 11,36 / 15,42 | 9,03 / 11,23 / 14,70 | 10,52 | -0,13 ms | 1.893,91 |
| `GET /me/queues` | 12.936 | 8,85 / 10,83 / 15,58 | 8,80 / 11,04 / 13,95 | 10,61 | +0,21 ms | 1.784,42 |
| `GET /net/ping` | 12.916 | 4,82 / 6,00 / 8,45 | 4,78 / 5,88 / 7,24 | 5,32 | -0,12 ms | 1.441,34 |
| `GET /me` | 10.811 | 10,11 / 12,50 / 16,46 | 10,06 / 12,45 / 16,20 | 11,68 | -0,05 ms | 1.792,26 |
| `GET /ai/status` | 8.456 | 8,92 / 11,15 / 13,94 | 8,89 / 11,46 / 15,24 | 10,11 | +0,31 ms | 2.245,08 |
| `GET /catalog/games/{slug}/quote` | 6.465 | 14,97 / 34,24 / 38,17 | 14,94 / 32,61 / 39,32 | 30,59 | -1,63 ms | 2.037,44 |
| `PUT /me/favorites/{id}` *(escrita CSRF)* | 4.291 | 9,30 / 11,31 / 13,75 | 8,76 / 10,50 / 12,61 | 11,29 | -0,81 ms | 888,84 |
| `POST /agents/heartbeat` *(escrita agente)* | 3.475 | 7,76 / 8,97 / 14,13 | 7,74 / 8,90 / 12,98 | 8,41 | -0,07 ms | 660,20 |

- **Sinal `BUG-0093` ([https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5)) — STATUS: PERMANECE ABERTO:** na janela de `2h` com `ramp_up_s=2` em `W1–W12` (exceção: `recovery_post_soak` roda com `ramp_up_s=0` e `5 VUs`, abaixo do pool de `10`), o indicador retornou `detected = false` (`web_catalog_p95_peak_ms = 44,47 ms`, `web_catalog_p99_peak_ms = 79,97 ms`, **zero** avisos `Espera no pool de conexões` em `api.log` durante `2h02m35s`).
- **Restrição explícita de interpretação (`BUG-0093`):** conforme estabelecido na rodada de 30m, a ausência de avisos sob `ramp_up_s=2` **não pode ser usada como evidência de "sem problema" de contenção de pool** sob rajadas simultâneas (`ramp_up_s=0`) — além disso, `api.log = 0 B` também decorre de a API ter rodado com `--log-level warning` (e `--no-access-log`), sendo evidência fraca isolada sob `ramp_up_s=2`. Como `DB_POOL_MAX_SIZE=10` + `_maintenance_status` por requisição continua sensível à chegada simultânea de >10 conexões no mesmo milissegundo (e `recovery_post_soak` com `ramp_up_s=0` usa apenas `5 VUs`, abaixo do pool de `10`), **`BUG-0093` permanece aberto** para correção de produto.

---

## 5. Tendências e Classificação Objetiva de Vazamentos e Estabilidade (`2h`)

**Classificação global da janela `2h`:** **`ESTAVEL_COM_OBSERVACOES`** (`exit_code = 0`, `status = passed`, `13/13` estágios aprovados, `0` critérios de parada disparados)
> **Escopo do workload na execução de `2h`:** Além das rotas públicas e autenticadas de leitura (`GET`) e `POST /agents/heartbeat` (`3.475` reqs `2xx`), a correção do cookie CSRF (`lp_csrf`) entrou em vigor nesta execução, exercendo **`4.291` escritas autenticadas `PUT /me/favorites/{id}` com `100%` de sucesso (`2xx`)** e `favorites_count: 0 → 180` no banco. Fluxos transacionais mais pesados (criação/cancelamento de reservas, pagamentos simulados e fila) continuam cobertos na suíte de concorrência (`CT-CONC-001..008`) e fora do loop sustentado do soak.

| Dimensão | Classificação | Tendência / Evidência Objetiva (`W1 → W12`, `2,0h`) |
|---|---|---|
| **Memória (RSS / Private Heap)** | **`NO_LEAK`** *(poder estatístico `adequate`)* | RSS `82,77 → 84,77 MB` (`Δ = +2,00 MB`, slope `+0,1264 MB/janela`, projeção **`+1,00 MB/h`**, pico `85,77 MB`); Private `67,92 → 70,30 MB` (`Δ = +2,38 MB`, slope `+0,1237 MB/janela`). Em `2,0h` (12 janelas de 600s), o classificador detecta `WATCH >= 2,5 MB/h`, `SUSPECTED_LEAK >= 7,5 MB/h` e `CONFIRMED_LEAK >= 15,0 MB/h`, oferecendo **poder estatístico adequado para descartar vazamentos lentos na faixa de `~10 MB/h`**. |
| **Pool / Conexões DB** | **`NO_LEAK`** | Conexões totais `7 → 9` (`Δ = +2`, pico `10/150`), ativas médias `0,26 → 0,17` (`slope = -0,0041`), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0`, `661.317` commits e `0` rollbacks. |
| **Threads / Handles / Sockets** | **`NO_LEAK`** | Threads `16 → 15` (`Δ = -1`, pico `24`), handles `349 → 355` (`Δ = +6`), `CLOSE_WAIT = 0` em todas as 13 etapas. |
| **Latência e Vazão** | **`STABLE`** | Comparação `W12 vs W1`: `P95 Δ = +0,07 ms` (`1,003×`, slope `-0,0737 ms/janela`, máx `33,01 ms`), `P99 Δ = -0,93 ms` (`0,98×`, slope `-0,1776 ms/janela`, máx `62,68 ms`), `RPS Δ = +1,2%` (`30,03 → 30,39 RPS`). *(Nota: `evaluation.drift` em `soak_report.json` reporta `p95_delta_ms = +6,68 ms` e `p99_delta_ms = +38,7 ms` porque compara `recovery_post_soak` vs `W1`, métrica distinta da deriva sustentada `W12 vs W1` acima.)* |
| **Event Loop e Filas** | **`STABLE`** | Runner `lag P95` plano (`13,02–13,46 ms`), `/net/ping P95` `5,80–9,33 ms` (máx em W6, retornando a `5,88 ms` em W12), `in_flight_peak = 10–11`. |
| **Requisições Penduradas** | **`WATCH`** *(única observação)* | Outliers pontuais `max_ms` de `1.784–2.245 ms > 1.500 ms` (`in_flight_max_age_ms_peak = 2.245,08 ms`), mas com `timeouts = 0`, `in_flight_end = 0` e `in_flight_avg_slope = -0,0004` (sem acúmulo ou travamento). |
| **Disco e Logs** | **`STABLE`** | `api.log` sem novos alertas (`0` linhas, `0 bytes` em 2h — também decorrente de `--log-level warning`/`--no-access-log`, sendo evidência fraca isolada sob `ramp_up_s=2`); crescimento total monitorado `api.log + pgdata = +7,928 MB` (`+0,117 MB` na recovery, compatível com `~661k` commits + 180 favoritos); disco `13,9%` usado (`714,63 GB` livres). |
| **Recuperação Pós-Carga** | **`PASSED`** | `recovery_post_soak` (5 VUs, `120s` após `15s` cooldown): `1.460` reqs, `12,13 RPS`, `P95 = 29,99 ms`, `P99 = 85,55 ms`, `0,0%` erros, CPU caiu para `6,77%`, DB ativas `0,06`, RSS estável (`84,88 → 85,18 MB`, `Δ = +0,30 MB`). |
| **Integridade de Dados** | **`PASSED`** | `10/10` verificações aprovadas pré vs pós-soak (incluindo escrita mutável `PUT /me/favorites/{id}` com `favorites_delta = +180` e heartbeat atualizado — ver Seção 6). |

---

## 6. Verificação de Integridade de Dados (Pré vs Pós-Soak — Janela `2h`)

| Verificação | Antes | Depois | Resultado |
|---|---:|---:|---|
| Entidades base preservadas (`users`, `games`, `consoles`, `console_agents`) | `51 / 12 / 6 / 2` | `51 / 12 / 6 / 2` | **PASSED** |
| Favoritos gravados via `PUT /me/favorites/{id}` (`favorites_count`) | `0` | `180` (`Δ = +180`) | **PASSED** *(escrita validada)* |
| Reservas ativas sobrepostas (`overlapping_active_reservations`) | `0` | `0` | **PASSED** |
| Pagamentos aprovados duplicados (`duplicate_approved_payments`) | `0` | `0` | **PASSED** |
| Delta de deadlocks PostgreSQL (`delta_deadlocks`) | `0` | `0` (`Δ = 0`) | **PASSED** |
| Transações presas pós-soak (`idle_in_tx`) | `0` | `0` | **PASSED** |
| Locks pendentes pós-soak (`waiting_lock`) | `0` | `0` | **PASSED** |
| `/health` pós-soak (`status="ok"`, `database=true`) | `ok / true` | `ok / true` | **PASSED** |
| Heartbeat do agente simulado atualizado | `2026-12-11 22:56:47-03` | `2026-12-12 00:59:27-03` | **PASSED** |
| Tamanho do banco `locaplay_soak_2h_test` | `15,23 MB` | `23,67 MB` (`+8,44 MB`) | Estável |

---

## 7. Histórico de Execuções, Riscos e Pendências

### 7.1 Histórico Consolidado (`30m` → `2h`)

1. **Tentativa 1 (`30m`, `15m12s`, `exit_code=2` — early-stop na transição `W3 → W4`):**
   - `W1–W3` passaram com `0%` erros e RSS estável (`84,72 → 85,01 MB`). Em `t=0` de `W4` (`ramp_up_s=0`), 15 conexões simultâneas geraram 6 alertas `Espera no pool de conexões: 125.0–156.0 ms (max_size=10)` em `api.log` e `7` transações instantâneas em `idle in transaction` (sub-ms), acionando o early-stop. Refinamento em `db_monitor.py` (`stuck_idle_in_tx > 5s`) e `soak_analysis.py` (`ramp_up_s=2`) eliminou o falso positivo mantendo a detecção de transações presas reais, porém com a ressalva explícita de que `BUG-0093` permanece aberto.
2. **Janela `30m` concluída (`2026-12-11T20:24–20:55-0300`, `exit_code=0`, `ESTAVEL`):**
   - `55.038` reqs (`~30,0 RPS`), `0,0%` erros, `P95` `21,82–23,05 ms`, `P99` `46,05–64,56 ms`, `RSS` `86,30 → 85,61 MB` (`Δ = -0,69 MB`), `DB pico 11/150`, `10/10` integridade. Escopo predominantemente de leitura porque `load_engine.py` lia `locaplay_csrf` em vez de `lp_csrf` (corrigido em seguida).
3. **Janela `2h` concluída (`2026-12-11T22:56–2026-12-12T00:59-0300`, `exit_code=0`, `ESTAVEL_COM_OBSERVACOES`, `PERF_SOAK_LONG_AUTH=owner-20261211-2h`):**
   - Autorizada pelo owner por mensagem em `11/12/2026`. `219.399` reqs (`~30,2 RPS`), `0,0%` erros/5xx/timeouts, `4.291` escritas `PUT /me/favorites/{id}` (`100%` `2xx`, `favorites_count: 0 → 180`), `RSS +2,00 MB` (`+1,00 MB/h`, `NO_LEAK` com poder estatístico `adequate`), `DB pico 10/150`, `661.317` commits (`0` rollbacks, `0` deadlocks), `api.log = 0 bytes`, `recovery PASSED`, `10/10` integridade e **nenhum critério de parada disparado**.

### 7.2 Riscos, Limitações e Decisão para a Janela de `4h`

- **Decisão técnica para `4h`:** como a janela de `2h` terminou com `exit_code=0`, `0` critérios de parada disparados, `NO_LEAK` em memória/DB/handles e recuperação + integridade aprovadas, o sistema está **tecnicamente apto** para avançar à janela de `4h` caso o owner autorize em janela separada (`PERF_SOAK_LONG_AUTH=<novo_id_4h>`). A janela de `4h` **não** foi disparada nesta execução.
- **`BUG-0093` continua aberto:** `W1–W12` usam `ramp_up_s=2` (suavizando rajadas simultâneas) e `recovery_post_soak`, embora rode com `ramp_up_s=0`, usa apenas `5 VUs` (abaixo do pool de `10`); além disso, `api.log = 0 B` também decorre de `--log-level warning`, sendo evidência fraca isolada sob `ramp_up_s=2`. A correção definitiva de contenção de pool sob chegada simultânea (`DB_POOL_MAX_SIZE=10` + `_maintenance_status`) segue pendente no produto.
- **Outliers `max_ms` (`1,78–2,25 s`, `hung_request_stability = WATCH`):** observados em `W1–W12` junto a `event_loop_lag_max_ms` até `1.049,72 ms`, `CPU pico 91,0%` em W3 e `max_active_query_ms` pontuais de `224,44 ms` (W6) e `294,33 ms` (W11). A relação com co-localização runner + API + PostgreSQL no mesmo host Windows e a correlação CPU/latência em `W4–W8` permanecem como **hipótese não isolada por medição server-side** nem por dados de processos externos; recomenda-se futuramente registrar latência server-side para separar jitter de host/runner vs latência efetiva da API.
- **Cobertura transacional pesada:** `PUT /me/favorites/{id}` e `POST /agents/heartbeat` foram validados em 2h contínuas; mutações pesadas (reservas, pagamentos simulados, filas) permanecem cobertas por `CT-CONC-001..008`, não no loop sustentado de soak.
- **Hardware real / produção:** execução 100% em QA local isolado e descartável; validação em produção ou console físico permanece fora de escopo sem autorização expressa do owner.

---

## 8. Como Executar a Janela Pendente (`4h`) Quando Autorizada

A janela de **`4h`** continua bloqueada por padrão pelos tetos baixos (`safety.py`) **e pelo gate explícito `PERF_SOAK_LONG_AUTH=<id_janela>`** (fail-closed: exportar apenas os tetos `PERF_MAX_*` não basta para liberar perfis `>= 2h`). Quando houver nova janela autorizada em ambiente QA isolado (nunca produção):

```powershell
# Perfil 4h (16 x 885s + 240s recovery = 14.400s) — PENDENTE / AGUARDANDO JANELA AUTORIZADA
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8031"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3031"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5451/locaplay_soak_4h_test"
$env:PERF_SOAK_LONG_AUTH="janela-265-4h-autorizada"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="14400"
$env:PERF_MAX_VU_SECONDS="230000"; $env:PERF_MAX_REQUESTS="450000"
python -u tests/performance/soak/run_soak.py --profile 4h --target-pid <PID_API_QA> --watch-path "<log_api>" --watch-path "<pgdata_qa>"
```

---

## 9. Testes Automatizados Validados

```powershell
python -I -B -m pytest -p no:cacheprovider -q tests/performance/test_soak_analysis.py tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py
```
- **Resultado:** `185 passed` (guardas fail-closed, gate `PERF_SOAK_LONG_AUTH` para perfis `>=2h`, limites não ampliáveis por CLI, critérios de parada de emergência por janela e early-stop intra-janela, detecção de requisição pendurada/in-flight crescente, anti-flapping, cookie CSRF `lp_csrf` + escrita `PUT /me/favorites/{id}`, classificação fail-closed de `INCONCLUSIVO`/`SUSPECTED_LEAK`/`DEGRADACAO_DETECTADA`/`recovery FAILED`, sensibilidade estatística em 30m vs 2h/4h, integridade de dados e monitoramento de logs/disco).
