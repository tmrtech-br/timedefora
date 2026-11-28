-- 043 - Aluguel de consoles por proprietários: interesse, adesão com aceite por cláusula + senha, termos revisados
-- (uso, privacidade, cancelamento e proprietário), e-mail de venda concluída ao proprietário e simulador de pagamentos.
-- Os textos usam marcadores trocados pela API com os Parâmetros atuais: {empresa}, {empresa_documento}, {empresa_endereco},
-- {email_suporte}, {parcela_proprietario}, {parcela_plataforma}, {prazo_repasse}, {antecedencia_reembolso}, {tempo_pagamento}.

alter table public.users add column if not exists owner_interest_at timestamptz;
alter table public.users add column if not exists owner_interest_source text;

alter table public.policy_acceptances add column if not exists details jsonb not null default '{}'::jsonb;

-- ------------------------------------------------------------------ simulador de pagamentos (isolado das vendas reais)
create table if not exists public.payment_simulations (
  id uuid primary key default gen_random_uuid(),
  provider text not null,
  method text not null check (method in ('pix', 'card')),
  amount_cents integer not null check (amount_cents > 0),
  owner_share_bps integer not null check (owner_share_bps between 0 and 10000),
  status text not null default 'created',
  events jsonb not null default '[]'::jsonb,
  created_by uuid references public.users(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
alter table public.payment_simulations enable row level security;
drop trigger if exists payment_simulations_updated_at on public.payment_simulations;
create trigger payment_simulations_updated_at before update on public.payment_simulations
  for each row execute function public.set_updated_at();
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on public.payment_simulations from anon, authenticated';
  end if;
end $$;

-- ------------------------------------------------------------------ modelos de notificação
insert into public.notification_templates (code, channel, subject, body_text) values
  ('owner_interest', 'in_app', 'Interesse em alugar console: {interessado}', '{interessado} ({email_interessado}) quer alugar o próprio console. Origem: {origem}.'),
  ('owner_enrolled', 'in_app', 'Novo proprietário: {interessado}', '{interessado} aceitou os termos do proprietário (versão {versao}) e liberou o portal.'),
  ('owner_sale_completed', 'in_app', 'Venda concluída: você recebeu {valor}', 'Sessão {codigo} de {jogo} no {console} concluída. Sua parte de {valor} foi enviada para {destino}.')
on conflict (code, channel) do nothing;
insert into public.notification_templates (code, channel, subject, body_text, body_html) values
  ('owner_interest', 'email', '[timedefora] Interesse em alugar console: {interessado}',
   '{interessado} ({email_interessado}) demonstrou interesse em alugar o próprio console. Origem: {origem}. Data: {quando}. Painel: {link}',
   '<p style="margin:0 0 16px">Novo interessado em <strong>alugar o próprio console</strong> na timedefora.</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px;border:1px solid #e6dcf5;border-radius:12px;border-collapse:separate">
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;width:38%">Nome</td><td style="padding:10px 14px;font-weight:bold">{interessado}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">E-mail</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{email_interessado}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Usuário</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{usuario_interessado}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Origem</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{origem}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Data</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{quando}</td></tr>
    </table>
    <a href="{link}" style="display:inline-block;padding:12px 18px;border-radius:8px;background-color:#6525ad;color:#ffffff;font-weight:bold;text-decoration:none">Abrir usuários no painel</a>'),
  ('owner_enrolled', 'email', '[timedefora] Novo proprietário: {interessado}',
   '{interessado} ({email_interessado}) aceitou os termos do proprietário (versão {versao}) em {quando} e liberou o portal. Painel: {link}',
   '<p style="margin:0 0 16px"><strong>{interessado}</strong> ({email_interessado}) aceitou todas as cláusulas dos termos do proprietário (versão {versao}), confirmou com a senha em {quando} e já pode cadastrar consoles.</p>
    <a href="{link}" style="display:inline-block;padding:12px 18px;border-radius:8px;background-color:#6525ad;color:#ffffff;font-weight:bold;text-decoration:none">Abrir aprovações</a>'),
  ('owner_sale_completed', 'email', 'Venda concluída: você recebeu {valor}',
   'Sessão {codigo} concluída. Jogo: {jogo}. Console: {console}. Início: {inicio}. Fim: {fim}. Duração: {duracao}. Valor pago pelo jogador: {valor_venda}. Sua parte ({percentual}): {valor}. Enviado para {destino} em {enviado_em}. Detalhes: {link}',
   '<p style="margin:0 0 16px">Olá, {nome_usuario}! Uma sessão no seu console foi <strong>concluída</strong> e o seu repasse já foi <strong>enviado</strong>.</p>
    <p style="margin:0 0 18px;padding:14px 16px;border-left:3px solid #2e9e5b;background-color:#eef8f1;font-size:18px">Você recebeu <strong>{valor}</strong><br><span style="font-size:14px;color:#2e6b45">Enviado para {destino} em {enviado_em}</span></p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px;border:1px solid #e6dcf5;border-radius:12px;border-collapse:separate">
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;width:42%">Reserva</td><td style="padding:10px 14px;font-weight:bold;font-family:Consolas,monospace">{codigo}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Jogo</td><td style="padding:10px 14px;border-top:1px solid #efe7f9;font-weight:bold">{jogo}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Console</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{console}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Início da sessão</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{inicio}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Fim da sessão</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{fim}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Duração contratada</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{duracao}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Valor pago pelo jogador</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{valor_venda}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Sua parte ({percentual})</td><td style="padding:10px 14px;border-top:1px solid #efe7f9;font-weight:bold">{valor}</td></tr>
      <tr><td style="padding:10px 14px;color:#6b5a84;font-size:14px;border-top:1px solid #efe7f9">Conta de destino</td><td style="padding:10px 14px;border-top:1px solid #efe7f9">{destino}</td></tr>
    </table>
    <a href="{link}" style="display:inline-block;padding:12px 18px;border-radius:8px;background-color:#6525ad;color:#ffffff;font-weight:bold;text-decoration:none">Ver meus repasses</a>')
on conflict (code, channel) do nothing;

-- ------------------------------------------------------------------ documentos legais (nova versão vigente)
update public.policy_documents set is_current = false where kind in ('terms', 'privacy', 'cancellation', 'owner_terms') and is_current;

insert into public.policy_documents (kind, version, title, body, requires_legal_review, is_current, published_at) values
('terms', '1.0', 'Termos de Uso', $terms$
Estes Termos de Uso regulam o acesso e o uso da plataforma timedefora, disponível em timedefora.com.br, operada por {empresa}{empresa_documento}{empresa_endereco}. Ao criar uma conta ou contratar qualquer serviço, você declara que leu, entendeu e concorda com estes termos, com a Política de Privacidade e com a Política de Cancelamento e Reembolso. Dúvidas: {email_suporte}.

## 1. O que é a timedefora
A timedefora é uma locadora de games na nuvem: você reserva um intervalo de tempo em um console físico (PlayStation e outros) e joga direto no navegador, por transmissão de vídeo e envio de comandos, usando controle, teclado e mouse ou a tela do celular. Os consoles podem ser da própria timedefora ou de proprietários parceiros que alugam o tempo ocioso do seu equipamento (veja a seção 9).
O serviço é de acesso remoto e temporário. Você não recebe a posse do console, não acessa a conta da loja do console (PSN ou equivalente) e não compra nem recebe licença de jogos: você contrata tempo de uso de um equipamento com o jogo já disponível.

## 2. Cadastro e conta
Para contratar é preciso ter 18 anos ou mais, ou estar assistido por responsável legal, e informar dados verdadeiros (nome completo, e-mail e nome de usuário). Você deve confirmar o e-mail antes de pagar.
A conta é pessoal e intransferível. Você é responsável por manter a senha em sigilo, ativar a verificação em duas etapas quando disponível e por todas as ações feitas com a sua conta. Avise imediatamente o suporte em caso de uso indevido.
O nome de usuário é público nas filas e transmissões. Não use nomes ofensivos, que imitem terceiros ou que violem direitos.

## 3. Reservas, fila e sessões
A compra reserva um intervalo exclusivo do console. No modo fila, o início é estimado e pode ser antecipado ou atrasado conforme as sessões anteriores; no horário marcado, o início é o reservado. A reserva aguarda o pagamento por {tempo_pagamento} minutos; sem confirmação, o horário é liberado.
O tempo contratado começa no início do intervalo e termina no fim previsto. Atraso do jogador não prorroga o término. Ao final, o servidor encerra o controle automaticamente.
Durante a sessão o controle é exclusivo do jogador. Espectadores podem assistir pela transmissão pública, sem controle.

## 4. Pagamentos
Os pagamentos são feitos por Pix ou cartão por meio de intermediador de pagamentos autorizado. A timedefora não recebe nem armazena dados completos de cartão. O preço exibido no checkout é o valor final, com o tempo, o jogo e o console contratados.
A reserva só é confirmada quando o intermediador aprova o pagamento. Pagamentos aprovados depois da expiração da reserva, sem horário disponível, são reembolsados automaticamente.
Cupons promocionais têm regras próprias informadas no momento do uso e não são convertidos em dinheiro.

## 5. Regras de uso e condutas proibidas
É proibido: tentar acessar consoles, contas, transmissões ou dados de terceiros; alterar configurações do console, da conta do console ou de privacidade; fazer compras, resgatar códigos ou acessar lojas e telas de pagamento no console; usar trapaças, automações ou programas que interfiram no serviço; transmitir conteúdo ilegal ou ofensivo; revender ou compartilhar o acesso da sua sessão; e praticar qualquer ato contra a lei, estes termos ou os termos dos jogos e plataformas.
Telas sensíveis podem ser ocultadas ou bloqueadas automaticamente. A violação destas regras permite encerrar a sessão sem reembolso, suspender a conta e comunicar as autoridades quando houver indício de crime.

## 6. Disponibilidade, falhas e compensações
O serviço depende de internet, energia, consoles físicos e serviços de terceiros. A timedefora monitora os consoles e informa no site quando algo não está funcionando.
Se o console, a transmissão ou a plataforma falharem por causa não atribuível a você, o tempo perdido não é cobrado: oferecemos remarcação, extensão (quando houver capacidade) ou reembolso, conforme a Política de Cancelamento e Reembolso.
Não respondemos por falhas da sua própria conexão, do seu navegador ou do seu equipamento, que você deve testar antes da sessão (há um teste de conexão e de controle na sala de espera).

## 7. Propriedade intelectual
A marca timedefora, o site, o software e os conteúdos próprios pertencem à operadora da plataforma. Jogos, marcas e imagens de terceiros pertencem aos seus titulares e são exibidos para identificar o conteúdo disponível. Você não adquire nenhum direito sobre jogos ou conteúdos por usar o serviço.

## 8. Responsabilidade
A timedefora responde pelos serviços que presta nos termos do Código de Defesa do Consumidor. Não responde por danos causados por uso em desacordo com estes termos, por falhas da sua conexão ou equipamento, por indisponibilidade de serviços de terceiros que não controla (como a rede da Sony) quando adotadas as medidas de compensação previstas, nem por lucros cessantes em uso não doméstico do serviço.

## 9. Proprietários parceiros
Usuários podem oferecer o tempo ocioso do próprio console para aluguel. Isso exige adesão específica aos Termos do Proprietário, com aceite de cada cláusula e confirmação por senha. Para o jogador nada muda: a timedefora é a responsável pela venda, pelo atendimento e pelos reembolsos.

## 10. Suspensão e encerramento
Você pode encerrar a conta a qualquer momento em Perfil > Privacidade. Podemos suspender ou encerrar contas em caso de fraude, chargeback indevido, violação destes termos ou determinação legal, preservando os registros exigidos por lei.

## 11. Alterações
Estes termos podem ser atualizados. Mudanças relevantes são avisadas no site ou por e-mail antes de entrar em vigor; reservas já pagas seguem as regras vigentes na data da compra.

## 12. Lei aplicável e foro
Aplicam-se as leis brasileiras, em especial o Código de Defesa do Consumidor (Lei 8.078/1990), o Marco Civil da Internet (Lei 12.965/2014) e a Lei Geral de Proteção de Dados (Lei 13.709/2018). Fica eleito o foro do domicílio do consumidor. Antes de recorrer ao Judiciário, procure o suporte ou a plataforma consumidor.gov.br.
$terms$, false, true, now()),

('privacy', '1.0', 'Política de Privacidade', $privacy$
Esta política explica como {empresa}{empresa_documento} ("timedefora", "nós"), na qualidade de controladora, trata os seus dados pessoais, em conformidade com a Lei Geral de Proteção de Dados (Lei 13.709/2018 — LGPD). Contato do encarregado (DPO): {email_suporte}.

## 1. Dados que coletamos
Cadastro: nome completo, nome de usuário, e-mail, senha (guardada somente como hash seguro), foto de perfil opcional e preferências de notificação.
Uso do serviço: reservas, filas, sessões, tempo jogado, mapeamento de teclas, chamados de suporte e mensagens.
Pagamentos: valor, meio (Pix ou cartão), situação e identificadores da transação. Dados de cartão são tratados apenas pelo intermediador de pagamentos.
Segurança e registros: endereço IP, data e hora de acesso, navegador, dispositivo, sessões ativas e registros de auditoria, guardados pelo prazo do Marco Civil da Internet.
Proprietários: além do acima, dados do console, conta PSN vinculada (tokens de acesso guardados criptografados), dados de repasse (chave Pix ou conta bancária, guardados criptografados), CPF/CNPJ quando exigido para fins fiscais e o histórico de aceite dos termos.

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
$privacy$, false, true, now()),

('cancellation', '1.0', 'Política de Agendamento, Cancelamento e Reembolso', $cancel$
Esta política complementa os Termos de Uso e explica o que acontece com a sua reserva em cada situação, conforme o Código de Defesa do Consumidor. Dúvidas ou pedidos: Suporte no site ou {email_suporte}.

## 1. Como a reserva funciona
A compra reserva um intervalo exclusivo do console. No modo fila, o início é estimado e pode ser antecipado; no horário marcado, o início é o reservado. A reserva fica provisória por {tempo_pagamento} minutos aguardando o pagamento; sem confirmação, o horário é liberado automaticamente e nada é cobrado.

## 2. Cancelamento pelo jogador
Com pelo menos {antecedencia_reembolso} minutos de antecedência do início: reembolso integral e automático.
Com menos antecedência: você pode pedir o cancelamento; a equipe analisa e, quando o horário puder ser revendido ou houver motivo justo, concede reembolso total ou parcial.
Direito de arrependimento (art. 49 do CDC): compras feitas pela internet podem ser desistidas em até 7 dias. Como o serviço é prestado em data escolhida por você, o arrependimento garante reembolso integral sempre que pedido antes do início da sessão. Depois de iniciada, a sessão é considerada serviço prestado.

## 3. Atraso e ausência do jogador
O atraso não prorroga o término: é possível entrar ou reconectar até o fim do intervalo, mas os minutos não usados não são devolvidos nem transferidos.
Sem nenhuma conexão durante o intervalo, a reserva é registrada como ausência (não comparecimento) e não há reembolso, pois o console ficou reservado exclusivamente para você.

## 4. Falha da plataforma ou do console
Se a sessão não puder começar ou for interrompida por falha do console, da transmissão, do agente, da conta do console ou da plataforma — inclusive de consoles de proprietários parceiros — o seu tempo não é consumido. Você escolhe entre remarcação, extensão (quando houver capacidade) ou reembolso integral do período afetado.
Falhas da sua própria internet, navegador ou equipamento não geram reembolso; use o teste de conexão da sala de espera antes de começar.

## 5. Manutenção e alterações pela operação
Se precisarmos cancelar ou alterar sua reserva (manutenção, retirada do jogo, problema no console), avisamos por e-mail e no site e fazemos o reembolso integral ou a remarcação, à sua escolha.

## 6. Prazos e forma do reembolso
O reembolso volta pelo mesmo meio de pagamento. Pix: devolvido para a conta de origem, normalmente em minutos e em até 2 dias úteis. Cartão: o estorno é pedido no mesmo dia à operadora e aparece em até 2 faturas, conforme o emissor. Você recebe e-mail quando o reembolso é processado.

## 7. Contestações (chargeback)
Antes de contestar uma compra no banco, fale com o suporte: resolvemos mais rápido. Contestações indevidas podem levar à suspensão da conta até a conclusão da análise.

## 8. Cupons e promoções
Reservas pagas com cupom são reembolsadas pelo valor efetivamente pago. O cupom pode ser devolvido quando o cancelamento ocorrer por falha nossa.
$cancel$, false, true, now()),

('owner_terms', '2.0', 'Termos do Proprietário — Aluguel de Console', $owner$
Este termo regula a adesão de usuários ("Proprietário") ao programa de aluguel de console da plataforma timedefora, operada por {empresa}{empresa_documento}{empresa_endereco} ("Plataforma"). Para aderir é obrigatório ler e aceitar cada cláusula abaixo e confirmar com a sua senha. O aceite eletrônico, com registro de data, hora, IP e versão, tem validade jurídica (MP 2.200-2/2001, art. 10, § 2º, e Lei 14.063/2020). Dúvidas: {email_suporte}.

## 1. Objeto
O Proprietário disponibiliza o tempo ocioso do seu console (PlayStation 4 ou 5) para que jogadores da Plataforma joguem remotamente, nos dias, horários, jogos e preço que ele cadastrar e a Plataforma aprovar. A Plataforma vende as sessões em nome próprio, recebe os pagamentos, atende os jogadores, opera a conexão (agente, transmissão e controle) e repassa ao Proprietário a parte que lhe cabe. Não há vínculo empregatício, sociedade, franquia ou representação entre as partes.

## 2. Requisitos e compromissos do Proprietário
Manter o console ligado ou em repouso com "Permanecer conectado à Internet" e "Ligar o console pela rede" ativos nos horários disponibilizados; usar internet estável, de preferência cabeada, com a velocidade mínima indicada no teste da Plataforma; e manter energia elétrica adequada.
Não usar o console, não desligá-lo e não trocar o jogo durante as sessões vendidas. Quando precisar do console, pausar a disponibilidade no portal com antecedência; reservas já confirmadas devem ser honradas.
Manter jogos, atualizações de sistema e de jogos e a conta PSN em dia, e retirar do console dados pessoais, métodos de pagamento salvos e compras com um clique.
Fornecer informações verdadeiras sobre o console, a conta PSN, os jogos e os dados de repasse, e mantê-las atualizadas.

## 3. Remuneração e percentuais
Por sessão concluída, o Proprietário recebe {parcela_proprietario} do valor efetivamente pago pelo jogador, e a Plataforma retém {parcela_plataforma}, que remunera intermediação, processamento de pagamentos, infraestrutura, atendimento e marketing. Os percentuais vigentes são os indicados neste termo na data da venda; mudanças são avisadas com pelo menos 30 dias de antecedência e não alcançam vendas já realizadas.
A base de cálculo é o valor pago pelo jogador, descontados reembolsos, cancelamentos e contestações daquela venda. Descontos de cupons promocionais criados pela Plataforma não reduzem a parte do Proprietário abaixo do preço que ele cadastrou, salvo se ele aderir à promoção.

## 4. Repasse dos valores
O repasse é agendado automaticamente cerca de {prazo_repasse} após o fim de cada sessão concluída sem problemas, e enviado por Pix ou transferência para a conta cadastrada pelo Proprietário no portal. A cada envio, o Proprietário recebe e-mail com o valor, os dados da sessão e a confirmação do envio.
Sem chave Pix ou conta bancária cadastrada e válida, em nome do próprio Proprietário (mesmo CPF/CNPJ), NÃO há envio: os valores ficam retidos, sem juros ou correção, até o cadastro, e são enviados no ciclo seguinte. Valores não reclamados seguem os prazos legais de prescrição.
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
$owner$, false, true, now());
