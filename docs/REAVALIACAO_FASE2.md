# Reavaliação da fase 2

1. **Concordo com ressalvas. MEDIDO:** a diferença no recorte é 1,30 thread. iPhone negociou H.264 e desktop VP8. **Sem prova** de que o codec explica toda a diferença. Compare o mesmo vídeo de jogo, 720p30, mesmo bitrate-alvo, em ordem alternada, mantendo navegador, rede e host constantes. Para isolar o encoder puro, repita offline com o mesmo clipe.
2. **Discordo.** 0,87 thread é o total de uma sessão VP8 específica. Isso limita o custo absoluto dessa sessão, mas não identifica o restante após descontar vídeo, nem seu peso em concorrência.
3. **Sem prova.** 0,39 e 0,42 são taxas estimadas de amostras com GIL em duas janelas distintas. A soma linear é uma hipótese. Meça um e dois consoles simultâneos no mesmo processo, com e sem CTR nativo, comparando GIL, filas, CPU por thread, FPS entregue e latência. Só compare com workers se houver saturação acompanhada de degradação.
4. **Concordo. MEDIDO:** montagem do contador domina as amostras com GIL nos dois perfis. Multiplicar 59,1% por 0,39 e 65% por 0,42 dá cerca de 0,23 e 0,27. A redução real depende do custo substituto e da concorrência. A bancada anterior e o perfil medem grandezas diferentes.
5. **Concordo com a lacuna no código. Sem prova da causa de cada pico.** O libx264 atual usa taxa-alvo sem VBV explícito. Os 12,63 e 7,44 Mbps ocorreram às 23:06:10 e 23:06:20, antes da reconexão das 23:07:31. Houve outros quatro excessos a partir de 23:13:19. As janelas somam payload RTP produzido, sem identificar IDR ou PLI. O experimento com cena e IDR controlados testa a hipótese.
6. **Concordo.** Pilhas Python podem identificar a chamada nativa, como `Vp8Encoder.encode`, sem contabilizar todas as threads do codec. Use CPU por thread e amostragem nativa para atribuir o tempo.
7. **Sem prova. ESTIMATIVA:** 5,5 ÷ 2,17 = 2,53. É uma conta de média de CPU com reserva hipotética. Capacidade, GIL, picos, rede e estabilidade requerem sessões concorrentes. Quatro e cinco continuam hipóteses.

**MEDIDO.** O rótulo `med` no resumo de vídeo representa média aritmética nesses campos. Recalculei diretamente os registros. FPS iPhone teve média 29,93 e mediana 30,00. Bitrate médio foi 3,533 Mbps, mediana 3,554. O valor 14,86 ms é a média dos p95 das janelas, com mediana 16,35 ms. Ele não equivale ao p95 de todos os quadros. 26,04 FPS é mínimo de uma janela de ~10 s e não comprova o critério em janelas de 1 s no navegador. No recorte do iPhone a média foi 2,171 threads e a mediana 2,11. No desktop foram 0,874 e 0,87. Os recortes excluem partes da transmissão e devem ser identificados ao comparar. As amostras de CPU total incluem o coletor e o restante do PC.

**CONFIRMADO NO CÓDIGO.** `AVHandler.process_packet` abriga tanto retirada da fila e espera de 100 µs quando vazia quanto decrypt e encaminhamento quando há pacote. Pilhas com folha em `av.py:91` apontam para a linha da espera e não devem ser somadas como trabalho de decrypt. Em asyncio, IOCP `_poll` também inclui espera. `recvfrom`, `sendto`, callbacks e `_write_to_self` indicam atividade e travessias de thread, mas as amostras não mostram quais despertares são evitáveis. Conte despertares, tempo de fila e pacotes por notificação antes de mudar o laço.

**Ordem.** Validar recorte de software, testar VBV em bancada, comparar CTR nativo e referência, corrigir o player em commit independente. Em console, testar uma mudança por vez e medir dois consoles antes de decidir sobre workers. Android, latência controle–imagem, causa da queda e ganho real seguem **NÃO VERIFICADOS**.

## Resultados offline

**MEDIDO.** VBV a 4 Mbps, 720p30, 330 quadros sintéticos com cortes, deslocamento e IDRs forçados. As janelas foram deslizantes, calculadas pelo tempo do vídeo.

