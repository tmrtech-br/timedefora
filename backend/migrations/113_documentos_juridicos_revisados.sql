-- 113: Estrutura para elegibilidade 18+, direito de arrependimento (art. 49 CDC)
-- e rascunhos revisados dos cinco instrumentos jurídicos.
-- Nenhum documento novo é publicado automaticamente (is_current=false, requires_legal_review=true).
-- Documentos vigentes e aceites históricos permanecem intactos.

alter table public.users
  add column if not exists adult_confirmed_at timestamptz;

alter table public.cancellation_requests
  add column if not exists request_kind text not null default 'cancellation';

do $$ begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'cancellation_requests_request_kind_check'
  ) then
    alter table public.cancellation_requests
      add constraint cancellation_requests_request_kind_check
      check (request_kind in ('cancellation', 'withdrawal'));
  end if;
end $$;

-- =====================================================================
-- Rascunhos revisados (somente após validação jurídica e parâmetros completos)
-- =====================================================================

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values (
  'terms',
  '2.0-revisao-juridica',
  'Termos de Uso',
  $terms_v2$
Estes Termos de Uso regulam o acesso e o uso da plataforma Time de Fora, disponível em timedefora.com.br, operada por {empresa}{empresa_documento}{empresa_endereco}, doravante denominada Plataforma. O atendimento está disponível em {canal_suporte} e {email_suporte}.

## 1. Identificação e objeto
Estes termos regulam a contratação de acesso remoto e temporário a consoles físicos, mediante transmissão de vídeo e envio de comandos pelo navegador. O serviço depende da disponibilidade indicada antes da compra. A contratação não transfere a propriedade do equipamento nem concede licença autônoma de jogo, assinatura ou conta de terceiros. A oferta de cada jogo depende dos direitos e autorizações aplicáveis.

## 2. Elegibilidade e conta
A contratação é destinada exclusivamente a pessoas com 18 anos ou mais. O usuário deve declarar sua maioridade, fornecer dados verdadeiros, confirmar seu e-mail e manter suas credenciais protegidas. A conta é pessoal e não pode ser cedida. Em caso de suspeita de acesso indevido, o usuário deve comunicar o suporte para adoção de medidas de proteção. A responsabilidade por atos de terceiros será apurada conforme as circunstâncias e a legislação aplicável.
O nome de usuário pode aparecer na fila. Não inclua dados pessoais, conteúdo ofensivo ou identificadores de terceiros nesse campo.

## 3. Reserva e fila
Antes do pagamento, a Plataforma informa jogo, console, duração, preço total, horário e fuso (horário de Brasília). A reserva fica pendente por até {tempo_pagamento} minutos para confirmação do pagamento. Se a confirmação chegar após a expiração e não houver disponibilidade, a Plataforma solicitará a devolução integral, sem impor nova reserva.
No horário marcado, vale o intervalo confirmado, que não é movido pela fila. Na fila, o horário inicial é estimado e pode ser antecipado (quando um horário anterior é liberado) ou ajustado (quando uma sessão anterior atrasa), com aviso por notificação. Caso o usuário não possa ou não concorde em jogar após uma alteração relevante de horário, poderá solicitar cancelamento ou devolução pela área de sessões ou pelo suporte. O início e o término efetivos ficam visíveis na área de sessões.
O acesso é exclusivo durante o intervalo confirmado. O atraso imputável ao usuário não amplia automaticamente o término. É possível reconectar até o fim do intervalo. Falhas de disponibilidade serão tratadas conforme a Política de Agendamento, Cancelamento e Reembolso.

## 4. Pagamento
O pagamento é realizado por Pix por meio do intermediador informado no checkout (Mercado Pago). A confirmação depende da aprovação da transação. Fechar a página não cancela necessariamente um pagamento em processamento. A Plataforma disponibilizará a confirmação e os dados da contratação em meio acessível. Aplicam-se as condições de devolução da política específica e os direitos previstos em lei, incluindo o direito de arrependimento.

## 5. Uso permitido
O usuário deve respeitar as leis, as regras do jogo e as condições aplicáveis às plataformas utilizadas. É proibido acessar contas ou dados alheios, realizar compras ou resgates na conta do console, alterar configurações de segurança, compartilhar o acesso, utilizar trapaças ou interferir na integridade do serviço.
A Plataforma poderá interromper uma sessão para conter risco concreto, registrar a ocorrência e comunicar o motivo. Medidas definitivas serão proporcionais à gravidade e sujeitas a contestação pelo suporte. A interrupção não elimina direitos legais de reembolso ou reparação.

## 6. Disponibilidade e suporte
O serviço depende de energia, internet, consoles e serviços de terceiros. O teste de conexão é indicativo e não determina sozinho a origem de uma falha. Em indisponibilidade atribuível à operação, o usuário poderá escolher as soluções previstas na legislação e na Política de Agendamento, Cancelamento e Reembolso. A Plataforma analisará registros técnicos e informações fornecidas pelo usuário, sem presumir que toda falha decorre da conexão dele.

## 7. Direitos de terceiros e riscos da PlayStation Network
Marcas, jogos e conteúdos de terceiros pertencem aos respectivos titulares. Não há afiliação, patrocínio ou autorização comercial da Sony ou das editoras dos jogos sem confirmação expressa. Os Termos de Serviço da PlayStation Network estabelecem restrições ao uso comercial e ao acesso por terceiros, o que pode resultar em advertência, suspensão temporária ou bloqueio permanente de contas, jogos ou consoles por decisão exclusiva dos respectivos titulares, podendo afetar a disponibilidade ou a continuidade da sessão.
A ciência desses riscos não concede direitos de exploração nem afasta a responsabilidade legal da Plataforma perante o consumidor pela oferta, pela informação adequada e pela prestação do serviço contratado, nos termos do Código de Defesa do Consumidor.

## 8. Proprietários parceiros
Consoles podem pertencer a parceiros sujeitos aos Termos do Proprietário. A Plataforma comercializa as sessões em nome próprio e responde pelo atendimento ao jogador e pelo tratamento dos pedidos de cancelamento e reembolso. O jogador não deve negociar pagamentos diretamente com o proprietário.

## 9. Privacidade e transmissão
O tratamento de dados segue a Política de Privacidade. O Modo Espectador para pessoas na fila permanece desativado e oculto até a conclusão da revisão de direitos de transmissão, implantação de controles de privacidade e autorização específica dos envolvidos. Transmissões públicas externas, quando oferecidas, são identificadas como tal. Nenhum usuário recebe controle de uma sessão alheia por assistir a uma transmissão.

## 10. Encerramento e alterações
O usuário pode solicitar o encerramento da conta pelo Perfil ou pelo suporte, e exercer direitos sobre seus dados em Configurações ou pelo canal de privacidade. Registros necessários ao cumprimento de obrigações legais e ao exercício regular de direitos poderão ser conservados nos limites informados na Política de Privacidade.
Alterações relevantes serão comunicadas previamente por meio acessível. Reservas pagas permanecem sujeitas às condições aceitas na contratação, ressalvadas mudanças legais obrigatórias. Novo aceite será solicitado quando necessário. A legislação brasileira rege a relação e ficam preservados os direitos de acesso ao foro competente, inclusive o do domicílio do consumidor quando aplicável.
$terms_v2$,
  false,
  true,
  null
) on conflict (kind, version) do nothing;

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values (
  'cancellation',
  '2.0-revisao-juridica',
  'Política de Agendamento, Cancelamento e Reembolso',
  $cancel_v2$
Esta política complementa os Termos de Uso da plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco}, e explica como funcionam reservas, cancelamentos, arrependimento e devoluções. Contato: {canal_suporte} e {email_suporte}.

