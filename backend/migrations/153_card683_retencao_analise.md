# Card 683: registro de análise de comissão retida

Migração aditiva: cria ciclos e histórico de retenção, com parâmetros originais congelados e motivo de atraso registrado manualmente. Não calcula vencimentos, não libera comissões e não movimenta dinheiro. Comissões já retidas recebem um ciclo iniciado no instante da migração. A migração exige autorização operacional antes de ser executada fora de banco descartável de testes.

Os padrões são 10 dias úteis e 30 corridos para contestação bancária. O cálculo no fuso America/Sao_Paulo e a manutenção operacional da lista de feriados nacionais pertencem ao pacote posterior; a lista começa vazia e deve ser preenchida por superadmin antes de qualquer cálculo. Para ciclos criados antes da configuração do calendário, é necessário decidir como fornecer os feriados ao cálculo sem alterar o histórico original. A classificação inicial usa o motivo registrado na comissão, e uma mudança posterior de motivo não altera o prazo original.

A remoção das tabelas descarta o histórico e não é um rollback seguro depois do uso. Uma reversão deve preservar os registros e ser planejada pelo coordenador.
