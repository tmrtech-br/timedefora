# Monitoramento externo de disponibilidade

O workflow `Disponibilidade externa` roda em máquinas hospedadas pelo GitHub, a cada 30 minutos (UTC), e verifica o site e `/health`. Cada endpoint é tentado até três vezes, com 10 segundos entre tentativas; o workflow falha se todas falharem por HTTP fora de 2xx, erro de conexão ou health sem `status: ok` e `database: true` (o endpoint pode retornar HTTP 200 degradado). Não monitora login, streaming nem consoles, e não comprova que todas as funções estão disponíveis.

## Ativação pelo owner

1. Após a revisão e o merge na branch padrão, confirme que Actions e o workflow estão habilitados no repositório.
2. Para que o e-mail chegue ao owner, o usuário do GitHub que será o ator do agendamento deve ser o próprio owner: ele deve alterar o cron na branch padrão ou desabilitar e reabilitar o workflow. Verifique em Settings → Notifications → Actions que o recebimento por e-mail de falhas está ativo e que o endereço está correto. O GitHub envia notificações de execuções agendadas ao ator do agendamento, não automaticamente a todos os owners.
3. Execute manualmente em Actions → Disponibilidade externa → Run workflow e confirme o resultado. Depois execute novamente marcando `Simular falha para testar entrega do aviso`: o job falhará intencionalmente após as verificações, sem derrubar produção; confirme o e-mail e a caixa de spam. A execução manual é associada a quem a iniciou e não comprova, sozinha, quem receberá a execução agendada: confira o ator da primeira execução agendada, que deve ser o owner.

Não há segredo nem destinatário configurado no código. Cada execução com falha pode gerar outro e-mail; não há aviso independente se o próprio GitHub parar, o agendamento não iniciar ou a cota acabar.

## Limites e alternativas

- GitHub Actions: agendamentos podem atrasar ou ser descartados sob carga; o workflow precisa estar na branch padrão. Em repositórios públicos, 60 dias sem atividade podem desabilitar o agendamento. Quando o repositório ficar privado, os minutos dos runners hospedados contam para a franquia e o faturamento da conta: a cada 30 minutos são cerca de 1.440 execuções em 30 dias e ao menos 1.440 minutos, pois cada job Linux é arredondado para cima ao minuto; execuções manuais, tentativas demoradas e outros workflows aumentam o consumo. Compare com a franquia real e o uso compartilhado da conta, pois a folga não é garantida; confira também orçamento e política de cobrança, já que ao esgotar o limite permitido o monitor pode parar silenciosamente.
- UptimeRobot gratuito: monitor externo com alertas por e-mail e verificações periódicas, mas exige criar/configurar conta e destinatário; consulte os limites atuais do plano.
- Cloudflare Workers Cron Trigger: execução fora do notebook, com franquia gratuita sujeita a limites, mas requer configurar e publicar um Worker e integrar um canal de e-mail; o cron sozinho não envia alertas. Exige conta/configuração e possivelmente credenciais para o envio.

Referências: [agendamentos GitHub](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule), [notificações](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs), [cobrança](https://docs.github.com/en/billing/concepts/product-billing/github-actions), [Workers Cron](https://developers.cloudflare.com/workers/configuration/cron-triggers/), [UptimeRobot](https://uptimerobot.com/pricing/).
