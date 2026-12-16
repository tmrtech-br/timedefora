# A/B da amostragem de GPU do experimento

Hipótese: a consulta periódica `nvidia-smi` pode contribuir para o hitch de
aproximadamente 10 s, mesmo após zerar as perdas na fila UDP. Este opt-out
permite isolar essa variável; não comprova a causa da travada.

No bloco local `consoles.<UUID>.video_quality_experiment` existente, adicionar
`"host_sampling": false`, preservando as demais opções e `enabled: true`.
Exemplo ilustrativo, não aplicado a configuração real:

```json
{"consoles":{"UUID":{"video_quality_experiment":{"enabled":true,"host_sampling":false}}}}
```

Somente booleanos são aceitos. Ausente/true mantém o comportamento atual:
inicia `quality_host_task` quando o experimento e o coletor estão disponíveis,
faz a primeira consulta e repete após 10 s. False não cria essa tarefa nem
executa o `nvidia-smi` desse caminho; registra uma vez por negociação elegível
`quality_host_sampling aplicado=false`. Valor não booleano é ignorado, conserva
true e emite WARNING apenas `host_sampling`, sem valor ou identificador.
As outras opções, coleta de performance, filas, encoder e IDR permanecem iguais.

Rollback: remover a chave ou definir true. O arquivo é carregado ao iniciar o
agente; qualquer reinício ou nova sessão física cabe ao fluxo autorizado do
coordenador/owner. Nenhum serviço ou configuração foi alterado neste trabalho.

A/B pendente ao coordenador: três sessões com true e três com false, mesma
cena/rota/resolução/FPS/teto e duração útil de 60–90 s, uma sessão por vez.
Manter o mesmo tamanho de fila e todos os demais diagnósticos. Confirmar o log
off e ausência de `quality_experiment_host` para a sessão false; não confundir
logs de outras sessões/processos. Registrar horários dos engasgos percebidos
pelo owner e comparar por janela `frames_repeated`/`frames_discarded`, AU
incompleta, drops e duração do coletor. Menos hitch repetidamente com false
reforça a hipótese; zero perdas de AU não demonstra ausência de pausa visual.

Validação offline: antes do ajuste, 14 testes novos falharam e um passou;
depois, 131 testes de amostragem, qualidade, negociação e rampa passaram.
Negociação usa SDP sintético, subprocesso mockado e rede bloqueada; não foi
executada consulta real à GPU ou sessão física. `git diff --check` limpo.
