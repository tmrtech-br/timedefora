# Card 597 — pacote 8: Stripe obrigatório

Base: `c6b0bc54f92d52fe4fa9b5495229007e9e2aa819` (PRs 870 e 869). Este documento não representa aprovação de pagamentos ou de publicação.

- O parâmetro `stripe_required_to_publish` começa desligado e é alterado somente por superadministrador com MFA e motivo auditado.
- Pix válido continua obrigatório. Stripe é adicional quando o gateway selecionado é Stripe e o recebedor consta da lista de teste; essa lista deve ser reavaliada quando o dono decidir sair do teste.
- Publicação, reativação e cupom com comissão fazem releitura fora da transação e revalidam o estado na operação; falha de consulta bloqueia.
- Consoles publicados não são despublicados ao ligar o parâmetro. Após restrição, novas reservas são bloqueadas, sessões e reservas existentes são preservadas e o repasse fica retido.
- A republicação em `console_profiles` também verifica Pix e Stripe; os consoles do aparelho são travados antes de revalidar seus titulares.
- Código existente de `owner_payouts.has_pix_key` foi ampliado para revalidar o conteúdo cifrado; o módulo não estava nomeado no desenho inicial.

Validação local: 121 testes unitários direcionados e 35 de integração passaram na seleção que cobre a alteração; outra seleção que inclui publicação Pix passou com 21 testes e uma seleção de compatibilidade com seis testes. O frontend passou em tipos, testes e build. A referência FEC com libJerasure não é coberta no Windows e permanece para o CI Linux.

Uma execução inicial foi interrompida antes de gerar resumo e mostrou falhas cujos nomes não foram capturados. Outra seleção identificou 12 falhas causadas por imports adicionados no P8; a comparação estática com a base confirmou a origem e as falhas passaram após correção. Não foi executada uma suíte completa na main limpa, então as falhas não identificadas não podem ser classificadas. A guarda de streaming interrompeu uma rodada de integração; nenhuma proteção foi contornada.

O pacote não cria migração. CI remoto, revisões independentes A/B e aprovação humana para área sensível permanecem pendentes; não foi feito merge nem deploy.

## Correções após os pareceres A e B

- Remarcações do jogador e da equipe respeitam a restrição; a política vale também quando a equipe escolhe o mesmo console. O catálogo não oferece consoles com estado local restrito.
- Edições que ativam ou retomam comissão, alteram recebedor ou ampliam prazo ou limites passam pela verificação. Outra leitura concorrente da mesma conta ativa não invalida o resultado anterior.
- Quando o Stripe ou sua configuração estiver indisponível, publica-se alerta operacional ao superadministrador e registra-se log sem credenciais. Publicação e ativação de comissão aguardam; novas reservas em consoles publicados usam o estado local e continuam bloqueadas se ele for restrito.
- Republicação recusada por Pix ou Stripe mantém a marca e avisa o proprietário e a equipe. Fora da lista ou com a flag desligada, o comportamento anterior de Pix é preservado. Conta restrita desvinculada mantém a restrição para uma futura ativação da flag.
- Streamer sem usuário identificável não pertence à lista de IDs de teste e segue fora da exigência Stripe; a decisão de retirar a lista continua reservada ao dono. Nenhuma contagem foi feita no banco real.
- Após a revisão do delta, `admin_reschedule` mantém obrigatoriamente o console original. Sem vaga no mesmo console, orienta escolher outra data ou solicitar estorno; titular e percentual da reserva permanecem intactos. O teste inclui outro console livre de proprietário diferente.
- Validação do delta: `ci-local.ps1 -Only unit,integration -NoPause` com seleção de P8, republicação, horário e parâmetro passou com 34 unitários (incluindo os 14 casos reprovados no CI) e 21 testes de integração. `libJerasure` continua não coberto no Windows. Uma rodada anterior falhou apenas por nome fictício de teste acima do limite; o fixture foi corrigido e a seleção repetida passou.
- Alertas de indisponibilidade e mudança de estado são deduplicados por titular, conta, causa ou estado, destinatário e janela de uma hora; cada tentativa continua registrada no log. O teste cobre chamadas concorrentes e diferenças de conta, causa e estado. A redução de comissão continua disponível com conta restrita; o aviso de republicação orienta publicar manualmente e cita apenas os cadastros aplicáveis.
- Revalidação do segundo delta: 34 testes unitários direcionados e 27 testes de integração passaram no ambiente descartável, incluindo a concorrência dos alertas, dois consoles de titulares diferentes e os testes existentes de remarcação administrativa. FEC permanece para o CI Linux.
