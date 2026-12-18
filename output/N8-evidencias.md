# N8 — F1.5

Sessão: 92dc112e-476b-4031-9776-45f0a97bc43b. Tarefa: task_af215a98efc6.

Configuração local nova (AgentConfig → server → WebRtcHub):
- `n8_remb_ramp_enabled`: false por padrão.
- `n8_remb_grace_seconds`: 25 segundos por padrão; intervalo válido (0, 60]. Para B720-r2 usar 60.
- `n8_remb_growth_seconds`: 2 segundos; intervalo válido (0, 30].

Só ativa com `n8_passthrough_lab_enabled` efetivo e `video_h264_passthrough_tolerant_enabled` ligados, experimento de qualidade ativo/Main e trilha codificada observada. O teto é o max_kbps efetivo da sessão, não um teto global fixo.

O episódio de banda insuficiente mantém seu início para verificar dano. Somente a persistência é adiada durante crescimento recente, até o limite da carência; crescimento contínuo não renova o episódio. Sem crescimento, prevalecem os 3 segundos originais; após carência, mais 3 segundos confirmam persistência. Perda/fila e NACK/PLI repetidos preservam o fallback imediato. Recuperação mantém 10 s estáveis, cooldown de 30 s, IDR fresco e MAX_FALLBACKS.

Patch `output/N8-remb-lab.patch`: exclusivamente ajustes 1–2 e encadeamento/configuração; não inclui os fixes locais de negociação/log nem os testes. Destinado à revisão/aplicação pelo coordenador; não aplicado em produção por este executor.

Reprodução: novo teste de oferta com dois PTs Main, primeiro max-fs=1200, falha com WebRtcUnavailable sem `and not quality_on`; passa após correção. Novos testes da política REMB falharam antes da implementação (16 falhas por ausência do método) e passaram depois.

Validação leve, sem GPU, rede externa, API/agente em execução ou porta 8000:
`$env:PYTHONPATH=(Join-Path (Get-Location) 'agent'); & E:\LocadoraOnline\_envs\ridley-311\Scripts\python.exe -m pytest agent/tests/test_h264_repasse.py agent/tests/test_card358_quality.py agent/tests/test_h264_main.py -q --tb=short`
Resultado: 203 passed em 10,22 s; após ampliar o teste de cooldown/terceiro fallback para N8 ligado/desligado, mais 4 casos passaram com `-k cooldown_and_third` (0,85 s). Negociação offline com gathering/conexão substituídos; NVENC substituído no teste de integração.

QA físico do lab e revisão independente pendentes. Sem autoaprovação, merge, deploy ou reinício.


## B720-r2 — investigação e ajuste

Fonte: bancada/n8-passthrough/rodadas/B720-r2, consultada somente para leitura. Fixture nova contém apenas 316 triplas numéricas (tempo relativo, taxa de origem, REMB), sem identificadores ou dados pessoais.

- Primeiro pacote: agent-tecnico.log.2:2155, 21:36:20 (idade da trilha ~2,422 s, a partir de IDR/pedido).
- Primeiro low: agent-tecnico.log.2:2166, `desde_inicio_ms=8953`, origem 1.318.000 e REMB 1.140.048 bps. A carência começa no episódio de low, não no início do modo.
- REMB ainda crescia: agent-tecnico.log.1:67–68, 4.003.232 → 4.071.760 bps em 41,500 → 41,719 s. Próxima amostra em 42,156 s: 4.210.080 bps. Nenhum gap de amostras maior que 454 ms no trecho selecionado.
- Fallback em agent-tecnico.log.1:69: duração do modo 41,953 s. A aritmética é exata: início low 8,953 + carência 30 + persistência 3 = 41,953. O último crescimento tinha 234 ms; growth_seconds=2 não explica a queda. O timer foi vencido no caminho `_check_bandwidth` chamado pelo recv entre duas amostras REMB.
- Primeiro low=false posterior: agent-tecnico.log.1:111, 49,375 s, origem 8.397.558 e REMB 7.334.528 bps (margem de banda 1,15). Primeiro REMB acima da origem: linha 124, 51,297 s, origem 8.465.552 e REMB 8.514.240 bps.

Ajuste: aceitar `n8_remb_grace_seconds` em (0, 60], preservando default 25 e growth em (0, 30], default 2. O lab precisa configurar explicitamente `n8_remb_grace_seconds=60`, `n8_remb_growth_seconds=2`, `n8_remb_ramp_enabled=true`, além dos gates N8/tolerância anteriores. Manter 30 conserva a queda reproduzida; não há extensão silenciosa. Mover o início da carência para início do modo/primeiro pacote encurtaria a proteção, por isso foi mantido o início do episódio insuficiente.

A carência de 60 segue limitada: crescimento indefinido acaba em fallback aos 63 s de low; perda/fila e NACK/PLI repetidos causam fallback imediato mesmo após 30 s. REMB parado e flag OFF seguem os caminhos anteriores. Novo log `causa=remb_carencia` registra episódio/crescimento/persistência/carência/dano apenas quando a política N8 dispara fallback, para distinguir os próximos resultados sem inferências.

Reprodução nova antes da correção: replay com 30 reproduziu o disparo e 12 casos de carência estendida falharam porque o teto anterior rejeitava 60. Depois: 230 testes leves passaram em 4,54 s no comando acima, incluindo replay com 30 (queda em 41,953), replay com 60 (sem queda nas 316 amostras até 73,812), dano após 45 s, teto de 60, validação de config, cooldown/MAX_FALLBACKS e negociação.

`N8-remb-lab.patch` atualizado é CUMULATIVO desde a base original do PR, só ajustes REMB, sem os fixes de negociação/log do servidor. `N8-remb-B720-r2-incremental.patch` contém só esta revisão sobre 3488f169 e é o indicado para o lab que já recebeu o patch anterior. Nenhum patch foi aplicado pelo executor fora do worktree.

Limite da evidência: replay usa as medições capturadas; a evolução real do REMB sem fallback e o freeze do navegador precisam de nova rodada física. JitterBufferDelay já crescia antes da transição, portanto não é demonstrado que eliminar esse fallback resolva o acúmulo do jitter buffer. CI anterior teve falha de pull do registry conforme diagnóstico do coordenador; não alterado nem contornado por este executor.
