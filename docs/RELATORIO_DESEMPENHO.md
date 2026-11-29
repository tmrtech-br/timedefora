# Relatório de desempenho do ConsoleAgent

Worktree `E:\LocadoraOnline\locaplay-desempenho`, branch `desempenho-consoles`, base `a6eed46`. O commit `a0dfca2` contém a instrumentação isolada para o portão A.

## MEDIDO

- Suíte do agente em Python 3.11.9, aiortc 1.17.0 e PyAV 18.1.1. Antes, **120 aprovados**. Depois, **128 aprovados**. Em ambos, houve um aviso de depreciação do cliente de teste Starlette. Na primeira preparação do ambiente, faltava `pytest-asyncio`. A linha de base foi refeita após instalar o plugin. O pacote legado `vgamepad` ficou fora do ambiente offline por falta de wheel. O teste WebRTC com janela usa controle falso e passou.
- Duas ofertas WebRTC falsas simultâneas via loopback entregaram duas imagens e dois sinais de áudio distintos. Cada canal aplicou apenas seus comandos. REMB de 4 Mbps resultou em alvos independentes de 1,2 e 4 Mbps. A segunda sessão continuou entregando vídeo após fechar a primeira. O ensaio usa dublês de console.
- No teste dirigido de falha do encoder, a sessão afetada passou para libx264 e a segunda preservou sua configuração QSV.
- A checagem funcional de bancada abriu VP8, libx264 veryfast, NVENC e QSV. Com quatro quadros sintéticos 720p de tom uniforme por rodada, a primeira configuração NVENC produziu dois sem flush. Com `delay=0`, os quatro saíram e foram decodificados. O QSV também produziu e decodificou quatro. Esse ensaio verificou a abertura e o caminho de empacotamento/decodificação.
- A rota da API foi exercitada com dublês de banco e do agente. Apenas a família do aparelho passou para a oferta encaminhada. A suíte completa do backend exige PostgreSQL de testes e aplica migrações, então a verificação da API foi limitada a esse ensaio.
- As medições anteriores continuam sendo a referência de carga. Uma sessão real teve 2,49 threads equivalentes em média e 3,24 no p95 durante sete minutos. A bancada anterior usou fonte sintética e taxas diferentes.

## CONFIRMADO NO CÓDIGO

- O sender recebe encoder, teto e feedback separados por sessão. O diagnóstico agora consulta um histórico de áudio independente da fila de reprodução.
- A instrumentação agrega a cada dez segundos. FPS enviado e bitrate efetivo representam quadros e payload produzidos para RTP. O navegador mede recepção separadamente. O coletor usa PIDs informados para identificar agente e API e mede a CPU do próprio processo. Consultas WMI e NVIDIA usam subprocessos.
- Presets, preferência H.264, hardware e passthrough são opt-in. O NVENC e o QSV usam NV12. O fallback local preserva RTP e retorna a libx264 com o preset escolhido, ou veryfast se nenhum foi configurado. Mudanças de bitrate de hardware acima de 10% podem recriar o contexto com intervalo mínimo de dois segundos. Uma mudança de resolução pode recriá-lo imediatamente.
- O repasse usa fila ordenada, SPS/PPS, validação conservadora do perfil/nível negociado e recuperação por IDR. Feedback PLI/FIR solicita IDR com limite por receptor. REMB insuficiente, perfil incompatível ou espera por vídeo codificado acima de dois segundos ativa recodificação para aquela trilha. A decodificação local continua ativa.
- A rota nativa PSN retorna 501 para PS5. PS5 pode participar dos testes LAN. É uma restrição do caminho de entrada, independente do encoder.
- Cada console tem runtime, laço e transporte próprios. O caminho legado de áudio via loopback captura a saída de som do PC e continua inadequado para várias sessões legadas no mesmo dispositivo de áudio. Contas PSN compartilham armazenamento com locks no processo. A pyremoteplay usa um caminho de perfis global e os locks atuais de conta e arquivo precisam de coordenação entre processos se houver mudança de arquitetura. O DPAPI continua no mesmo usuário Windows.

## Processos e admissão

| Arquitetura | Efeito a verificar |
|---|---|
| Um processo atual | Uma porta e um supervisor. Os laços de consoles são independentes. A queda do processo afeta todas as sessões. |
| Um worker por console | Permite recuperar o console isoladamente. Exige roteamento para cada worker, porta ou IPC, supervisão, medição de RAM e coordenação atômica de contas/perfis. Limites da GPU continuam compartilhados pelo PC. |
| Pool de workers | Reduz a quantidade de processos e permite limitar inscrições por worker. Uma queda afeta todos os consoles atribuídos ao worker. Exige afinidade por console e coordenação central. |

A decisão depende do perfil real ou da exigência de isolamento de falhas. Antes de multiprocessos, validar concorrência de uso de cada conta, renovação, escrita de arquivos e liberação após falha. Polling, AES, FEC, cópias, áudio e decode por GPU permanecem como candidatos condicionados ao perfil.

A agenda em `backend/app/services/scheduling.py` seleciona e bloqueia consoles e calcula ocupação por console. Proponho, após o aceite, um limite configurável por agente com mensagem **Este computador atingiu o limite de transmissões. Escolha outro horário.** O limite operacional deve contar preparação e sessões ativas e reservar CPU para fallback. Para evitar venda acima da capacidade, uma futura alteração na API deverá considerar reservas sobrepostas dos consoles com o mesmo agente, sob bloqueio transacional do agente, incluindo confirmação e realocação. A mudança exige desenho e aprovação próprios.

## ESTIMATIVA

A referência de 75% de oito threads dá 6,0 threads equivalentes, com cerca de 5,5 após a reserva hipotética de 0,5. Para quatro consoles, a média teria de ficar em até 1,38 por console. Para seis, em até 0,92. A conta anterior de 4 a 7 dependia de H.264 medium na sessão original e extrapolação linear. O diagnóstico real de codec ainda não está disponível, então a estimativa fica condicionada a essas premissas.

## NÃO VERIFICADO

- Codec por celular, FPS entregue, latência, par ICE, custo efetivo da instrumentação e do GIL, banda em ambos os sentidos e margem térmica em sessão real.
- CPU, qualidade e latência dos presets e GPUs em clipe de jogo comparável. Os scripts `bench.py` e `nvconc.py` estão preparados para uma gravação de jogo. O ensaio de concorrência registra VRAM e temperatura via NVIDIA. As métricas térmicas Intel ficam pendentes de medição própria.
- Resposta ao IDR, recuperação após perda, aderência a REMB e compatibilidade com Safari/Chrome no passthrough em sessão real.
- Capacidade de um PC com dois consoles reais. A autorização de produção e os testes de 30 minutos, 2 horas, 8 horas e 24 horas ficam nos portões seguintes. Quatro e seis permanecem metas.
