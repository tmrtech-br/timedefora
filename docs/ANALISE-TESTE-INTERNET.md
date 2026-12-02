# Análise do Teste de Conexão (`TESTE-INTERNET` — Etapa 1)

Documento apenas de diagnóstico (sem alteração de código de produto).

---

## 1. Como o teste mede atualmente (arquivos e linhas)

### Orquestração e limiares
- **Componente principal:** `frontend/src/components/NetworkTest.tsx`
- **Limiares públicos:** obtidos via `useFeatures()` (`frontend/src/lib/features.ts:14-16`), que consulta `GET /features` (`backend/app/routers/catalog.py:120-125`, padrões em `backend/app/services/settings_store.py:24-27`):
  - `min_download_mbps`: `50` (`NetworkTest.tsx:168`)
  - `max_rtt_ms`: `100` (`NetworkTest.tsx:169`)
  - `max_jitter_ms`: `30` (`NetworkTest.tsx:170`)
- **Cache e economia de dados:** quando `autoRun=true`, lê `sessionStorage` (`locaplay_network_test_v1`, TTL de 10 min, `NetworkTest.tsx:26-27, 50-61, 234-241`) e pula execução automática se `navigator.connection?.saveData` estiver ativo (`NetworkTest.tsx:242`).
- **Fluxo de `run()` (`NetworkTest.tsx:197-229`):** executa `measureLatency()` (linha 202) e, em seguida, `measureDownload()` (linha 203). Só classifica como `'inconclusive'` se alguma das duas funções lançar exceção (linhas 215-223). Caso contrário, se `mbps >= minDownload`, marca `'good'` (mesmo com latência/jitter altos, apenas adicionando `reason` nas linhas 211-213); se menor, marca `'poor'` (linhas 204-214).

### Latência e variação (`measureLatency`)
- **Frontend (`frontend/src/components/NetworkTest.tsx:73-85`):**
  - Executa **6 requisições sequenciais** `GET /api/net/ping?t=${Date.now()}-${i}` com `cache: 'no-store'` (linhas 75-78).
  - Mede com `performance.now()` o tempo total de `await fetch(...)` (linhas 76-79).
  - Descarta a 1ª amostra (`rtts.shift()`, linha 81) para tentar excluir abertura de conexão.
  - Calcula `rttMs` como a média das 5 amostras restantes (`Math.round(avg)`, linhas 82, 84) e `jitterMs` como a média das diferenças absolutas entre amostras consecutivas (`|rtts[i+1] - rtts[i]|`, linhas 83-84).
- **Roteamento e Backend:**
  - O navegador chama o próprio domínio (`/api/net/ping`).
  - O Next.js faz rewrite `/api/:path*` → `${API_URL}/:path*` (`frontend/next.config.ts:38-40`).
  - A requisição atravessa o túnel Cloudflare até a API FastAPI local e passa pelo `security_middleware` (`backend/app/main.py:62-116`):
    - Se houver cookie `lp_session`, chama `load_principal(token)` (`backend/app/main.py:79-80`, `backend/app/core/deps.py:48-70`), consultando sessão, usuário, permissões, MFA e papéis no PostgreSQL/Supabase.
    - Como `('GET', '/net/ping')` **não está** em `MAINTENANCE_OPEN` (`backend/app/main.py:27-32`), o middleware executa `await run_in_threadpool(_maintenance_status)` (`backend/app/main.py:91-92`), abrindo uma transação no banco (`backend/app/main.py:35-37`, `backend/app/core/db.py:39-54`, `backend/app/services/maintenance.py:20-31`).
  - O endpoint `net_ping()` (`backend/app/routers/catalog.py:106-109`) retorna HTTP `204` com `Cache-Control: no-store`.

### Download (`measureDownload`)
- **Destino atual:** **não** usa a API local. Usa `SPEED_CDN = 'https://speed.cloudflare.com'` (`frontend/src/components/NetworkTest.tsx:18, 117`), autorizado no CSP em `frontend/next.config.ts:20-21`.
  - *Observação:* o endpoint `GET /net/download` ainda existe em `backend/app/routers/catalog.py:112-117` (gera `os.urandom(kb * 1024)` até `4096` KB com rate limit `30/600s` no banco), mas não é chamado pelo `NetworkTest.tsx`.
