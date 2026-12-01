# PERFIL-F2A — contrato corrigido em C2

Correção C2 sobre c2ebb51. A 070 continua uma migração aditiva ainda não publicada;
nunca editar esse arquivo depois de aplicado em ambiente persistente.
Não houve execução de migração, banco, serviço, commit, push ou PR pelo executor.

## Cadastro e exigência são independentes

physical_console_devices.profile_requirement_enabled começa false.
Proposta, aprovação para teste, suspensão, retirada, exclusão e mudança de conta
registram a identidade e sua versão. Desligada a exigência, nenhuma dessas ações
despublica, invalida testes, revoga pareamento, apaga evidências ou restringe roteiro,
reserva, preparo ou sessão. Renovação da mesma conta não muda sequer a versão.

O titular usa GET/POST /owner/consoles/{console_id}/profile. A proposta recebe
display_name, psn_account_id e expected_version; a conta é copiada do registro
PSN autorizado, normalizada de decimal/base64 little-endian e protegida por AES-GCM.
Nunca se devolve identidade, ciphertext ou HMAC na resposta pública.

Equipe com função admin, permissões de consoles e MFA conforme a política existente:

- GET /admin/consoles/{console_id}/profile: cadastro, versão e exigência.
- POST .../profile/review: profile_id, version e ação aprovar, suspender ou retirar.
- POST .../profile/adequacy: liga explicitamente a exigência e inicia sete dias.
  Repetir enquanto ligada não prorroga o prazo. Aviso aponta a /proprietario.
- DELETE .../profile/adequacy: desliga antes de existir qualquer prova física
  histórica e restaura apenas a publicação retirada pela própria exigência que
  ninguém alterou depois e que ainda satisfaz as regras legadas de publicação.
  Preserva estados/versionamento administrativos; não ressuscita aprovação antiga.

Não existe API que produza verificado ou habilitado. A oferta protegida continua
dependente de bancada/F3/F4. A ativação administrativa não certifica mídia ou controle.

## Exigência ligada

Na adequação inicial, enquanto o aparelho nunca teve perfil habilitado e o prazo
ainda está aberto, cadastro, proposta, revisão e teste supervisionado não retiram
a oferta nem bloqueiam a operação legada, publicação ou reserva. Isso não certifica
identidade nem autoriza rota protegida: F3/F4 continuam pendentes.

Nova reserva deve caber inteira antes do prazo, incluindo blocked_until (a margem
de preparo/limpeza): terminar exatamente no prazo é permitido; ultrapassá-lo é
recusado. Assim não se criam novos compromissos que já exigiriam resolução ao vencer.
Reservas anteriores à ativação seguem a resolução explícita descrita abaixo.

profile_first_enabled_at registra de forma permanente a primeira habilitação
física; retirar ou substituir esse perfil não devolve sete dias de dispensa.
A leitura da API informa first_enabled_at e initial_adequacy para distinguir essas fases.
Depois dessa habilitação, ou do vencimento inicial, mudança administrativa de perfil
respeita ocupações e reservas dos cadastros irmãos, incrementa a geração de
diagnóstico e retira a oferta. Evidências, títulos, roteiros,
validações e pareamentos permanecem com sua versão de origem; material antigo é
recusado pelos consumidores, sem apagar o histórico. Roteiro exige
expected_profile_version apenas quando já exigível. Conexão então exige reteste de cada canal.

Login falho/expirado e importação falha não revogam o perfil. Somente identidade
realmente alterada, ou exclusão/desativação da conta, o revoga. Triggers registram
a troca real inclusive com reserva existente: não recusam renovação da mesma conta
por ocupação nem deixam metadados antigos após o agente já ter mudado a identidade.
Quando já exigível, a troca real retira a oferta; autorização de mídia é escopo F3.

No vencimento, reserva não paga expira e libera hold/cupom. Reserva confirmada sem
sessão/preparo ativo vai para resolução explícita. O aviso profile_adequacy_expired
não afirma recebimento de pagamento nem início de estorno. A marca
profile_resolution_required também impede que callback de pagamento tardio
caia no reembolso automático por expiração comum. Não há concessão de crédito sem
pagamento nem estorno disparado pela adequação; a equipe decide a resolução.

Cada aparelho é processado em SAVEPOINT. expire_deadlines retorna expired e failed;
o worker expõe profile_deadlines_expired e profile_deadlines_failed. Falhas geram
auditoria profile.deadline_failed com tipo/SQLSTATE, sem dados de conta. Testes de
sucesso usam strict=True e recebem a exceção original, em vez de um zero silencioso.
Falha de um aparelho deixa seu prazo pendente sem reverter os demais. Falha no
levantamento não interrompe o tick.
Preparo bloqueado por perfil fica pendente com mensagem, sem comando ao agente e
sem impedir o preparo dos outros consoles.

## Evidências e validação

Na C2, a leitura das constraints identificou que release_reason='profile_adequacy'
não é permitido pelo CHECK da 004. Agora o hold é liberado com 'expired'; a causa
administrativa permanece no marcador e nas notas da reserva. O UPDATE com alias e
RETURNING é válido, e os guards de reserva ignoram os estados finais dessa operação.
O log completo da CI 46723291087 confirmou o CHECK nas duas falhas de vencimento.

Na terceira falha, o vencimento era concluído, mas faltava a notificação. O truncate
de users CASCADE das fixtures também leva notification_templates pela FK updated_by.
O novo código está agora no seed T, seguindo o mesmo mecanismo dos demais avisos,
sem sobrescrever modelos editados pelo operador. Há regressão para recriação do modelo.
Na parte do teste antes não alcançada, o callback usa agora source='webhook', permitido
pelo CHECK da 005; o provedor continua simulado. Não foi afrouxada nenhuma constraint.

publication_revision avança em toda escrita de is_published, inclusive false -> false.
A exigência grava profile_unpublished_revision somente ao retirar um console que
estava publicado. A reversão compara as revisões, valida canais/tarifa/jogo e consome
o marcador; retirada manual anterior ou posterior nunca é republicada por ela.

Log completo da CI 46719036631, integração 142899049175: as 20 falhas eram
15 UUIDs passados a set_config, três fixtures de console do titular sem tarifa
(a reserva não existia, gerando KeyError) e duas fixtures de migração: substituição
indevida da role PUBLIC e plataforma sem fabricante/família. Corrigidos os quatro
problemas sem remover ou afrouxar testes.

Local: 41 testes de política/contrato passaram; compilação Python e conferência do
patch. PostgreSQL e dependências de integração não estão disponíveis no sandbox.
CI: executar a suíte normal, incluindo test_console_profiles.py,
test_console_profiles_c1.py, test_console_profiles_c2.py, test_physical_console.py, test_psn_accounts.py e
unit_tests/test_profile_worker_c1.py. Não se afirma aprovação deles localmente.

Decisão pendente do dono: sessão sem perfil próprio do cliente. M-005 B não foi construído.
