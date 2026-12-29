# 142: vínculo do streamer por convite e termos do streamer (card 597, S1)

Não aplicada em nenhum banco real. Precisa do OK do dono.

## O que faz

- `streamers`: `user_id`, `linked_at`, `linked_via`, `owner_authorized`; um usuário tem no máximo um cadastro não arquivado.
- `streamer_invites`: convites (só o HMAC da parte secreta do código).
- Preenche os vínculos atuais com a regra antiga de recebedor.
- Termos do streamer (`streamer_terms`, versão `1.0-rascunho`) no mesmo mecanismo dos termos do proprietário.

## Antes de aplicar

1. Rodar `scripts/sql/streamer_vinculos_conferencia.sql` (somente leitura) e o dono conferir a lista.
2. Aplicar a migração **antes** de publicar a API nova: o código novo lê `streamers.user_id`.
3. Quem sair como "fica sem vinculo" para de ser recebedor no Stripe de teste (o valor fica retido) até usar um convite.

## Voltar atrás

Publicar o código anterior basta: as colunas e a tabela novas são ignoradas por ele. Não apague `policy_acceptances`
já registradas.
