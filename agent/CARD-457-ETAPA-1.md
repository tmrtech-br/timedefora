# Card 457: primeira etapa de reconexão PS5

As opções locais `ps5_disconnect_events_enabled`, `ps5_disconnect_capture_enabled` e
`ps5_reconnect_reopen_enabled` são desligadas por padrão. A coleta exige que os eventos
estejam ativados e não envia imagens pela rede. A detecção usa perda de vídeo/Remote Play;
não identifica desconexão isolada do controle físico.

Com a coleta habilitada, o agente mantém em memória o quadro válido mais recente e grava
quadros antes e depois da queda em uma pasta `evento-*` dentro de
`%TEMP%/locaplay-ps5-capturas`. O quadro anterior pode não existir; o posterior depende
da reconexão e de um quadro válido. O agente remove cada pasta após uma hora e limpa
pastas antigas ao iniciar uma nova coleta. Se o processo parar antes da limpeza, os
arquivos antigos só serão removidos quando a coleta for iniciada novamente.

A reabertura é uma função interna sem acionamento automático nesta etapa. Ela usa o
CloudLauncher e confirma a presença do título antes de informar sucesso. A etapa seguinte
precisa fornecer a decisão por IA, bloquear a entrada e avisar o jogador; esta etapa não
implementa essas funções nem comprova comportamento em console físico.
