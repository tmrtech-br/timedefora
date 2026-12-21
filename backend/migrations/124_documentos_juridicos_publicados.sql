-- 124: Card 478 — publica atomicamente os quatro documentos jurídicos revisados:
--   - terms 2.0 (sucede 1.0)
--   - cancellation 2.0 (sucede 1.0)
--   - owner_terms 2.3 (sucede 2.2 do Card 473: preserva Pix exclusivo e cláusula 2 da 2.1/2.2,
--     incorpora regra de cupons sobre o preço cheio com desconto da parte da Plataforma e
--     suspensão do prazo de repasse em apuração/estorno/cupom integral)
--   - privacy 1.2 (sucede 1.1 do Card 473: preserva Pix + dados bancários legados, atualiza
--     fornecedores reais incluindo Brevo/UE, países de transferência sem garantias não comprovadas,
--     access_records por 6 meses com expurgo automático e tabela de retenção coerente com o sistema)
-- Preserva todas as versões anteriores e todos os aceites históricos em policy_acceptances.
-- Mantém MEL-0015-v2 e checkout_connection_consent_enabled desligados.

set local lock_timeout = '3s';

do $$
declare
  v_company text;
  v_email   text;
begin
  -- Mesma trava exclusiva usada por owner_terms.lock() e pelas migrações 085 e 122.
  perform pg_advisory_xact_lock(390021);

  -- 1) Validação defensiva de company_legal_name (preserva valor válido; preenche provisório se ausente/vazio).
  select coalesce(btrim(value #>> '{}'), '')
    into v_company
    from public.global_settings
   where key = 'company_legal_name';
  v_company := coalesce(v_company, '');

  if v_company = '' then
    v_company := 'Time de Fora';
    insert into public.global_settings(key, value)
    values ('company_legal_name', to_jsonb(v_company))
    on conflict (key) do update set value = excluded.value, updated_at = now();
  elsif length(v_company) < 3 then
    raise exception 'Migração 124 recusada: company_legal_name inválido (mínimo 3 caracteres).';
  end if;

  -- 2) Validação defensiva de support_email (preserva valor válido; preenche padrão monitorado se vazio/noreply).
  select coalesce(btrim(value #>> '{}'), '')
    into v_email
    from public.global_settings
   where key = 'support_email';
  v_email := coalesce(v_email, '');

  if v_email = '' or v_email ~* '^(nao[-_.]?responda|no[-_.]?reply|noreply)(\+.*)?@' then
    v_email := 'suporte@timedefora.com.br';
    insert into public.global_settings(key, value)
    values ('support_email', to_jsonb(v_email))
    on conflict (key) do update set value = excluded.value, updated_at = now();
  elsif v_email !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' then
    raise exception 'Migração 124 recusada: support_email inválido.';
  end if;

  -- 3) Publica Termos de Uso 2.0 (preserva 1.0, 2.0-revisao-juridica e aceites históricos).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'terms'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'terms',
    '2.0',
    'Termos de Uso',
    $terms_v20$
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
O pagamento é realizado exclusivamente por Pix por meio do intermediador informado no checkout (Mercado Pago). A confirmação depende da aprovação da transação. Fechar a página não cancela necessariamente um pagamento em processamento. A Plataforma disponibilizará a confirmação e os dados da contratação em meio acessível. Cupons promocionais seguem as condições previamente divulgadas no momento do uso e não são convertidos em dinheiro. Aplicam-se as condições de devolução da política específica e os direitos previstos em lei, incluindo o direito de arrependimento.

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
O tratamento de dados segue a Política de Privacidade. O Modo Espectador para pessoas na fila permanece desativado e oculto até a conclusão da revisão de direitos de transmissão, implantação de controles de privacidade e autorização específica dos envolvidos. Transmissões públicas externas incorporadas de serviços de terceiros (como Twitch ou Kick), quando oferecidas, são identificadas como tal e sujeitas também às políticas desses provedores. Nenhum usuário recebe controle de uma sessão alheia por assistir a uma transmissão.

## 10. Encerramento e alterações
O usuário pode solicitar o encerramento da conta pelo Perfil ou pelo suporte, e exercer direitos sobre seus dados em Configurações ou pelo canal de privacidade. Registros necessários ao cumprimento de obrigações legais e ao exercício regular de direitos poderão ser conservados nos limites informados na Política de Privacidade.
Alterações relevantes serão comunicadas previamente por meio acessível. Reservas pagas permanecem sujeitas às condições aceitas na contratação, ressalvadas mudanças legais obrigatórias. Novo aceite será solicitado quando necessário. A legislação brasileira rege a relação e ficam preservados os direitos de acesso ao foro competente, inclusive o do domicílio do consumidor quando aplicável.
$terms_v20$,
    true,
    false,
    now()
  )
  on conflict (kind, version) do update
     set title                 = excluded.title,
         body                  = excluded.body,
         is_current            = true,
         requires_legal_review = false,
         published_at          = coalesce(public.policy_documents.published_at, excluded.published_at),
         updated_at            = now();

  -- 4) Publica Política de Agendamento, Cancelamento e Reembolso 2.0
  -- (preserva 1.0, 2.0-revisao-juridica, MEL-0015-v1-minuta, MEL-0015-v2 e aceites históricos; não altera MEL-0015-v2).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'cancellation'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'cancellation',
    '2.0',
    'Política de Agendamento, Cancelamento e Reembolso',
    $cancel_v20$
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
A devolução será solicitada ao intermediador (Mercado Pago) exclusivamente pelo meio de pagamento original (Pix), imediatamente quando exigido por lei. A Plataforma informará a solicitação e acompanhará eventuais falhas. O crédito na conta depende do processamento pelas instituições envolvidas. O usuário receberá confirmação quando houver informação de conclusão.
Em reservas contratadas com cupom promocional, a devolução financeira corresponde ao valor efetivamente pago pelo usuário; o cupom segue as condições previamente divulgadas e não substitui a devolução do valor pago.