- **Perfis (`getDownloadProfile`, `NetworkTest.tsx:39-48`):**
  - Padrão (Wi-Fi/cabo/4G ou quando `navigator.connection` é `undefined`, como no Safari/iOS): `streams = 4`, `streamBytes = 5_000_000` (5 MB/stream), `maxTotalBytes = 20_000_000` (20 MB, linha 19).
  - `3g`: `2` streams × `3 MB` (máx. `6 MB`); `slow-2g`/`2g`: `2` streams × `1 MB` (máx. `2 MB`).
- **Execução e cálculo (`NetworkTest.tsx:87-154`):**
  - Marca `startedAt = performance.now()` **antes** de disparar os `fetch` (`NetworkTest.tsx:91`).
  - Inicia `streams` (4) `fetch` paralelos para `https://speed.cloudflare.com/__down?bytes=${streamBytes}&r=...` com `AbortController` e timeout `MAX_DURATION_MS = 3500` ms (`NetworkTest.tsx:25, 89-90, 115-120`).
  - Lê chunks via `res.body?.getReader()` (linhas 122-133; fallback `arrayBuffer()` nas linhas 123-127).
  - Em `recordChunk(len)` (linhas 96-112):
    - Só acumula `postWarmupBytes` e define `warmupEndAt = now` quando `now - startedAt >= WARMUP_MS` (`500 ms`, linhas 22, 99-102).
    - Aborta o teste (`controller.abort()`) se `totalBytes >= maxTotalBytes` (20 MB) **ou** se `sufficientSample` for verdadeiro: `warmupEndAt !== null && now - warmupEndAt >= 1000 && postWarmupBytes >= 500_000` (`SUFFICIENT_POST_WARMUP_MS = 1000` ms e `SUFFICIENT_POST_WARMUP_BYTES = 500_000` bytes, linhas 23-24, 103-110).
  - Validação mínima: exige `totalBytes >= 1024` e `totalElapsed >= 100` ms (`MIN_SAMPLE_BYTES`, `MIN_SAMPLE_MS`, linhas 20-21, 147-149).
  - Cálculo final (linhas 150-153): se `postWarmupBytes >= 1024`, `warmupEndAt !== null` e `finishedAt - warmupEndAt >= 100` ms, retorna `toMbps(postWarmupBytes, finishedAt - warmupEndAt)` arredondado a 0,1 Mbps; senão cai no fallback `toMbps(totalBytes, totalElapsed)`.

---

## 2. Avaliação das hipóteses

| Hipótese | Veredito | Evidência no código |
|---|---|---|
| **H1:** duração curta e no máximo 20 MB limitam a velocidade medida | **Confirmada no código** (para conexões rápidas e pelo corte precoce em ~1,5 s) | `NetworkTest.tsx:19, 23-25, 47, 89-90, 103-110`: `MAX_TOTAL_BYTES = 20_000_000`, `MAX_DURATION_MS = 3500`, e `sufficientSample` aborta assim que completa **1000 ms pós-warmup** com >= 500 KB (≈ 1,5 s total). No PC (357 Mbps), ~1 s útil após 500 ms não estabiliza a janela TCP/TLS. No iPhone a 8,6 Mbps (~1,07 MB/s), o teste também corta em ~1,5 s ao cruzar 500 KB, antes de sair do slow-start. |
| **H2:** o tempo de descarte inicial conta desde o início do teste e não desde o primeiro byte recebido | **Confirmada no código** | `NetworkTest.tsx:91, 99-102, 115-120, 150-153`: `startedAt` é gravado **antes** do `fetch` (linha 91). Se DNS + TCP + TLS até `speed.cloudflare.com` consumir parte dos 500 ms, o warmup real pós-primeiro-byte encolhe ou zera. Se todos os dados chegarem antes de 500 ms, cai no fallback da linha 153 (`totalBytes / totalElapsed`), que inclui todo o handshake. |
| **H3:** o servidor de medição (API local atrás do túnel) é o gargalo ou está em outro lugar que os medidores externos | **Confirmada para latência; refutada para download (atual)** | **Latência:** `/api/net/ping` (`NetworkTest.tsx:77`) passa por rewrite do Next (`frontend/next.config.ts:39`) + túnel Cloudflare + API local (`backend/app/routers/catalog.py:106-109`), caminho distinto do servidor local do speedtest.net em Fortaleza. **Download:** vai direto para `https://speed.cloudflare.com/__down` (`NetworkTest.tsx:18, 117`), não para `/net/download` da API local. Qual PoP/rota da Cloudflare foi atingido vs Fortaleza **depende de medição**. |
| **H4:** a "latência" é a de um pedido completo até a API, não um ping | **Confirmada no código** | `NetworkTest.tsx:76-79` mede o ciclo HTTP completo de `fetch('/api/net/ping')`. Além disso, `/net/ping` não está em `MAINTENANCE_OPEN` (`backend/app/main.py:27-32`), executando `load_principal` (`backend/app/main.py:79-80`, `backend/app/core/deps.py:48-70`) e `_maintenance_status` (`backend/app/main.py:91-92`, `backend/app/services/maintenance.py:20-31`) no banco (Supabase) a **cada** uma das 6 requisições. |

