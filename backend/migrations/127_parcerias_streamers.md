# Migração 127 — parcerias com streamers (card 499)

**Aplicar somente com autorização do dono.** O código deste card **não funciona sem ela**: falham todo recálculo de
apuração (fim de sessão, mudança de pagamento, estorno, incidente), a compra com cupom e `/admin/coupons`.

## Ordem de implantação
1. Ter a autorização do dono. Até lá, não mesclar nem atualizar a pasta de produção.
2. Fazer backup do banco.
3. Aplicar a 127 (`python -m app.migrate` em `backend/`, apontando para o banco alvo) antes de atualizar o código
   em produção. Ela só acrescenta, então o código antigo continua funcionando.
4. Só então atualizar o código e reiniciar a API, sem sessão ativa.

Atenção: `dev.py` roda `app.migrate` na partida. Quem atualizar o código e reiniciar por ele aplica a 127 sem o
passo de autorização.

## O que muda
Só acrescenta: 4 tabelas (`streamers`, `streamer_commissions`, `streamer_commission_decisions`,
`streamer_payouts`), colunas nulas em `coupons` e `coupon_redemptions`, índices, e uma nova versão de
`audit_retention_days` (90 dias para os dados de streamer). Não altera linhas existentes. O `reindex` de auditoria
bloqueia a escrita de auditoria enquanto roda (`lock_timeout` de 3 s).

## Reversão
Voltar o código da API. O esquema novo pode ficar: o código antigo ignora colunas e tabelas novas. Cupons de
streamer criados continuariam valendo como cupons comuns; desative-os antes de voltar o código.