## 7. Contestação bancária e MED
O usuário pode procurar sua instituição financeira pelos canais próprios (inclusive pelo Mecanismo Especial de Devolução do Pix, quando aplicável). O suporte da Plataforma também está disponível. Contestações legítimas não motivam punição automática. Suspeitas de fraude serão apuradas com possibilidade de manifestação do usuário.
$cancel_v20$,
    true,
    false,
    now()
  )
  on conflict (kind, version) do update
     set title                 = excluded.title,
         body                  = excluded.body,
         is_current            = true,
         requires_legal_review = false,
         published_at          = coalesce(public.policy_documents.published_at, excluded.published_at),
         updated_at            = now();

  -- 5) Publica Termos do Proprietário 2.3 (sucede 2.2 do Card 473; preserva 1, 2.0, 2.1, 2.2, 2.2-revisao-juridica e aceites).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'owner_terms'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'owner_terms',
    '2.3',
    'Termos do Proprietário — Aluguel de Console',
    $owner_v23$
Este termo regula a adesão de usuários maiores de 18 anos ("Proprietário") ao programa de aluguel de console da plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). O atendimento está disponível em {canal_suporte} e {email_suporte}. Para aderir é obrigatório ler e aceitar cada cláusula abaixo e confirmar com a senha da conta.

## 1. Participação
O Proprietário maior de 18 anos disponibiliza o tempo de uso de console sob sua guarda nos horários, jogos e preços cadastrados e aprovados. A Plataforma comercializa as sessões em nome próprio, opera a transmissão, atende o jogador e administra pagamentos e devoluções. A relação não pressupõe exclusividade, subordinação ou obrigação de disponibilizar horários. A natureza jurídica será apurada conforme a realidade da operação e a legislação aplicável.

