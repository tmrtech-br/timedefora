# 146: candidatura pública de streamer

Migração aditiva; executar antes da publicação do backend, com autorização do owner. Não aplicada em produção.

- Cria `streamer_applications` e `streamer_application_events`.
- Acrescenta `streamers.invite_same_email` e `policy_documents.requires_reacceptance`.
- Publica a versão seguinte da Política de Privacidade (a vigente mais a seção de candidatos), sem novo aceite de quem aceitou desde a última versão que pedia. O texto e o prazo de 90 dias pedem revisão jurídica.

## Antes de ligar em produção

- `TDF_CLIENT_IP_SECRET` precisa existir, com o mesmo valor, na API e no site (Vercel). Sem ele o envio responde 503 (bloqueado de propósito).
- Publicar o backend logo depois da migração: entre os dois, o backend antigo ainda pede novo aceite da Privacidade a contas que entram só com Google.
- O e-mail de confirmação usa `FRONTEND_URL` no link.