### Outras causas identificadas
1. **Consultas ao banco dentro de `/net/ping` (`backend/app/main.py:27-32, 79-92`):** cada ping paga o RTT da API local até o PostgreSQL/Supabase (1 a 2 queries) somado ao RTT navegador → Next → túnel Cloudflare → PC local, explicando os 190 ms (PC) e 430 ms (iPhone) e o jitter elevado (34–76 ms).
2. **Corte prematuro de `sufficientSample` e possível rota/recurso do iOS (`NetworkTest.tsx:23-24, 103-108`):** `SUFFICIENT_POST_WARMUP_BYTES = 500_000` (apenas 4 Mbps em 1 s) encerra o teste cedo demais. Já a diferença extrema no iPhone no Wi-Fi (8,6 Mbps no site vs 200,8 Mbps no PC na mesma rede) **depende de medição** — possíveis fatores externos ao código são *iCloud Private Relay*/VPN no aparelho, Wi-Fi 2,4 GHz vs 5 GHz ou roteamento distinto para o PoP da Cloudflare no Safari/iOS.
3. **Ausência de critério de baixa confiança para `inconclusive` (`NetworkTest.tsx:147-153, 215-223`):** qualquer medição >= 1 KB em >= 100 ms vira `'good'` ou `'poor'`, mesmo quando a janela pós-warmup é curta, ruidosa ou incompleta.

---

## 3. Plano de correção (ordem de ganho e risco)

1. **Remover banco do `/net/ping` e renomear a latência na UI** *(Ganho: alto na latência/jitter | Risco: baixo)*
   - **Backend (`backend/app/main.py`):** adicionar `('GET', '/net/ping')` em `MAINTENANCE_OPEN` e evitar `load_principal` nessa rota (ou responder antes do middleware de sessão/manutenção).
   - **Frontend (`NetworkTest.tsx`):** renomear o rótulo para **"Latência até o servidor"** (ou **"Tempo de resposta do servidor"**), deixando claro que mede uma requisição HTTPS até a plataforma (e não ping ICMP nem a latência direta do streaming WebRTC). Opcionalmente, medir também o RTT até a borda CDN (`speed.cloudflare.com`) para separar rede do usuário de rota até o túnel.
2. **Corrigir warmup a partir do 1º byte e ampliar janela de download** *(Ganho: alto no download | Risco: baixo)*
   - Iniciar `WARMUP_MS` a partir do **primeiro byte recebido** (`firstByteAt`), não de `startedAt`.
   - Aumentar a janela útil pós-warmup (`SUFFICIENT_POST_WARMUP_MS` de `1000 ms` para `3000–4000 ms`, `MAX_DURATION_MS` de `3500 ms` para `6000–8000 ms` e `MAX_TOTAL_BYTES` para `40–60 MB` no perfil padrão).
   - Calcular a taxa por janelas (ex.: buckets de 200–250 ms pós-warmup) usando mediana/média aparada, evitando distorção por rajadas de buffer.