## 1. Como solicitar
Na área de sessões (página da própria reserva) ou em {canal_suporte}, informe a reserva e o pedido. A Plataforma confirmará o recebimento e fornecerá resposta fundamentada. O canal de sessões permite exercer o direito de arrependimento pela mesma ferramenta utilizada na contratação, sem prejuízo de outros meios disponíveis.

## 2. Arrependimento (art. 49 do CDC)
Nas contratações fora do estabelecimento comercial, aplica-se o direito de arrependimento do art. 49 do Código de Defesa do Consumidor, no prazo legal de 7 dias contado da contratação ou do recebimento do serviço, conforme o caso. O exercício válido implica devolução imediata dos valores pagos, monetariamente atualizados, nos termos legais.
O horário da reserva e a regra comercial de {antecedencia_reembolso} minutos não reduzem esse direito. A proximidade ou o início da sessão não geram negativa automática nem constituem renúncia automática. Não há penalidade automática nem exigência de justificativa para o exercício do direito legal de arrependimento. Pedidos envolvendo serviço já iniciado serão examinados individualmente à luz da legislação e das circunstâncias, com resposta fundamentada.

## 3. Cancelamento voluntário adicional
Com pelo menos {antecedencia_reembolso} minutos de antecedência do horário confirmado, o usuário poderá cancelar diretamente na área de sessões com reembolso integral automático.
Com antecedência menor, o usuário também poderá registrar o pedido na própria página da reserva ou no suporte. A equipe verificará primeiro a existência de direito legal à devolução (inclusive arrependimento). Fora das hipóteses legais, avaliará a possibilidade de revenda do horário, a antecedência, os custos efetivos e a proporcionalidade, comunicando o resultado fundamentado.

