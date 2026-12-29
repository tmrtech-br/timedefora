-- Card 597 S1b: comissão retida por cadastro incompleto expira; Pix obrigatório também no repasse pelo Stripe.
alter table public.streamer_commissions drop constraint streamer_commissions_status_check;
alter table public.streamer_commissions add constraint streamer_commissions_status_check
  check (status in ('held', 'eligible', 'cancelled', 'paid', 'rejected', 'expired'));
alter table public.streamer_commissions
  add column eligible_since timestamptz,          -- desde quando está liberada (vazio: usa created_at)
  add column retention_reset_at timestamptz,      -- cadastro completo pela última vez, ou valor devolvido
  add column expired_at timestamptz,
  add column expired_reason text;
alter table public.streamer_commissions add constraint streamer_commissions_expired_ck
  check ((status = 'expired') = (expired_at is not null));

-- Avisos já dados, por comissão e por ciclo de prazo.
create table public.streamer_retention_notices (
  commission_id uuid not null references public.streamer_commissions(id) on delete cascade,
  cycle timestamptz not null,
  mark integer not null,
  sent_at timestamptz not null,
  primary key (commission_id, cycle, mark)
);
alter table public.streamer_retention_notices enable row level security;
revoke all on public.streamer_retention_notices from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.streamer_retention_notices from anon, authenticated;
  end if;
end $$;

-- Versão nova dos termos: quem aceitou a anterior aceita de novo.
update public.policy_documents set is_current = false where kind = 'streamer_terms' and is_current;
insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values ('streamer_terms', '1.2', 'Termos do Streamer', $streamer$
Este termo regula a parceria de divulgação por cupom entre você ("Streamer") e a plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). O aceite é registrado com a sua conta, a versão deste texto, data, hora e IP. Dúvidas: {email_suporte}.

## 1. Quando a comissão é devida
A comissão é calculada sobre o preço cheio da venda feita com o seu cupom, antes do desconto, e só é devida sobre sessão realizada sem pendência. Enquanto houver incidente aberto ou sem responsabilidade definida, cancelamento ou estorno em andamento, contestação do pagamento, estorno recusado ou sessão encerrada fora do normal, o valor fica retido até a análise da equipe, que pode liberá-lo ou rejeitá-lo.

Não há comissão quando o jogador não comparece sem ter usado a compra, quando recebe o valor de volta por inteiro ou quando o incidente é de responsabilidade do próprio jogador. Falha do console compensada reduz a comissão na mesma proporção.

## 2. Percentual e reembolso
Vale o percentual do seu cadastro no momento da compra: mudanças posteriores não alcançam vendas já feitas. Reembolso parcial reduz a comissão na mesma proporção do valor devolvido.

## 3. Cupom em console próprio
O cupom não vale em console que seja seu, identificado pela conta, pelo e-mail ou pela chave Pix em comum.

## 4. Prazo de liberação
{prazo_streamer}

O envio é registrado pela Plataforma. Valores podem ser descontados para compensar dívidas ou reversões de repasses anteriores. A Plataforma pode alterar o dia e a hora do repasse.

## 5. Para receber
É obrigatório ter uma chave Pix cadastrada no seu cadastro de streamer, mesmo quando o repasse é feito pelo Stripe (informe a chave ao suporte para registrá-la). Quando o repasse pelo Stripe estiver ativo para a sua conta, também é preciso ter a conta Stripe vinculada e ativa. Sem esses dados o valor fica retido, sem juros ou correção.

{retencao_streamer}

O prazo vale somente para o valor parado por falta desses dados, e não para o que está retido em análise. Ele conta da data em que o valor poderia ser pago, ou da última vez em que o cadastro esteve completo.

## 6. Ambiente de teste do Stripe
Tudo o que aparecer marcado como teste do Stripe não move dinheiro real e não substitui o repasse por Pix.

## 7. Dados pessoais (LGPD) e contato
Usamos seu nome, e-mail, canais informados, chave Pix (guardada cifrada), cupons, vendas, comissões, repasses e os registros de aceite (data, hora e IP) para operar a parceria, pagar, prevenir fraude e cumprir obrigações legais. Os dados de pagamento podem ser tratados pelo provedor de pagamento. Você não recebe dados que identifiquem os jogadores. Para exercer seus direitos ou tirar dúvidas, escreva para {email_privacidade} ou use o suporte do site.

## 8. Vigência e encerramento
A parceria pode ser encerrada por qualquer das partes. O cupom é desativado no encerramento e o vínculo da conta pode ser desfeito pela equipe, com motivo registrado e aviso a você. Comissões já devidas continuam sujeitas a estas regras.
$streamer$, true, false, now());
