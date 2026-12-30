# 146: candidatura pública de streamer

Migração aditiva; executar antes da publicação do backend, com autorização do owner. Não aplicada em produção.

- Cria `streamer_applications` e `streamer_application_events`.
- Acrescenta `streamers.invite_same_email` e `policy_documents.requires_reacceptance`.
- Publica a versão seguinte da Política de Privacidade (a vigente mais a seção de candidatos), sem novo aceite de quem aceitou desde a última versão que pedia. Falha se a abertura ou a tabela de retenção da vigente não tiverem o trecho esperado.
- Cria `streamer_rejection_reasons` (motivos de recusa, com 5 de partida).
- Publica a próxima versão livre dos Termos do Streamer (a vigente mais a regra dos 18 anos), com novo aceite. Candidatas não vigentes não são alteradas.

## Antes de ligar em produção

1. Criar `TDF_CLIENT_IP_SECRET` com o mesmo valor na API e no site (Vercel). Sem ele, ou com valores diferentes, o envio responde 503.
2. Publicar o backend logo depois da migração: entre os dois, o backend antigo ainda pede novo aceite da Privacidade a contas que entram só com Google.
3. Superadmin: em Parâmetros, ligar "Candidatura pública de streamer" (nasce desligada). O painel só deixa ligar quando o pedido chega com o IP assinado pelo site.
- O limite diário de e-mails de confirmação (padrão 30) também é parâmetro. O link do e-mail usa `FRONTEND_URL`.
