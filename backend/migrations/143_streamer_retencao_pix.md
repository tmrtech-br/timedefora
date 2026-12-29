# 143: expiração da comissão retida e termos 1.2 (card 597, S1b)

Não aplicada em nenhum banco real. Vai junto com a 142, só depois do S1 aprovado e mesclado, **antes** da API nova.

- `streamer_commissions`: estado `expired` e colunas de prazo.
- `streamer_retention_notices`: avisos dados.
- Termos do streamer `1.2` (cláusula 5); exige novo aceite de quem aceitou a anterior.

Parâmetros (só superadministrador): `streamer_retained_expiry_days` (padrão 0 = desligado até o dono decidir onde o streamer cadastra a chave Pix) e
`streamer_retained_expiry_test` (desligado: comissões de teste não expiram).

Voltar atrás: o código anterior ignora as colunas novas. Comissões já `expired` ficam fora das somas dele; para
devolvê-las, `update streamer_commissions set status='eligible', expired_at=null, expired_reason=null where status='expired'`.
