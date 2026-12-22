# Monitor de disponibilidade na Cloudflare (card 453)

Worker com cron a cada 5 min. Verifica API (`/health`) e site com as regras de
`../check_availability.py` (15 s de limite, 3 tentativas com 10 s) e manda e-mail
na queda e na volta, uma vez cada. Roda fora do PC.

Teste (Node 20+, sem dependências): `node --test monitor.test.mjs`

## Plano gratuito (documentação conferida em 22/12/2026)

| Recurso | Limite grátis | Uso do monitor |
|---|---|---|
| [Requisições](https://developers.cloudflare.com/workers/platform/limits/) | 100.000/dia | 288 execuções/dia |
| Cron Triggers | 5 por conta | 1 |
| CPU por execução de cron | 10 ms | só compara respostas (espera de rede não conta) |
| Subrequisições | 50 por execução | até 6, mais KV e e-mail |
| [KV](https://developers.cloudflare.com/kv/platform/limits/) | 100.000 leituras e 1.000 gravações/dia | 288 leituras; grava só quando o estado muda |
| [E-mail](https://developers.cloudflare.com/email-service/platform/pricing/) | grátis só para destino verificado | 1 destino |

Não pede cartão nem plano pago. Se o painel pedir, **pare**: não contrate.

## Publicação (só com autorização do dono)

Antes, no painel da Cloudflare:

1. Compute (Workers) → abrir a página uma vez (cria o subdomínio `workers.dev`, sem o
   qual o cron não é registrado) e conferir menos de 5 Cron Triggers em uso.
2. Domínio `timedefora.com.br` → Email Routing: deve estar ativo (o MX já aponta
   para a Cloudflare) e o e-mail que receberá os avisos deve constar como
   endereço de destino **verificado**. Não altere registros MX.

Nesta pasta:

```sh
npx wrangler@4 login
npx wrangler@4 kv namespace create MONITOR_STATE   # só na primeira vez; id já está no wrangler.toml
npx wrangler@4 deploy
npx wrangler@4 secret put ALERT_TO                 # e-mail verificado
npx wrangler@4 secret put ALERT_FROM               # ex.: monitor@timedefora.com.br
```

## Teste depois de publicar

O cron pode levar até 15 min para começar a valer.

```sh
npx wrangler@4 tail                                   # outra janela: ver as execuções
npx wrangler@4 deploy --var SIMULATE_FAILURE:1        # chega "FORA DO AR: API, site"
npx wrangler@4 deploy                                 # chega "VOLTOU: API, site"
```

Na simulação deve chegar **um** e-mail, mesmo após várias execuções. Depois do
segundo deploy, os logs devem mostrar `"events":[]` com os serviços no ar. Olhe
também a caixa de spam.

## Desfazer

`npx wrangler@4 delete` remove o Worker e o cron. O KV pode ser apagado no painel.

## Limitações

- Se a própria Cloudflare falhar, o monitor pode não avisar.
- Se o envio de e-mail falhar, o estado não é gravado e há nova tentativa em
  5 min; o erro aparece nos logs do Worker.
- `.github/workflows/availability.yml` continua ligado. Desligar só depois do
  monitor funcionando e com ok do dono.
