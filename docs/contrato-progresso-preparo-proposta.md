# Contrato de progresso do preparo — card 561

Após implantação compatível, a sala de espera pode receber, dentro de
`preparation`, um campo opcional `stage`, cujo valor é uma das etapas reais
observadas: `device_validated`, `session_created`,
`console_join`, `control_ack` ou `media_video`.

Campo ausente significa que nenhuma etapa confiável está disponível, inclusive
quando o agente é antigo; não significa início, conclusão ou falha. Valores
desconhecidos devem ser ignorados. A etapa não altera `status`, `message` nem
autoriza entrada; não representa porcentagem, ordem obrigatória ou prazo.
Tentativas podem reiniciar e nem toda rota emite todas as etapas.
`network_firewall` é diagnóstico paralelo, não uma etapa; ele não substitui o progresso.
A leitura é assíncrona. Durante uma nova consulta, a última observação da
mesma reserva, console e concessão pode ser apresentada por até 10 segundos,
inclusive quando o contador de chamadas da API ao agente muda. Uma nova
tentativa real de conexão pode tornar essa última observação desatualizada por
esse intervalo. O campo fica ausente se a identidade mudar, após o limite ou
quando a reconsulta confirmar que o agente está indisponível.

O progresso deve pertencer exclusivamente à reserva e à tentativa em curso,
deixar de ser apresentado ao cancelar ou substituir essa tentativa e nunca
reaproveitar eventos de reconexão ou de outra reserva. Apenas o identificador
da etapa deve ser exposto: mensagens internas, identificadores de dispositivos,
credenciais e detalhes de rede não fazem parte do contrato público.

Para futura interface, 30 a 45 segundos é uma estimativa de referência, não
uma promessa nem um limite; o tempo real depende da conexão e do console.
