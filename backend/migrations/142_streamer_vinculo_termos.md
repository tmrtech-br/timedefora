# 142: vínculo do streamer por convite e termos do streamer (card 597, S1)

Não aplicada em nenhum banco real. Precisa do OK do dono.

## O que faz

- `streamers`: `user_id`, `linked_at`, `linked_via`, `owner_authorized`; um usuário tem no máximo um cadastro não arquivado.
- `streamer_invites`: convites (só o HMAC da parte secreta do código).
- Preenche os vínculos atuais com a regra antiga de recebedor.
- Termos do streamer (`streamer_terms`, versão `1.1`) no mesmo mecanismo dos termos do proprietário.

## Antes de aplicar

1. Rodar `scripts/sql/streamer_vinculos_conferencia.sql` (somente leitura) e o dono conferir a lista.
2. Aplicar a migração **antes** de publicar a API nova: o código novo lê `streamers.user_id`.
3. Quem sair como "fica sem vinculo" para de ser recebedor no Stripe de teste (o valor fica retido) até usar um convite.

## Voltar atrás

Publicar o código anterior não desfaz a migração. Ele ignora as colunas e a tabela novas, e o gatilho continua desfazendo o vínculo quando o e-mail muda, mas ele não exige vínculo, termos nem bloqueia o Pix de cadastro desvinculado. Cadastros criados pelo código anterior nesse intervalo ficam sem vínculo: ao publicar o novo de novo, rode a conferência outra vez. Não apague `policy_acceptances` já registradas.
