# MEL-0049 P2: trava de sessão

O gate é por aparelho físico e também cobre cadastros que apontam para o mesmo aparelho. O agente informa início, abertura aceita, falha e fechamento local por canal autenticado, vinculando os sinais à geração da concessão, à geração do gate e à execução do agente. O fechamento local não é uma confirmação de fechamento remoto.

Por padrão o intervalo após fechamento é 10 segundos e o intervalo para uma única tentativa adicional é 30 segundos. O tempo decorrido autoriza tentar a abertura: ele não libera a venda. Uma nova abertura aceita é necessária; recusa, limpeza incerta, segunda falha ou reinício incerto mantêm o aparelho bloqueado. A recuperação explícita e a liberação manual são ações administrativas com justificativa e auditoria.

Esta regra foi aprovada pelo dono em 30/12/2026, segundo o coordenador, e substitui a orientação mais conservadora do rascunho que não permitia liberação automática sem confirmação remota observável. Os testes de bancada de 30/12 mostram aceitação de aberturas após espera, mas não mostram confirmação remota de fechamento. A evidência não garante que um intervalo específico nunca falhará.

A configuração local `mel0049_gate_enabled` começa desligada. A migração 150 apenas cria o armazenamento e não cadastra aparelhos, altera allowlist, liga o segundo assento ou libera vendas. Não aplicar migração nem ativar o recurso sem autorização e procedimento de implantação. Não há reconexão adicional de A no fim.

Os testes locais usam dublês para transporte e um PostgreSQL descartável com esquema mínimo, sem aplicar a migração do produto. Validação real em console e teste da migração permanecem pendentes de autorização e ambiente apropriado. O segundo assento também tem chave local própria, desligada por padrão. O preparo revalida a reserva, a allowlist, o jogo e as contas e encaminha apenas o ID normalizado de B pelo canal privado; o P4 continua responsável pela venda, preço e política financeira. A entrega exige revisão independente antes de qualquer habilitação.

## Disponibilidade durante o segundo assento

O dono aprovou, para a fase de teste, manter o estado `guest_active` fora da venda para todos os horários enquanto o segundo assento está em uso. Isso também bloqueia reservas futuras daquele aparelho durante a sessão, inclusive se o agente perder contato com a API antes de conseguir informar a queda. A decisão foi comunicada pelo coordenador e deve constar da revisão independente.

O envio local de solturas e centragem não comprova que o console recebeu cada pacote. A saída normal só é considerada concluída após o aceite de saída do B; perda ou limpeza incerta mantém o aparelho retido. Não há evidência de console físico nesta alteração, portanto não se afirma garantia física de ausência de botão preso.

Na perda do assento, a recuperação automática admite uma tentativa apenas se o canal de controle ainda permitir confirmar a saída anterior. O novo assento é neutralizado antes de receber entradas. Falha de leitor, saída não confirmada, cancelamento ou esgotamento do prazo conservam a trava e não autorizam continuar somente com o titular.
