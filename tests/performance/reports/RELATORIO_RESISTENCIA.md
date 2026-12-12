# Relatório de Teste de Resistência Progressivo (`Soak Testing` — Card #265)

- **Card Trello:** `#265` — [https://trello.com/c/Z8GSu2Y2](https://trello.com/c/Z8GSu2Y2)
- **Referência `BUG-0093`:** [https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5) — **PERMANECE ABERTO (REFORÇADO POR EVIDÊNCIA SERVER-SIDE NA JANELA `4h`)** *(além de `W1–W11` rodarem com `ramp_up_s=2` — que suaviza rajadas simultâneas —, a execução de `4h` registrou **4 alertas server-side** `Espera no pool de conexões: 102.2–303.0 ms (max_size=10)` em `api.log` e atingiu `12/12` (`100%`) do pool nominal `10+2` em `W5` e `W8`, confirmando que a contenção de pool persiste — ver Seções 3.3, 4 e 7)*
- **Autorizações do owner para janelas longas (`>= 2h`):**
  - **Janela de `2h`:** **O owner autorizou explicitamente a execução da janela de `2h` por mensagem em `11/12/2026`** (via Coordenador Claude, gate fail-closed `PERF_SOAK_LONG_AUTH=owner-20261211-2h`).
  - **Janela de `4h`:** **O owner autorizou explicitamente a execução da janela de `4h` por mensagem em `11/12/2026`** (via Coordenador Claude, gate fail-closed `PERF_SOAK_LONG_AUTH=owner-20261211-4h`).
- **Data/Hora das execuções realizadas:**
  - **Janela `30m` (inicial):** `2026-12-11T20:24` – `2026-12-11T20:55:31-0300` (duração total `31m25s`, `exit_code=0`, `ESTAVEL` — workload predominantemente de leitura)
  - **Janela `2h` (intermediária):** `2026-12-11T22:56:55-0300` – `2026-12-12T00:59:30-0300` (duração total `2h02m35s`, `exit_code=0`, `ESTAVEL_COM_OBSERVACOES` — leitura + escrita autenticada `PUT /me/favorites/{id}` e `POST /agents/heartbeat`)
  - **Janela `4h` (estendida — ativa nos artefatos):** `2026-12-12T02:50:30-0300` – `2026-12-12T05:33:06-0300` (duração efetiva **`2h42m38s`**, `W1–W11` de `16` concluídas, **`exit_code=2`**, **`INTERROMPIDO_POR_CRITERIO_DE_PARADA`** — abortada automaticamente pelo critério de parada de emergência `CPU pico do host (96.4%) > limite (95.0%)` no fechamento de `soak_window_11`; `W12–W16` e `recovery_post_soak` **não executados**, `approved=false`)
- **Ambiente QA isolado da janela `4h` (descartável, portas exclusivas, fail-closed):**
  - API: `http://127.0.0.1:8033` (Uvicorn 1 processo, `PID=<PID_API_QA>`, `APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=true`, `--no-access-log --log-level warning`)
  - Banco: PostgreSQL 18.4 local descartável `127.0.0.1:5453/locaplay_soak_4h_test` (`max_connections=150`, pool API `10+2=12`; portas `5449` e `8029` reservadas ao `#262` não utilizadas)
  - Host pré-soak / pós-soak: CPU `6,6% → 24,6%` (caindo a `13,0%` após término), RAM `65,9% → 66,1%` (`5,37–5,40 GB` livres; `63,9%` / `5,72 GB` livres pós-encerramento), GPU GTX 1650 `0%` / `0` sessões NVENC / `0` processos de streaming ativos
  - Worktree isolada: `E:\LocadoraOnline\_worktrees\qa-265-soak` (produção `E:\LocadoraOnline\locaplay` intocada; processos isolados de API e PostgreSQL encerrados e diretório temporário `<qa_dir>` removido após o teste)
- **Artefatos gerados (janela `4h` — interrompida após `W11`):**
  - Dados brutos: [`soak_report.json`](./soak_report.json)
  - Gráficos: [`soak_latency.svg`](./soak_latency.svg) | [`soak_throughput.svg`](./soak_throughput.svg) | [`soak_memory.svg`](./soak_memory.svg) | [`soak_resources.svg`](./soak_resources.svg)

---

## 1. Cronograma Progressivo de Janelas (`30m` / `2h` / `4h`)

> **Regra de governança:** Janelas não executadas ou interrompidas por critério de parada **nunca** são marcadas como aprovadas. A janela de **`4h`** foi executada mediante autorização explícita do owner por mensagem em `11/12/2026` (`PERF_SOAK_LONG_AUTH=owner-20261211-4h`), porém foi **interrompida de forma fail-closed** ao final de `soak_window_11` (`2h42m38s`) por `CPU pico do host (96.4%) > limite (95.0%)` (`exit_code=2`, `approved=false`, `recovery_post_soak` não executado). *(Nota sobre `soak_report.json: progressive_schedule`: o artefato ativo reflete apenas a invocação única da janela de `4h`, por isso `30m` e `2h` aparecem no JSON com `evaluation_status: "not_executed"` / `PENDENTE`, embora ambas tenham sido executadas e aprovadas em rodadas anteriores; o histórico consolidado de `30m` + `2h` + `4h` está registrado na tabela abaixo.)*

| Janela Progressiva | Perfil CLI | Composição | Carga Alvo | Status | Classificação / Aprovação |
|---|---|---|---|---|---|
| **30 minutos** *(inicial)* | `--profile 30m` | `6 × 300s` + `10s` cooldown + `60s` recovery | `15 VUs` (< limite estável `25 VUs`), teto `35 RPS` | **EXECUTADO** (`11/12/2026 20:24–20:55`, `exit_code=0`) | **`ESTAVEL` (APROVADO — workload predominantemente de leitura)** |
| **2 horas** *(intermediária)* | `--profile 2h` | `12 × 600s` + `15s` cooldown + `120s` recovery | `15 VUs` (< limite estável `25 VUs`), teto `35 RPS` | **EXECUTADO** (`11/12/2026 22:56 – 12/12 00:59`, `exit_code=0`, `PERF_SOAK_LONG_AUTH=owner-20261211-2h`) | **`ESTAVEL_COM_OBSERVACOES` (APROVADO — `0` critérios de parada, `NO_LEAK` com poder estatístico adequado; `WATCH` em outliers `max_ms`)** |
| **4 horas** *(estendida)* | `--profile 4h` | `16 × 885s` + `20s` cooldown + `240s` recovery *(executadas `11/16` janelas)* | `15 VUs` (< limite estável `25 VUs`), teto `30 RPS` | **EXECUTADO — INTERROMPIDO EM `W11`** (`12/12/2026 02:50–05:33`, `2h42m38s`, `exit_code=2`, `PERF_SOAK_LONG_AUTH=owner-20261211-4h`) | **`INTERROMPIDO_POR_CRITERIO_DE_PARADA` (`approved=false` — `CPU pico do host 96,4% > 95,0%` em `W11`; `W12–W16` e `recovery` não executados; `0,0%` erros de API e `NO_LEAK` até `W11`)** |

---

## 2. Orçamento Pré-Execução, Parada de Emergência vs Classificador Fino Pós-Execução

Antes de iniciar qualquer tráfego, `run_soak.py` valida `PERF_QA_OPT_IN=1`, gate `PERF_SOAK_LONG_AUTH`, isolamento local loopback, processo alvo, `/health`, identidade do banco descartável e o orçamento explícito abaixo:

- **Orçamento (`4h`, ativo):** `profile = "4h"`, `long_soak_auth_id = "owner-20261211-4h"`, `peak_vus = 15 / 20`, `total_duration_s = 14.400s / 14.400s`, `VU*s = 213.600 / 230.000`, `req_estimadas = 432.000 / 450.000`, `custo_máx = R$ 0,00`, `carga < limite estável medido (25 VUs)` = **`true`**.
- **Orçamento (`2h`, histórico):** `profile = "2h"`, `long_soak_auth_id = "owner-20261211-2h"`, `peak_vus = 15 / 20`, `total_duration_s = 7.320s / 7.320s`, `VU*s = 108.600 / 120.000`, `req_estimadas = 256.200 / 300.000`, `custo_máx = R$ 0,00`.
- **Orçamento (`30m`, histórico):** `peak_vus = 15 / 20`, `total_duration_s = 1.860s / 1.860s`, `VU*s = 27.300 / 30.000`, `req_estimadas = 65.100 / 80.000`, `custo_máx = R$ 0,00`.

> **Separação em duas camadas (Circuit Breaker vs Classificador Fino):**
> 1. **Parada de emergência (`early-stop` intra-janela / fim de janela → `exit_code = 2`):** usa limiares propositalmente amplos (como `P95 > 250 ms` **e** `>= 2,5× W1`, `RSS +50 MB/janela` e `CPU pico do host > 95%`) exclusivamente para **abortar falhas catastróficas ou proteção de host** sem falso-aborto por oscilação leve. Esses cortes **não** são critérios de aprovação.
> 2. **Classificador fino pós-execução (`analyze_soak_report` + `evaluate_suite_report` → `exit_code = 1`):** detecta degradação progressiva, vazamento suspeito/confirmado, falha de recuperação, integridade ou telemetria ausente (`INCONCLUSIVO` em perfis `--profile`), bloqueando aprovação com `exit_code != 0` mesmo quando nenhum circuit breaker de emergência disparou.

### 2.1 Camada 1 — Critérios de Parada de Emergência (`Circuit Breaker` → `exit_code = 2`)

**Resultado na janela `4h`:** **1 critério de parada disparou ao final de `soak_window_11` (`aborted = true`, `exit_code = 2`):**
- `aborted_reasons = ["CPU pico do host (96.4%) > limite (95.0%)"]`
- Nenhum critério intra-janela (`early_stop_reasons = []` em `W1–W11`) disparou; o corte ocorreu na avaliação fail-closed de fechamento da janela `W11`, impedindo o início de `W12–W16` e `recovery_post_soak`.

| Dimensão | Critério de Parada de Emergência (`early-stop` / fim de janela) | Medido na Janela `4h` (`W1–W11`, `2h42m38s`) | Status |
|---|---|---|---|
| **Taxa de erro inesperado** | `> 1,0%` ou `HTTP 5xx > 5` por janela | `0,0%` (`0` erros, `0` HTTP 5xx em `206.529` reqs) | OK |
| **Degradação P95 / P99** | `P95 > 5.000 ms` ou `>= 2,5× W1` (piso `250 ms`); `P99 > 5.000 ms` ou `>= 3,0× W1` (piso `600 ms`) | P95 máx `32,73 ms` em W11 (`W11/W1 = 1,339×`); P99 máx `68,66 ms` em W8 (`W11/W1 = 1,055×`) | OK |
| **RSS / Heap (Private)** | `> +50 MB/janela`, `> +250 MB` acumulado ou pico `> 1.024 MB` | RSS `87,64 → 86,48 MB` (`Δ = -1,16 MB`, pico `88,23 MB` em W1); Private `69,58 → 75,55 MB` (`Δ = +5,97 MB`, pico `81,07 MB` em W9) | OK |
| **Pool / Conexões DB** | Utilização `>= 95%` servidor, `stuck_idle_in_tx (>5s) > 3`, `waiting_lock > 5`, `deadlocks > 0`, `max_active_query > 10.000 ms` | DB pico `12/150` (`8,0%` servidor; `100%` do pool nominal `10+2` em W5/W8), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0`, `max_active_query = 387,82 ms` (W5) | OK *(4 alertas pool wait em `api.log` — ver Seção 4)* |
| **Fila / Event Loop Lag** | Runner `lag P95 > 250 ms` (`> 375 ms` live), `/net/ping P95 > 500 ms`, `CLOSE_WAIT > 50` | `lag P95` `13,61–15,59 ms`, `/net/ping P95` `4,55–6,08 ms`, `CLOSE_WAIT = 0` | OK |
| **Requisições Penduradas** | `max_ms > 10.000 ms`, `in_flight_max_age > 10.000 ms`, `timeouts >= 3` ou acúmulo crescente de `in_flight` (`WATCH` se `max_ms > 1.500 ms`) | `timeouts = 0`, `in_flight_avg = 0,58–0,66` (`slope = +0,0053`, pico `13–16`, `in_flight_end = 0`); outliers `max_ms` de `2,31–4,31 s` documentados na Seção 3.3 | WATCH *(sem travamento crítico)* |
| **Disco e Logs** | Disco `> 92%`, espaço livre `< 2,0 GB`, logs/pgdata `> 200 MB/janela` ou `> 500 MB` total | Disco `13,9–14,1%` (`713,34 GB` livres), `api.log = 552 B` (`8` linhas), crescimento total `api.log + pgdata = +10,232 MB` | OK |
| **Pressão Host CPU / RAM** | CPU média `> 88%`, **CPU pico `> 95%`** (fim de janela ou 3 amostras live), RAM pico `> 92%` | CPU média `11,23–31,86%`; **CPU pico atingiu `96,4%` em `W11` (`> 95,0%`, após `93,6%` em `W9`)**; RAM host pico `54,1–78,5%` | **DISPAROU PARADA (`W11`)** |

### 2.2 Camada 2 — Critérios do Classificador Fino Pós-Execução (`exit_code = 1` em falha/inconclusivo)

| Dimensão | Observação (`WATCH` / `DRIFT_WATCH`, `exit_code = 0`) | Falha / Reprovação (`exit_code = 1`, fail-closed) |
|---|---|---|
| **Memória (RSS / Private)** | `Δ >= +5 MB` ou (`slope >= 0,5 MB/janela` e `Δ >= +3 MB`) | `SUSPECTED_LEAK` (`slope >= 2 MB/janela` e `Δ >= 15 MB`) → `DEGRADACAO_DETECTADA`; `CONFIRMED_LEAK` (`slope >= 5 MB/janela`, `Δ >= 30 MB` ou `+25%`, monotonicidade `>= 75%`) → `VAZAMENTO_CONFIRMADO` |
| **Latência e Vazão** | `P95 >= 1,25× W1` e `+30 ms`, ou `P99 >= 1,5× W1` e `+100 ms` | `DEGRADED`: `P95 > 500 ms`, `P99 > 1.000 ms`, `P95 >= 1,5× W1` com `P95 > 150 ms` e `slope > 0`, ou queda de `RPS <= -20%` |
| **Requisições Penduradas** | `max_ms > 1.500 ms` ou `timeouts > 0` | `DEGRADED`: `max_ms > 10.000 ms`, `in_flight_max_age > 10.000 ms`, `timeouts >= 3`, `in_flight_end > 0` ou `in_flight_avg` crescente (`>= 2×` e `+2` em `>= 75%` das transições) |
| **DB / Handles / Loop / Disco** | `CLOSE_WAIT > 0`, `handles Δ >= 50`, `lag P95 > 50 ms`, `logs > 50 MB` | `SUSPECTED_LEAK` / `CONFIRMED_LEAK` DB ou handles, `loop DEGRADED`, `disk EXCESSIVE_GROWTH` |
| **Recuperação e Integridade** | — | `recovery FAILED` (`P95 > 500 ms`, `P99 > 1.000 ms`, erro `> 0,1%`, `idle_in_tx > 0` ou `RSS Δ > +15 MB`) ou `integrity FAILED` → `DEGRADACAO_DETECTADA` |
| **Telemetria em `--profile`** | — | Qualquer `mem`/`db`/`res`/`recovery`/`integrity` como `NOT_MEASURED` ou `NOT_EXECUTED` → `INCONCLUSIVO` (`status = inconclusive`, `exit_code = 1`) — nesta rodada precedido pelo aborto `exit_code = 2` |

---

## 3. Resultados por Janela Temporal — Execução `4h` (`W1–W11` de `16` antes da Parada)

**Comando executado (janela autorizada pelo owner por mensagem em `11/12/2026`):**
```powershell
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8033"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3033"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5453/locaplay_soak_4h_test"
$env:PERF_SOAK_LONG_AUTH="owner-20261211-4h"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="14400"
$env:PERF_MAX_VU_SECONDS="230000"; $env:PERF_MAX_REQUESTS="450000"
python -u tests/performance/soak/run_soak.py --profile 4h --target-pid <PID_API_QA> --watch-path "<qa_dir>\api.log" --watch-path "<qa_dir>\pgdata"
```

### 3.1 Latência, Vazão, Erros, Fila / Event Loop e Escrita `PUT /me/favorites/{id}`

| Janela | Papel | VUs | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Máx (ms) | Erros / 5xx | Loop Lag P95 (ms) | In-Flight Pico | `/net/ping` P95 (ms) | `PUT /me/favorites` (2xx) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | nominal | 15 | 887,11s | 19.855 | 22,38 | 11,88 | 24,44 | 59,50 | 3.412,36 | 0,0% / 0 | 15,59 | 16 | 5,43 | 404 / 404 |
| `soak_window_2` | nominal | 15 | 887,04s | 18.571 | 20,94 | 11,12 | 22,09 | 52,26 | 2.307,68 | 0,0% / 0 | 14,89 | 13 | 4,55 | 355 / 355 |
| `soak_window_3` | nominal | 15 | 885,48s | 18.603 | 21,01 | 11,64 | 26,53 | 58,22 | 2.880,33 | 0,0% / 0 | 14,72 | 15 | 5,00 | 346 / 346 |
| `soak_window_4` | nominal | 15 | 885,91s | 18.734 | 21,15 | 11,71 | 26,72 | 50,59 | 3.382,91 | 0,0% / 0 | 13,82 | 16 | 4,63 | 391 / 391 |
| `soak_window_5` | nominal | 15 | 887,11s | 18.739 | 21,12 | 11,70 | 24,68 | 54,06 | 3.083,96 | 0,0% / 0 | 13,61 | 15 | 4,82 | 375 / 375 |
| `soak_window_6` | nominal | 15 | 886,02s | 18.580 | 20,97 | 11,55 | 24,65 | 54,46 | 3.436,92 | 0,0% / 0 | 14,79 | 16 | 4,66 | 384 / 384 |
| `soak_window_7` | nominal | 15 | 886,53s | 18.606 | 20,99 | 11,75 | 24,84 | 63,25 | 2.828,01 | 0,0% / 0 | 14,71 | 15 | 4,89 | 368 / 368 |
| `soak_window_8` | nominal | 15 | 886,40s | 18.657 | 21,05 | 12,53 | 27,15 | 68,66 | 4.314,04 | 0,0% / 0 | 14,42 | 16 | 5,41 | 371 / 371 |
| `soak_window_9` | nominal | 15 | 885,76s | 18.697 | 21,11 | 12,70 | 28,65 | 53,13 | 3.622,12 | 0,0% / 0 | 14,52 | 16 | 5,51 | 348 / 348 |
| `soak_window_10` | nominal | 15 | 886,95s | 18.656 | 21,03 | 11,88 | 27,28 | 56,10 | 2.507,55 | 0,0% / 0 | 14,73 | 14 | 5,01 | 373 / 373 |
| `soak_window_11` *(corte fail-closed)* | nominal | 15 | 886,97s | 18.831 | 21,23 | 12,98 | 32,73 | 62,80 | 3.871,40 | 0,0% / 0 | 14,10 | 16 | 6,08 | 355 / 355 |
| `soak_window_12..16` + `recovery_post_soak` | — | — | — | — | — | — | — | — | — | — | — | — | — | *(não executados após parada em W11)* |
| **Total executado (`11` estágios)** | — | — | **9.751,28s** | **206.529** | **~21,2 nominal** | — | — | — | **4.314,04** | **0,0% / 0** | — | — | — | **4.070 / 4.070** |

### 3.2 Memória (RSS/Private), Threads/Handles, DB Pool, CPU (Host vs API) e Disco/Logs

| Janela | CPU Host Méd / Pico | CPU API Méd / Pico | RAM Host Pico | RSS Alvo (MB) | Private/Heap (MB) | Threads Fim (Pico) | Handles Fim | `CLOSE_WAIT` | DB Conn Pico | DB Ativas Méd/Pico | `stuck_idle_tx` / Deadlocks | Commits (`Δ`) | DB Size (MB) | Log+PGData (`Δ MB`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | 13,32% / 58,4% | 12,59% / 23,1% | 69,3% | 87,64 → 83,23 *(pk 88,23)* | 69,58 → 69,50 *(pk 69,68)* | 13 (32) | 262 | 0 | 9 | 0,18 / 2 | 0 / 0 | 61.018 | 15,32 → 16,99 | +1,872 |
| `soak_window_2` | 11,23% / 57,8% | 11,02% / 21,2% | 54,1% | 84,55 → 83,81 *(pk 84,70)* | 70,96 → 70,69 *(pk 70,96)* | 14 (24) | 267 | 0 | 10 | 0,17 / 1 | 0 / 0 | 57.410 | 16,99 → 17,85 | +0,867 |
| `soak_window_3` | 17,86% / 78,6% | 11,99% / 24,0% | 62,1% | 84,98 → 84,19 *(pk 85,13)* | 72,95 → 72,82 *(pk 73,21)* | 14 (24) | 280 | 0 | 11 | 0,14 / 2 | 0 / 0 | 57.465 | 17,86 → 18,79 | +0,930 |
| `soak_window_4` | 24,23% / 77,7% | 11,66% / 24,3% | 65,1% | 85,60 → 84,66 *(pk 85,66)* | 74,31 → 73,90 *(pk 74,38)* | 14 (26) | 268 | 0 | 10 | 0,16 / 2 | 0 / 0 | 57.866 | 18,79 → 19,67 | +0,883 |
| `soak_window_5` | 24,19% / 69,4% | 11,78% / 22,2% | 64,0% | 85,84 → 85,04 *(pk 86,02)* | 75,43 → 75,11 *(pk 75,43)* | 14 (25) | 270 | 0 | 12 | 0,16 / 2 | 0 / 0 | 57.780 | 19,67 → 20,37 | +0,703 |
| `soak_window_6` | 17,17% / 87,3% | 11,65% / 24,8% | 66,2% | 86,23 → 85,25 *(pk 86,43)* | 76,47 → 76,11 *(pk 76,73)* | 13 (25) | 267 | 0 | 11 | 0,14 / 2 | 0 / 0 | 57.232 | 20,37 → 21,17 | +0,797 |
| `soak_window_7` | 19,20% / 75,9% | 12,01% / 26,0% | 65,1% | 86,27 → 85,50 *(pk 86,49)* | 77,51 → 77,28 *(pk 77,77)* | 14 (23) | 270 | 0 | 11 | 0,13 / 1 | 0 / 0 | 57.418 | 21,17 → 22,02 | +0,859 |
| `soak_window_8` | 25,02% / 74,3% | 12,69% / 22,5% | 78,5% | 87,44 → 86,45 *(pk 87,64)* | 80,00 → 79,53 *(pk 80,21)* | 16 (29) | 273 | 0 | 12 | 0,14 / 2 | 0 / 0 | 57.403 | 22,02 → 22,82 | +0,797 |
| `soak_window_9` | 23,94% / 93,6% | 12,82% / 25,1% | 77,2% | 87,32 → 86,48 *(pk 87,57)* | 80,68 → 74,82 *(pk 81,07)* | 15 (25) | 274 | 0 | 11 | 0,15 / 1 | 0 / 0 | 57.663 | 22,83 → 23,54 | +0,719 |
| `soak_window_10` | 19,91% / 78,0% | 11,80% / 25,3% | 64,5% | 87,20 → 86,33 *(pk 87,27)* | 75,88 → 75,55 *(pk 75,88)* | 15 (21) | 270 | 0 | 10 | 0,12 / 2 | 0 / 0 | 57.390 | 23,54 → 24,44 | +0,890 |
| `soak_window_11` | **31,86% / 96,4%** | 13,72% / 27,6% | 70,5% | 87,20 → 86,48 *(pk 87,41)* | 76,10 → 75,55 *(pk 76,10)* | 15 (25) | 270 | 0 | 11 | 0,15 / 2 | 0 / 0 | 58.061 | 24,44 → 25,34 | +0,915 |

### 3.3 Análise do Disparo de Parada (`CPU Pico 96,4%`), Outliers `max_ms` e Evidência Server-Side em `api.log`

- **Motivo objetivo do aborto em `W11` (`exit_code = 2`):**
  - A CPU média do host subiu de `11,23–13,32%` (`W1–W2`) para `23,94–25,02%` (`W8–W9`, pico `93,6%` em `W9`) e atingiu **`31,86%` de média com pico `96,4%`** em `W11`, excedendo o limite fail-closed de parada de emergência (`95,0%`).
  - No mesmo período (`W1–W11`), o processo isolado da API manteve consumo de CPU estável e baixo (`proc_cpu_avg_pct = 11,02–13,72%`, `proc_cpu_peak_pct = 21,2–27,6%`, com pico `27,6%` em `W11`).
  - **Rigor de causalidade (hipótese vs fato):** os dados comprovam objetivamente que o pico de `96,4%` do host não foi causado exclusivamente pelo processo Uvicorn da API (`pico 27,6%`), mas **sem telemetria de processos externos no host** (nem medição isolada de CPU do PostgreSQL/runner no mesmo instante) a origem do restante da carga de CPU no host Windows permanece como **hipótese** (não afirmada como fato).
- **Evidência server-side capturada em `api.log` (`552 bytes`, `8` linhas durante `2h42m38s`):**
  - **4 alertas de contenção de pool (`BUG-0093`):** `Espera no pool de conexões: 102.2 ms`, `215.1 ms`, `235.7 ms`, `303.0 ms (max_size=10)`. Diferente da execução de `2h` (`0` linhas), a janela estendida demonstrou espera real acima de `100 ms` no pool mesmo com `ramp_up_s=2` e `15 VUs`.
  - **4 alertas de requisição lenta server-side (`SLOW_REQUEST_SECONDS = 1.0`):** `Requisição lenta: method=POST route=/agents/heartbeat status=200` com `duration_ms = 1104`, `1118`, `1195` e `1561`. Isto comprova que parte das caudas `>1 s` em `POST /agents/heartbeat` ocorreu efetivamente no lado do servidor.
- **Outliers pontuais de `max_ms` (`2,31–4,31 s`, `hung_request_stability = WATCH`):**
  - Em `W1–W11`, `overall.max_ms` variou entre **`2.307,68 ms` (`W2`) e `4.314,04 ms` (`W8`, `GET /me/reservations`)**, embora `P99` tenha permanecido entre `50,59 ms` e `68,66 ms`, `timeouts = 0`, `network_errors = {}`, `in_flight_peak = 13–16`, `in_flight_avg = 0,58–0,66` (`slope = +0,0053`) e `in_flight_end = 0`.
  - No runner, `event_loop_lag_max_ms` variou entre **`662,01 ms` (`W2`) e `1.564,82 ms` (`W8`)** (`1.426,37 ms` em `W11`). **Hipótese (não isolada por medição server-side completa nas rotas `GET`):** embora `api.log` confirme atrasos server-side de `1,10–1,56 s` em `POST /agents/heartbeat` e 4 esperas de `102–303 ms` no pool DB, a diferença adicional até `2,31–4,31 s` observada no cliente em rotas leves (`GET /net/ping` até `2.500,15 ms`, `GET /me/reservations` até `4.314,04 ms`, `GET /catalog/games` até `3.871,40 ms`) não possui decomposição server-side por requisição e permanece como hipótese associada à co-localização de runner + `SysMonitor` + API + PostgreSQL + contenção de CPU no mesmo host Windows.

---

## 4. Estabilidade por Endpoint e Correlação com `BUG-0093` (Janela `4h` — `W1–W11`)

| Endpoint | Total Req. (`W1–W11`) | `W1` P50 / P95 / P99 (ms) | `W11` P50 / P95 / P99 (ms) | Deriva (`W11 - W1` P95) | Máx (ms) |
|---|---:|---:|---:|---:|---:|
| `GET /catalog/home` | 50.486 | 16,85 / 29,45 / 78,98 | 18,33 / 42,08 / 74,46 | +12,63 ms | 3.734,27 |
| `GET /catalog/games` | 40.607 | 11,72 / 22,20 / 75,15 | 12,65 / 35,17 / 67,18 | +12,97 ms | 3.871,40 |
| `GET /catalog/games/{slug}` | 30.437 | 14,06 / 38,89 / 50,59 | 15,90 / 43,77 / 66,59 | +4,88 ms | 3.250,89 |
| `GET /catalog/filters` | 16.031 | 7,66 / 10,61 / 13,60 | 8,10 / 13,58 / 16,17 | +2,97 ms | 2.686,84 |
| `GET /me/queues` | 12.348 | 7,40 / 10,30 / 14,10 | 7,80 / 13,09 / 17,29 | +2,79 ms | 2.455,16 |
| `GET /net/ping` | 12.152 | 3,26 / 5,43 / 8,76 | 3,46 / 6,08 / 11,80 | +0,65 ms | 2.500,15 |
| `GET /me/reservations` | 11.991 | 7,67 / 10,69 / 15,03 | 8,10 / 13,66 / 16,22 | +2,97 ms | 4.314,04 |
| `GET /me` | 10.046 | 8,63 / 12,01 / 15,06 | 9,07 / 15,50 / 17,30 | +3,49 ms | 2.973,06 |
| `GET /ai/status` | 8.182 | 7,58 / 11,05 / 13,95 | 7,83 / 12,91 / 15,44 | +1,86 ms | 1.626,91 |
| `GET /catalog/games/{slug}/quote` | 6.028 | 13,35 / 33,07 / 43,71 | 14,32 / 39,95 / 55,77 | +6,88 ms | 1.892,49 |
| `POST /agents/heartbeat` *(escrita agente)* | 4.151 | 7,13 / 19,77 / 51,42 | 6,92 / 21,67 / 149,78 | +1,90 ms | 3.835,51 |
| `PUT /me/favorites/{id}` *(escrita CSRF)* | 4.070 | 8,45 / 12,94 / 39,74 | 7,76 / 13,07 / 16,12 | +0,13 ms | 3.436,92 |

- **Sinal `BUG-0093` ([https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5)) — STATUS: PERMANECE ABERTO (COM EVIDÊNCIA SERVER-SIDE EM `api.log`):**
  - O indicador heurístico automático do relatório retornou `detected = false` (`web_catalog_p95_peak_ms = 44,21 ms`, `web_catalog_p99_peak_ms = 94,31 ms`), porém **`api.log` registrou 4 avisos diretos de `Espera no pool de conexões: 102.2 / 215.1 / 235.7 / 303.0 ms (max_size=10)`** e o monitor DB registrou `peak_total_connections = 12` (`100%` do pool `10+2`) em `W5` e `W8`.
  - Mesmo com `ramp_up_s=2` e `15 VUs`, a contenção de pool (`DB_POOL_MAX_SIZE=10` + `_maintenance_status` por requisição) manifestou-se de forma reproduzível no log server-side. Portanto, **`BUG-0093` permanece aberto** para correção de produto.

---

## 5. Tendências e Classificação Objetiva de Vazamentos e Estabilidade (`4h` — `W1–W11`, `2,71h`)

**Classificação global da janela `4h`:** **`INTERROMPIDO_POR_CRITERIO_DE_PARADA`** (`exit_code = 2`, `status = aborted`, `10/11` janelas aprovadas, `W11` reprovada por `CPU pico do host 96,4% > 95,0%`, `W12–W16` e `recovery_post_soak` não executados, **`approved = false`**)
> **Escopo do workload na execução de `4h` (`W1–W11`):** Todas as rotas de leitura (`GET`), `POST /agents/heartbeat` (`4.151/4.151` `2xx`) e `PUT /me/favorites/{id}` com CSRF `lp_csrf` (`4.070/4.070` `2xx`, `favorites_count: 0 → 180`) executaram com `100%` de sucesso HTTP. Fluxos transacionais pesados (criação/cancelamento de reservas, pagamentos simulados e fila) continuam cobertos na suíte de concorrência (`CT-CONC-001..008`).

| Dimensão | Classificação | Tendência / Evidência Objetiva (`W1 → W11`, `2,71h`) |
|---|---|---|
| **Memória (RSS / Private Heap)** | **`NO_LEAK`** *(poder estatístico `adequate`)* | RSS `87,64 → 86,48 MB` (`Δ = -1,16 MB`, slope `+0,3385 MB/janela`, projeção **`-0,43 MB/h`**, pico `88,23 MB` em W1). Em `2,71h`, o classificador detecta `WATCH >= 1,8 MB/h`, `SUSPECTED_LEAK >= 5,5 MB/h` e `CONFIRMED_LEAK >= 11,1 MB/h` (`adequate`). **Observação transparente em Private/Heap:** `69,58 → 75,55 MB` (`Δ = +5,97 MB`, slope `+0,6284 MB/janela`), com pico `81,07 MB` em `W9` seguido de recuo para `74,82 MB` (fim W9) e estabilização em `75,55 MB` (`W10–W11`), sem crescimento monotônico até o corte. |
| **Pool / Conexões DB** | **`NO_LEAK`** *(com 4 alertas de espera de pool em `api.log`)* | Conexões totais `6 → 9` (`W1 fim 8 → W11 fim 9`, `Δ = +1`, pico `12/150` = `8,0%` do servidor e `100%` do pool `10+2` em W5/W8), ativas médias `0,18 → 0,15` (`slope = -0,0035`), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0`, `636.706` commits e `0` rollbacks. **4 avisos `Espera no pool de conexões` (`102,2–303,0 ms`) em `api.log`** reforçam `BUG-0093`. |
| **Threads / Handles / Sockets** | **`NO_LEAK`** | Threads fim `13 → 15` (`Δ = +2`, pico inicial `32` em W1), handles fim `262 → 270` (`Δ = +8`, pico `344` em W8), `CLOSE_WAIT = 0` em todas as 11 janelas. |
| **Latência e Vazão** | **`STABLE`** *(até `W11`)* | Comparação `W11 vs W1`: `P95 24,44 → 32,73 ms` (`Δ = +8,29 ms`, `1,339×`, slope `+0,6326 ms/janela`), `P99 59,50 → 62,80 ms` (`Δ = +3,30 ms`, `1,055×`, slope `+0,5629 ms/janela`, máx `68,66 ms` em W8), `RPS 22,38 → 21,23` (`Δ = -5,14%`), `0,0%` erros em `206.529` reqs. *(Nota: a elevação gradual de P95 de `22–26 ms` para `32,73 ms` em `W11` acompanhou o aumento da CPU média do host de `11–13%` para `31,86%`, permanecendo muito abaixo da meta nominal de `500 ms`.)* |
| **Event Loop e Filas** | **`STABLE`** | Runner `lag P95` `13,61–15,59 ms`, `/net/ping P95` `4,55–6,08 ms`, `in_flight_peak = 13–16`, `in_flight_end = 0`. |
| **Requisições Penduradas** | **`WATCH`** | Outliers pontuais `max_ms` de `2.307,68–4.314,04 ms > 1.500 ms` (`in_flight_max_age_ms_peak = 4.314,05 ms`), com `timeouts = 0`, `in_flight_end = 0`, `in_flight_avg_slope = +0,0053` e 4 registros server-side de `1.104–1.561 ms` em `POST /agents/heartbeat` no `api.log`. |
| **Disco e Logs** | **`STABLE`** | `api.log = 552 B` (`8` linhas de alerta — 4 `Espera no pool` + 4 `Requisição lenta` em `/agents/heartbeat`); crescimento total monitorado `api.log + pgdata = +10,232 MB` (`~637k` commits + 180 favoritos); disco `14,1%` usado (`713,34 GB` livres). |
| **Recuperação Pós-Carga** | **`NOT_EXECUTED`** *(telemetria ausente)* | `recovery_post_soak` **não foi executado** devido à parada de emergência após `W11` (`missing_telemetry = ["recovery_post_load=NOT_EXECUTED"]`). |
| **Integridade de Dados** | **`PASSED`** | `10/10` verificações aprovadas pré vs pós-soak mesmo após o corte em `W11` (incluindo `favorites_delta = +180` e heartbeat atualizado — ver Seção 6). |

---

## 6. Verificação de Integridade de Dados (Pré vs Pós-Soak — Janela `4h`, Corte em `W11`)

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
| Heartbeat do agente simulado atualizado | `2026-12-12 02:50:28-03` | `2026-12-12 05:33:03-03` | **PASSED** |
| Tamanho do banco `locaplay_soak_4h_test` | `15,01 MB` | `25,34 MB` (`+10,33 MB`) | Estável |

---

## 7. Histórico Consolidado de Execuções, Riscos e Pendências

### 7.1 Histórico Consolidado (`30m` → `2h` → `4h`)

1. **Tentativa 1 (`30m`, `15m12s`, `exit_code=2` — early-stop na transição `W3 → W4`):**
   - `W1–W3` passaram com `0%` erros e RSS estável (`84,72 → 85,01 MB`). Em `t=0` de `W4` (`ramp_up_s=0`), 15 conexões simultâneas geraram 6 alertas `Espera no pool de conexões: 125.0–156.0 ms (max_size=10)` em `api.log` e `7` transações instantâneas em `idle in transaction` (sub-ms), acionando o early-stop. Refinamento em `db_monitor.py` (`stuck_idle_in_tx > 5s`) e `soak_analysis.py` (`ramp_up_s=2`) eliminou o falso positivo mantendo a detecção de transações presas reais, com `BUG-0093` aberto.
2. **Janela `30m` concluída (`2026-12-11T20:24–20:55-0300`, `exit_code=0`, `ESTAVEL`):**
   - `55.038` reqs (`~30,0 RPS`), `0,0%` erros, `P95` `21,82–23,05 ms`, `P99` `46,05–64,56 ms`, `RSS` `86,30 → 85,61 MB` (`Δ = -0,69 MB`), `DB pico 11/150`, `10/10` integridade. Escopo predominantemente de leitura antes da correção do cookie CSRF `lp_csrf`.
3. **Janela `2h` concluída (`2026-12-11T22:56–2026-12-12T00:59-0300`, `exit_code=0`, `ESTAVEL_COM_OBSERVACOES`, `PERF_SOAK_LONG_AUTH=owner-20261211-2h`):**
   - Autorizada pelo owner por mensagem em `11/12/2026`. `219.399` reqs (`~30,2 RPS`), `0,0%` erros/5xx/timeouts, `4.291` escritas `PUT /me/favorites/{id}` (`100%` `2xx`, `favorites_count: 0 → 180`), `RSS +2,00 MB` (`+1,00 MB/h`, `NO_LEAK`), `DB pico 10/150`, `661.317` commits (`0` rollbacks, `0` deadlocks), `api.log = 0 B`, `recovery PASSED`, `10/10` integridade e `0` critérios de parada disparados.
4. **Janela `4h` — Tentativa 1 interrompida externamente por reinício do Orca (`2026-12-12T01:27:09–02:16:26-0300`, `49m17s`, `W1–W3`):**
   - Autorizada pelo owner por mensagem em `11/12/2026` (`PERF_SOAK_LONG_AUTH=owner-20261211-4h`). Completou `W1–W3` com `0,0%` erros (`55.397` reqs, `P95 20,37–21,68 ms`, `RSS 87,04–87,93 MB`, `DB pico 7–8`, 1 linha de `Requisição lenta` em `/agents/heartbeat` de `1310 ms`), até encerramento externo dos processos em background por reinício do servidor Orca (`0x40010004`). O ambiente descartável (`pgdata`, banco e `api.log`) foi removido e reprovisionado do zero antes da Tentativa 2.
5. **Janela `4h` — Tentativa 2 interrompida por critério de parada fail-closed (`2026-12-12T02:50:30–05:33:06-0300`, `2h42m38s`, `W1–W11`, `exit_code=2`, `INTERROMPIDO_POR_CRITERIO_DE_PARADA`, ativa nos artefatos):**
   - `206.529` reqs (`~21,2 RPS`), `0,0%` erros/5xx/timeouts, `4.070` escritas `PUT /me/favorites/{id}` e `4.151` `POST /agents/heartbeat` (`100%` `2xx`), `RSS -1,16 MB` (`NO_LEAK`; Private `+5,97 MB` com pico `81,07 MB` em W9 recuando a `75,55 MB`), `DB pico 12/150` (`636.706` commits, `0` rollbacks, `0` deadlocks), `10/10` integridade, `4` alertas `Espera no pool de conexões` (`102,2–303,0 ms`) e `4` `Requisição lenta` em `/agents/heartbeat` (`1104–1561 ms`) em `api.log`. **Abortada ao final de `W11`** pelo guard fail-closed **`CPU pico do host (96.4%) > limite (95.0%)`** (enquanto `CPU API pico = 27,6%`), deixando `W12–W16` e `recovery_post_soak` não executados (`approved = false`).

### 7.2 Riscos, Limitações e Próximos Passos

- **Pendência da janela completa de `4h` (`approved = false`):** como o guard fail-closed interrompeu legitimamente a execução após `2h42m38s` (`W11`) para proteger o host (`CPU pico 96,4% > 95,0%`), `W12–W16` e `recovery_post_soak` não foram executados. A aprovação formal da janela de `4h` exige **nova execução completa (16 janelas + recovery) em período de host livre de picos externos de CPU**, sem relaxar nenhum guard ou critério de parada.
- **`BUG-0093` permanece aberto e reforçado por log server-side:** na rodada de `2,71h` houve **4 alertas `Espera no pool de conexões: 102.2–303.0 ms (max_size=10)`** em `api.log` e pico `12/12` (`100%`) do pool nominal `10+2` em `W5` e `W8`, mesmo com `ramp_up_s=2` e `15 VUs`. A correção definitiva no produto (`DB_POOL_MAX_SIZE=10` + `_maintenance_status` por requisição) continua pendente.
- **Saturação pontual de CPU no host (`96,4%` em `W11`, `93,6%` em `W9`) vs CPU da API (`27,6%` pico):** o processo da API não consumiu `96,4%` do host, porém sem telemetria dos demais processos do Windows no momento do pico não é possível afirmar qual processo externo concorreu por CPU; manter a atribuição como **hipótese** e, se reexecutar `4h`, idealmente isolar o host de tarefas concorrentes em segundo plano.
- **Outliers `max_ms` (`2,31–4,31 s`, `hung_request_stability = WATCH`) e Private/Heap (`+5,97 MB` com recuo pós-W9):** há evidência server-side de `1,10–1,56 s` em `POST /agents/heartbeat` (`api.log`), mas as caudas maiores (`2,31–4,31 s`) em rotas `GET` seguem sem instrumentação server-side por requisição (causa tratada como hipótese). Em memória, RSS permaneceu negativo (`-1,16 MB`, `NO_LEAK`), mas vale acompanhar `Private/Heap` (`69,58 → 81,07 → 75,55 MB`) numa eventual reexecução completa de 4h com `recovery_post_soak`.
- **Cobertura transacional pesada e hardware real:** mutações pesadas (reservas, pagamentos simulados, filas) seguem cobertas por `CT-CONC-001..008`; validação em produção ou console físico permanece fora de escopo sem autorização expressa do owner.

---

## 8. Como Reexecutar a Janela Completa de `4h` (Quando Autorizada / Host Livre)

A janela de **`4h`** continua protegida pelos tetos baixos (`safety.py`), pelo gate explícito `PERF_SOAK_LONG_AUTH=<id_janela>` e pelos critérios fail-closed de proteção do host (nunca contornar). Em nova janela limpa em ambiente QA isolado (portas exclusivas, nunca produção):

```powershell
# Perfil 4h (16 x 885s + 20s cooldown + 240s recovery = 14.400s) — REEXECUCAO PENDENTE PARA APROVACAO
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8033"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3033"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5453/locaplay_soak_4h_test"
$env:PERF_SOAK_LONG_AUTH="owner-20261211-4h"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="14400"
$env:PERF_MAX_VU_SECONDS="230000"; $env:PERF_MAX_REQUESTS="450000"
python -u tests/performance/soak/run_soak.py --profile 4h --target-pid <PID_API_QA> --watch-path "<qa_dir>\api.log" --watch-path "<qa_dir>\pgdata"
```

---

## 9. Testes Automatizados Validados

```powershell
python -I -B -m pytest -p no:cacheprovider -q tests/performance/test_soak_analysis.py tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py
```
- **Resultado:** `185 passed` (guardas fail-closed, gate `PERF_SOAK_LONG_AUTH` para perfis `>=2h`, limites não ampliáveis por CLI, critérios de parada de emergência por janela e early-stop intra-janela, detecção de requisição pendurada/in-flight crescente, anti-flapping, cookie CSRF `lp_csrf` + escrita `PUT /me/favorites/{id}`, classificação fail-closed de `INCONCLUSIVO`/`SUSPECTED_LEAK`/`DEGRADACAO_DETECTADA`/`recovery FAILED`, sensibilidade estatística em 30m vs 2h/4h, integridade de dados e monitoramento de logs/disco).