## 2. Requisitos e disponibilidade
O Proprietário deve manter o console em condições de energia e internet para a conexão remota, com "Permanecer conectado à Internet" e "Ligar o console pela rede" ativos nos horários disponibilizados, usar internet estável, de preferência cabeada, manter jogos, atualizações e conta em condições regulares, remover do console dados pessoais, cartões salvos e compras com um clique, e manter seus dados atualizados. Os jogos e contas devem possuir autorizações suficientes para a utilização comercial proposta. A aprovação no portal não substitui essas autorizações.
Durante o preparo informado e as sessões confirmadas, o Proprietário e terceiros no local não podem usar ou ligar o console manualmente, trocar de perfil, abrir outro jogo nem jogar nele localmente, devendo mantê-lo no perfil cadastrado na Plataforma. O período de preparo começa antes da sessão, no horário informado pela Plataforma. Para uso pessoal fora desses períodos, devem pausar ou bloquear horários futuros ainda não vendidos com antecedência. O bloqueio ou pausa não cancela reservas já confirmadas. O uso local ou a troca de perfil durante o preparo ou a sessão pode interromper o acesso do jogador e levar ao bloqueio de novas reservas até conferência do console. Em emergência, o Proprietário deve avisar imediatamente o suporte.

## 3. Remuneração
A proposta comercial vigente prevê {parcela_proprietario} ao Proprietário e {parcela_plataforma} à Plataforma sobre a base da venda, conforme o percentual vigente registrado na data da venda. A base e o valor estimado são exibidos no portal.
Quando uma reserva utiliza cupom promocional da Plataforma, a participação do Proprietário incide sobre o preço cheio cadastrado para aquela sessão, sendo o valor do desconto suportado integralmente pela parcela da Plataforma. Reservas sem cupom seguem o valor efetivamente cobrado pela venda (reposições gratuitas concedidas sem cupom não geram repasse). Em caso de cancelamento ou devolução parcial ou integral ao jogador, a base de cálculo do repasse é reduzida na mesma proporção do valor devolvido, com discriminação por venda no portal. Sessões contratadas com cupom integral (sem cobrança no intermediador de pagamentos) passam por conferência operacional humana antes da liberação do repasse.
Alterações de percentual serão comunicadas operacionalmente com pelo menos 30 dias de antecedência antes da atualização do parâmetro e não alcançarão vendas anteriores.

## 4. Repasse
O repasse é apurado após o encerramento da sessão concluída sem pendências, agendado após o intervalo técnico de {prazo_repasse} e processado pela Plataforma exclusivamente por Pix para chave Pix válida de titularidade do Proprietário (mesmo CPF ou CNPJ). O cadastro de uma chave Pix válida no portal é obrigatório para publicar ou republicar consoles. Não há garantia de envio imediato em 10 minutos. Prazo operacional informado: {prazo_repasse_operacional}.
O prazo de repasse fica suspenso enquanto houver incidente técnico em apuração, pedido de cancelamento ou arrependimento em aberto, estorno em processamento, contestação bancária ou conferência operacional de cupom integral vinculada àquela venda.
O portal exibe os valores a pagar, retidos, pendentes e pagos. A Plataforma comunicará impedimentos de envio. Valores não pagos por chave Pix inválida ou ausente permanecem identificados e disponíveis para regularização até o cadastro de chave válida, preservando-se eventuais dados bancários já gravados antes da vigência desta regra apenas para regularização de créditos anteriores, observados os direitos legais. A saída do programa não extingue créditos devidos.

## 5. Falhas e contestações
Quando houver falha, a Plataforma apurará a causa e informará o Proprietário sobre o impacto financeiro. Valores de sessões devolvidas ao jogador serão discriminados. Em prestação parcial, a apuração considerará o serviço efetivamente prestado e os direitos das partes. Custos de estorno e compensações não serão descontados automaticamente sem fundamento contratual válido, comprovação, comunicação e oportunidade de contestação.
Em caso de contestação bancária ou pedido de devolução em análise, poderá ser retido temporariamente o valor diretamente relacionado à transação em apuração. A Plataforma informará o motivo, acompanhará a apuração e liberará valores devidos após a conclusão. O Proprietário poderá contestar pelo suporte, preferencialmente em 7 dias após a comunicação, sem perda de direitos legais.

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
$owner_v23$,
    true,
    false,
    now()
  )
  on conflict (kind, version) do update
     set title                 = excluded.title,
         body                  = excluded.body,
         is_current            = true,
         requires_legal_review = false,
         published_at          = coalesce(public.policy_documents.published_at, excluded.published_at),
         updated_at            = now();

  -- 6) Publica Política de Privacidade 1.2 (sucede 1.1 do Card 473; preserva 0.1/0.3/1.0/1.1/2.0-revisao-juridica e aceites).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'privacy'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'privacy',
    '1.2',
    'Política de Privacidade',
    $privacy_v12$
