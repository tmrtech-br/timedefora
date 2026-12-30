# 143: expiração da comissão retida e termos 1.2 (card 597, S1b)

Não aplicada em nenhum banco real. Vai junto com a 142, só depois do S1 aprovado e mesclado, **antes** da API nova.

- `streamer_commissions`: estado `expired` e colunas de prazo.
- `streamer_retention_notices`: avisos dados.
- Termos do streamer `1.2` (cláusula 5); exige novo aceite de quem aceitou a anterior.

Parâmetros (só superadministrador): `streamer_retained_expiry_days` (padrão 0 = desligado até o dono decidir onde o streamer cadastra a chave Pix) e
`streamer_retained_expiry_test` (desligado: comissões de teste não expiram).

## Como ligar o prazo em produção
1. Conferir onde o streamer informa a chave Pix (decisão do dono pendente) e comunicar a mudança com antecedência.
2. Superadministrador, nos Parâmetros, define os dias (recomendado: 30 ou mais). O sistema publica uma versão nova
   dos termos com o prazo escrito, avisa os vinculados e passa a contar dali (nunca retroativo).
3. Cada streamer aceita a nova versão; a contagem dele começa no aceite. Quem não aceita, ou não tem conta
   vinculada, não perde nada. Avisos aos 30 e 60 dias (quando couberem) e 7 dias antes do fim.

Mudar ou desligar e religar o prazo repete os passos: versão nova, novo aceite e contagem do zero.

## Voltar atrás
**Antes** de publicar o código anterior, devolva as comissões expiradas; o código antigo trata `expired` como comissão
viva (pode transferi-la no Stripe) e um recálculo dela viola `streamer_commissions_expired_ck`:

    update streamer_commissions set status='eligible', expired_at=null, expired_reason=null where status='expired';

Esses valores voltam a ser devidos. Só então publique o código anterior; as colunas e a tabela novas podem ficar.
