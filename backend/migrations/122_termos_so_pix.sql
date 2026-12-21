-- 122: Card 473 — publica atomicamente Termos do Proprietário 2.2 (cláusula 2 ampliada da 2.1 + repasse somente Pix)
-- e Política de Privacidade 1.1 (somente Pix mantendo transparência LGPD sobre dados bancários legados),
-- desliga owner_terms_v21_enabled e preenche company_legal_name ("Time de Fora", provisório) e
-- support_email ("suporte@timedefora.com.br") quando ausentes/vazios.
-- Preserva todas as versões anteriores e todos os aceites históricos em policy_acceptances.

set local lock_timeout = '3s';

do $$
declare
  v_company text;
  v_email   text;
begin
  -- Mesma trava exclusiva usada por owner_terms.lock() e pelos triggers da 085.
  perform pg_advisory_xact_lock(390021);

  -- 1) company_legal_name: preenche "Time de Fora" (provisório) se ausente/vazio; falha sem alterar nada se inválido.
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
    raise exception 'Migração 122 recusada: company_legal_name inválido (mínimo 3 caracteres).';
  end if;

  -- 2) support_email: preenche "suporte@timedefora.com.br" se ausente/vazio ou nao-responda/noreply; falha se inválido.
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
    raise exception 'Migração 122 recusada: support_email inválido.';
  end if;

  -- 3) Publica owner_terms 2.2 como vigente (preserva 2.0, 2.1, 2.2-revisao-juridica e aceites históricos).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'owner_terms'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'owner_terms',
    '2.2',
    'Termos do Proprietário — Aluguel de Console',
    $owner_v22_pix$
Este termo regula a adesão de usuários ("Proprietário") ao programa de aluguel de console da plataforma timedefora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). Para aderir é obrigatório ler e aceitar cada cláusula abaixo e confirmar com a sua senha. O aceite eletrônico, com registro de data, hora, IP e versão, tem validade jurídica (MP 2.200-2/2001, art. 10, § 2º, e Lei 14.063/2020). Dúvidas: {email_suporte}.

## 1. Objeto
O Proprietário disponibiliza o tempo ocioso do seu console (PlayStation 4 ou 5) para que jogadores da Plataforma joguem remotamente, nos dias, horários, jogos e preço que ele cadastrar e a Plataforma aprovar. A Plataforma vende as sessões em nome próprio, recebe os pagamentos, atende os jogadores, opera a conexão (agente, transmissão e controle) e repassa ao Proprietário a parte que lhe cabe. Não há vínculo empregatício, sociedade, franquia ou representação entre as partes.

## 2. Requisitos e compromissos do Proprietário
Manter o console em condições de energia e internet para a conexão remota, com "Permanecer conectado à Internet" e "Ligar o console pela rede" ativos nos horários disponibilizados; usar internet estável, de preferência cabeada, com a velocidade mínima indicada no teste da Plataforma; e manter energia elétrica adequada.
Durante os horários vendidos e durante o preparo de cada reserva, você e outras pessoas no local não podem usar ou ligar o console manualmente, trocar de perfil, abrir outro jogo nem jogar nele localmente. Mantenha o console no perfil cadastrado na Plataforma e nas condições de energia e internet exigidas para a conexão remota. A Plataforma poderá ligar e operar o console remotamente para preparar e prestar o serviço.
O período de preparo começa antes da sessão, no horário informado pela Plataforma. Deixe o console livre desde esse horário até o encerramento da sessão. Para usar o console fora desses períodos, pause com antecedência os horários ainda não vendidos. Pausar a disponibilidade não libera o uso durante reservas já confirmadas.
O uso local ou a troca de perfil pode interromper o acesso do jogador. Se isso ocorrer, a Plataforma poderá avisar você e bloquear novas reservas do console até verificar que ele está pronto para voltar a atender. Você deverá deixar o console no perfil cadastrado e seguir as orientações do suporte para restabelecer a conexão. A Plataforma poderá tentar reconectar a sessão, mas não garante que a reconexão será possível.
Manter jogos, atualizações de sistema e de jogos e a conta PSN em dia, e retirar do console dados pessoais, métodos de pagamento salvos e compras com um clique.
Fornecer informações verdadeiras sobre o console, a conta PSN, os jogos e os dados de repasse, e mantê-las atualizadas.

## 3. Remuneração e percentuais
Por sessão concluída, o Proprietário recebe {parcela_proprietario} do valor efetivamente pago pelo jogador, e a Plataforma retém {parcela_plataforma}, que remunera intermediação, processamento de pagamentos, infraestrutura, atendimento e marketing. Os percentuais vigentes são os indicados neste termo na data da venda; mudanças são avisadas com pelo menos 30 dias de antecedência e não alcançam vendas já realizadas.
A base de cálculo é o valor pago pelo jogador, descontados reembolsos, cancelamentos e contestações daquela venda. Descontos de cupons promocionais criados pela Plataforma não reduzem a parte do Proprietário abaixo do preço que ele cadastrou, salvo se ele aderir à promoção.