## 4. Atraso e ausência
O atraso do jogador não prorroga automaticamente o intervalo confirmado, sendo possível entrar ou reconectar até o fim do período. A ausência será registrada se não houver acesso durante o intervalo. A cobrança em caso de ausência depende da efetiva disponibilização do serviço e da inexistência de direito legal à devolução. Divergências poderão ser contestadas na área de sessões ou pelo suporte.

## 5. Falhas e alterações pela operação
Se o console, agente, transmissão, conta do console ou plataforma falhar, o usuário poderá optar, conforme o caso, por nova reserva, extensão disponível ou devolução do valor correspondente ao serviço não prestado. Se a falha comprometer a utilidade de toda a sessão, será oferecida devolução integral, sem prejuízo de outros direitos legais. A Plataforma não imporá crédito como única solução.
Se a causa for exclusivamente a conexão ou o equipamento do usuário, essa circunstância deverá ser demonstrada antes de negar ressarcimento por falha técnica. O resultado do teste de conexão, isoladamente, é insuficiente e não nega estorno automaticamente. Causas compartilhadas ou inconclusivas serão analisadas individualmente, preservada a legislação de proteção do consumidor.
Se a operação cancelar uma reserva ou alterar materialmente seu horário, oferecerá remarcação mediante concordância do usuário ou devolução integral. Pagamento confirmado após expiração da reserva provisória ({tempo_pagamento} minutos) sem disponibilidade será devolvido integralmente.

## 6. Devolução
A devolução será solicitada ao intermediador (Mercado Pago) pelo meio de pagamento original (Pix), imediatamente quando exigido por lei. A Plataforma informará a solicitação e acompanhará eventuais falhas. O crédito na conta depende do processamento pelas instituições envolvidas. O usuário receberá confirmação quando houver informação de conclusão. Cupons seguem as condições previamente divulgadas e não substituem a devolução do valor pago.

## 7. Contestação bancária e MED
O usuário pode procurar sua instituição financeira pelos canais próprios (inclusive pelo Mecanismo Especial de Devolução do Pix, quando aplicável). O suporte da Plataforma também está disponível. Contestações legítimas não motivam punição automática. Suspeitas de fraude serão apuradas com possibilidade de manifestação do usuário.
$cancel_v2$,
  false,
  true,
  null
) on conflict (kind, version) do nothing;

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values (
  'cancellation',
  'MEL-0015-v2',
  'Requisitos de Conexão e Pagamento',
  $conn_v2$
Estes requisitos integram a contratação realizada na plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco}, e devem ser lidos em conjunto com a Política de Agendamento, Cancelamento e Reembolso. Contato: {canal_suporte} e {email_suporte}.

