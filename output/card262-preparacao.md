# Card 262 — preparação da medição

Documento histórico da preparação. Janela concluída em 12/12/2026; estado final e resultados em `card262-resultados.md`, com cluster removido do caminho ativo para a Lixeira.

Base investigada: a0fb7a9. Nenhuma otimização de cache/pool foi aplicada.

## Fatos e hipóteses

- `main._maintenance_status` adquire uma transação antes de cada rota protegida. Aquisições sequenciais não representam duas conexões simultâneas.
- `core.db.tx` mede espera por aquisição e avisa acima de 100 ms; também executa barreira compartilhada de lifecycle e contexto de auditoria. O tempo de entrada na transação inclui aquisição, BEGIN e essa consulta; não deve ser apresentado como espera pura pelo pool.
- `maintenance.status` executa uma leitura por chave e calcula o estado com o relógio atual. `save/stop` usam advisory lock transacional. TTL sem coordenação entre processos pode atrasar ativação/encerramento; cachear o estado calculado pode atravessar horários. Não implementar antes da medição.
- Os relatórios históricos demonstram degradação, mas pico de conexões sozinho não comprova saturação: precisam ser correlacionados espera de aquisição, consultas, locks e fila de threads.
- CONF-03 compartilha main.py; nenhuma mudança em criação do app/docs. CONF-07 compartilha health; health e heartbeat permanecem sem alterações.

## Instrumentação preparada

Logger `locaplay` em DEBUG registra `maintenance_dispatch` (fila AnyIO e serviço) e `maintenance_probe` (entrada na transação e consulta). Sem caminho, query, mensagem, cookies ou identidade. Serviço inclui saída/commit da transação; consulta não inclui commit. Falhas são propagadas e suas durações registradas.

Para espera pura, coletar `get_pool().get_stats()` no processo da API, sem reset: deltas de `requests_wait_ms`, `requests_queued`, `requests_errors`, `requests_num` e amostras `requests_waiting`, `pool_available`, `pool_size`. São agregados do pool, não percentis individuais. Correlacionar com avisos de `core.db` (>100 ms). Não atribuir estatísticas agregadas exclusivamente à manutenção.

## Roteiro A/B pendente de janela exclusiva

1. Confirmar ausência de soak concorrente, pressão normal, RAM <=75% e zero sessões de jogo antes e durante cada rodada. Interromper carga se perder essas condições; nunca interromper processos alheios.
2. Cluster próprio inicializado em `%TEMP%/pg262`, parado, loopback e porta 5449; logs de consultas >=100 ms e locks habilitados. Banco futuro `locaplay262_test`. API exclusiva 8029, APP_ENV=test, PAYMENT_PROVIDER=simulated, EMAIL_PROVIDER=dev, worker desativado. Nunca usar 5439/8019/3019/8000.
3. Aplicar migrations/seed somente no banco descartável por ferramentas existentes. Congelar snapshot do seed e carga (endpoints, usuários sintéticos, sequência/seed aleatório, think time, duração, limites e aquecimento). Usar o mesmo snapshot nas duas variantes.
4. Baseline instrumentado: 100 VUs, aquecimento separado, rodada curta <=5 minutos. Coletar p95/p99/RPS/erros por endpoint e global; estatísticas do pool, fila AnyIO, duração da consulta; pg_stat_activity (wait_event_type/idade), pg_locks não concedidos, deadlocks e logs SQL lentos. Amostragem idêntica em A/B; guardar métricas brutas e versão Python/dependências.
5. Somente após baseline identificar gargalo e escolher candidato. Pool/workers exigem orçamento total por processo + heartbeat + outros clientes, sem extrapolar produção. Cache exige decisão explícita de consistência/invalidação entre processos e testes de commit/rollback, corridas, horários e falhas.
6. Restaurar seed; executar candidato com exatamente a mesma carga/configuração/instrumentação. Preferir repetição A/B para identificar ruído. Comparar metas iniciais p95<=500 ms/p99<=1000 ms, erros e espera. Não declarar capacidade de produção.
7. Executar testes de manutenção no banco descartável e testes offline de middleware; preservar CORS/503, exceções superadmin/MFA, rotas abertas, horários e heartbeat. Parar apenas API/cluster próprios e remover cluster ao concluir, validando caminho absoluto antes de remoção recursiva.

## Estado

Baseline/A/B e testes integrados aguardam janela exclusiva. Preparação offline não valida desempenho nem regras transacionais reais. Python padrão sem pytest; testes offline usam interpretador/dependências já existentes da venv de bug261-deadlock, sem instalação, sem bytecode e sem cache pytest. Nenhum arquivo dessa worktree externa foi alterado.
