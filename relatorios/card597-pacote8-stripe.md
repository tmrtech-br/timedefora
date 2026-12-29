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
