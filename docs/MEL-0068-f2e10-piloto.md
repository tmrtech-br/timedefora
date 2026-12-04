# MEL-0068 fase 2, etapa 10 — roteiro do dono e registro do piloto

## Escopo e estado inicial

Piloto aprovado pelo dono somente para **PS5 0001**, nome público do aparelho,
sem seus identificadores internos. Perfil aceito: **720p30**, sem vibração,
gatilhos adaptativos ou microfone; transporte nativo H.264 a 6 Mbps, distinto
do teto WebRTC ao jogador. Sessão longa acordada: **1 hora**.

**QA físico desta etapa: NÃO EXECUTADO. Liberação a clientes: BLOQUEADA.**
O dono consulta advogado antes de liberar a clientes. A bancada anteriormente
informada não comprova cadastro, reserva, sala, sessão longa ou licença.

A primeira versão deve abrir o jogo pela nuvem no PS5, tanto em Mesma rede
quanto em Outra rede (PSN). **Sem prova de perfil PS5, cloud indisponível com
guarda ligada**: não desativar a guarda para passar. A indisponibilidade é o
resultado seguro esperado hoje, mas não satisfaz a exigência de abertura
cloud do dono; mantém o aceite final bloqueado. Presença não prova perfil.
PS4 não oferece nem tenta abertura cloud. LAN e PS4 PSN devem ser preservados.

Este roteiro não autoriza ligar chaves, alterar configuração, escrever em
produção, implantar ou executar teste em console físico pelo executor.
Execução futura pelo dono, em ambiente de QA isolado e autorizado; qualquer
habilitação necessária exige o fluxo de autorização externo a este documento.
Não usar o roteiro antigo de config manual da bancada para validar o cadastro.

## Roteiro final e critérios observáveis

Marcar cada cenário como PASSOU, FALHOU, BLOQUEADO ou NÃO EXECUTADO. Em falha
de identidade, perfil, controle ou limpeza, interromper e registrar; não
forçar ingresso nem repetir comandos cloud com resultado incerto.

