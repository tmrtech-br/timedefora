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