3. **Marcar `inconclusive` quando a confiança for baixa** *(Ganho: médio em UX/suporte | Risco: baixo)*
   - Classificar como `'inconclusive'` se: `warmupEndAt === null`, duração útil pós-warmup `< 1500 ms`, menos de 2 streams contribuírem pós-warmup, variância entre janelas muito alta, ou menos de 3 amostras válidas de ping após descarte da primeira.
4. **Avaliar destino/PoP do download se a anomalia no iOS persistir** *(Ganho: médio | Risco: médio — depende das medições abaixo)*
   - Caso as medições mostrem que `speed.cloudflare.com` sofre limitação específica no iPhone/operadora local, testar endpoint alternativo de borda (mantendo o download fora do túnel da API local).

---

## 4. Medições que só o dono pode fazer (roteiro curto)

Dependem da rede real (provedor em Fortaleza, aparelho, Wi-Fi vs dados móveis e configurações do iOS).

**Antes de começar:** no iPhone, confirmar se *Retransmissão Privada (iCloud Private Relay)* ou VPN estão desligados e anotar se está em Wi-Fi 5 GHz ou 2,4 GHz.

**Executar os 3 cenários abaixo, com intervalo menor que 1 minuto entre os 3 testes de cada cenário:**
1. **Computador** (cabo ou Wi-Fi 5 GHz)
2. **iPhone no mesmo Wi-Fi**
3. **iPhone nos dados móveis (4G/5G)**

**Em cada cenário, anotar:**
- **(a) Site LocaPlay:** Download (Mbps), Latência (ms), Variação (ms) e status exibido.
- **(b) `speed.cloudflare.com` (no navegador do próprio aparelho):** Download (Mbps), Latency (ms), Jitter (ms) e localização do servidor/PoP exibida na página.
- **(c) `speedtest.net` (app ou navegador):** Download (Mbps), Ping (ms) e cidade/provedor do servidor selecionado.
- **(d) Opcional no PC (DevTools → aba Network durante o teste do site):** tempo de cada `/api/net/ping` (Wait/TTFB) e tempo até o 1º byte de `speed.cloudflare.com/__down`.

---

## 5. Etapa 2: o que mudou

- **Backend (`backend/app/main.py`):** `('GET', '/net/ping')` foi adicionado a `MAINTENANCE_OPEN` e o `security_middleware` passou a pular `load_principal` nessa rota, eliminando consultas ao banco em cada ping (coberto por `backend/tests/test_net_ping.py`).
- **Cálculo puro (`frontend/src/lib/networkMeasure.ts`):** criadas as funções puras `windowedMbps` (descarte de 500 ms a partir do 1º byte recebido, mediana de janelas completas de 250 ms e indicador `capReached`) e `classifyDownload` (assimétrica: `'good'` vale com `>= 1` janela completa quando `capReached` e mediana `>= minDownload`, ou com `>= 3` janelas, `>= 1500 ms` e variação baixa nos demais casos; `'poor'` continua exigindo `>= 3` janelas, `>= 1500 ms` e variação baixa; o restante vira `'inconclusive'`).
- **Teste no navegador (`frontend/src/components/NetworkTest.tsx`):** passou a usar `windowedMbps` e `classifyDownload`, com janela útil de até 3 s, `MAX_DURATION_MS = 8000`, `MAX_TOTAL_BYTES = 40_000_000` (4 fluxos de 10 MB) no perfil padrão e envio de `capReached` quando o limite de bytes é atingido, mantendo perfis `3g`/`2g`, cache de 10 min, `saveData` e limiares sem bloquear pagamento.
- **Rótulo de latência:** alterado na tela para **"Tempo de resposta do servidor"** com a explicação de que mede um pedido HTTPS até a plataforma, mantendo **"Variação"**.

## 6. Medições do dono depois do deploy