## 1. Requisitos de conexão e teste de conexão direta
Para melhor experiência, recomendamos download de {min_download_mbps} Mbps ou mais, latência de até {max_rtt_ms} ms e variação de até {max_jitter_ms} ms no teste de velocidade/latência da plataforma. Esses valores são referências e não garantem desempenho. A rota de rede, o dispositivo, o servidor e o console também influenciam a sessão.
O teste de velocidade e latência é opcional e apenas indicativo: resultados elevados, inconclusivos ou ausentes não impedem a contratação nem retiram direitos de cancelamento, arrependimento ou atendimento.
Quando o limite mensal de retransmissão (relé/TURN) estiver esgotado para o período, o checkout poderá exigir a confirmação prévia do teste de conexão direta com o console antes de liberar o pagamento. Se a conexão direta não for confirmada nessa situação, o pagamento não é liberado e nenhuma cobrança é feita. Quando a venda ocorrer mediante conexão direta confirmada e o vídeo não chegar ao jogador na sessão, o caso será tratado como falha da operação com devolução integral.

## 2. Pagamento e reembolso
O pagamento por Pix ocorre pelo intermediador identificado no checkout (Mercado Pago). A reserva fica provisória por até {tempo_pagamento} minutos e depende da confirmação da transação. Consulte o preço, a duração e o horário antes de pagar.
Cancelamentos com pelo menos {antecedencia_reembolso} minutos de antecedência contam com reembolso integral automático. Pedidos com menor antecedência ou após o início são analisados individualmente, preservado o direito legal de arrependimento (art. 49 do CDC) e demais direitos previstos na Política de Agendamento, Cancelamento e Reembolso.

## 3. Registro de ciência
O registro de ciência poderá conter a versão do texto, o hash do conteúdo exibido, data e hora, identificador da conta e da reserva e a categoria do resultado do teste (ok, alto, inconclusivo ou não feito). Outros registros técnicos são tratados separadamente conforme a Política de Privacidade. A ciência destes requisitos não implica renúncia a direitos.
$conn_v2$,
  false,
  true,
  null
) on conflict (kind, version) do nothing;

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values (
  'owner_terms',
  '2.2-revisao-juridica',
  'Termos do Proprietário',
  $owner_v22$
Este termo regula a adesão de usuários maiores de 18 anos ("Proprietário") ao programa de aluguel de console da plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). O atendimento está disponível em {canal_suporte} e {email_suporte}. Para aderir é obrigatório ler e aceitar cada cláusula abaixo e confirmar com a senha da conta.

## 1. Participação
O Proprietário maior de 18 anos disponibiliza o tempo de uso de console sob sua guarda nos horários, jogos e preços cadastrados e aprovados. A Plataforma comercializa as sessões em nome próprio, opera a transmissão, atende o jogador e administra pagamentos e devoluções. A relação não pressupõe exclusividade, subordinação ou obrigação de disponibilizar horários. A natureza jurídica será apurada conforme a realidade da operação e a legislação aplicável.

## 2. Requisitos e disponibilidade
O Proprietário deve manter energia, conexão estável, console e jogos aptos à operação, conta em condições regulares e dados atualizados. Deve habilitar os recursos necessários à conexão remota quando disponíveis e remover do console dados pessoais, cartões salvos e compras com um clique. Os jogos e contas devem possuir autorizações suficientes para a utilização comercial proposta. A aprovação no portal não substitui essas autorizações.
Durante o preparo informado e as sessões confirmadas, o Proprietário e terceiros no local não devem utilizar o console, trocar perfis ou interromper a conexão. Para uso pessoal, devem pausar ou bloquear horários futuros com antecedência. O bloqueio não cancela reservas confirmadas. Em emergência, devem avisar imediatamente o suporte.

## 3. Remuneração
A proposta comercial vigente prevê {parcela_proprietario} ao Proprietário e {parcela_plataforma} à Plataforma sobre a base da venda, conforme o percentual vigente registrado na data da venda. A base e o valor estimado são exibidos no portal. [VALIDAR REGRA DE CUPONS COM O SISTEMA ANTES DA PUBLICAÇÃO: definir se cupons financiados pela Plataforma incidem sobre o preço cheio cadastrado ou sobre o valor líquido pago pelo jogador.] Cancelamentos e devoluções serão discriminados por venda. Alterações de percentual serão comunicadas operacionalmente com pelo menos 30 dias de antecedência antes da atualização do parâmetro e não alcançarão vendas anteriores.