| ID | Ação pelo dono em QA | Evidência/aceite |
|---|---|---|
| Q01 | Registrar commits do agente/API/site, firmware e navegador em versões genéricas; confirmar PS5 0001 fisicamente, piloto fechado e nenhum outro cliente Remote Play ativo. PSN com console em rede distinta do agente, sem LAN/VPN entre eles. | Aparelho correto; versões conferidas; sem clientes/contas reais no ensaio. |
| Q02 | Cadastro admin: login, conta, descoberta, escolha por nome, salvar/reabrir, aplicar e diagnosticar. Repetir pelo proprietário: proposta, reabertura, aprovação e aplicação autorizadas. Exercitar publicação apenas no QA autorizado. | Nenhum config manual; sem identificador técnico em tela/DOM/resposta; proprietário não aplica sua proposta nem escolhe agente arbitrário. |
| Q03 | Com opções sintéticas ou apoio controlado, testar nomes semelhantes, conta errada, Uso Remoto desligado, opção vencida/removida e troca de conta. Não incluir outro console físico no piloto. | Sem escolha automática; rejeição segura, nova seleção quando necessária; nenhuma associação cruzada. |
| Q04 | Reserva e ingresso pelo site até a sala; verificar jogo/perfil corretos e quadro recente. Se a prova PS5 impedir o fluxo, marcar BLOQUEADO e não contornar. | Só entregar mídia/controle após todas as guardas; conta/jogo/perfil errados, presença antiga e vídeo congelado não autorizam. |
| Q05 | Testar imagem em movimento, som conhecido, sincronismo, todos os botões e analógicos permitidos, inclusive soltar controle. | 720p30 efetivo; sem prometer vibração/microfone; PS e touchpad bloqueados ao jogador. PS administrativo apenas em contexto autorizado, sem alterar a política do jogador. |
| Q06 | Separar prontidão de presença, cloud e prova de perfil. Nas duas rotas PS5, observar jogo aberto, jogo diferente, repouso, presença indisponível/antiga e resultado de envio incerto. | Com guarda ligada e sem prova PS5: indisponibilidade explícita. Não repetir envio incerto nem navegar às cegas. Futuro sucesso cloud depende de prova implementada e novo QA. |
| Q07 | Quando o ingresso seguro estiver disponível, jogar por 1 hora contínua. Antes, o dono registra os limites aceitáveis para estabilidade, latência, perda e sincronismo. | Medir duração, interrupções, FPS/resolução, latência, perda, CPU/memória e renovação de acesso de forma agregada. Marcar renovação não observada se não ocorrer nessa hora; não inferir sucesso. |
| Q08 | Queda console–agente e navegador–agente, troca de aba/dispositivo, reconexão e concorrência de ingresso/diagnóstico/rota/conta alias em ambiente isolado. | Controle neutralizado, canal anterior revogado, exclusão mantida; nenhuma sessão paralela ou mídia antiga liberada. |
| Q09 | Encerrar pelo botão, término do tempo, cancelamento, falha e interrupção de perfil; simular falha de limpeza e repetição. | Entrada revogada; controle, WebRTC, mídia, sockets e sessão Sony encerrados. Falha fica pendente e não declara aparelho livre. |
| Q10 | Testar próxima sessão, limpeza atrasada e repouso com e sem reserva próxima. | Limpeza antiga não afeta sucessora; confirmar repouso na tela física, nunca por simples desconexão. |
| Q11 | Em ensaio autorizado, desligar chave durante sessão; testar novas vendas/admissões, drenagem e encerramento. | Novas entradas bloqueadas, limpeza ainda disponível; sem fallback LAN automático, sem apagar associações/cofres. Política de reservas vendidas decidida pelo dono antes de uso comercial. |
| Q12 | Regressão PS4 PSN e PS5 LAN em ensaio separado autorizado (fora do piloto físico PS5 0001). | Rotas preservadas; PS4 sem cloud. Se não houver ambiente autorizado, manter pendente; não usar outro console por inferência. |
| Q13 | Conferir inventário, textos/avisos no pacote real e decisão do advogado. | Código correspondente e construção conforme decisão registrada; teste offline sozinho não libera clientes. |

## Registro público a preencher após execução

Não anexar logs brutos, capturas de contas/perfis, tokens, DUID, Account ID,
IDs internos de console/conta/sessão, IP, MAC, email, serial, cofre ou config.
Usar somente PS5 0001, IDs Q01–Q13, commits públicos, números agregados e
descrição saneada. Evidência privada fica fora do repositório; aqui registrar
somente resumo e aprovação por papel (dono/revisor), sem dados pessoais.

| Campo | Registro atual |
|---|---|
| Data da decisão de escopo do dono | 03/12/2026; não é data de execução |
| Console e qualidade autorizados | PS5 0001; 720p30 sem vibração/microfone |
| Build/commits efetivamente ensaiados | PENDENTE |
| Ambiente e versões genéricas | PENDENTE |
| Janela de execução e duração medida | PENDENTE; meta de 1 hora |
| Limites definidos pelo dono antes da sessão | PENDENTE |
| Métricas agregadas observadas | PENDENTE |
| Q01–Q13 | Todos NÃO EXECUTADOS nesta etapa; preencher individualmente |
| Prova de perfil PS5 e abertura cloud | BLOQUEADO: sem prova compatível com guarda ligada |
| Pacote, dependências transitivas e código correspondente | PENDENTE de conferência do artefato real |
| Consulta ao advogado e decisão aplicável | PENDENTE; obrigatória antes de liberar a clientes |
| Aprovação do dono por cenário e revisão final | PENDENTE |
| Decisão comercial/disputa externa/reversão de reservas | PENDENTE |
| Liberação a clientes | BLOQUEADA; nenhuma chave alterada por este registro |

Documentos e testes prontos significam conclusão documental da etapa 10.
Aceite físico, jurídico e comercial são portões separados e continuam
pendentes até evidência e decisão explícitas. Falha ou bloqueio não vira
PASSOU por existir aprovação de escopo.