| libx264 | Pico 1 s | Pico 10 s | Maior IDR |
|---|---:|---:|---:|
| Sem VBV | 35,467 Mbps | 5,733 Mbps | 1.977,62 kB |
| Com VBV | 5,204 Mbps | 4,056 Mbps | 248,23 kB |

O teste mostra que a configuração permite rajadas e que o VBV as limita. Um IDR pode continuar acima da taxa instantânea. Escolhi buffer de meia duração de segundo à taxa-alvo, para reduzir o orçamento de rajada preservando margem para quadros-chave e cortes. VBV modela o débito do encoder e não insere por si só uma espera de meio segundo no player. O software mantém recriação para diferenças superiores a 10%, evitando reabertura por oscilações pequenas. Qualidade e atraso em jogo seguem **NÃO VERIFICADOS**.

**MEDIDO.** CTR a 5,2 Mbps por fluxo, 1.400 bytes por pacote, quatro segundos por rodada. CPU é a soma das threads de trabalho dividida pela duração. O py-spy contou pilhas com a função do worker a 199 Hz, incluindo custo do laço e do agendamento. Leituras curtas e concorrência no host limitam a precisão.

| Implementação | CPU 1 fluxo | CPU 2 fluxos | Amostras GIL, 1 / 2 fluxos |
|---|---:|---:|---:|
| Referência | 0,098 | 0,168 | 219 / 211 |
| CTR nativo | 0,066 | 0,074 | 184 / 204 |
| ECB reutilizado por thread + blocos Python | 0,031 | 0,109 | 167 / 186 |

O ECB reutilizado teve menos amostras com GIL nessa bancada, mas mantém a montagem de blocos em Python e precisa de armazenamento da cifra por thread. Escolhi o CTR nativo por custo de CPU no ensaio de dois fluxos e pela implementação sem cache compartilhado. A equivalência passou com 2.845 casos, incluindo tamanhos de 0 a 1.500, todos os alinhamentos, offsets grandes, virada do contador e chamadas fora de ordem em duas threads. As medições não demonstram redução de GIL em console real. ECDH, GMAC e envio mantêm o caminho anterior.

**NÃO VERIFICADO.** Não encontrei gravação de jogo no workspace para comparar medium, veryfast e superfast por CPU, qualidade e latência. A fonte sintética foi usada apenas para provocar rajadas de bitrate.

## Entrega e retorno

| Item | Branch completo | Recorte a partir da produção instrumentada | Retorno |
|---|---|---|---|
| Preset | `bf2005b`, `bc66e47`, `a2efcf7` | `bf2005b`, `bc66e47`, `241e14b` | `video_h264_preset: null`. Mantenha `prefer_h264: false`. |
| VBV | `d8ea735`, após a adaptação de encoder | `bc56daf` após o recorte do preset | `video_h264_limit_bitrate: false`. O VBV também funciona com o preset desligado e, no branch completo, no fallback libx264. |
| CTR | `66ae149` | `cfd9393` após o VBV na sequência testada | `remoteplay_native_ctr: false`. CTR independe do codec e do VBV na execução. |
| Player | `9fc1f79` | O mesmo commit pode sair sozinho | Reverta o commit. |

**MEDIDO.** Suíte do agente com 125 aprovados no recorte até o preset, 127 no recorte com VBV e CTR e 131 no branch completo. TypeScript sem erros. Playwright passou em WebKit com iPhone 13, Chromium com Pixel 7 e Chromium desktop. Os testes mediram a posição do aviso em relação ao cronômetro e vídeo e checaram interseções entre botões na paisagem. Chromium exercitou dois toques simultâneos. WebKit exercitou o toque simples. As capturas, feitas com sessão e mídia substituídas por dublês, estão em `frontend/test-results/player-layout-before` e `frontend/test-results/player-layout-after`. A execução de regressão no WebKit acusou a sobreposição antes da correção.

O controle virtual fica reservado à tela cheia em paisagem em aparelhos de toque. O aviso de rotação no modo de tela cheia em retrato ocupa uma linha própria. A dica do mouse segue a capacidade de ponteiro do navegador. A validação em celulares físicos continua **NÃO VERIFICADA**. O backend ficou fora deste conjunto de mudanças.