## 4. Repasse
O repasse é processado manualmente pela equipe da Plataforma para chave Pix ou conta bancária válida de titularidade do Proprietário. Não há garantia de transferência automática nem de envio em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.
O portal exibe os valores a pagar, pendentes e pagos. A Plataforma comunicará impedimentos de envio. Valores não pagos por dados inválidos ou ausentes permanecem identificados e disponíveis para regularização, observados os direitos legais. A saída do programa não extingue créditos devidos.

## 5. Falhas e contestações
Quando houver falha, a Plataforma apurará a causa e informará o Proprietário sobre o impacto financeiro. Valores de sessões devolvidas ao jogador serão discriminados. Em prestação parcial, a apuração considerará o serviço efetivamente prestado e os direitos das partes. Custos de estorno e compensações não serão descontados automaticamente sem fundamento contratual válido, comprovação, comunicação e oportunidade de contestação.
Em caso de contestação bancária, poderá ser retido temporariamente o valor diretamente relacionado à transação em análise. A Plataforma informará o motivo, acompanhará a apuração e liberará valores devidos após a conclusão. O Proprietário poderá contestar pelo suporte, preferencialmente em 7 dias após a comunicação, sem perda de direitos legais.

## 6. Direitos e riscos da PlayStation Network e de terceiros
A PlayStation Network e os jogos estão sujeitos às condições dos respectivos titulares. Não há autorização comercial da Sony ou das editoras sem confirmação expressa. O uso comercial, o acesso por terceiros e a transmissão podem violar os termos da Sony e resultar em advertência, suspensão temporária ou banimento permanente da conta, dos jogos, das assinaturas e do próprio console, sem reembolso por parte dos titulares. O uso de conta dedicada pode reduzir impactos, mas não elimina esse risco.
A adesão não concede direitos de terceiros, não transfere ao Proprietário responsabilidade por atos exclusivos da Plataforma e não afasta obrigações legais aplicáveis a cada parte.

## 7. Acesso remoto e dados
O Proprietário autoriza a operação remota do console para preparar e prestar as sessões contratadas, nos limites das permissões necessárias. Testes e capturas de tela têm finalidade operacional definida, acesso restrito e retenção limitada conforme a Política de Privacidade. Dados de acesso, tokens e informações de repasse são protegidos e nunca exibidos ao jogador. Eventual ativação futura do Modo Espectador exigirá revisão de direitos, controles de privacidade e autorização específica.

## 8. Equipamento e tributos
O console permanece sob guarda do Proprietário. Desgaste normal e danos de origem externa serão avaliados segundo a causa e a responsabilidade de cada parte. A Plataforma responde por danos que lhe sejam legalmente imputáveis. Cada parte cumprirá suas obrigações tributárias, inclusive declarações, retenções e fornecimento de informações quando exigidos por lei.

## 9. Suspensão e encerramento
O Proprietário pode encerrar a participação pelo portal ou suporte, preservando as reservas confirmadas ou comunicando impedimento para atendimento ao jogador. A Plataforma poderá suspender novas vendas diante de risco técnico, fraude ou descumprimento, com informação do motivo e canal de revisão. Medida urgente poderá anteceder a manifestação quando necessária à proteção do serviço. Créditos incontroversos permanecem pagáveis.

## 10. Aceite e alterações
O aceite eletrônico registra a versão, o conteúdo aceito, seu hash, data, hora e identificação do usuário, com registros técnicos necessários à comprovação. Alterações relevantes serão comunicadas com antecedência mínima de 30 dias e exigirão novo aceite para novas disponibilizações. Reservas já contratadas serão preservadas. Aplicam-se as leis brasileiras e o foro legalmente competente, respeitada a proteção do consumidor quando aplicável.
$owner_v22$,
  false,
  true,
  null
) on conflict (kind, version) do nothing;

insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
values (
  'privacy',
  '2.0-revisao-juridica',
  'Política de Privacidade',
  $privacy_v2$
Esta Política de Privacidade explica como a plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco}, na qualidade de controladora, trata os dados pessoais de jogadores, proprietários e pessoas que procuram o suporte, conforme a Lei Geral de Proteção de Dados (Lei 13.709/2018 — LGPD). Canal de privacidade: {email_privacidade}. Encarregado (DPO): {encarregado_lgpd}.

