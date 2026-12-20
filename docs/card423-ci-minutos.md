# Card 423 — estimativa de minutos de Actions

Levantamento pela API GitHub em 20/12/2026, desde 13/12 UTC: 386 execuções CI (261 em pull request, incluindo uma em andamento, e 125 em push) e 609 Gate em pull request. Foram 102 CI push concluídos com sucesso ou falha e 23 cancelados; a API lista o evento, não a ação do pull request. O grupo de concorrência por PR já existia, assim como o filtro padrão que não dispara o CI por etiqueta.

Na amostra CI 50556440932, os tempos arredondados por job são: unitários 4 min; integração 1/3 7 min, 2/3 6 min, 3/3 5 min; frontend 1 min; autoridade de espectadores 1 min; resumo 1 min; check CI 1 min. É apenas uma amostra, não uma medição dos minutos faturáveis de todos os jobs.

| Cenário mensal (30 dias) | Antes | Depois estimado |
| --- | ---: | ---: |
| CI, 386 rodadas/7 dias a 27 min por rodada | 44.666 min | 32.863 min, menos rascunhos e cancelamentos evitados |
| Gate, 609 rodadas/7 dias a pelo menos 1 min | 2.610 min | pelo menos 2.610 min |
| Monitor externo, 48 rodadas/dia a pelo menos 1 min | 1.440 min | pelo menos 1.440 min |
| Total aproximado | 48.716 min | até 36.913 min |

A economia de 11.803 min/mês supõe 102 rodadas de push completas a 27 min cada, projetadas por 30/7; os 23 pushes cancelados e os rascunhos não são contabilizados como economia adicional por falta de duração faturável e contagem de rascunhos. Misturar a média de 27 min com rodadas canceladas superestima os totais; custos reais variam com duração dos jobs, arredondamento, paralelismo e volume. O consumo permanece muito acima dos 3.000 min/mês informados; a proposta não resolve sozinha o orçamento.

As mesmas suítes continuam obrigatórias em PR pronto. Em rascunho, os quatro jobs pesados são ignorados e o check final `CI` falha, pois exige sucesso de todos; ao marcar como pronto o evento `ready_for_review` dispara nova execução completa. O ruleset consultado exige `CI` e `Aprovação` e não exige atualização estrita com a base. Eliminar CI no push da main remove a validação pós-merge: o commit final de merge e combinações com mudanças posteriores na base não são mais retestados automaticamente; exige atenção do coordenador, especialmente porque o ruleset não exige base atualizada. O Gate permanece intacto.

Ao tornar privado, Actions consome franquia compartilhada e pode parar ao atingir limites; o monitor externo também consome minutos e depende da configuração e confirmação de e-mail. O Gate e as verificações obrigatórias precisam continuar disponíveis no plano e configuração do repositório. Na Vercel, verificar plano, acesso da integração e identidade do autor: deploys de repositório privado exigem acesso do autor ao projeto; times Hobby não aceitam repositório privado de organização GitHub, e aprovações ou assentos adicionais podem ser necessários em planos pagos. Referências: https://vercel.com/docs/git#deploying-private-git-repositories e https://docs.github.com/en/billing/reference/actions-runner-pricing.
