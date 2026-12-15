# Card #358 — viabilidade e experimento de qualidade de imagem

15/12/2026. Fase 1: bancada offline na máquina do agente e implementação opt-in.
**Nada foi habilitado em produção. Não há homologação visual, de rede ou de latência de entrada.**
**Ativação gradual: UM console por vez**, em janela sem jogadores. Cinco contextos 1080p30 tiveram encode
p95 de até **70 ms** nesta GTX 1650; throughput médio não garante prazo nem autoriza ativar cinco consoles.
O bloqueio de ambiente do relatório preliminar foi superado com o Python existente do agente;
aquele relatório descreve apenas a tentativa inicial.

## 1. Viabilidade medida na GTX 1650

Python do agente: `%LOCALAPPDATA%\Timedefora\agent-venv\Scripts\python.exe`, Python 3.11.9,
PyAV 18.1.1, libavcodec 62.28.103. NVIDIA GeForce GTX 1650, driver **621.47**, 4 GiB.
O encoder `h264_nvenc` foi efetivamente aberto e produziu H.264 decodificável. FFmpeg CLI não foi necessário.
Não foi instalado nada no ambiente do agente ou em produção. pytest foi instalado somente em venv de `%TEMP%`.
Telemetria inicial: **normal, zero sessões de jogadores**. O script monitora logs/sockets/processos do agente
durante a bancada e interrompe ao detectar jogador, falha de coleta ou GPU >=85 °C.

### Perfis e níveis realmente produzidos

`card358_nvenc_profiles.json`: 60 combinações; 39 aceitas, com SPS e PPS conferidos e três quadros
decodificados por combinação. Baseline produziu Constrained Baseline (42c0), Main 4d40 e High 6400.
O bit `entropy_coding_mode_flag` do PPS confirmou **CABAC em Main/High**, desativado em Baseline.
`card358_nvenc_product.json` também abre a classe final `QualityNVENC` do produto em Baseline/Main/High,
720p60 e 1080p30: seis casos, cinco quadros decodificados em cada, encoder `h264_nvenc`, SPS/PPS válidos,
uma abertura e nenhuma recriação. Confirma o caminho do produto, além das opções testadas diretamente no PyAV.

| Origem sintética | 3.1 | 3.2 | 4.0 | 4.1 | 4.2 |
|---|---|---|---|---|---|
| 720p30 | aceito | aceito | aceito | aceito | aceito |
| 720p60 | rejeitado | aceito | aceito | aceito | aceito |
| 1080p30 | rejeitado | rejeitado | aceito | aceito | aceito |
| 1080p60 | rejeitado | rejeitado | rejeitado | rejeitado | aceito |

A tabela vale para os três perfis testados. Rejeições são coerentes com limites de macroblocos do nível.
**1080p60 é possível no hardware, mas continua bloqueado no produto**: exige level 4.2, negociação e
receptores ainda não homologados. O pedido PS5/PSN existente em 1080p é de 30 fps.

### Contextos simultâneos e capacidade bruta

`card358_nvenc_offline.json`: N contextos abertos **ao mesmo tempo**, N workers, 5 s por caso,
8 Mbps, Main/p5/AQ/VBV 1 s. O `nvidia-smi` também observou 5 sessões NVENC simultâneas.
O menor fps entre workers e o maior p95 por worker foram:

| Formato | N | Menor fps | Maior encode p95 (ms) |
|---|---:|---:|---:|
| 720p60 | 1 / 2 / 3 / 5 | 267,1 / 295,4 / 216,2 / 116,9 | 14,43 / 3,28 / 3,75 / 23,17 |
| 1080p30 | 1 / 2 / 3 / 5 | 167,8 / 172,7 / 112,0 / 58,3 | 15,75 / 7,69 / 15,11 / 70,12 |
| 1080p60 | 1 / 2 / 3 / 5 | 165,5 / 163,3 / 105,3 / 71,4 | 18,28 / 15,48 / 28,05 / 36,08 |

Limite provado: **pelo menos 5 contextos**, não o limite máximo do driver. Maior média de throughput
não garante prazo por quadro: há p95 acima de 16,7/33,3 ms em algumas cargas. É microbenchmark sem pacing,
com origem sintética NV12 pré-gerada; não inclui decode, RTP, rede ou disputa do event loop de várias sessões.
Nesta execução: GPU do host até 31%, NVENC até 72%, CPU do host até 65,5%, temperatura até 68,5 °C.
As séries CPU/GPU/NVENC/VRAM e CPU por worker/processo estão no JSON; GPU é compartilhada pelo host.

