# PERFIL-F2A — cadastro administrativo do perfil PlayStation

Base: `4339f1b`; migração aditiva `070_console_profiles.sql`. Não depende da 063.
Nenhuma migração foi aplicada pelo executor. Não há alteração de frontend, mídia,
comandos, tempo, cobrança, saves ou vínculo de cliente.

## Contrato

- `GET /owner/consoles/{console_id}/profile`: titular, termos vigentes e autenticação
  existentes. Retorna versão, perfil atual e prazo. Nunca retorna a identidade Sony,
  ciphertext ou HMAC.
- `POST` no mesmo endereço: `display_name`, `psn_account_id`, `expected_version`.
  O servidor copia e normaliza o Account ID de 64 bits (decimal ou base64 little-endian do OAuth existente) do registro PSN do
  titular. Não recebe Account ID arbitrário do navegador. Usa AES-GCM existente.
- `GET /admin/consoles/{console_id}/profile`: equipe com função mínima admin,
  permissões existentes de consoles e MFA conforme a política atual.
- `POST .../profile/review`: `profile_id`, `version`, `action` (`aprovar`,
  `suspender`, `retirar`). Aprovação só produz `aprovado_para_teste`.
- `POST .../profile/adequacy`: registra uma única ativação com sete dias completos;
  repetições não prorrogam. Notifica titulares pelo sino. Leitura informa o prazo
  para futura interface.

Não existe endpoint que produza `verificado` ou `habilitado`. As colunas de prova
reservam o contrato futuro; referência textual de prova não é uma certificação.
F3/F4 e bancada continuam necessários para disponibilizar a oferta protegida.

## Troca e compatibilidade

Um padrão vigente por aparelho físico; versões anteriores permanecem históricas.
Proposta/substituição, retirada, suspensão, alteração do Account ID no mesmo UUID,
exclusão da conta e troca de conta no transporte revogam material do aparelho inteiro.
Relogin/importação/desativação/exclusão pelo agente retiram o perfil antes da mutação
externa. Falha externa exige nova proposta; não restaura aprovação anterior.

A aplicação e os triggers usam a linha de hardware da 062. Sessão, limpeza pendente,
preparo, diagnóstico em andamento ou reserva comprometida recusam a troca; o operador
deve resolver o compromisso antes de tentar novamente. Não há cancelamento silencioso.
Cadastros do mesmo hardware com titulares divergentes exigem reconciliação da equipe.
Reassociação de hardware com histórico de perfil é recusada nesta fase.

Na revogação: despublica todos os cadastros, limpa aprovação do console e validações de
conexão, marca testes históricos como invalidados, revoga pareamento e remove título,
imagem e aprovação de reconhecimento. Os passos permanecem como rascunho sem versão
válida. Salvar/aprovar/testar material passa a exigir `expected_profile_version` nos
aparelhos com histórico de perfil. Material vazio/antigo não pode gerar payload que
recorra ao `config.json` local (A16). Uma nova gravação explícita permite reteste;
reconhecimento de jogo não certifica identidade de perfil.

A migração não cria perfis, não inicia prazo nem toca publicação/validações existentes.
Com versão zero e sem ativação, os payloads e as regras existentes permanecem iguais.
Depois de qualquer troca, publicação e novas reservas exigem um padrão habilitado da
versão atual; a parte A não consegue habilitá-lo. Isso impede reativação por API antiga.

O worker existente retira oferta no vencimento e encaminha reservas sem sessão/preparo
ativo para `needs_resolution`, com avisos ao cliente e à equipe. Sessão/preparo já ativo
permanece sob o ciclo existente e é sinalizado à equipe; F2 não encerra mídia nem altera
contabilidade. Não há estorno automático. O guard de reserva também recusa novas
contratações vencidas mesmo antes do próximo ciclo do worker.

## Validação

Local: 32 testes puros e de contrato passaram; compilação dos Python alterados e
`git diff --check`. O ambiente não possui psycopg/psycopg-pool/pyotp nem acesso de
rede para instalá-los. Nenhum serviço foi iniciado.

CI PostgreSQL: executar `pytest -q backend/tests/test_console_profiles.py
backend/tests/test_physical_console.py backend/tests/test_psn_accounts.py` e os testes
de roteiros/conexão existentes, além da suíte normal. Os testes novos cobrem acesso,
unicidade, corrida de revisão/substituição, troca/exclusão, cadastros irmãos, runtime,
prazo, grants/RLS e instalação/atualização em schema descartável com rollback.

Decisão pendente do dono: permitir ou não sessão sem perfil próprio do cliente.
M-005 B segue sem implementação; `cliente_exclusivo` é somente capacidade estrutural.