## 4. Repasse dos valores
O repasse é processado pela Plataforma por Pix para a chave Pix cadastrada pelo Proprietário no portal, após {prazo_repasse} do fim de cada sessão concluída sem problemas (prazo operacional: em até 2 dias úteis após o encerramento da sessão). A cada envio, o Proprietário recebe e-mail com o valor, os dados da sessão e a confirmação do envio.
O cadastro de uma chave Pix válida em nome do próprio Proprietário (mesmo CPF/CNPJ) é obrigatório para publicar ou republicar consoles no portal. Sem chave Pix cadastrada e válida, NÃO há envio: os valores ficam retidos, sem juros ou correção, até o cadastro, e são enviados no ciclo seguinte (destinos bancários já gravados antes desta regra são preservados apenas para regularização de créditos anteriores). Valores não reclamados seguem os prazos legais de prescrição.
Sessões com incidente em análise ficam retidas até a conclusão da análise.

## 5. Estornos e falhas
Falha da Plataforma (infraestrutura, transmissão, agente, sistema de pagamento): o jogador é reembolsado ou remarcado pela Plataforma. Não há repasse sobre o valor reembolsado; quando a sessão tiver sido parcialmente prestada, a Plataforma pode, a seu critério, pagar a parte proporcional ao Proprietário.
Falha do Proprietário (console desligado ou sem internet, uso do console durante a sessão, jogo ausente, conta PSN bloqueada, desconectada ou com senha trocada, dados falsos): o jogador recebe reembolso integral, o repasse daquela venda é cancelado e os custos de processamento do estorno podem ser descontados de repasses futuros. Falhas repetidas levam à suspensão do console ou do programa.
Falha ou ausência do jogador (atraso, não comparecimento, problemas da internet dele): a sessão é considerada prestada conforme a Política de Cancelamento e o repasse é mantido.
Contestação (chargeback) ou fraude: o repasse fica suspenso até a decisão; se o valor já tiver sido repassado e a contestação for perdida, ele pode ser compensado em repasses futuros, com aviso prévio.
Cada caso fica registrado no portal, com o motivo, e o Proprietário pode contestar a classificação pelo suporte em até 7 dias.

## 6. Conta PSN: risco de bloqueio
O Proprietário declara saber que pode perder a conta PSN e o acesso a jogos, assinaturas e saldo. Os Termos de Serviço da PlayStation Network são da Sony e proíbem, entre outras coisas, o uso comercial do serviço, o compartilhamento de credenciais e o acesso por terceiros. O aluguel do console e o acesso remoto por outra pessoa, de outros endereços IP e locais, podem ser entendidos pela Sony como violação desses termos, levando a advertência, suspensão temporária ou banimento permanente da conta e, em alguns casos, do próprio console, sem aviso e sem reembolso por parte da Sony.
A Plataforma não tem vínculo com a Sony, não controla essas decisões e não indeniza perdas de conta, jogos, assinaturas ou console decorrentes delas. Para reduzir o risco, recomendamos usar uma conta PSN dedicada ao aluguel, sem cartão salvo e sem itens de alto valor. O Proprietário adere por sua livre escolha e assume integralmente esse risco.

## 7. Segurança, privacidade e acesso
A Plataforma guarda os tokens de acesso da PSN e os dados de repasse criptografados e nunca mostra ao jogador e-mail, senha ou dados de pagamento da conta. O jogador só controla o jogo durante a sessão; telas sensíveis podem ser bloqueadas. O Proprietário autoriza a Plataforma a ligar, colocar em repouso, abrir jogos e fazer testes e capturas de tela do console para operar e conferir o serviço, nos limites da Política de Privacidade.

## 8. Equipamento e responsabilidades
O console permanece sob a guarda e propriedade do Proprietário. A Plataforma não responde por desgaste natural, danos elétricos, quedas de energia ou internet, furto ou defeitos do equipamento, nem por multas ou cobranças da operadora de internet. O jogador não tem acesso físico ao console. O Proprietário pode, se desejar, contratar seguro próprio.

## 9. Tributos e informações fiscais
Os valores recebidos são rendimentos do Proprietário, que é o único responsável por declará-los e recolher os tributos devidos. A Plataforma pode exigir CPF ou CNPJ, emitir informes de rendimentos e fazer as retenções que a lei determinar.

## 10. Vigência, suspensão e saída
O programa vigora por prazo indeterminado. O Proprietário pode sair a qualquer momento pelo portal ou pelo suporte, honrando ou cancelando com antecedência as reservas já confirmadas (cancelamentos geram reembolso ao jogador). A Plataforma pode recusar, suspender ou encerrar a participação em caso de fraude, falhas repetidas, violação deste termo ou determinação legal. Valores devidos por sessões concluídas são pagos mesmo após a saída, descontados eventuais estornos.

