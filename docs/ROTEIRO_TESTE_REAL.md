# Roteiro de teste real do ConsoleAgent

## Antes de começar

Confirme os modelos dos dois consoles e quais contas correspondem a cada um, usando apenas apelidos. Combine uma janela sem jogadores e sem preparações em andamento. Use o notebook na tomada e com cabo de rede. Para cada rodada, anote modelo do console, jogo, cena, duração, aparelho e rede do jogador. Guarde qualquer gravação de teste sem informações pessoais.

## A — Linha de base

1. Quando autorizar a janela, leve apenas o commit de instrumentação `a0dfca2` para produção. Ele inclui uma pequena alteração na API para encaminhar a família do aparelho. Preserve a configuração atual e mantenha as otimizações desligadas.
2. Faça 10 minutos de jogo no Safari do iPhone e repita no Chrome do Android com o mesmo console, jogo, cena e condições de rede. Observe travamentos, áudio e resposta do controle.
3. Registre upload e download do PC e reúna as linhas `video_metrics`. Use as métricas de vídeo do jogador para conferir a recepção. O FPS do agente conta quadros produzidos antes do transporte. Se a rota aparecer vazia, marque como indisponível. Nunca copie SDP, IP, credenciais ou o log inteiro para compartilhar.
4. Filme o controle e a tela do celular juntos em câmera lenta. Para cada tentativa, conte os quadros do início do pressionamento até a primeira mudança visível. Divida pelo FPS da câmera e multiplique por 1.000 para obter milissegundos. Repita com a mesma ação e relate mediana e p95 por aparelho.

### Coleta na janela autorizada

Use o Python e o py-spy do ambiente separado. Localize os PIDs do agente e da API na aba **Detalhes** do Gerenciador de Tarefas. A partir do worktree, execute os comandos abaixo substituindo os nomes entre aspas pelos seus valores. O PID da API pode ser zero se estiver desconhecido. Para encerrar o coletor antes do tempo, crie o arquivo de parada no lugar indicado. Se ele já existir, escolha outro nome.

```powershell
.\.venv-agent311\Scripts\python.exe docs/evidencias/desempenho-20261128/monitor.py coleta.jsonl parar-coleta.txt 2 25 PID_AGENTE PID_API "CAMINHO_DO_LOG_DO_AGENTE"
.\docs\evidencias\desempenho-20261128\perfil.ps1 -AgentPid PID_AGENTE -PySpy .\.venv-agent311\Scripts\py-spy.exe -OutputDirectory perfis -Seconds 60
```

Inicie o segundo comando em outro terminal durante um trecho estável. Ele amostra CPU e depois GIL, em janelas consecutivas. Compare o perfil com as threads mais ocupadas e com a coluna do próprio monitor. Revise as pilhas e as métricas antes de compartilhar. Para comparar o custo da coleta, faça um trecho equivalente com coletor e profiler parados e anote a CPU total no Gerenciador de Tarefas.

## Fase 2 — Compare uma mudança por vez

Use o branch local `desempenho-fase2`. Ele reúne as três mudanças do agente sem os commits de GPU e passthrough. Aplique cada etapa entre sessões, com autorização, e guarde a configuração anterior. Em todas as rodadas, deixe `prefer_h264` como `false`, use o mesmo iPhone, Ghost Recon Wildlands, a mesma cena e a mesma rede, e confirme H.264 no registro.

