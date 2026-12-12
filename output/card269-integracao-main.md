# Card 269 - integração de origin/main

Base integrada: d6e28f9; merge local f032f30 preserva os quatro commits revisados, sem reescrever histórico.
Conflito resolvido em HardwareH264._encode_frame: lease.software() precede reset e abertura de libx264; aviso conserva resolução, FPS e classe do erro.
resource_budget.py permanece idêntico a origin/main.

Primeira validação: 45 passed, 4 failed. Os quatro casos do orçamento usavam frame=None, incompatível com o diagnóstico de dimensões do #269.
Correção dos testes: frames simulados com dimensões válidas, preservando todas as asserções de limite, recusa e contabilização; acrescentada verificação do aviso visível.

Validação final offline (64 passed em 2.60s):

    E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -I -B -m pytest -p no:cacheprovider -o pythonpath=agent agent/tests/test_nvenc_levels.py agent/tests/test_resource_budget.py agent/tests/test_encoder_framerate.py agent/tests/test_bug0088_peer_close.py -q

Sem instalação, benchmark, NVENC real, ConsoleAgent ativo, produção, regressivo, push, PR, deploy ou reinício.
Testes de framerate usam codificação software local de frames sintéticos; testes NVENC usam mocks e orçamento usa negociação offline protegida contra rede/encoder real.
Aviso não bloqueante: pytest-asyncio sem asyncio_default_fixture_loop_scope explícito.
Riscos pendentes: revisão independente da resolução de integração, CI pelo coordenador e homologação física/SDP; NVENC level 4.2 continua bloqueado.
Arquivos herdados de #262/#268 e relatórios de isolamento entram apenas pela integração de main, sem edição adicional.