## 11. Disposições gerais e foro
Este termo integra os Termos de Uso e a Política de Privacidade. Alterações são avisadas com 30 dias de antecedência e exigem novo aceite para continuar no programa. Aplicam-se as leis brasileiras. Fica eleito o foro do domicílio do Proprietário quando ele for consumidor; nos demais casos, o foro da sede da Plataforma.
$owner_v22_pix$,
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

  -- 4) Publica privacy 1.1 como vigente (preserva 1.0, 2.0-revisao-juridica e aceites históricos).
  update public.policy_documents
     set is_current = false,
         updated_at = now()
   where kind = 'privacy'
     and is_current;

  insert into public.policy_documents (kind, version, title, body, is_current, requires_legal_review, published_at)
  values (
    'privacy',
    '1.1',
    'Política de Privacidade',
    $privacy_v11_pix$
Esta política explica como {empresa}{empresa_documento} ("timedefora", "nós"), na qualidade de controladora, trata os seus dados pessoais, em conformidade com a Lei Geral de Proteção de Dados (Lei 13.709/2018 — LGPD). Contato do encarregado (DPO): {email_suporte}.

## 1. Dados que coletamos
Cadastro: nome completo, nome de usuário, e-mail, senha (guardada somente como hash seguro), foto de perfil opcional e preferências de notificação.
Uso do serviço: reservas, filas, sessões, tempo jogado, mapeamento de teclas, chamados de suporte e mensagens.
Pagamentos: valor, meio (Pix ou cartão), situação e identificadores da transação. Dados de cartão são tratados apenas pelo intermediador de pagamentos.
Segurança e registros: endereço IP, data e hora de acesso, navegador, dispositivo, sessões ativas e registros de auditoria, guardados pelo prazo do Marco Civil da Internet.
Proprietários: além do acima, dados do console, conta PSN vinculada (tokens de acesso guardados criptografados), dados de repasse (chave Pix e, quando cadastrados anteriormente em versões anteriores da plataforma, dados de conta bancária legados mantidos para regularização, todos guardados criptografados), CPF/CNPJ quando exigido para fins fiscais e o histórico de aceite dos termos.

## 2. Para que usamos e com qual base legal
Executar o contrato (art. 7º, V): criar a conta, reservar, cobrar, liberar o console, enviar avisos da sessão, fazer repasses a proprietários e prestar suporte.
Cumprir obrigações legais (art. 7º, II): guardar registros de acesso, documentos fiscais e financeiros.
Legítimo interesse (art. 7º, IX): prevenir fraudes, manter a segurança, melhorar o serviço e medir o uso, sempre com o mínimo de dados necessário.
Consentimento (art. 7º, I): envio de novidades e promoções por e-mail, que você pode revogar a qualquer momento.

## 3. Com quem compartilhamos
Somente o necessário com: intermediadores de pagamento (processar Pix, cartão, estornos e repasses); provedor de e-mail (avisos transacionais); provedores de hospedagem, banco de dados e rede (infraestrutura do site); e autoridades, quando houver obrigação legal ou ordem judicial. Nas filas e transmissões públicas aparece apenas o seu nome de usuário. Não vendemos dados pessoais.

## 4. Transferência internacional
Alguns fornecedores de infraestrutura podem processar dados fora do Brasil. Nesses casos exigimos garantias adequadas de proteção, conforme os arts. 33 a 36 da LGPD.

## 5. Por quanto tempo guardamos
Enquanto a conta estiver ativa e pelo tempo necessário às finalidades acima. Registros de acesso: no mínimo 6 meses (Marco Civil). Dados financeiros e fiscais: pelo prazo da legislação tributária (em regra, 5 anos). Após a exclusão da conta, os dados pessoais são anonimizados, salvo os que a lei manda guardar.

## 6. Seus direitos
Você pode, a qualquer momento: confirmar o tratamento e acessar seus dados; corrigir dados incompletos ou desatualizados; pedir anonimização, bloqueio ou eliminação de dados desnecessários; pedir a portabilidade; saber com quem compartilhamos; revogar o consentimento; e pedir a exclusão da conta. Faça o pedido em Perfil > Privacidade ou pelo e-mail {email_suporte}. Respondemos em até 15 dias. Você também pode reclamar à Autoridade Nacional de Proteção de Dados (ANPD).

## 7. Segurança
Usamos conexão criptografada (HTTPS), senhas com hash forte, verificação em duas etapas para a equipe, criptografia de credenciais e dados de repasse, controle de acesso por perfil e registros de auditoria. Durante as sessões, telas sensíveis do console podem ser ocultadas da transmissão. Em caso de incidente de segurança relevante, avisaremos os titulares e a ANPD.

## 8. Cookies
Usamos apenas cookies necessários para manter a sessão, proteger contra ataques (CSRF) e lembrar preferências. Não usamos cookies de publicidade de terceiros.

## 9. Crianças e adolescentes
O serviço é destinado a maiores de 18 anos ou a adolescentes assistidos pelos responsáveis. Não coletamos intencionalmente dados de crianças.

## 10. Alterações desta política
Avisaremos no site ou por e-mail as mudanças relevantes. A versão vigente e a data de publicação ficam sempre no topo desta página.
$privacy_v11_pix$,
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

  -- 5) Desliga a vigência agendada da 2.1 na mesma transação atômica.
  insert into public.global_settings(key, value)
  values ('owner_terms_v21_enabled', 'false'::jsonb)
  on conflict (key) do update set value = 'false'::jsonb, updated_at = now();
end $$;
