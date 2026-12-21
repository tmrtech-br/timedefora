# Card 457: primeira etapa de reconexão PS5

As opções locais `ps5_disconnect_events_enabled`, `ps5_disconnect_capture_enabled` e
`ps5_reconnect_reopen_enabled` são desligadas por padrão. A coleta exige que os eventos
estejam ativados e não envia imagens pela rede. O gatilho cobre perda de vídeo ou de
Remote Play; não detecta a queda isolada de controle nem a volta ao menu com vídeo
ativo. A etapa 2 precisa de um gatilho adicional, por exemplo perda da entrada do
controle, cuja escolha depende de decisão do dono.

Com a coleta habilitada, o agente mantém em memória o quadro válido mais recente e grava
quadros antes e depois da queda em uma pasta `evento-*` dentro de
`%TEMP%/locaplay-ps5-capturas`. O quadro anterior pode não existir; o posterior depende
da reconexão e de um quadro válido. A coleta limita a três pastas por sessão e usa um
único temporizador; remove todas as pastas ao revogar ou aposentar a sessão ou após uma
hora. Na partida do agente, independentemente da flag de coleta, são removidas as
pastas de eventos com mais de uma hora deixadas por encerramento inesperado; uma
varredura periódica trata as que ainda eram recentes durante a partida.

A reabertura é uma função interna sem acionamento automático nesta etapa. Ela usa o
CloudLauncher e confirma a presença do título antes de informar sucesso. Aceita no
máximo duas tentativas por sessão, com intervalo mínimo de um minuto e sem repetir o
mesmo identificador. A chamada é síncrona e a etapa 2 deve executá-la fora do monitor.
A etapa seguinte precisa fornecer a decisão por IA, bloquear a entrada e avisar o
jogador; esta etapa não implementa essas funções nem comprova comportamento em console
físico.

## Integração de análise da etapa 2

`ps5_recovery_ai_enabled` é local e desliga por padrão; exige
`ps5_disconnect_events_enabled` e também depende de `ps5_disconnect_ai_enabled` no
backend. Quando a tela exige reabertura, `ps5_reconnect_reopen_enabled` e a abertura
cloud devem estar habilitadas. Quadros usados na análise ficam somente em memória,
a menos que a coleta local de diagnóstico seja habilitada separadamente.

Na queda de vídeo, o controle é pausado durante a análise. Erro, dúvida ou término do
prazo de 120 segundos encerram a análise, liberam o controle e exibem aviso; não
comprovam que a tela voltou ao jogo. Sair e voltar à mesma sessão preserva a pausa
somente até esse prazo. A abertura automática exige duas leituras consecutivas de
outra tela com confiança alta, separadas por intervalo de estabilização. Antes da
leitura após reabertura, há espera de estabilização e nova tentativa de captura se o
quadro estiver indisponível.

Enquanto `ps5_recovery_ai_enabled` estiver ligado, o vigia legado
`exit_reopen_enabled` fica desativado, para evitar reabertura sem as duas leituras.
O gatilho atual cobre perda de vídeo/Remote Play. A opção separada
`ps5_controller_disconnect_trigger_enabled` permanece desligada e não pode ser
ativada até haver um sinal confiável de desconexão isolada do controle virtual.
