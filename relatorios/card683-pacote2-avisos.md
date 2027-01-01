# Card 683 — avisos de análise

Os avisos usam apenas as categorias públicas abaixo. Eles não enviam a justificativa interna registrada pela equipe. Causas desconhecidas usam o texto genérico.

- Incidente: incidente técnico em análise.
- Cancelamento: cancelamento ou estorno em análise.
- Contestação, estorno no provedor ou devolução recusada: contestação ou estorno do pagamento em análise.
- Remarcação ou reposição não realizada: remarcação em análise.
- Sessão encerrada para revisão: análise operacional da sessão.
- Pagamento não identificado: análise operacional do pagamento.
- Outras causas: análise pela equipe.

Para resultado de rejeição ou cancelamento, os textos são separados dos textos de análise: incidente técnico na sessão; cancelamento ou estorno do pagamento; pagamento contestado ou estornado; situação da devolução do pagamento; remarcação da sessão; sessão remarcada não realizada; encerramento da sessão; pagamento não identificado ou não aprovado. A categoria desconhecida informa: decisão da equipe após análise; peça o detalhamento ao suporte.

O histórico de retenção é a fonte durável; o worker enfileira os avisos por evento e canal, com deduplicação, sem enviar mensagens dentro da transação. Alteração da causa gera aviso com a categoria atual; e-mails pendentes que retratam causa anterior ou ciclo já encerrado são ignorados antes de nova tentativa. Não se enfileira aviso de retenção para ciclo já encerrado. O e-mail usa o endereço cadastrado do streamer, inclusive sem conta vinculada; um vínculo posterior permite criar o aviso do portal sem repetir o e-mail. A disponibilidade de e-mail cadastrado é necessária para entrega por esse canal.

O prazo é informado como quantidade de dias úteis ou corridos fotografada no início da retenção. Não se calcula data final neste pacote: a migração 153 fotografa os feriados que existiam na abertura e uma lista vazia não comprova ausência de feriados. Não foi consultada nem alterada configuração de ambiente operacional; o cálculo e a correção auditada de calendários incompletos dependem de decisão posterior.
Quando o estado final é cancelado, o aviso informa o cancelamento e a categoria da análise; liberação, rejeição e cancelamento não são tratados como pagamento.

Para o pacote de cálculo: avaliar e corrigir a classificação de `provider_reversal` e `failed_refund` para o prazo de 30 dias corridos, conforme orientação do coordenador; este pacote não altera a regra ou o prazo original registrado.
