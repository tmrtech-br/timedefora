# Migração 127 — parcerias com streamers (card 499)

**Aplicar somente com autorização do dono**, e **antes** de reiniciar a API com este código: o encerramento de
sessão passa a consultar `coupon_redemptions.streamer_id`.

Só acrescenta: 4 tabelas (`streamers`, `streamer_commissions`, `streamer_commission_decisions`,
`streamer_payouts`), colunas nulas em `coupons` e `coupon_redemptions`, índices, e uma nova versão de
`audit_retention_days` (90 dias para os dados de streamer). Não altera linhas existentes.

Aplicação: `python -m app.migrate` (em `backend/`, com o banco alvo configurado).

Reversão: voltar o código da API. O esquema novo pode ficar: o código antigo ignora colunas e tabelas novas.
Cupons de streamer criados continuariam valendo como cupons comuns; desative-os antes de voltar o código.
