# Repositório privado: checklist para o lançamento

Este documento é um plano; nenhuma mudança de visibilidade, configuração ou cobrança foi executada.

## Confirmado em leitura em 20/12/2026

- [x] O ruleset ativo da branch padrão exige os checks `CI` e `Aprovação`; a opção de exigir branch atualizada está desativada (`strict_required_status_checks_policy=false`). Confirme novamente antes de qualquer mudança.
- [x] O CI atual roda em pull requests e em push para `main`. O PR #553 foi encerrado sem merge porque a main ficaria sem teste.
- [x] `availability.yml` agendava execuções duas vezes por hora na main consultada e também permite execução manual. Esta proposta altera a frequência para cada três horas. Uma execução observada em 20/12 teve job de cinco segundos; isso não mede cobrança histórica.

## Antes da mudança: depende do owner

- [ ] Confirmar o plano Pro da equipe Vercel, vínculo do projeto com o repositório da organização, acesso do aplicativo GitHub e acesso dos autores de commits à equipe. Revisar custos e inclusão automática de membros antes de qualquer contratação: [documentação Vercel](https://vercel.com/docs/git) e [preços do plano Pro](https://vercel.com/docs/plans/pro-plan).
- [ ] Conferir novamente o ruleset efetivo, proteções, bypasses e checks obrigatórios. Não desativar checks nem permitir merge com CI pendente ou falho. A remoção do CI de push depende de exigir branch atualizada e de aprovação expressa do owner; o teste do commit de merge permanece uma diferença a avaliar.
- [ ] Verificar que as etiquetas e o fluxo de aprovação continuam acessíveis e funcionais no repositório privado, com revisão independente e aprovação humana quando exigida.
- [ ] Conferir a disponibilidade e o escopo dos secrets e variáveis de GitHub e Vercel sem exibir valores; conferir restrições para workflows de forks e atores não confiáveis.
- [ ] Revisar consequências da privatização para forks, acesso de colaboradores e integrações; registrar o procedimento de reversão antes de alterar a visibilidade.
- [ ] No faturamento da organização, conferir franquia efetiva, uso compartilhado, armazenamento e configurar orçamento de Actions com limite de US$ 0 e bloqueio ao atingir o limite, se o produto e o plano permitirem; validar o comportamento no painel. Não presumir que o limite de Actions cubra todos os produtos ou custos de Vercel.
- [ ] Planejar o que fazer quando os minutos acabarem: suspender merges que dependam de checks não executados, preservar proteção, aguardar o reinício da franquia ou obter aprovação do owner para capacidade adicional; testes locais não substituem checks obrigatórios.
- [ ] Para voltar atrás, avaliar com o owner a visibilidade, integração Vercel e custos; reverter por PR o commit específico que alterar gatilhos e exigir checks verdes antes do merge. A mudança de visibilidade não apaga cópias públicas anteriores.

## Estimativa para planejamento

A franquia de 3.000 minutos e os 62 minutos por pacote são premissas fornecidas, não medições de faturamento. Em repositório público, runners padrão hospedados pelo GitHub são gratuitos; em privado consomem franquia conforme o plano ([cobrança GitHub Actions](https://docs.github.com/en/billing/concepts/product-billing/github-actions)).

| Componente | Atual, min/mês | Cenário proposto, min/mês |
| --- | ---: | ---: |
| CI para P pacotes | 62 × P | 62 × P; push completo preservado |
| CI semanal | 0 | 4,33 × C, custo C da suíte completa em minutos |
| Disponibilidade | cerca de 1.440 | cerca de 240 |
| Total estimado | 62 × P + 1.440 | 62 × P + 4,33 × C + 240 |

A disponibilidade assume 30 dias, 48 execuções diárias antes e 8 depois, um job Linux com menos de um minuto e arredondamento por job; falhas, execuções manuais e atrasos do agendamento alteram o valor. A amostra observada é insuficiente para confirmar o custo real; conferir faturamento por job após privatização. Os valores de CI são aproximações: medir PR e push separadamente, incluir reexecuções, armazenamento e outros workflows. A execução semanal e manual e a frequência reduzida são propostas neste conjunto de commits. O CI completo no push permanece: ainda não foi demonstrada uma prova segura de que a árvore aprovada no merge ref do PR é a árvore do commit mesclado. O owner pode considerar exigir branch atualizada no ruleset antes de revisitar a alteração; isso não elimina por si só a diferença entre a árvore testada e a do commit final.

A redução de frequência pode atrasar a detecção em até três horas ou mais, pois agendamentos podem atrasar ou ser descartados; ela exige avaliação do owner antes do merge. Como alternativa, [UptimeRobot Free](https://uptimerobot.com/free-uptime-monitoring/) informa verificações HTTP a cada cinco minutos e alertas por e-mail, sem minutos do Actions; conferir equivalência dos endpoints, validações e alertas atuais, limites e privacidade antes de adotar. Nenhuma conta ou monitor externo foi criado.