### Decode software de 1080p

Três execuções por cadência, clipe sintético H.264 Main a 10 Mbps:

| Formato | Throughput decode | CPU de 1 núcleo, projetada na cadência nominal |
|---|---:|---:|
| 1080p30 | 78,7–409,9 fps | 7,0–42,2% |
| 1080p60 | 457,4–485,0 fps | 11,7–13,3% |

São tempos/CPU do processo, incluindo threads nativas e possível coleta concorrente; o outlier foi preservado.
Máquina de 8 CPUs lógicas: dividir por 8 para estimativa de percentual do host. Textura, movimento e
conteúdo real do PS5 podem custar mais. Não extrapolar esses números para cinco PS5 reais.

## 2. Por que 10 Mbps não deve virar recomendação

Owner: a 6 Mbps, PC 60 fps e 5.830 kbps sem travar; 720p ampliado só 1,19× e ainda muito inferior ao console.
Celular: 30 fps, 6.047 kbps, 178 pacotes perdidos, 4 freezes. A 10 Mbps, a experiência piorou.
Escala sozinha não explica. O fluxo atual decodifica o H.264 do PS5 e o recomprime em Baseline.

### Um encoder isolado, caps 4/6/8/10 Mbps

Origem 720p60, sem rede, sem descarte implementado pelo benchmark. `over_frame_budget` registra
chamadas acima de 16,7 ms; não equivale a pacote perdido ou frame descartado pelo navegador.

| Perfil | Cap Mbps | Throughput fps | Encode p95 ms | Chamadas acima do prazo |
|---|---:|---:|---:|---:|
| Baseline/p4/VBV 0,5 s | 4 / 6 / 8 / 10 | 444,7 / 356,8 / 380,5 / 411,8 | 2,34 / 14,28 / 2,62 / 2,40 | 29 / 38 / 36 / 30 |
| Main/p5/AQ/VBV 1 s | 4 / 6 / 8 / 10 | 281,1 / 301,3 / 324,8 / 264,2 | 14,53 / 14,01 / 3,23 / 14,73 | 38 / 38 / 29 / 45 |

Não apareceu um colapso de capacidade do encode isolado ao passar de 6 para 10 Mbps.
Contudo, o maior pacote codificado Baseline passou de **262.606 para 328.028 bytes**; é um acesso H.264,
que vira muitos pacotes RTP, não um datagrama de 328 KB. Rajadas maiores, REMB, reenvios, jitter e
ausência de pacing são candidatos a investigar na sessão real, não causas já demonstradas.

### Pipeline decodifica → converte → NVENC, relógio 60 fps

`card358_pipeline_offline.json`: 5 s por caso, fonte Main 720p60/10 Mbps. Saltos descartam apenas frames
já decodificados atrasados, preservando referências H.264; são descartes **da bancada**, não getStats real.

| Caminho | Caps Mbps | FPS efetivo | Frames descartados por atraso | Decode p95 ms | Encode p95 ms |
|---|---|---|---|---|---|
| Legado | 4 / 6 / 8 / 10 | 35,1 / 43,3 / 34,9 / 40,7 | 125 / 84 / 126 / 95 | 19,7 / 18,6 / 29,9 / 31,0 | 4,13 / 5,56 / 5,50 / 5,14 |
| Experimental | 4 / 6 / 8 / 10 | 35,3 / 40,8 / 35,9 / 40,8 | 124 / 95 / 121 / 96 | 29,4 / 24,6 / 19,2 / 19,2 | 5,74 / 4,94 / 7,10 / 6,39 |

CPU do processo ficou entre 50,8 e 66,6% de um núcleo no legado e 54,0–64,8% no experimento.
A passagem por decode/relógio teve atrasos que o teste só de NVENC não mostra. O teste é serial,
usa relógio/scheduler Windows e textura sintética: não reproduz o pipeline assíncrono completo nem
demonstra que a origem real sustenta só esses fps. Não há piora monotônica com bitrate nos resultados.
**Não subir cap sozinho em produção; testar perfil/estabilidade inicialmente mantendo o teto explícito de 6 Mbps.**

### Um parâmetro por vez

`card358_nvenc_tuning.json`, carga idêntica 720p60/6 Mbps:

