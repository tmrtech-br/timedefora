# Relatório de Teste de Resistência Progressivo (`Soak Testing` — Card #265)

- **Card Trello:** `#265` — [https://trello.com/c/Z8GSu2Y2](https://trello.com/c/Z8GSu2Y2)
- **Referência `BUG-0093`:** [https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5) — **PERMANECE ABERTO** *(a 2ª tentativa de 30m usou `ramp_up_s=2` entre janelas, o que mascara rajadas simultâneas de abertura de conexão; portanto, **não** serve como evidência de "sem problema" de contenção de pool — ver Seções 4 e 7)*
- **Data/Hora da execução concluída (30 min):** `2026-12-11T20:24` – `2026-12-11T20:55:31-0300` (duração total `31m25s`)
- **Ambiente QA isolado (descartável, fail-closed):**
  - API: `http://127.0.0.1:8029` (Uvicorn 1 processo, `PID=16096`, `APP_ENV=test`, `PAYMENT_PROVIDER=simulated`, `EMAIL_PROVIDER=dev`, `RUN_WORKER=true`)
  - Banco: PostgreSQL 18.4 local descartável `127.0.0.1:5449/locaplay_soak_perf` (`max_connections=150`, pool API `10+2=12`)
  - Worktree isolada: `E:\LocadoraOnline\_worktrees\qa-265-soak` (produção `E:\LocadoraOnline\locaplay` intocada)
- **Artefatos gerados:**
  - Dados brutos: [`soak_report.json`](./soak_report.json)
  - Gráficos: [`soak_latency.svg`](./soak_latency.svg) | [`soak_throughput.svg`](./soak_throughput.svg) | [`soak_memory.svg`](./soak_memory.svg) | [`soak_resources.svg`](./soak_resources.svg)

---

## 1. Cronograma Progressivo de Janelas (`30m` / `2h` / `4h`)

> **Regra de governança:** Janelas não executadas **nunca** são marcadas como aprovadas. As janelas de **2h** e **4h** estão estruturadas no runner (`--profile 2h` e `--profile 4h`) com tetos fail-closed explícitos e **gate dedicado de autorização (`PERF_SOAK_LONG_AUTH=<id_janela>`)**, permanecendo pendentes de janela autorizada.

| Janela Progressiva | Perfil CLI | Composição | Carga Alvo | Status | Classificação / Aprovação |
|---|---|---|---|---|---|
| **30 minutos** *(inicial)* | `--profile 30m` | `6 × 300s` + `10s` cooldown + `60s` recovery | `15 VUs` (< limite estável `25 VUs`), teto `35 RPS` | **EXECUTADO** (`exit_code=0`) | **`ESTAVEL` (APROVADO — workload predominantemente de leitura)** |
| **2 horas** *(intermediária)* | `--profile 2h` | `12 × 600s` + `15s` cooldown + `120s` recovery | `15 VUs`, teto `35 RPS` | **PENDENTE / AGUARDANDO JANELA AUTORIZADA** | Não executado (`approved=false`) |
| **4 horas** *(estendida)* | `--profile 4h` | `16 × 885s` + `20s` cooldown + `240s` recovery | `15 VUs`, teto `30 RPS` | **PENDENTE / AGUARDANDO JANELA AUTORIZADA** | Não executado (`approved=false`) |

---

## 2. Orçamento Pré-Execução, Parada de Emergência vs Classificador Fino Pós-Execução

Antes de iniciar qualquer tráfego, `run_soak.py` valida `PERF_QA_OPT_IN=1`, isolamento local loopback, processo alvo, `/health`, identidade do banco descartável e o orçamento explícito abaixo:

- **Orçamento (`30m`):** `peak_vus = 15 / 20`, `total_duration_s = 1.860s / 1.860s`, `VU*s = 27.300 / 30.000`, `req_estimadas = 65.100 / 80.000`, `custo_máx = R$ 0,00`, `carga < limite estável medido (25 VUs)` = **`true`**.

> **Separação em duas camadas (Circuit Breaker vs Classificador Fino):**
> 1. **Parada de emergência (`early-stop` intra-janela / fim de janela → `exit_code = 2`):** usa limiares propositalmente amplos (como `P95 > 250 ms` **e** `>= 2,5× W1`, onde uma baseline baixa de `~22 ms` pode subir `~11×` antes do corte de emergência, e `RSS +50 MB/janela`) exclusivamente para **abortar falhas catastróficas** sem falso-aborto por oscilação transitória. Esses cortes **não** são critérios de aprovação.
> 2. **Classificador fino pós-execução (`analyze_soak_report` + `evaluate_suite_report` → `exit_code = 1`):** detecta degradação progressiva, vazamento suspeito/confirmado, falha de recuperação, integridade ou telemetria ausente (`INCONCLUSIVO` em perfis `--profile`), bloqueando aprovação com `exit_code != 0` mesmo quando nenhum circuit breaker de emergência disparou.

### 2.1 Camada 1 — Critérios de Parada de Emergência (`Circuit Breaker` → `exit_code = 2`)

| Dimensão | Critério de Parada de Emergência (`early-stop` / fim de janela) | Medido na Janela `30m` | Status |
|---|---|---|---|
| **Taxa de erro inesperado** | `> 1,0%` ou `HTTP 5xx > 5` por janela | `0,0%` (`0` erros, `0` HTTP 5xx em `55.038` reqs) | OK |
| **Degradação P95 / P99** | `P95 > 5.000 ms` ou `>= 2,5× W1` (piso `250 ms`); `P99 > 5.000 ms` ou `>= 3,0× W1` (piso `600 ms`) | P95 máx `23,05 ms` (`0,999× W1`); P99 máx `64,56 ms` (`1,02× W1`) | OK |
| **RSS / Heap (Private)** | `> +50 MB/janela`, `> +250 MB` acumulado ou pico `> 1.024 MB` | RSS `86,30 → 85,61 MB` (`-0,69 MB`, pico `87,25 MB`); Private `-0,36 MB` | OK |
| **Pool / Conexões DB** | Utilização `>= 95%`, `stuck_idle_in_tx (>5s) > 3`, `waiting_lock > 5`, `deadlocks > 0`, `max_active_query > 10.000 ms` | DB pico `11/150` (`7,3%`), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0` | OK |
| **Fila / Event Loop Lag** | Runner `lag P95 > 250 ms` (`> 375 ms` live), `/net/ping P95 > 500 ms`, `CLOSE_WAIT > 50` | `lag P95` `13,12–13,47 ms`, `/net/ping P95` `5,78–6,04 ms`, `CLOSE_WAIT = 0` | OK |
| **Requisições Penduradas** | `max_ms > 10.000 ms`, `in_flight_max_age > 10.000 ms`, `timeouts >= 3` ou acúmulo crescente de `in_flight` (`WATCH` se `max_ms > 1.500 ms`) | `timeouts = 0`, `in_flight_avg = 0,65–0,68` estável (`pico 10–11`); outliers `max_ms` de `1,83–2,11 s` documentados na Seção 3.3 | WATCH *(sem travamento crítico)* |
| **Disco e Logs** | Disco `> 92%`, espaço livre `< 2,0 GB`, logs/pgdata `> 200 MB/janela` ou `> 500 MB` total | Disco `13,8%` (`715,16 GB` livres), crescimento total `api.log + pgdata = +1,968 MB` | OK |
| **Pressão Host CPU / RAM** | CPU média `> 88%`, CPU pico `> 95%` (3 amostras live), RAM pico `> 92%` (3 amostras live) | CPU média `12,27–12,90%` (pico `56,9%`), RAM host `59,4–62,4%` | OK |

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

## 3. Resultados por Janela Temporal — Execução `30m` (15 VUs Sustentados + Recuperação)

**Comando executado:**
```powershell
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8029"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3029"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5449/locaplay_soak_perf"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="1860"
$env:PERF_MAX_VU_SECONDS="30000"; $env:PERF_MAX_REQUESTS="80000"
python tests/performance/soak/run_soak.py --profile 30m --target-pid 16096 --watch-path "<qa_dir>\api.log" --watch-path "<qa_dir>\pgdata"
```

### 3.1 Latência, Vazão, Erros e Fila / Event Loop

| Janela | Papel | VUs | Duração | Req. | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Máx (ms) | Erros / 5xx | Loop Lag P95 (ms) | In-Flight Pico | `/net/ping` P95 (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | nominal | 15 | 301,63s | 9.071 | 30,07 | 13,20 | 22,32 | 46,05 | 2.021,92 | 0,0% / 0 | 13,12 | 11 | 6,00 |
| `soak_window_2` | nominal | 15 | 301,96s | 9.052 | 29,98 | 13,13 | 21,82 | 64,56 | 2.109,49 | 0,0% / 0 | 13,28 | 11 | 5,78 |
| `soak_window_3` | nominal | 15 | 301,84s | 9.053 | 29,99 | 13,28 | 22,39 | 49,83 | 1.832,51 | 0,0% / 0 | 13,30 | 10 | 5,79 |
| `soak_window_4` | nominal | 15 | 301,29s | 9.038 | 30,00 | 13,21 | 23,05 | 54,17 | 2.024,42 | 0,0% / 0 | 13,25 | 11 | 5,99 |
| `soak_window_5` | nominal | 15 | 301,91s | 9.060 | 30,01 | 13,11 | 22,24 | 48,26 | 1.998,23 | 0,0% / 0 | 13,24 | 11 | 5,88 |
| `soak_window_6` | nominal | 15 | 301,66s | 9.037 | 29,96 | 13,09 | 22,29 | 46,95 | 2.064,18 | 0,0% / 0 | 13,47 | 11 | 6,04 |
| `recovery_post_soak` *(após 10s cooldown)* | recovery | 5 | 61,61s | 727 | 11,80 | 13,53 | 32,19 | 94,77 | 1.057,92 | 0,0% / 0 | 14,39 | 6 | 5,37 |

### 3.2 Memória (RSS/Private), Threads/Handles, DB Pool, CPU e Disco/Logs

| Janela | CPU Host Méd / Pico | RAM Host Pico | RSS Alvo (MB) | Private/Heap (MB) | Threads Fim (Pico) | Handles Fim | `CLOSE_WAIT` | DB Conn Pico | DB Ativas Méd/Pico | `stuck_idle_tx` / Deadlocks | Commits (`Δ`) | DB Size (MB) | Log+PGData (`Δ MB`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `soak_window_1` | 12,51% / 41,9% | 62,4% | 86,30 → 86,65 *(pk 86,73)* | 72,41 → 72,45 | 15 (20) | 361 | 0 | 11 | 0,23 / 2 | 0 / 0 | 27.205 | 17,11 → 17,36 | +0,242 |
| `soak_window_2` | 12,50% / 49,4% | 62,1% | 86,65 → 84,98 *(pk 87,25)* | 72,45 → 71,71 | 15 (19) | 366 | 0 | 11 | 0,29 / 2 | 0 / 0 | 27.283 | 17,36 → 17,69 | +0,328 |
| `soak_window_3` | 12,71% / 39,6% | 61,7% | 84,98 → 85,85 *(pk 85,88)* | 71,71 → 72,53 | 14 (20) | 358 | 0 | 11 | 0,17 / 1 | 0 / 0 | 27.309 | 17,69 → 18,04 | +0,367 |
| `soak_window_4` | 12,90% / 56,9% | 61,4% | 85,85 → 85,08 *(pk 86,95)* | 72,53 → 70,89 | 15 (18) | 363 | 0 | 10 | 0,17 / 1 | 0 / 0 | 27.318 | 18,04 → 18,39 | +0,336 |
| `soak_window_5` | 12,52% / 47,3% | 60,8% | 85,08 → 84,56 *(pk 85,54)* | 70,89 → 71,09 | 14 (19) | 357 | 0 | 10 | 0,17 / 1 | 0 / 0 | 27.234 | 18,39 → 18,71 | +0,320 |
| `soak_window_6` | 12,27% / 46,4% | 59,4% | 84,56 → 85,61 *(pk 85,64)* | 71,09 → 72,05 | 14 (17) | 357 | 0 | 9 | 0,12 / 1 | 0 / 0 | 27.286 | 18,71 → 19,08 | +0,375 |
| `recovery_post_soak` | 7,13% / 14,2% | 57,1% | 85,73 → 86,03 *(pk 86,09)* | 72,27 → 72,56 | 14 (18) | 354 | 0 | 9 | 0,04 / 1 | 0 / 0 | 2.317 | 19,08 → 19,14 | +0,055 |

### 3.3 Análise dos Outliers Recorrentes de `max_ms` (`1,83–2,11 s`) e Telemetria de Requisição Pendurada

Em todas as 6 janelas sustentadas (`W1–W6`) de `soak_report.json`, o tempo máximo pontual (`overall.max_ms`) situou-se entre **`1.832,51 ms` e `2.109,49 ms`** (`1.057,92 ms` em `recovery_post_soak`), embora `P99` tenha permanecido em `46,05–64,56 ms`:

- **Evidência objetiva nos dados de `soak_report.json`:**
  - Os picos atingiram inclusive rotas triviais sem query pesada, como `GET /net/ping` (`862,27 ms` em W2, `1.434,89 ms` em W4, `1.056,55 ms` em W6) e `GET /catalog/filters` (`2.109,49 ms` em W2, `1.832,51 ms` em W3, `838,59 ms` em `recovery`).
  - No PostgreSQL, `max_active_query_ms` nunca passou de **`0,89 ms`** em nenhuma janela (`0,47 ms` na recuperação), descartando consultas SQL lentas ou lock contention no banco como causa desses picos de ~2 s.
  - Não houve travamento ou acúmulo de fila: `timeouts = 0`, `network_errors = {}`, `in_flight_peak` manteve-se plano em `10–11` e `in_flight_avg` em `0,65–0,68` em todas as 6 janelas.
  - Em contrapartida, `loop_metrics.event_loop_lag_max_ms` do próprio runner atingiu **`894,74–945,62 ms`** em todas as janelas `W1–W6` (contra apenas `29,36 ms` em `recovery_post_soak` com 5 VUs).
- **Hipóteses prováveis (sem afirmar causa única não isolada):** a combinação de (i) criação de novos `httpx.AsyncClient` e abertura de 15 conexões TCP no início de cada janela, (ii) pausas de escalonamento/GIL/GC no host Windows único que executa simultaneamente runner + `SysMonitor` (`psutil.net_connections` e varredura `os.walk` de `pgdata`) + API Uvicorn 1 processo + PostgreSQL, e (iii) breve enfileiramento no threadpool/pool síncrono da API durante a transição de janela explica picos esporádicos na faixa de ~1–2 s sem impacto em P99.
- **Telemetria e critério fail-closed adicionados para `2h`/`4h`:** o runner (`load_engine.py`) e o analisador (`soak_analysis.py`) passaram a rastrear `in_flight_max_age_ms`, `in_flight_end`, tendência `in_flight_start_avg → in_flight_end_avg`, `max_ms` e `timeouts`, acionando parada automática (`early-stop` / fim de janela) se qualquer requisição ultrapassar `10.000 ms`, houver `>= 3` timeouts ou acúmulo crescente de `in_flight`, e marcando `hung_request_stability = WATCH` para outliers recorrentes acima de `1.500 ms`. Para `2h`/`4h`, recomenda-se também correlacionar com latência medida no lado servidor para separar completamente jitter do runner vs API.

---

## 4. Estabilidade por Endpoint e Correlação com `BUG-0093`

| Endpoint | `W1` P50 / P95 / P99 (ms) | `W6` P50 / P95 / P99 (ms) | `Recovery` P95 (ms) | Deriva (`W6 - W1` P95) |
|---|---:|---:|---:|---:|
| `GET /catalog/home` | 17,74 / 26,04 / 69,41 | 17,62 / 27,18 / 71,58 | 25,26 | +1,14 ms |
| `GET /catalog/games` | 13,11 / 20,00 / 47,68 | 13,01 / 20,16 / 63,51 | 62,51 | +0,16 ms |
| `GET /catalog/games/{slug}` | 14,92 / 39,31 / 47,24 | 15,10 / 41,16 / 45,58 | 42,66 | +1,85 ms |
| `GET /catalog/games/{slug}/quote` | 14,61 / 32,15 / 35,76 | 14,92 / 32,14 / 35,41 | 32,64 | -0,01 ms |
| `GET /catalog/filters` | 9,01 / 11,41 / 14,80 | 8,99 / 10,87 / 13,65 | 12,21 | -0,54 ms |
| `GET /me/reservations` | 9,03 / 11,57 / 16,90 | 8,99 / 11,43 / 15,22 | 9,87 | -0,14 ms |
| `GET /me/queues` | 8,77 / 11,02 / 15,22 | 8,78 / 11,15 / 13,38 | 10,64 | +0,13 ms |
| `GET /me` | 9,92 / 12,36 / 16,38 | 9,97 / 12,31 / 15,07 | 13,81 | -0,05 ms |
| `GET /ai/status` | 8,94 / 11,46 / 13,78 | 8,94 / 11,56 / 14,49 | 10,38 | +0,10 ms |
| `GET /features` | 8,12 / 10,13 / 11,51 | 8,08 / 10,22 / 12,68 | 9,05 | +0,09 ms |
| `GET /net/ping` | 4,78 / 6,00 / 8,53 | 4,76 / 6,04 / 10,38 | 5,37 | +0,04 ms |
| `POST /agents/heartbeat` | 7,66 / 8,78 / 12,93 | 7,67 / 8,85 / 11,70 | 9,02 | +0,07 ms |

- **Sinal `BUG-0093` ([https://trello.com/c/mgHUgXU5](https://trello.com/c/mgHUgXU5)) — STATUS: PERMANECE ABERTO:** na 2ª tentativa com `ramp_up_s=2`, o indicador pós-aquecimento retornou `detected = false` em 15 VUs sustentados (`web_catalog_p95_peak_ms = 41,27 ms`, `web_catalog_p99_peak_ms = 92,44 ms`, zero avisos `Espera no pool de conexões` durante os 31m25s).
- **Restrição explícita de interpretação (`BUG-0093`):** a ausência de avisos na 2ª tentativa **não pode ser usada como evidência de "sem problema" de contenção de pool**. Na Tentativa 1 (sem stagger entre janelas, `ramp_up_s=0`), o disparo simultâneo de 15 novas conexões no mesmo milissegundo gerou 6 avisos `Espera no pool de conexões: 125.0–156.0 ms (max_size=10)` em `api.log`, demonstrando que `DB_POOL_MAX_SIZE=10` + consulta `_maintenance_status` por requisição continua sensível a rajadas simultâneas mesmo abaixo de 25 VUs. O `ramp_up_s=2` suaviza a chegada simultânea e mascara esse gargalo; **`BUG-0093` permanece aberto** para correção de produto.

---

## 5. Tendências e Classificação Objetiva de Vazamentos e Estabilidade

**Classificação global da janela `30m`:** **`ESTAVEL` (workload predominantemente de leitura)** (`exit_code = 0`)
> **Escopo do workload na execução de 30 min:** Esta execução exerceu carga predominantemente de leitura (`GET`s autenticados/públicos + `POST /agents/heartbeat`), pois `PUT /me/favorites/{id}` não disparou naquela rodada devido à divergência do cookie CSRF (`locaplay_csrf` vs `lp_csrf`, já corrigida em `load_engine.py` para as próximas janelas `2h`/`4h`). Fluxos transacionais de escrita pesada (reservas, pagamentos e fila) também não fazem parte deste perfil; portanto, o veredito `ESTAVEL` e `Integridade PASSED` da rodada de 30 min aplicam-se explicitamente a **workload predominantemente de leitura**.

| Dimensão | Classificação | Tendência / Evidência Objetiva (`W1 → W6`) |
|---|---|---|
| **Memória (RSS / Private Heap)** | **`NO_LEAK`** *(sem vazamento detectável acima do limiar estatístico em 30 min)* | RSS `86,30 → 85,61 MB` (`Δ = -0,69 MB`, slope `-0,2066 MB/janela`, projeção `-1,37 MB/h`); Private `72,41 → 72,05 MB` (`Δ = -0,36 MB`, slope `-0,1571 MB/janela`). **Limite estatístico de 30 min:** com 6 pontos de 300s (`0,5h`), o classificador só acusa `SUSPECTED_LEAK` acima de `~30 MB/h` (`Δ >= 15 MB`) e `CONFIRMED_LEAK` acima de `~60 MB/h` (`Δ >= 30 MB`); vazamentos lentos (`~10 MB/h`) podem passar abaixo do limiar de confirmação. **Apenas as janelas de `2h` e `4h` oferecem poder estatístico adequado para descartar vazamentos lentos (`~10 MB/h`).** |
| **Pool / Conexões DB** | **`NO_LEAK`** | Conexões totais `11 → 9` (`Δ = -2`), ativas médias `0,23 → 0,12` (slope `-0,026`), `stuck_idle_in_tx = 0`, `waiting_lock = 0`, `deadlocks = 0`. |
| **Threads / Handles / Sockets** | **`NO_LEAK`** | Threads `15 → 14` (`Δ = -1`), handles `361 → 357` (`Δ = -4`), `CLOSE_WAIT = 0` em todas as janelas. |
| **Latência e Vazão** | **`STABLE`** | `P95 Δ = -0,03 ms` (`0,999×`), `P99 Δ = +0,90 ms` (`1,02×`), `RPS Δ = -0,37%` (`30,07 → 29,96 RPS`). |
| **Event Loop e Filas** | **`STABLE`** | Runner `lag P95` estável (`13,12–13,47 ms`), `/net/ping P95` `5,78–6,04 ms`, `in_flight_peak = 11`. |
| **Disco e Logs** | **`STABLE`** | `api.log` sem novos alertas na execução 30m (`0` linhas adicionadas); crescimento total `api.log + pgdata = +1,968 MB` (principalmente crescimento esperado de WAL/tabelas em `~166k` transações); disco `13,8%` usado (`715,16 GB` livres). |
| **Recuperação Pós-Carga** | **`PASSED`** | `recovery_post_soak` (5 VUs, 60s): `P95 = 32,19 ms`, `P99 = 94,77 ms`, `0,0%` erros, CPU caiu para `7,13%`, DB ativas `0,04`, RSS estável (`85,73 → 86,03 MB`). |
| **Integridade de Dados** | **`PASSED` *(workload de leitura)*** | `10/10` verificações aprovadas na rodada 30m (ver Seção 6). Sem escrita mutável de favoritos/reservas/pagamentos na rodada 30m, verificações de sobreposição de reservas, pagamentos duplicados e deadlocks de escrita não foram estressadas por mutações de aplicação. |

---

## 6. Verificação de Integridade de Dados (Pré vs Pós-Soak)

| Verificação | Antes | Depois | Resultado |
|---|---:|---:|---|
| Entidades base preservadas (`users`, `games`, `consoles`, `console_agents`) | `51 / 12 / 6 / 2` | `51 / 12 / 6 / 2` | **PASSED** |
| Reservas ativas sobrepostas (`overlapping_active_reservations`) | `0` | `0` | **PASSED** |
| Pagamentos aprovados duplicados (`duplicate_approved_payments`) | `0` | `0` | **PASSED** |
| Delta de deadlocks PostgreSQL (`delta_deadlocks`) | `0` | `0` (`Δ=0`) | **PASSED** |
| Transações presas pós-soak (`idle_in_tx`) | `0` | `0` | **PASSED** |
| Locks pendentes pós-soak (`waiting_lock`) | `0` | `0` | **PASSED** |
| `/health` pós-soak (`status="ok"`, `database=true`) | `ok / true` | `ok / true` | **PASSED** |
| Heartbeat do agente simulado atualizado | `20:23:58-03` | `20:55:29-03` | **PASSED** |
| Tamanho do banco `locaplay_soak_perf` | `17,11 MB` | `19,14 MB` (`+2,03 MB`) | Estável |

---

## 7. Histórico de Calibração e Achados Durante a Execução

1. **Tentativa 1 (`15m12s`, `exit_code=2` — early-stop acionado na transição `W3 → W4`):**
   - `W1` (`9.016` reqs, P95 `22,57 ms`), `W2` (`9.044` reqs, P95 `24,22 ms`) e `W3` (`9.049` reqs, P95 `23,99 ms`) passaram com `0%` de erros e RSS estável (`84,72 → 85,01 MB`).
   - No instante `t=0` de `soak_window_4` (`ramp_up_s=0`), 15 VUs abriram sockets simultaneamente, produzindo 6 alertas `Espera no pool de conexões: 125.0–156.0 ms (max_size=10)` em `api.log` e `7` transações instantâneas em `state = 'idle in transaction'` (sub-milissegundo entre `SET LOCAL` e `SELECT`), acionando o early-stop (`DB idle_in_tx=7 > 3`). Inspeção imediata em `pg_stat_activity` confirmou 0 transações presas (todas retornaram para `idle`/`COMMIT`).
   - **Refinamento aplicado em `tests/performance/` (e ressalva de processo):** `db_monitor.py` passou a separar `idle_in_tx` instantâneo de `stuck_idle_in_tx` (`> 5s`) e `soak_analysis.py` passou a usar `stuck_idle_in_tx` nos critérios de parada + `ramp_up_s=2` entre janelas, eliminando o falso positivo de `idle_in_tx` sem afrouxar a detecção de transações presas reais. **Ressalva explícita:** o `ramp_up_s=2` mascara a contenção de pool sob chegada simultânea observada na Tentativa 1 (15 conexões disputando `max_size=10`); por isso, a 2ª tentativa **não** comprova resolução de pool contention e o **`BUG-0093` permanece aberto**.
2. **Cobertura do workload (`PUT /me/favorites/{id}`) e correção de cookie CSRF:**
   - Na execução de 30 min já concluída, o cliente autenticado em `load_engine.py` executou todas as rotas autenticadas de leitura (`GET /me`, `/me/reservations`, `/me/queues`, `/ai/status`) e `POST /agents/heartbeat`, mas o endpoint mutável `PUT /me/favorites/{id}` **não disparou** porque `load_engine.py:161` lia a chave legada `locaplay_csrf`, enquanto o backend (`backend/app/core/deps.py:19`, `backend/app/main.py:81`) emite e valida o cookie `lp_csrf` em conjunto com o cabeçalho `X-CSRF-Token`.
   - **Correção aplicada em `tests/performance/helpers/load_engine.py` (sem alterar código de produto):** leitura atualizada para `lp_csrf`, com teste unitário validando o envio de `PUT /me/favorites/{id}` com cookie `lp_csrf` + header `X-CSRF-Token`. Assim, a execução de 30 min permanece registrada como **estável para workload predominantemente de leitura**, e as próximas janelas (`2h`/`4h`) passarão a exercer escrita simulada em `PUT /me/favorites/{id}`.

---

## 8. Como Executar as Janelas Pendentes (`2h` e `4h`) Quando Autorizadas

As janelas de **2h** e **4h** continuam bloqueadas por padrão pelos tetos baixos (`safety.py`) **e pelo gate explícito `PERF_SOAK_LONG_AUTH=<id_janela>`** (fail-closed: exportar apenas os tetos `PERF_MAX_*` não basta para liberar perfis `>= 2h`). Quando houver janela autorizada em ambiente QA isolado (nunca produção):

```powershell
# Perfil 2h (12 x 600s + 120s recovery = 7.320s) — PENDENTE / AGUARDANDO JANELA AUTORIZADA
$env:PERF_QA_OPT_IN="1"; $env:APP_ENV="test"; $env:PAYMENT_PROVIDER="simulated"; $env:EMAIL_PROVIDER="dev"
$env:PERF_BASE_URL="http://127.0.0.1:8029"; $env:PERF_FRONTEND_URL="http://127.0.0.1:3029"
$env:PERF_DATABASE_URL="postgresql://postgres@127.0.0.1:5449/locaplay_soak_perf"
$env:PERF_SOAK_LONG_AUTH="janela-265-2h-autorizada"
$env:PERF_MAX_VUS="20"; $env:PERF_MAX_RPS="50"; $env:PERF_MAX_DURATION_S="7320"
$env:PERF_MAX_VU_SECONDS="120000"; $env:PERF_MAX_REQUESTS="300000"
python tests/performance/soak/run_soak.py --profile 2h --target-pid <PID_API_QA> --watch-path "<log_api>" --watch-path "<pgdata_qa>"

# Perfil 4h (16 x 885s + 240s recovery = 14.400s) — PENDENTE / AGUARDANDO JANELA AUTORIZADA
$env:PERF_SOAK_LONG_AUTH="janela-265-4h-autorizada"
$env:PERF_MAX_DURATION_S="14400"; $env:PERF_MAX_VU_SECONDS="230000"; $env:PERF_MAX_REQUESTS="450000"
python tests/performance/soak/run_soak.py --profile 4h --target-pid <PID_API_QA> --watch-path "<log_api>" --watch-path "<pgdata_qa>"
```

---

## 9. Testes Automatizados Validados

```powershell
python -I -B -m pytest -p no:cacheprovider -q tests/performance/test_soak_analysis.py tests/performance/test_safety_guards.py tests/performance/test_runner_thresholds.py
```
- **Resultado:** `185 passed` (guardas fail-closed, gate `PERF_SOAK_LONG_AUTH` para perfis `>=2h`, limites não ampliáveis por CLI, critérios de parada de emergência por janela e early-stop intra-janela, detecção de requisição pendurada/in-flight crescente, anti-flapping, cookie CSRF `lp_csrf` + escrita `PUT /me/favorites/{id}`, classificação fail-closed de `INCONCLUSIVO`/`SUSPECTED_LEAK`/`DEGRADACAO_DETECTADA`/`recovery FAILED`, sensibilidade estatística em 30m vs 2h/4h, integridade de dados e monitoramento de logs/disco).
