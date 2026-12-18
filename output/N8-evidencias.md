# N8 — F1.5

Sessão: 92dc112e-476b-4031-9776-45f0a97bc43b. Tarefa: task_af215a98efc6.

Configuração local nova (AgentConfig → server → WebRtcHub):
- `n8_remb_ramp_enabled`: false por padrão.
- `n8_remb_grace_seconds`: 25 segundos; intervalo válido (0, 30].
- `n8_remb_growth_seconds`: 2 segundos; intervalo válido (0, 30].

Só ativa com `n8_passthrough_lab_enabled` efetivo e `video_h264_passthrough_tolerant_enabled` ligados, experimento de qualidade ativo/Main e trilha codificada observada. O teto é o max_kbps efetivo da sessão, não um teto global fixo.

O episódio de banda insuficiente mantém seu início para verificar dano. Somente a persistência é adiada durante crescimento recente, até o limite da carência; crescimento contínuo não renova o episódio. Sem crescimento, prevalecem os 3 segundos originais; após carência, mais 3 segundos confirmam persistência. Perda/fila e NACK/PLI repetidos preservam o fallback imediato. Recuperação mantém 10 s estáveis, cooldown de 30 s, IDR fresco e MAX_FALLBACKS.

Patch `output/N8-remb-lab.patch`: exclusivamente ajustes 1–2 e encadeamento/configuração; não inclui os fixes locais de negociação/log nem os testes. Destinado à revisão/aplicação pelo coordenador; não aplicado em produção por este executor.

Reprodução: novo teste de oferta com dois PTs Main, primeiro max-fs=1200, falha com WebRtcUnavailable sem `and not quality_on`; passa após correção. Novos testes da política REMB falharam antes da implementação (16 falhas por ausência do método) e passaram depois.

Validação leve, sem GPU, rede externa, API/agente em execução ou porta 8000:
`$env:PYTHONPATH=(Join-Path (Get-Location) 'agent'); & E:\LocadoraOnline\_envs\ridley-311\Scripts\python.exe -m pytest agent/tests/test_h264_repasse.py agent/tests/test_card358_quality.py agent/tests/test_h264_main.py -q --tb=short`
Resultado: 203 passed em 10,22 s; após ampliar o teste de cooldown/terceiro fallback para N8 ligado/desligado, mais 4 casos passaram com `-k cooldown_and_third` (0,85 s). Negociação offline com gathering/conexão substituídos; NVENC substituído no teste de integração.

QA físico do lab e revisão independente pendentes. Sem autoaprovação, merge, deploy ou reinício.