| Passo | FPS bruto | Encode p95 ms |
|---|---:|---:|
| Baseline, p4, VBV 0,5 s, sem AQ | 413,8 | 2,41 |
| Apenas Main/CABAC | 415,1 | 2,61 |
| Depois VBV 1 s | 413,0 | 2,66 |
| Depois AQ | 311,4 | 14,67 |
| Depois p5 | 319,4 | 3,32 |

Microbenchmark sequencial de 5 s: não usar variações de p95 como prova de causalidade ou de melhora visual.
AQ custou throughput nesta textura; continua muito acima de 60 fps em uma sessão isolada.

### REMB: evitar reopen não basta

`card358_nvenc_rate_policy.json` verifica o encoder real do produto e decodifica todos os frames.
A alteração direta de `CodecContext.bit_rate` mudou o bitrate efetivo, **sem reabrir o contexto**, porém
o FFmpeg/NVENC inseriu IDR em cada reconfiguração. Não prometer zero IDR só por retirar `reset()`.
O experimento aplica **histerese de 20% e intervalo mínimo de 10 s**, mantendo redução imediata quando
o alvo cai para menos da metade da taxa aplicada. PLI e mudanças reais de resolução/fps mantêm a recuperação.
**Quedas moderadas, por exemplo 8 → 5 Mbps (−37,5%), podem esperar até 10 s** e causar perda/freeze
durante a espera, especialmente no celular. A revisão não alterou essa política: medir no A/B antes de expandir.
Oscilações pequenas deixam de reconfigurar; mudanças efetivamente aplicadas ainda podem gerar IDR do driver,
além dos IDRs periódicos do GOP original. O JSON distingue IDRs do bitstream e IDRs forçados pela aplicação.

## 3. Implementação e flags locais

Nova opção **por console**, apenas no JSON local do agente:

```json
{
  "consoles": {
    "PS5-TDF-0001": {
      "video_quality_experiment": {
        "enabled": true,
        "mode": "encode",
        "profile": "main",
        "source_resolution": "inherit",
        "preset": "p5",
        "vbv_seconds": 1,
        "spatial_aq": true,
        "stabilize_remb": true,
        "max_kbps": 8000,
        "direct_floor_kbps": 4000
      }
    }
  }
}
```

**Exemplo para o coordenador/owner; não foi aplicado.** Ausência da chave ou `enabled:false` preserva o caminho
original, inclusive 1080p por software. Flags não entram pela oferta do jogador. Configuração inválida é recusada.
Somente o coordenador aplica/recarrega a configuração em janela autorizada, preservando as demais chaves do console.
Desligar/remover a chave e reconectar reverte. O executor não reinicia API/ConsoleAgent.

- `mode=encode`: NVENC preferencial, Main/CABAC ou High/CABAC. Se NVENC não abrir, atingir limite de sessões
  ou falhar ao codificar, o sender daquele console recua para o encoder existente **libx264**, com log explícito
  `quality_experiment_nvenc_failed ... acao=fallback_libx264`. Mantém perfil negociado, level 4.0, teto da sessão
  e força quadro-chave para recuperação; não tenta reabrir NVENC a cada quadro. Usa o preset software local
  (ou `medium`). Não altera os outros consoles. Conferir **encoder efetivo**, pois 1080p pode passar a software
  nessa degradação, com maior custo de CPU. Quando há orçamento de recursos configurado, a reserva software
  deve ser aceita antes de abrir libx264; não contorna recusas de orçamento, SDP incompatível ou level 4.2.
- `profile=main` é a primeira comparação; `high` só aceita High normal compatível (6400), não trata
  Constrained High (640c) como equivalente. Baseline é opção de controle do experimento. Sem SDP compatível,
  a negociação experimental é recusada com instrução de desligar a flag; nenhum global de aiortc é alterado.
- `source_resolution=inherit` mantém o pedido atual; `1080p` pede **1080p30/very_high (15 Mbps)** via PSN
  só para esse console. A flag legada global continua intacta. Pedido não é evidência de entrega real.
- `mode=passthrough`: habilita também repasse de 1080p, reaproveitando buffer/validação de SPS e feedback.
  Se o teto explícito não comportar o pedido de origem (10 Mbps em 720p, 15 em 1080p), inicia em fallback
  NVENC; REMB do repasse também é limitado ao teto da sessão. A estimativa inicial é conservadora.
  Usa negociação por conexão; perfil/nível da origem incompatíveis, perda ou banda insuficiente podem
  ativar recodificação NVENC. Verificar encoder efetivo, não apenas a flag. Origem Main exige negociação Main;
  não se pode transformar Main em High apenas alterando SDP. Repasse elimina a segunda compressão, mas o
  receiver atual ainda decodifica a origem para observação/fallback: **não elimina o custo de decode**.