1. Confirmar no iPhone que *Retransmissão Privada (iCloud Private Relay)* e VPN estão desligados e anotar se está em Wi-Fi 5 GHz ou 2,4 GHz.
2. Rodar o teste em 3 cenários (intervalo < 1 min entre ferramentas): **(1) Computador**, **(2) iPhone no mesmo Wi-Fi** e **(3) iPhone nos dados móveis (4G/5G)**.
3. Anotar em cada cenário:
   - **Site LocaPlay:** Download (Mbps), Tempo de resposta do servidor (ms), Variação (ms) e status exibido (`Ótima para jogar`, `Abaixo do recomendado` ou `Teste inconclusivo`).
   - **`speed.cloudflare.com` (no mesmo aparelho):** Download, Latency, Jitter e PoP/cidade exibida.
   - **`speedtest.net`:** Download, Ping e servidor selecionado.

---

## Segunda rodada

### Resultado observado após a 1ª correção
- **iPhone no Wi-Fi:** valor ficou mais próximo do `speedtest.net`.
- **Computador com cabo:** a discrepância continuou grande (antes: ~200 Mbps no site contra 357 Mbps no `speedtest.net`).
- **Correção de premissa:** a hipótese de "download pelo túnel" é **falsa**. O download é feito direto de `https://speed.cloudflare.com/__down` (`NetworkTest.tsx`); apenas `/api/net/ping` passa pela API local via túnel.

### Causa provável (código/cálculo vs. suposições)

**Confirmado no código (`frontend/src/components/NetworkTest.tsx` e `frontend/src/lib/networkMeasure.ts`):**
1. **Teto de 40 MB esgota em ~0,9–1,3 s em links rápidos:** um link de 357 Mbps (~44,6 MB/s) baixa 40 MB (`4` conexões × `10 MB`) em menos de 1 s após estabilizar. Descontado o aquecimento de `WARMUP_MS = 500` ms a partir do primeiro byte (`firstByteAt`), sobram apenas ~400–800 ms úteis — ou seja, 1 a 3 janelas completas de `BUCKET_MS = 250` ms (qualquer fração final `< 250 ms` é descartada).
2. **Encerramento assimétrico das 4 conexões paralelas:** cada conexão tem limite fixo de `streamBytes = 10_000_000` e **não** é substituída quando termina. Se 1 ou 2 conexões iniciam antes ou sobem a janela TCP mais rápido, elas terminam seus 10 MB ainda perto do fim do aquecimento ou na primeira janela útil; nas janelas seguintes restam menos conexões ativas, derrubando a mediana reportada por `windowedMbps`.
3. **Classificação correta, exibição enganosa:** quando `capReached` é `true` e há `>= 1` janela completa `>= minDownload`, `classifyDownload` já devolve `'good'`. O problema estava em exibir essa mediana de janela curta como se fosse a velocidade máxima medida, em vez de um **piso**.

**Suposições (não medidas diretamente no ambiente do dono):**
- Rampa de slow-start TCP/TLS de ~300–600 ms e diferença de partida entre as 4 conexões na rede do usuário.
- Possível diferença de capacidade/rota entre o PoP da Cloudflare atendendo `speed.cloudflare.com` e o servidor local selecionado pelo `speedtest.net` em Fortaleza no momento do teste.

### O que mudou nesta 2ª correção
1. **Exibição de piso quando `capReached = true` (`NetworkTest.tsx`):** em vez de mostrar `Download X Mbps`, exibe `Download mais de X Mbps` com a explicação de que, em conexões muito rápidas, o teste termina cedo para não gastar dados. A classificação continua `'good'` e o pagamento nunca é bloqueado.
2. **Segunda rodada opcional até 100 MB (`NetworkTest.tsx`):** se a primeira rodada atingir o teto em menos de `1000 ms` desde o primeiro byte **e** `navigator.connection` estiver disponível com `type` explícito não celular (ex.: `wifi` ou `ethernet`) e `saveData` falso, executa uma segunda rodada (`4` × `25 MB = 100 MB`). Se `navigator.connection` ou `type` não existir (ex.: Safari/iOS), não executa a segunda rodada. Em caso de falha na rodada estendida, mantém o resultado da primeira.
3. **Testes sem rede real (`frontend/e2e/network-test.spec.ts`):** adicionados testes unitários puros de `windowedMbps` / `classifyDownload` simulando link de 357 Mbps com rampa e encerramento desigual de conexões, além de testes de UI com stream mockado para `capReached` (`mais de ... Mbps`) vs. fluxo normal.


