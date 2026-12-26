# 129: compensação da falta de vídeo por lotação (card 449)

- Somente aditiva: cria `session_capacity_video_outages` (RLS ligada, sem acesso do navegador).
- **Aplicar antes de publicar o backend:** o encerramento de sessão consulta a tabela.
- Desfazer: voltar o backend para a versão anterior. A tabela pode ficar; não afeta a versão antiga.