Esta Política de Privacidade explica como a plataforma Time de Fora, operada por {empresa}{empresa_documento}{empresa_endereco}, na qualidade de controlador, trata os dados pessoais de jogadores, proprietários e pessoas que procuram o suporte, conforme a Lei Geral de Proteção de Dados (Lei nº 13.709/2018 — LGPD). Canal de privacidade: {email_privacidade}. Encarregado (DPO) ou canal responsável pelo atendimento aos titulares: {encarregado_lgpd}.

## 1. Controlador e contato
Para dúvidas, solicitações de direitos dos titulares ou questões de privacidade, utilize a seção Configurações da conta, {canal_suporte} ou o e-mail {email_privacidade}.

## 2. Dados tratados
Tratamos dados de cadastro e autenticação (nome completo, nome de usuário, e-mail, hash seguro de senha ou vínculo Google OAuth, foto de perfil enviada pelo usuário ou importada opcionalmente do Google, declaração de maioridade de 18 anos e links de perfis públicos como Twitch, Kick ou Discord quando informados voluntariamente), preferências de notificação, favoritos, reservas, sessões, avaliações, mapeamentos de controles, mensagens e anexos enviados ao suporte. Recebemos do intermediador de pagamentos informações de valor, meio (Pix), situação e identificadores da transação (não armazenamos dados completos de cartão).
Para proprietários, tratamos informações do console, jogos, dados de repasse (chave Pix cadastrada no portal e, quando cadastrados em versões anteriores da plataforma, dados de conta bancária legados mantidos exclusivamente para regularização de créditos anteriores, todos armazenados criptografados), identificação fiscal quando necessária e credenciais ou tokens necessários à conexão remota autorizada.
Registros técnicos podem incluir endereço IP, data, hora, navegador, eventos de segurança, resultado categórico do teste de conexão e registros de aceite com versão, hash e conteúdo vigente na data da aceitação. Em caso de exclusão de conta, geramos um código criptográfico irreversível (HMAC) do e-mail para impedir recadastro indevido, sem manter o e-mail original em claro. Evite enviar senhas, documentos pessoais ou comprovantes completos ao assistente de IA ou em anexos de suporte além do estritamente necessário.

## 3. Finalidades e bases legais
Usamos dados necessários à conta, reserva, pagamento, transmissão, suporte e repasse para execução de contrato ou procedimentos preliminares solicitados pelo titular (art. 7º, V, LGPD). Cumprimos obrigações legais e regulatórias para registros de acesso exigidos pelo Marco Civil da Internet e informações fiscais e financeiras (art. 7º, II). A prevenção à fraude, o bloqueio de recadastro abusivo e a segurança da operação podem apoiar-se em legítimo interesse, mediante avaliação de necessidade e proteção dos direitos do titular (art. 7º, IX). O exercício regular de direitos justifica a guarda restrita de provas contratuais, técnicas e financeiras (art. 7º, VI). Comunicações promocionais dependem de consentimento específico e revogável, separado do cadastro (art. 7º, I).