- `max_kbps` disponibiliza cap >=8 Mbps para 720p60/1080p30; 720p30 limita a 6 Mbps e o cap acompanha
  a cadência real do encoder. **Teto explícito de sessão/painel menor continua
  soberano**; o valor de 8 Mbps não é piso nem recomendação automática. Para comparar só perfil, conservar 6 Mbps
  no pedido da sessão. Cap maior exige nova rodada, observando perdas/freezes/upload.
- Piso direto é limitado pelo cap e só vale com RR recente sem perda, RTT válido <=20 ms e ICE direto.
  TURN, silêncio >3 s, RTT desconhecido, perda e NACK/PLI/FIR suspendem o piso. Pode ser desligado com `0`.
- Preset, AQ, perfil, estabilização e piso são ajustáveis separadamente; VBV experimental deve ser >=1 s.
  B-frames, lookahead, tune `ull`, controles, RTT probes e cadência de input não foram alterados.

Com a flag ligada, reutiliza-se o coletor de performance por sessão: CPU, filas, decode/encode, rede e
`control_internal` (latência interna de despacho de entrada). `quality_experiment_host` registra GPU/NVENC/VRAM
associados à mesma `sessao_opaca`; métricas de host são compartilhadas, não custo exclusivo daquele jogador.
`input_to_photon_ms` permanece nulo: exige captura externa. Não apresentar latência interna como latência total.

## 4. Parte B e comparação com #353/HDMI

Owner liberou uma janela física com aviso prévio; o preflight encontrou somente vínculo Cloud na configuração,
sem os campos de autorização PSN local. O contrato backend exigiria lease real; emitir/renovar/liberar lease
escreve no banco. O coordenador **cancelou a bancada PSN** para preservar a proibição de escrita e orientou
medição pelo owner numa sessão normal pelo painel do #353. Nenhuma conexão foi aberta nem botão enviado.
Não foi mantido um script alternativo de conexão nem alterado o fluxo de autenticação/retentativas.

Na sessão normal, registrar dimensões efetivas, cadência contada por frames recebidos, bitrate real de origem,
perfil, decode p95 e CPU/GPU por janela. Não confundir `receiver.source_fps` declarado com fps contado nem
`very_high` com bitrate real. O helper existente pode recuar a 720p se 1080p for recusado; o diagnóstico deve
confirmar **1920×1080 efetivo**. Esse resultado permanece **pendente de medição do owner**.

Protocolo A/B do owner, uma mudança por rodada e mesmo jogo/cena em movimento:

1. Repetir #353: PC e celular, mesma rede, 5 min cada, teto explícito 6 Mbps. `?diagvideo=1`/diagnóstico já
   existente: origem/exibição/escala, codec/profile-level-id, fps, kbps, perdas, freezes, dropped frames,
   jitter/RTT e contador de IDRs/encoder recreations. Exportar métricas sem dados pessoais.
2. Comparar Main/CABAC mantendo resolução/cap; depois VBV, AQ e p5, e separadamente estabilização/piso.
   Para controle: perfil Baseline, p4, AQ false, `stabilize_remb=false`, piso 0. A bancada acima inclui
   a caracterização do VBV legado 0,5 s; o modo experimental valida VBV >=1 s.
3. Só então origem 1080p30 por NVENC e depois passthrough Main, conferindo codec/encoder efetivos.
   Upload e banda precisam comportar o fluxo de origem; cap 8 não garante repasse de uma origem de 15 Mbps.
4. Caps 4/6/8/10 em rodadas distintas, voltar imediatamente a 6 se perdas/freezes/latência piorarem.
   Não avaliar nitidez de um quadro parado como qualidade em movimento.
5. Capturar HDMI e o frame exibido no navegador no mesmo trecho, SDR, resolução comparável; alinhar
   temporalmente antes de SSIM/VMAF. Sem captura HDMI local disponível, essa comparação está pendente.
6. Registrar CPU/GPU/NVENC, decode/encode, IDRs/min e latência de entrada interna por sessão. Input-to-photon
   exige observação/câmera externa PC e celular; não foi medido por esta bancada sem controles reais.

## 5. Validação e limites

