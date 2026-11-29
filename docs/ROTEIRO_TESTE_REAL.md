# Roteiro de teste real do ConsoleAgent

## Antes de começar

Confirme os modelos dos dois consoles e quais contas correspondem a cada um, usando apenas apelidos. Combine uma janela sem jogadores e sem preparações em andamento. Use o notebook na tomada e com cabo de rede. Para cada rodada, anote modelo do console, jogo, cena, duração, aparelho e rede do jogador. Guarde qualquer gravação de teste sem informações pessoais.

## A — Linha de base

1. Leve apenas o commit de instrumentação para produção. Preserve a configuração atual e mantenha todas as otimizações desligadas.
2. Faça 10 minutos de jogo no Safari do iPhone e repita no Chrome do Android com o mesmo console, jogo, cena e condições de rede. Observe travamentos, áudio e resposta do controle.
3. Registre upload e download do PC durante a sessão e reúna somente as métricas sanitizadas. O FPS enviado pelo agente e o FPS recebido no navegador são medidas diferentes.
4. Filme o controle e a tela do celular juntos em câmera lenta. Para cada tentativa, conte os quadros do início do pressionamento até a primeira mudança visível. Divida pelo FPS da câmera e multiplique por 1.000 para obter milissegundos. Repita com a mesma ação e relate mediana e p95 por aparelho.

## B — Um console com otimizações

Repita a linha de base com uma opção por vez, usando o mesmo aparelho, jogo e cena. Observe textos finos, movimento rápido, tempo de resposta, interrupções e sincronia. Teste o pedido de quadro-chave em cada modelo disponível, inclusive após reconexão. Se houver regressão, volte à configuração anterior entre sessões.

## C — Dois consoles

Use um iPhone e um Android ao mesmo tempo. Confirme que cada controle afeta apenas o seu console, a imagem pertence ao jogo certo e o áudio corresponde à imagem. Reconecte apenas uma sessão e observe a outra. Se houver janela autorizada para degradar rede, afete apenas a sessão escolhida.

## D — Resistência

Repita com dois consoles em janelas de 30 minutos, 2 horas, 8 horas e 24 horas. Registre temperatura, RAM, CPU média e p95, rede, quadros entregues, quedas e reconexões. O aceite exige CPU média até 75%, p95 até 90%, pelo menos 28 FPS entregues em 95% das janelas de um segundo por jogador, zero quedas inesperadas e zero cruzamentos. A latência deve preservar a linha de base.

## E — Publicação

A publicação depende de aprovação explícita. Se houver regressão, restaure as opções anteriores ou o código anterior durante uma janela sem sessões e preparações. Ensaios com fontes gravadas são simulados e o aceite real fica limitado aos consoles efetivamente testados.