## 1. Controlador e contato
Para dúvidas, solicitações de direitos dos titulares ou questões de privacidade, utilize a seção Configurações da conta, {canal_suporte} ou o e-mail {email_privacidade}.

## 2. Dados tratados
Tratamos dados de cadastro e autenticação (nome completo, nome de usuário, e-mail, hash de senha ou vínculo Google OAuth, declaração de maioridade de 18 anos), preferências, reservas, sessões, mapeamentos de controles, mensagens e anexos enviados ao suporte. Recebemos do intermediador de pagamentos informações de valor, situação e identificadores da transação (não armazenamos dados completos de cartão).
Para proprietários, tratamos informações do console, jogos, dados de repasse (chave Pix ou conta bancária, armazenados criptografados), identificação fiscal quando necessária e credenciais ou tokens necessários à conexão autorizada.
Registros técnicos podem incluir IP, data, hora, navegador, eventos de segurança, resultado categórico do teste de conexão e registros de aceite com versão, hash e conteúdo vigente na data da aceitação. Evite enviar senhas, documentos pessoais ou comprovantes completos ao assistente de IA ou em anexos de suporte além do estritamente necessário.

## 3. Finalidades e bases legais
Usamos dados necessários à conta, reserva, pagamento, transmissão, suporte e repasse para execução de contrato ou procedimentos preliminares solicitados pelo titular (art. 7º, V, LGPD). Cumprimos obrigações legais e regulatórias para registros exigidos pelo Marco Civil da Internet e informações fiscais e financeiras (art. 7º, II). A prevenção à fraude e a segurança da operação podem apoiar-se em legítimo interesse, mediante avaliação de necessidade e proteção dos direitos do titular (art. 7º, IX). O exercício regular de direitos justifica a guarda restrita de provas contratuais e financeiras (art. 7º, VI). Comunicações promocionais dependem de consentimento específico e revogável, separado do cadastro (art. 7º, I).

## 4. Compartilhamento, fornecedores e inteligência artificial
Compartilhamos somente o necessário com os operadores efetivamente utilizados na operação:
- Infraestrutura, hospedagem, banco de dados, armazenamento privado de anexos e rede/retransmissão WebRTC: Vercel, Supabase e Cloudflare;
- Autenticação opcional: Google (OAuth 2.0 / OpenID Connect, quando o usuário escolhe entrar com Google);
- Pagamentos e devoluções: Mercado Pago;
- Envio de e-mails transacionais: provedor de e-mail configurado (Resend ou SMTP);
- Conexão remota e jogos: serviços PlayStation Network (Sony), conforme a sessão contratada;
- Inteligência artificial no assistente de dúvidas e apoio interno ao atendimento: OpenAI (provedor ativo configurado).
Ao utilizar o assistente de IA, podem ser enviadas à OpenAI as mensagens digitadas, o histórico recente da conversa e dados limitados das próximas reservas do próprio usuário. No apoio interno à equipe, a IA pode processar assunto e mensagens de chamados, dados operacionais de consoles e registros técnicos de incidentes (com minimização de identificadores). O envio de anexos de chamados à IA permanece desativado por padrão e sujeito a controle explícito.
Respostas de suporte podem ser automatizadas em dúvidas simples. O usuário é informado quando interage com IA e pode solicitar atendimento humano e revisão de decisões exclusivamente automatizadas que afetem seus interesses (art. 20 da LGPD). Dados poderão ser fornecidos a autoridades mediante obrigação legal ou ordem judicial. Não comercializamos dados pessoais.

## 5. Transferências internacionais
Fornecedores como OpenAI, Google, Vercel, Supabase, Cloudflare e Resend podem tratar dados pessoais fora do Brasil (incluindo nos Estados Unidos e demais regiões de sua infraestrutura global). A Plataforma observa os arts. 33 a 36 da LGPD e a Resolução CD/ANPD nº 19/2024, exigindo garantias contratuais adequadas e mecanismos válidos de transferência. [PREENCHER E VALIDAR PAÍSES, CLÁUSULAS-PADRÃO OU MECANISMOS CONTRATUAIS EFETIVAMENTE FIRMADOS COM CADA OPERADOR ANTES DA PUBLICAÇÃO.]