## 4. Compartilhamento, fornecedores e inteligência artificial
Compartilhamos somente o necessário com os operadores e serviços efetivamente utilizados na operação:
- Infraestrutura própria no Brasil: servidor da API, rotinas de agendamento e limpeza, ConsoleAgent e armazenamento local de avatares;
- Hospedagem da interface web e roteamento HTTP: Vercel Inc.;
- Banco de dados PostgreSQL e armazenamento privado de anexos de suporte: Supabase, Inc. (projeto hospedado na região AWS São Paulo — Brasil);
- Túnel seguro da API, retransmissão de vídeo e áudio WebRTC (TURN, quando necessária), medição agregada de tráfego TURN e teste de velocidade do navegador: Cloudflare, Inc.;
- Envio de e-mails transacionais e avisos: Brevo (Sendinblue SAS, via SMTP);
- Autenticação opcional, importação opcional de foto de perfil e servidor público STUN para negociação de conexão WebRTC: Google LLC;
- Pagamentos e devoluções por Pix: Mercado Pago (MercadoPago.com Representações Ltda. / Grupo Mercado Livre);
- Conexão remota e operação dos consoles contratados: serviços PlayStation Network e PlayStation App (Sony Interactive Entertainment);
- Inteligência artificial no assistente de dúvidas e apoio interno à operação: OpenAI (OpenAI, L.L.C., provedor configurado).

Ao utilizar o assistente de IA, podem ser enviadas à OpenAI as mensagens digitadas, o histórico recente da conversa e dados limitados das próximas reservas do próprio usuário (código, situação e horário). No apoio interno à equipe, conforme os recursos habilitados nos parâmetros do sistema, a IA pode processar assunto e mensagens de chamados, dados operacionais de consoles, registros técnicos de incidentes (com mascaramento prévio de e-mails, IPs, documentos, URLs e códigos longos) e, em quedas registradas do console PS5, uma captura pontual reduzida da tela do console exclusivamente para classificação técnica da tela (sem gravação da imagem no servidor). O envio de anexos de chamados de suporte à IA permanece desligado por padrão e sujeito a controle explícito.
Respostas de suporte podem ser automatizadas em dúvidas simples quando esse recurso estiver ativo. O usuário é informado quando interage com IA e pode solicitar atendimento humano e revisão de decisões exclusivamente automatizadas que afetem seus interesses (art. 20 da LGPD).
A sincronização do catálogo público de jogos (IGDB/Twitch) utiliza apenas metadados públicos de títulos e não envia dados pessoais de usuários. Quando o usuário opta por assistir a transmissões públicas externas incorporadas (Twitch ou Kick), o navegador se conecta diretamente a esses serviços, sujeitos às políticas próprias de cada plataforma. Dados poderão ser fornecidos a autoridades mediante obrigação legal ou ordem judicial. Não comercializamos dados pessoais.

## 5. Transferências internacionais
Parte dos operadores efetivamente utilizados trata ou transita dados pessoais fora do Brasil, conforme sua sede e arquitetura:
- **Brasil:** infraestrutura própria da API e ConsoleAgent; banco de dados PostgreSQL e armazenamento de anexos no Supabase (região AWS São Paulo — `sa-east-1`); operação local de pagamentos do Mercado Pago no Brasil;
- **União Europeia (França, Alemanha e Bélgica):** Brevo (Sendinblue SAS), para envio de e-mails transacionais — jurisdição abrangida pela Decisão de Adequação entre Brasil e União Europeia (Resolução CD/ANPD nº 32/2026, art. 33, I, da LGPD), observada a lista de suboperadores do fornecedor;
- **Estados Unidos e rede global de infraestrutura/borda:** Vercel Inc. (hospedagem web e roteamento HTTP), Cloudflare, Inc. (túnel, TURN e teste de velocidade em rede Anycast global), Google LLC (Google OAuth e servidor STUN), OpenAI, L.L.C. (processamento de IA via API), plano de controle, suporte e suboperadores da Supabase, Inc., infraestrutura em nuvem do Grupo Mercado Livre (que pode envolver Estados Unidos e América Latina) e Sony Interactive Entertainment LLC (PlayStation Network);
- **Japão e infraestrutura global:** Sony Interactive Entertainment Inc. / Grupo Sony, nos serviços PlayStation Network.

As transferências para a União Europeia observam a Resolução CD/ANPD nº 32/2026. Para operadores sediados nos Estados Unidos, no Japão ou com infraestrutura global, os respectivos fornecedores disponibilizam termos e políticas próprios de proteção de dados, e a Plataforma busca conformidade contínua aos arts. 33 a 36 da LGPD e à Resolução CD/ANPD nº 19/2024. Informações atualizadas sobre os operadores e mecanismos aplicáveis podem ser solicitadas pelo canal de privacidade ({email_privacidade}).

