# Política de consentimento do espectador — card 325

Decisão do owner: com `spectator_requires_screen_guard=true` (ou ausente),
preservar o opt-out existente. Ausência de registro de auditoria não bloqueia
transmissão; os booleanos da reserva e da sessão continuam obrigatórios, assim
como os demais controles de elegibilidade. Opt-out explícito permanece válido.

Com `spectator_requires_screen_guard=false`, exigir o último registro afirmativo
`spectator.preference`, do dono e da reserva, com `consent_version=2:unguarded`.
Aceite legado, de outra versão ou ausente não autoriza transmissão sem proteção.
O endpoint do proprietário e a autoridade de mídia seguem a mesma regra.

O frontend exibe `message` retornado pelo servidor, sem manter outra cópia do texto.
Novo aceite explícito pelo modal é exigido somente no cenário sem proteção.

## R2 — alteração de política com grants ativos

Emissão e validação/renovação reavaliam a política. Trocar para proteção dispensada
sem aceite compatível recusa o grant na próxima validação; não há revogação
proativa. O TTL existente limita a janela a até 60 segundos. Esta correção não
altera esse protocolo nem toca consoles ou processos de transmissão.

## R3 — custo das consultas

Com proteção exigida, não há consulta de auditoria. Quando dispensada, a autoridade
reutiliza a configuração efetiva já lida e consulta o último aceite usando o índice
existente de `(table_name, record_id)`; não relê settings para calcular a versão.

## R4 — retenção da auditoria

`audit_logs` é fonte de comprovação apenas para transmissão sem proteção. Qualquer
política futura de purge/anonimização deve preservar ou transferir essa comprovação
antes de remover registros. Se ela desaparecer, a transmissão sem proteção falha
fechada até novo aceite. Com proteção exigida, o opt-out não depende da retenção.
Nenhuma migração é necessária nesta correção.

## N2 — fora do escopo

A frase “Telas sensíveis são bloqueadas” em `frontend/src/app/alugue-seu-console/page.tsx`
é material para proprietários. Permanece como nota para card próprio, conforme a revisão.