## 6. Retenção e eliminação
Conservamos dados apenas pelo tempo necessário às finalidades informadas e às obrigações legais:
- Registros de acesso a aplicações (sessões de autenticação e conexões de jogo) sujeitos ao Marco Civil da Internet: mínimo de 6 meses [VALIDAR POLÍTICA DE EXPIRAÇÃO E PRESERVAÇÃO DE IP EM CASO DE EXCLUSÃO DE CONTA ANTES DA PUBLICAÇÃO];
- Registros operacionais de auditoria (`audit_logs`): seguem classes de retenção próprias (3, 7 ou 90 dias, conforme a natureza do evento, quando a rotina de retenção estiver ativa);
- Conversas com o assistente de IA no banco da Plataforma: até {retencao_ia_dias} dias (sem prejuízo da política de retenção própria do provedor de IA);
- Anexos de chamados de suporte: até {retencao_anexos_dias} dias após o fechamento do chamado;
- Documentos financeiros, fiscais, reservas, pagamentos, repasses e aceites contratuais: pelos prazos legais aplicáveis (em regra, até 5 anos para fins fiscais e prazos prescricionais aplicáveis ao exercício regular de direitos);
- Demais registros operacionais, auditoria e ciclo de expiração de backups: [COMPLETAR TABELA DE RETENÇÃO APROVADA ANTES DA PUBLICAÇÃO].
Após o encerramento da conta pelo Perfil, removemos ou anonimizamos os dados do perfil, credenciais, avatar e personalizações, preservando com acesso restrito apenas registros exigidos por lei ou necessários à execução de obrigações contratuais e defesa de direitos.

## 7. Direitos do titular
Você pode solicitar confirmação de tratamento, acesso, correção, anonimização, bloqueio ou eliminação de dados excessivos ou irregulares, portabilidade (inclusive exportação em Configurações), informações sobre compartilhamento, revogação de consentimento, eliminação de dados tratados com consentimento, oposição a tratamento irregular e revisão de decisões exclusivamente automatizadas. Responderemos nos prazos legais, com verificação proporcional de identidade, observando o prazo legal de até 15 dias para declaração completa de acesso. O titular também pode recorrer à Autoridade Nacional de Proteção de Dados (ANPD).

## 8. Segurança
Adotamos medidas técnicas e administrativas proporcionais de controle de acesso, HTTPS, hash seguro de senhas, criptografia de credenciais e dados de repasse, MFA para contas administrativas e registros de auditoria. Nenhum sistema é totalmente imune a incidentes. Em caso de incidente de segurança com risco ou dano relevante, realizaremos as comunicações exigidas pela LGPD e pela Resolução CD/ANPD nº 15/2024. Evite abrir telas sensíveis durante a sessão.

## 9. Modo Espectador
O Modo Espectador permanece desativado e oculto. Sua eventual ativação futura dependerá de avaliação prévia dos direitos de transmissão, implantação e validação de controles de proteção de tela, informação transparente e autorização específica do jogador e do proprietário, além da definição prévia dos prazos de retenção dos registros de acesso. O vídeo não é gravado sem finalidade, fundamento e aviso próprios.

## 10. Cookies e menores de 18 anos
Utilizamos cookies estritamente necessários para autenticação, proteção CSRF e funcionamento da sessão. Preferências de interface podem ser armazenadas localmente. Cookies opcionais que dependam de consentimento somente serão ativados mediante escolha específica.
A contratação é destinada exclusivamente a maiores de 18 anos. Caso sejam identificados dados de menores sem amparo legal, adotaremos medidas imediatas de proteção e eliminação conforme o melhor interesse do menor, mediante contato pelo canal de privacidade ({email_privacidade}).

## 11. Atualizações
A versão e a data de vigência constam sempre no topo desta página. Mudanças relevantes serão comunicadas previamente por meio acessível e, quando necessário, será solicitado novo consentimento ou aceite.
$privacy_v2$,
  false,
  true,
  null
) on conflict (kind, version) do nothing;