- Testes próprios demonstrados antes da implementação: **8 falhas e 13 aprovações**, por ausência do novo
  encoder/negociação. Validação inicial: **224 aprovados**, incluindo as regressões de espectadores #347
  após atualizar a branch com `main` (`1a749fc5`).
- Revisão independente: sete casos novos de indisponibilidade/limite NVENC e falha dupla falhavam antes da
  correção; depois, **233 testes afetados aprovados**, incluindo esses casos, isolamento por sender, SPS e
  decode reais do fallback Baseline/Main/High 1080p30, reserva antes de software, orçamento recusado e
  bloqueio de level 4.2. Software é o `PresetH264/libx264` existente; o primeiro quadro de recuperação é IDR.
  O fallback pode aumentar CPU/latência e não homologa ativação simultânea: **ligar um console por vez**.
- Suíte completa do agente no Windows: **3300 aprovados, 35 falhas, 1 erro, 10 skips**. Todas as 36 ocorrências
  de falha/erro foram reproduzidas no código-base inalterado `d9b1c9ad`, combinando execução completa e
  confirmação isolada. Incluem dependências backend ausentes (`argon2`/`psycopg`), OCR, timers e cleanup.
  O caso de controle em tempo real também falhou isoladamente na base (232/256) e no trabalho (248/256).
  Nenhum teste foi removido/afrouxado. Artefatos locais: `output/card358-*.xml` e logs correspondentes.
- Cópia de base rastreada foi extraída apenas em `output/card358-baseline` do worktree; não houve troca de
  branch, escrita ou teste no checkout de produção. Erros adicionais de inventário nessa cópia incompleta
  não foram atribuídos ao produto. A CI Linux completa ainda precisa ser confirmada no PR.
- Sem VMAF/SSIM real, medição física de input, sustentação prolongada de cinco PS5, upload real ou perda/jitter
  reproduzidos. Não afirmar equivalência ao console, correção das travadas a 10 Mbps ou homologação mobile.
- Escopo técnico: novo `video_quality.py`, configuração local, conexão do servidor/SDP/encoder WebRTC;
  reaproveitados `perf_diagnostics`, buffer H.264 e telemetria existentes. Sobrepõe temas dos cards #269/#271
  apenas sob flag; o coordenador deve considerar conflitos. Sem banco, deploy, alteração de workflow ou merge.

### Reproduzir a bancada offline

```powershell
$benchPython = "$env:LOCALAPPDATA\Timedefora\agent-venv\Scripts\python.exe"
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_nvenc_profiles.json --phase matrix
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_nvenc_product.json --phase product
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_nvenc_offline.json --seconds 5
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_nvenc_tuning.json --phase tuning --seconds 5
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_nvenc_rate_policy.json --phase policy
& $benchPython tools/bench_card358_nvenc.py --output reports/card358_pipeline_offline.json --phase pipeline --seconds 5
```

Executar apenas em janela sem jogadores, telemetria normal. Os JSONs preservam tempos e limites da execução;
hardware/scheduler compartilhados impedem reprodutibilidade numérica exata. Mudanças posteriores de script
ou encoder podem alterar hashes e dados; cada artefato registra a versão/instante utilizados.

Comandos de testes (venv temporário com pytest; apenas reutiliza bibliotecas já instaladas do agente):

```powershell
$env:PYTHONPATH = "agent;$env:LOCALAPPDATA\Timedefora\agent-venv\Lib\site-packages"
& "$env:TEMP\card358-tests\Scripts\python.exe" -m pytest -q agent/tests/test_card358_quality.py agent/tests/test_ps5_h264_browser.py agent/tests/test_ps5_psn_1080p.py agent/tests/test_h264_main.py agent/tests/test_nvenc_levels.py agent/tests/test_encoder_framerate.py agent/tests/test_h264_repasse.py agent/tests/test_card353_agent_video_measurement.py agent/tests/test_card347_spectator.py --tb=short --junitxml=output/card358-after-rebase.xml
# 233 passed após correção da revisão independente (output/card358-review-affected.xml)
$env:PYTHONPATH = "agent;backend;$env:LOCALAPPDATA\Timedefora\agent-venv\Lib\site-packages"
& "$env:TEMP\card358-tests\Scripts\python.exe" -m pytest -q agent/tests --tb=short --junitxml=output/card358-agent-tests.xml
# 3300 passed, 35 failed, 1 error, 10 skipped (comparados com a base inalterada)
```