## 6. Retenção, expiração e eliminação
Conservamos dados apenas pelo tempo necessário às finalidades informadas e ao cumprimento de obrigações legais, conforme o funcionamento real do sistema:

| Categoria de dados | Prazo de retenção e mecanismo de expiração | Comportamento na exclusão de conta |
|---|---|---|
| Registros de acesso a aplicações (Marco Civil da Internet, art. 15 — tabela dedicada `access_records`: identificador interno da conta, IP, data/hora e origem de eventos autenticados: login, início/fim de transmissão e atividade) | **6 meses** a partir do evento, com acesso restrito no banco (sem exposição em API ou exportação automatizada do perfil) e **expurgo automático contínuo** em lotes após 6 meses | **Preservados** de forma isolada pelo prazo legal de 6 meses (sem navegador nem conteúdo), enquanto IP e navegador são limpos imediatamente das sessões operacionais |
| Sessões de autenticação, códigos temporários e credenciais efêmeras | Sessão web válida por 14 dias (revogável a qualquer momento); códigos de e-mail por 10 min; recuperação de senha por 30 min; estados OAuth por 10 min; credenciais TURN efêmeras não gravadas em banco/disco (TTL em minutos) | Sessões revogadas; IP, navegador e tokens limpos; códigos, MFA, vínculos OAuth e preferências apagados imediatamente |
| Dados de perfil, avatar local, favoritos, mapeamentos de controle e dados de repasse (chave Pix / conta bancária legada) | Enquanto a conta estiver ativa | Removidos ou anonimizados imediatamente (após conclusão de eventuais pendências operacionais, financeiras ou de desligamento de console/PSN) |
| Bloqueio de reutilização de e-mail após exclusão | Código HMAC irreversível (sem e-mail em claro) mantido para prevenção à fraude e impedimento de recadastro | Gerado na exclusão da conta e mantido sob acesso restrito |
| Conversas com o assistente de IA (no banco da Plataforma) | Até **{retencao_ia_dias} dias** (padrão: 5 dias), com **expurgo automático** pelo worker; no provedor de IA (OpenAI API), aplicam-se a política e os prazos próprios de retenção e segurança da API da OpenAI conforme os termos vigentes da conta do controlador | Seguem o expurgo automático; sugestões internas vinculadas a chamados e incidentes não mantêm dados cadastrais diretos |
| Anexos de chamados de suporte (Supabase Storage privado) e mensagens de suporte | Anexos mantidos por até **{retencao_anexos_dias} dias** após o fechamento do chamado (padrão: 5 dias), com **expurgo automático** do arquivo no Storage | Anexos marcados e apagados do Storage pela fila de limpeza; textos de mensagens e assuntos de chamados são anonimizados |
| Amostras de saúde dos consoles e telemetria técnica de vídeo | Amostras de saúde do console: **7 dias** com **expurgo automático**; telemetria de diagnóstico de vídeo: somente em memória volátil (sem gravação em banco e sem dados pessoais) | Sem vinculação cadastral direta |
| Registros operacionais de auditoria (`audit_logs`) | Preservados com acesso restrito e campos sensíveis redigidos enquanto a rotina automática de retenção por classes estiver desativada; quando ativada, aplicam-se os prazos de **90 dias** (financeiro, cupons e LGPD), **7 dias** (ações administrativas, reservas, usuários, IA, perfis e parâmetros) e **3 dias** (demais eventos operacionais), preservadas 10 ações de estado técnico enquanto necessárias | Preservados com acesso restrito e campos sensíveis redigidos |
| Reservas, pagamentos, estornos, apurações/repasses, aceites contratuais (com versão, texto e hash), provas imutáveis do PS App e protocolos LGPD | Conservados pelos **prazos legais aplicáveis** (em regra, mínimo de **5 anos** para fins fiscais/tributários e prazos prescricionais aplicáveis ao exercício regular de direitos) | Preservados com acesso restrito e remoção de textos livres desnecessários (sem apagamento integral de provas contratuais, fiscais e financeiras) |
| Logs operacionais locais e cópias de segurança | Logs sanitizados do supervisor rotacionam localmente a 1 MiB (até 3 arquivos anteriores por processo); backups locais de configuração do servidor **não incluem o banco de dados** | Eventuais cópias de segurança do banco mantidas pelo provedor de banco ou pelo controlador, quando existentes, seguem o ciclo operacional aplicável com acesso restrito |