1. **Rodada 1, somente veryfast.** Use o recorte até `241e14b` e coloque `"video_h264_preset": "veryfast"`. Compare com 2,17 threads em média, p95 de 3,31 e 29,93 FPS enviados. Observe também os FPS no navegador, texto fino, imagem em movimento, som e atraso. Reprove se houver piora repetível de imagem, áudio ou latência, queda de sessão, ou ausência de ganho de CPU com qualidade equivalente. Volte o preset a `null` para repetir a base.
2. **Rodada 2, acrescente o limite de taxa.** Inclua `bc56daf` e coloque `"video_h264_limit_bitrate": true`. Compare picos nas janelas do coletor, especialmente em cenas com cortes e movimento. As janelas da instrumentação têm cerca de 10 s. Para picos de 1 s, use uma coleta de um segundo no navegador ou no transporte, identificando a fonte dos bytes. Reprove se os picos problemáticos persistirem ou se houver piora visível de nitidez, atraso, FPS ou áudio. Volte a opção para `false` e mantenha o preset aprovado.
3. **Rodada 3, acrescente CTR nativo.** Inclua `cfd9393` e coloque `"remoteplay_native_ctr": true`. Use as mesmas janelas com e sem profiler e procure por erros de decodificação, imagem corrompida e reconexões. Compare CPU e amostras com GIL com a rodada anterior. Reprove se surgirem falhas de imagem, áudio, FPS ou estabilidade, ou se o custo medido não melhorar de forma repetível. Volte a opção para `false` e mantenha as opções já aprovadas.
4. **Dois consoles.** Faça uma rodada em paralelo no mesmo processo, mantendo os aparelhos e cenas fixos. Compare com cada sessão sozinha e, se a janela permitir, repita com CTR desligado. Verifique FPS por jogador, GIL, CPU, latência, filas e isolamento. Reprove por queda, cruzamento de comandos/áudio/vídeo, atraso maior que a referência, CPU média acima de 75% ou p95 acima de 90%. O critério de FPS permanece 28 em 95% das janelas de um segundo por jogador.

A correção do player está em `9fc1f79`. Pode ser publicada sozinha e não tem opção de configuração. Para voltar, reverta somente esse commit na próxima janela de publicação.

## B — Um console com otimizações

Repita a linha de base com uma opção por vez, usando o mesmo aparelho, jogo e cena. Observe textos finos, movimento rápido, tempo de resposta, interrupções e sincronia.

| Rodada | Opção no config.json |
|---|---|
| Preferência de codec | `"prefer_h264": true`. Confira qual codec realmente saiu no log. |
| Preset por software | `"video_h264_preset": "veryfast"`, depois compare os demais presets com H.264 negociado. |
| NVENC | `"video_h264_hardware": "nvenc"`. Confira `h264_nvenc` no log. |
| QSV | `"video_h264_hardware": "qsv"`. Confira `h264_qsv` no log. |
| Repasse | `"experimental_h264_passthrough": true`. Confira `passthrough` no log e teste recuperar imagem após entrar, reconectar ou perder pacotes. |

Mantenha as demais opções da linha de base. Para um ensaio de encoder em H.264, se o navegador só priorizar VP8, use a preferência por H.264 em toda a comparação. NVENC e QSV podem voltar para software. Se acontecer, registre a troca. Para voltar à configuração anterior, use `null` no preset e no hardware e `false` nas duas opções booleanas, com a janela de manutenção autorizada.

A rota nativa pela PSN hoje aceita PS4. Se houver PS5 disponível na mesma rede, valide-o pela LAN e registre a diferença. O cenário com PS5 pela PSN fica pendente de suporte dessa rota.

## C — Dois consoles

Use um iPhone e um Android ao mesmo tempo. Confirme que cada controle afeta apenas o seu console, a imagem pertence ao jogo certo e o áudio corresponde à imagem. Reconecte apenas uma sessão e observe a outra. Se houver janela autorizada para degradar rede, afete apenas a sessão escolhida.

## D — Resistência

Repita com dois consoles em janelas de 30 minutos, 2 horas, 8 horas e 24 horas. Registre temperatura, RAM, CPU média e p95, rede, quadros entregues, quedas e reconexões. O aceite exige CPU média até 75%, p95 até 90%, pelo menos 28 FPS entregues em 95% das janelas de um segundo por jogador, zero quedas inesperadas e zero cruzamentos. A latência deve preservar a linha de base.

## E — Publicação

A publicação depende de aprovação explícita. Se houver regressão, restaure as opções anteriores ou o código anterior durante uma janela sem sessões e preparações. Ensaios com fontes gravadas são simulados e o aceite real fica limitado aos consoles efetivamente testados.