Após o encerramento da conta pelo Perfil (mediante confirmação de identidade e inexistência de impedimentos pendentes), removemos ou anonimizamos os dados do perfil, credenciais, avatar, anexos e personalizações, preservando com acesso restrito apenas os registros exigidos por lei ou necessários à execução de obrigações contratuais e defesa de direitos, nos termos acima.

## 7. Direitos do titular
Você pode solicitar confirmação de tratamento, acesso, correção, anonimização, bloqueio ou eliminação de dados excessivos ou irregulares, portabilidade (inclusive exportação em Configurações), informações sobre compartilhamento, revogação de consentimento, eliminação de dados tratados com consentimento, oposição a tratamento irregular e revisão de decisões exclusivamente automatizadas. Responderemos nos prazos legais, com verificação proporcional de identidade, observando o prazo legal de até 15 dias para declaração completa de acesso. O titular também pode recorrer à Autoridade Nacional de Proteção de Dados (ANPD).

## 8. Segurança
Adotamos medidas técnicas e administrativas proporcionais de controle de acesso, HTTPS, hash seguro de senhas (Argon2id), criptografia de credenciais e dados de repasse, verificação em duas etapas (MFA) no acesso administrativo e na vinculação de console pela PS App, proteção contra excesso de requisições e registros de auditoria. Nenhum sistema é totalmente imune a incidentes. Em caso de incidente de segurança com risco ou dano relevante, realizaremos as comunicações exigidas pela LGPD e pela Resolução CD/ANPD nº 15/2024. Evite abrir telas sensíveis durante a sessão.

## 9. Modo Espectador
O Modo Espectador permanece desativado e oculto. Sua eventual ativação futura dependerá de avaliação prévia dos direitos de transmissão, implantação e validação de controles de proteção de tela, informação transparente e autorização específica do jogador e do proprietário, além da definição prévia dos prazos de retenção dos registros de acesso. O vídeo não é gravado sem finalidade, fundamento e aviso próprios.

## 10. Cookies e menores de 18 anos
Utilizamos cookies estritamente necessários para autenticação, proteção CSRF e funcionamento da sessão. Preferências de interface podem ser armazenadas localmente. Não utilizamos cookies de publicidade ou rastreamento comportamental de terceiros; cookies opcionais que dependam de consentimento somente serão ativados mediante escolha específica. Caso o usuário opte por abrir transmissões incorporadas de terceiros (Twitch ou Kick), esses serviços poderão aplicar suas próprias políticas de cookies.
A contratação é destinada exclusivamente a maiores de 18 anos. Caso sejam identificados dados de menores sem amparo legal, adotaremos medidas imediatas de proteção e eliminação conforme o melhor interesse do menor, mediante contato pelo canal de privacidade ({email_privacidade}).

## 11. Atualizações
A versão e a data de vigência constam sempre no topo desta página. Mudanças relevantes serão comunicadas previamente por meio acessível e, quando necessário, será solicitado novo consentimento ou aceite.
$privacy_v12$,
    true,
    false,
    now()
  )
  on conflict (kind, version) do update
     set title                 = excluded.title,
         body                  = excluded.body,
         is_current            = true,
         requires_legal_review = false,
         published_at          = coalesce(public.policy_documents.published_at, excluded.published_at),
         updated_at            = now();

  -- 7) Garante owner_terms_v21_enabled=false na mesma transação atômica (idempotente; não liga MEL-0015-v2).
  insert into public.global_settings(key, value)
  values ('owner_terms_v21_enabled', 'false'::jsonb)
  on conflict (key) do update set value = 'false'::jsonb, updated_at = now();
end $$;
