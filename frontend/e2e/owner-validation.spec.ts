import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test } from '@playwright/test';
import { payoutReady } from './helpers/payout';

for (const published of [false, true]) {
  test(`teste aprovado é obrigatório para avançar, inclusive com rascunho e publicação=${published}`, async ({ page }) => {
    const prefix = '/api/owner/consoles/console';
    let validated = false;
    await page.addInitScript(() => {
      localStorage.setItem('lp-owner-registration:owner', JSON.stringify({
        console: { version: 2, step: 8, furthest: 8, fields: {} },
      }));
    });
    await page.route('**/api/**', (route) => {
      const path = new URL(route.request().url()).pathname;
      const reply = (json: unknown) => route.fulfill({ json });
      if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
      if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
      if (path === '/api/owner/consoles') return reply([{
        id: 'console', code: 'PS4-01', name: 'PS4 de teste', platform_code: 'PS4',
        review_status: 'approved', is_published: false, approved_at: new Date().toISOString(),
      }]);
      if (path === `${prefix}/review`) return reply({
        status: 'approved', approved_at: new Date().toISOString(), is_published: published,
        tests_validated: validated, network: { passed: true }, pending: {}, pending_windows: [], missing: [],
        setup: { connection: true, psn: true, games: true, price: true, availability: true },
      });
      if (path === `${prefix}/diagnostics`) return reply({ run: null, validation: { validated_at: validated ? new Date().toISOString() : null } });
      if (path === `${prefix}/launch-scripts`) return reply({ games: [], buttons: [] });
      return reply([]);
    });
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await continueOwnerRegistration(page);
    const tabs = page.getByRole('navigation', { name: 'Etapas do cadastro' });
    await expect(tabs.getByRole('button', { name: 'Teste de internet' })).toHaveAttribute('aria-current', 'step');
    await expect(tabs.getByRole('button', { name: 'Detectar jogo' })).toBeDisabled();
    await tabs.getByRole('button', { name: 'Teste de conexão com o console' }).click();
    await expect(page.getByRole('button', { name: 'Avançar', exact: true })).toBeDisabled();
    await page.getByRole('button', { name: 'Salvar rascunho' }).click();
    await page.reload();
    await continueOwnerRegistration(page);
    await expect(tabs.getByRole('button', { name: 'Detectar jogo' })).toBeDisabled();
    validated = true;
    await page.reload();
    await continueOwnerRegistration(page);
    await expect(tabs.getByRole('button', { name: 'Detectar jogo' })).toBeEnabled();
    await tabs.getByRole('button', { name: 'Teste de conexão com o console' }).click();
    await page.getByRole('button', { name: 'Avançar', exact: true }).click();
    await expect(tabs.getByRole('button', { name: 'Detectar jogo' })).toHaveAttribute('aria-current', 'step');
  });
}

test('o cadastro salva um rascunho incompleto e libera somente etapas já alcançadas', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const prefix = '/api/owner/consoles/console';
  let console: Record<string, unknown> | null = null;
  let connection = false;
  let connectionPuts = 0;
  let platformCode = 'PS5';
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
    if (path === '/api/owner/consoles') {
      if (request.method() === 'POST') {
        console = { ...request.postDataJSON(), id: 'console', review_status: 'draft', platform_code: platformCode };
        return reply(console);
      }
      return reply(console ? [{ ...console, platform_code: platformCode }] : []);
    }
    if (path === `${prefix}/connection-settings`) {
      if (request.method() === 'PUT') { connection = true; connectionPuts += 1; }
      return reply({ current: null, pending: null });
    }
    if (path === `${prefix}/profile`) return reply({ profile: null, version: 1, requirement_enabled: true, deadline: null, expired_at: null });
    if (path === `${prefix}/review`) return reply({ status: 'draft', setup: { connection, psn: false, games: false, price: false, availability: false },
      pending: {}, pending_windows: [], missing: ['Conclua o login Sony.'],
      step2: { account_selected: false, sony_linked: false, sony_tested: false, psapp_linked: false, ps5_queried: false, profile_filled: false, can_continue: false } });
    if (path === '/api/features') return reply({ ps5_psn_enabled: false, signup_enabled: true, sales_paused: false });
    if (path === '/api/owner/payout-destination') return reply({ kind: 'pix' });
    return reply([]);
  });
  await page.goto('/proprietario#cadastro');
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const tabs = page.getByRole('navigation', { name: 'Progresso do cadastro' });
  await expect(tabs.getByRole('button', { name: 'Conexão e transmissão' })).toBeDisabled();
  await page.getByLabel('Nome *', { exact: true }).fill('Console de teste');
  await page.getByRole('button', { name: 'Salvar rascunho' }).click();
  await page.reload();
  await expect(page.getByText('Em rascunho', { exact: true })).toBeVisible();
  await continueOwnerRegistration(page);
  await expect(page.getByLabel('Nome *', { exact: true })).toHaveValue('Console de teste');
  await page.getByLabel('Código do console').fill('CONSOLE');
  await page.getByRole('button', { name: 'Salvar e continuar' }).click();
  await expect(tabs.getByRole('button', { name: 'Conexão e transmissão' })).toHaveAttribute('aria-current', 'step');
  await expect(tabs.getByRole('button', { name: 'Dados do console' })).toBeEnabled();
  await expect(tabs.getByRole('button', { name: 'Configurações de uso' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Salvar e continuar' })).toBeDisabled();
  await expect(page.getByText('Por enquanto o aluguel pela internet (PSN) funciona só com PS4. Este console ainda não pode ser configurado.')).toBeVisible();
  await expect(page.getByText('Escolha a rede e a conta PSN vinculada acima e use “Consultar consoles PS5”. A confirmação do console e o vínculo Cloud são feitos junto à configuração de conexão.')).toBeVisible();
  expect(connectionPuts).toBe(0);
  await page.getByRole('button', { name: 'Suporte', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Suporte do proprietário' })).toBeVisible();
  await page.getByRole('button', { name: 'Fechar suporte' }).click();
  await expect(tabs.getByRole('button', { name: 'Conexão e transmissão' })).toHaveAttribute('aria-current', 'step');
  await expect(tabs.getByRole('button', { name: 'Configurações de uso' })).toBeDisabled();

  // PS4 ainda salva a conexão. As etapas seguintes do teste original voltam com esse mock.
  platformCode = 'PS4';
  await page.reload();
  await continueOwnerRegistration(page);
  await expect(page.getByText('Por enquanto o aluguel pela internet (PSN) funciona só com PS4. Este console ainda não pode ser configurado.')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Salvar e continuar' })).toBeEnabled();
  await page.getByRole('button', { name: 'Salvar e continuar' }).click();
  await expect(tabs.getByRole('button', { name: 'Configurações de uso' })).toHaveAttribute('aria-current', 'step');
  expect(connectionPuts).toBe(1);
  const pendencias = page.getByRole('list', { name: 'Pendências da etapa' });
  await expect(pendencias.getByRole('listitem').filter({ hasText: 'Login Sony feito' })).toContainText('Pendente');
  await expect(pendencias.getByRole('listitem').filter({ hasText: 'Login Sony testado' })).toContainText('Pendente');
  await expect(pendencias.getByRole('listitem').filter({ hasText: 'Conta PSN escolhida para o console' })).toContainText('Pendente');
  await expect(page.getByRole('status').filter({ hasText: 'Vincule e teste o login Sony da conta para preencher o perfil.' })).toBeVisible();
  const continuar = page.getByRole('button', { name: 'Salvar e continuar' });
  await expect(continuar).toBeDisabled();
  await expect(continuar).toHaveAttribute('title', 'Conclua os itens pendentes da lista acima para continuar.');
  await page.getByRole('button', { name: 'Suporte', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Suporte do proprietário' })).toBeVisible();
  await page.getByRole('button', { name: 'Fechar suporte' }).click();
  await expect(tabs.getByRole('button', { name: 'Configurações de uso' })).toHaveAttribute('aria-current', 'step');
  await expect(continuar).toBeDisabled();
});

test('proprietário acompanha as etapas do console, o diagnóstico e os períodos no calendário', async ({ page }) => {
  const prefix = '/api/owner/consoles/console';
  const now = new Date();
  const day = new Date(now.getTime() - 10800000).toISOString().slice(0, 10);
  const window = { id: 'periodo', title: 'Jogo de teste', starts_at: `${day}T08:00:00-03:00`, ends_at: `${day}T22:00:00-03:00`, status: 'pending_review' };
  let reviewStatus = 'approved';
  let diagnosticStatus: string | null = null;
  let published = false;
  let validated = false;
  let submittedHours = false;
  let payoutKind: 'pix' | 'bank' = 'bank';
  let publishPosts = 0;

  // Card 676: com a conta bancária antiga a janela do recebimento abre ao entrar em Cadastro.
  const closePayoutDialog = () => page.getByRole('dialog', { name: 'Configure o recebimento primeiro' })
    .getByRole('button', { name: 'Fechar' }).click();
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: now.toISOString(), is_owner: true });
    if (path === '/api/owner/consoles') return reply([{ id: 'console', code: 'PS4-01', name: 'PS4 de teste', platform_code: 'PS4', review_status: reviewStatus,
      is_published: published, review_notes: 'Confira o horário de sábado.',
      approved_at: now.toISOString() }]);
    if (path === `${prefix}/review`) return reply({
      status: reviewStatus, approved_at: now.toISOString(), is_published: published, tests_validated: validated, pending: {}, missing: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true },
      detections: { total: 2, approved: 1, missing: 1, submitted: 0, unsent: 0 },
      publication_games: { offered_count: 1, excluded_games: [{ game_id: 'sem-reconhecimento', title: 'Jogo sem reconhecimento' }] },
      network: { passed: true },
      notes: reviewStatus === 'rejected' ? 'Confira o horário de sábado.' : '',
      pending_windows: reviewStatus === 'changes_pending' ? [window] : [],
    });
    if (path === `${prefix}/diagnostics`) {
      if (route.request().method() === 'POST') diagnosticStatus = 'running';
      return reply({ run: diagnosticStatus ? { id: 'run', status: diagnosticStatus, results: [] } : null,
        validation: { validated_at: validated ? now.toISOString() : null, network_route: 'internet_psn' } });
    }
    if (path === `${prefix}/diagnostics/run/cancel`) { diagnosticStatus = 'cancelled'; return reply({ status: diagnosticStatus }); }
    if (path === `${prefix}/publish`) { publishPosts += 1; published = true; return reply({ is_published: true }); }
    if (path === `${prefix}/games`) return reply({ games: [], drafts: [], assignments: [window] });
    if (path === `${prefix}/launch-scripts`) return reply({ games: [], buttons: [] });
    if (path === `${prefix}/hours`) {
      if (route.request().method() === 'PUT') { reviewStatus = 'changes_pending'; return reply({ pending: true }); }
      return reply({ hours: [], pending: null });
    }
    if (path === `${prefix}/submit`) { submittedHours = true; reviewStatus = 'submitted'; return reply({ status: reviewStatus }); }
    if (path === '/api/owner/payout-destination') return reply({ kind: payoutKind });
    return reply([]);
  });

  await page.goto('/proprietario#cadastro');
  await closePayoutDialog();
  await continueOwnerRegistration(page);
  const review = page.locator('#validacao');
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Teste de conexão com o console' }).click();
  await expect(review.getByText('Em andamento', { exact: true })).toBeVisible();
  // Card 504: o teste só libera depois de confirmar como deixar o console.
  await review.getByRole('button', { name: 'Como deixar seu console para o teste' }).dispatchEvent('click');
  await page.getByRole('switch', { name: /Li e entendi/ }).check();
  await page.getByRole('button', { name: 'Entendi, testar a conexão' }).click();
  await review.getByRole('button', { name: 'Aplicar configuração e testar' }).click();
  const progress = page.getByRole('dialog', { name: 'Diagnóstico do console' });
  await expect(progress.getByRole('progressbar')).toBeVisible();
  await expect(progress.getByText('Durante os testes, não mexa no console nem no controle.')).toBeVisible();
  await expect(progress.getByText('Em execução', { exact: true })).toBeVisible();
  await progress.getByRole('button', { name: 'Cancelar', exact: true }).click();
  await expect(review.getByText('Diagnóstico cancelado.', { exact: true })).toBeVisible();
  await progress.getByRole('button', { name: 'Fechar', exact: true }).click();   // card 519: o resultado fica na janela até fechar

  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Disponibilidade' }).click();
  await expect(page.getByRole('heading', { name: 'Calendário do dia' })).toBeVisible();
  await expect(page.locator('.owner-calendar .cal2-ev')).toContainText(window.title);
  await page.getByRole('button', { name: 'Próximo dia' }).click();
  await expect(page.getByText('Nenhum período de jogo neste dia.')).toBeVisible();
  await page.getByRole('button', { name: 'Salvar e continuar' }).click();
  await review.getByRole('button', { name: 'Enviar para análise' }).click();
  expect(submittedHours).toBe(true);
  await expect(page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: /Teste/ })).toHaveCount(0);
  await page.getByRole('button', { name: 'Cadastros', exact: true }).click();
  await expect(page.getByText('Aguardando aprovação', { exact: true })).toBeVisible();
  reviewStatus = 'rejected';
  await page.reload();
  await closePayoutDialog();
  await page.getByRole('button', { name: /^Ações de / }).first().click();
  await page.getByRole('menuitem', { name: 'Ver motivo', exact: true }).click();
  const rejection = page.getByRole('dialog', { name: 'Motivo da reprovação' });
  await expect(rejection.getByText('Confira o horário de sábado.')).toBeVisible();
  await rejection.getByRole('button', { name: 'Fechar', exact: true }).click();
  reviewStatus = 'approved';
  validated = true;
  await page.reload();
  await closePayoutDialog();
  await continueOwnerRegistration(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Detectar jogo' }).click();
  await expect(page.getByText(/Jogos ocultos ao cliente por falta de reconhecimento aprovado: Jogo sem reconhecimento/)).toBeVisible();
  const publish = review.getByRole('button', { name: 'Publicar para aluguel' });
  await expect(publish).toBeDisabled();
  await expect(review.getByText('Cadastre sua chave Pix para publicar.')).toBeVisible();
  await expect(review.getByText('a conta bancária cadastrada não libera a publicação')).toBeVisible();
  expect(publishPosts).toBe(0);
  payoutKind = 'pix';
  await page.reload();
  await continueOwnerRegistration(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Detectar jogo' }).click();
  await expect(publish).toBeEnabled();
  await publish.click();
  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();
  await expect(page.getByText('Publicado', { exact: true })).toBeVisible();
});

test('a página do jogo resume a disponibilidade e lista durações só na reserva', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const packages = Array.from({ length: 23 }, (_, index) => ({ minutes: 10 + index * 5, price_cents: 100, fits: true }));
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/catalog/games/jogo-teste') return route.fulfill({ json: {
      id: 'game', title: 'Jogo teste', status: 'scheduled', status_label: 'Agendado', platforms: [], genres: [],
      availability: { server_time: new Date().toISOString(), notice: 'Horários estimados.', consoles: [
        { console_id: 'console', console_name: 'PS4 de teste', messages: ['Próxima disponibilidade: amanhã.'], queue_size: 0, packages, queue: [] },
      ] }, packages, rate_cents_per_minute: 0,
    } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: false } });
    return route.fulfill({ json: {} });
  });
  await page.goto('/jogos/jogo-teste');
  const availability = page.getByRole('region', { name: 'Disponibilidade e fila' });
  await expect(availability.getByText('Próxima disponibilidade: amanhã.')).toBeVisible();
  await expect(availability.getByRole('listitem')).toHaveCount(1);
  await page.getByRole('radio', { name: 'Informar minutos', exact: false }).check();
  const durations = page.getByLabel('Quantidade de minutos');
  // Card 509: campo numérico com atalhos, limitado às durações ofertadas (10 a 120, de 5 em 5).
  await expect(durations).toHaveAttribute('min', '10');
  await expect(durations).toHaveAttribute('max', '120');
  await expect(durations).toHaveAttribute('step', '5');
  await page.getByRole('button', { name: '30 min' }).click();
  await expect(durations).toHaveValue('30');
});

test('Ajuda abre uma conversa com o suporte na mesma página', async ({ page }) => {
  let message = '';
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
    if (path === '/api/support/tickets' && request.method() === 'POST') {
      expect(request.postDataJSON()).toMatchObject({ subject: 'Portal do proprietário', category: 'geral' });
      message = request.postDataJSON().message;
      return reply({ id: 'ticket' });
    }
    const ticket = { id: 'ticket', subject: 'Portal do proprietário', status: 'open', reservation_id: null };
    if (path === '/api/support/tickets') return reply(message ? [ticket] : []);
    if (path === '/api/support/tickets/ticket') return reply({ ...ticket, messages: [{ id: 'message', body: message, created_at: new Date().toISOString() }] });
    return reply([]);
  });
  await payoutReady(page);
  await page.goto('/proprietario#ajuda');
  await page.getByRole('button', { name: 'Falar com o suporte' }).click();
  const chat = page.getByRole('dialog', { name: 'Suporte do proprietário' });
  await chat.getByLabel('Mensagem ao suporte').fill('Preciso de ajuda com meu cadastro.');
  await chat.getByRole('button', { name: 'Enviar', exact: true }).click();
  await expect(chat.getByText('Preciso de ajuda com meu cadastro.')).toBeVisible();
  await expect(page).toHaveURL(/\/proprietario#ajuda$/);
});

test('admin confere e publica o jogo antes de aprovar o console', async ({ page }) => {
  const game = { id: 'game', title: 'Jogo para revisão', slug: 'jogo-para-revisao', status: 'draft',
    commercial_license_status: 'pending', platform_codes: ['PS4'], genres: [] };
  let approved = false;
  // O grid limita a altura em oito registros; nove exercitam a rolagem.
  const others = Array.from({ length: 8 }, (_, i) => ({
    id: `outro-${i}`, code: `PS4-0${i + 2}`, name: `Outro console ${i + 1}`, status: 'changes_pending',
    pending: {}, hours: [], windows: [],
  }));
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin', username: 'admin', roles: ['superadmin'], mfa_enabled: true, mfa_verified: true } });
    if (path === '/api/admin/owner-reviews/agent-pending') return reply({ consoles: [], released_agents: 0 });
    if (path === '/api/admin/agents') return reply([{ id: 'agent', name: 'Agente' }]);
    if (path === '/api/admin/owner-reviews') return reply(approved ? others : [{
      id: 'console', code: 'PS4-01', name: 'Console para revisão', platform_code: 'PS4', status: 'submitted',
      pending: {}, hours: [], agent_id: 'agent', psn_status: 'linked',
      windows: [{ id: 'window', game_id: game.id, title: game.title, game_status: game.status, min_minutes: 10, max_minutes: 60,
        starts_at: '2026-11-28T08:00:00-03:00', ends_at: '2026-11-28T22:00:00-03:00' }],
    }, ...others]);
    if (path === '/api/admin/games/game') {
      if (request.method() === 'PATCH') game.status = request.postDataJSON().status;
      return reply(game);
    }
    if (path === '/api/admin/owner-reviews/console/agent-capacity') {
      return reply([{ id: 'agent', name: 'Agente', max_simultaneous_consoles: 2, peak: 0, projected_peak: 1, suggestions: [], conflicts: [] }]);
    }
    if (path === '/api/admin/owner-reviews/console/approve') { approved = true; return reply({ ok: true }); }
    return reply([]);
  });
  await page.goto('/admin/aprovacoes');
  const approvalsCard = page.locator('section.card').filter({ has: page.getByRole('heading', { name: 'Cadastros para aprovação' }) });
  await expect(approvalsCard.getByRole('heading', { name: 'Cadastros para aprovação' })).toBeVisible();
  await expect(approvalsCard.getByRole('table')).toBeVisible();
  const approvalsTableWrap = approvalsCard.locator('.table-wrap');
  await expect(approvalsTableWrap).toHaveAttribute('data-limited', 'true');
  await expect(approvalsTableWrap.locator('tbody').getByRole('row')).toHaveCount(9);
  await expect.poll(() => approvalsTableWrap.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  await page.getByLabel('Situação', { exact: true }).selectOption('submitted');
  await expect(approvalsTableWrap).toHaveAttribute('data-limited', 'false');
  await expect(approvalsTableWrap.locator('tbody').getByRole('row')).toHaveCount(1);
  await expect(page.getByRole('button', { name: /Ações de Outro console/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Aprovar vínculo', exact: false })).toHaveCount(0);
  await page.getByLabel('Buscar cadastro').fill('sem resultado');
  await expect(page.getByText('Nenhum cadastro corresponde aos filtros.')).toBeVisible();
  await page.getByRole('button', { name: 'Limpar filtros' }).click();
  await page.getByRole('button', { name: 'Ações de Console para revisão' }).click();
    await page.getByRole('menuitem', { name: 'Ver cadastro' }).click();
  await page.getByRole('tab', { name: 'Decisão' }).click();
  const approve = page.getByRole('button', { name: 'Aprovar vínculo', exact: false });
  await expect(approve).toBeDisabled();
  await page.getByRole('tab', { name: /Jogos/ }).click();
  await page.getByRole('button', { name: `Ver cadastro de ${game.title}` }).click();
  const details = page.getByRole('dialog', { name: `Cadastro de ${game.title}` });
  await expect(details.getByText('Plataformas', { exact: true })).toBeVisible();
  await details.getByRole('button', { name: 'Publicar jogo' }).click();
  await expect(details.getByText('publicado', { exact: true })).toBeVisible();
  await details.getByRole('button', { name: 'Fechar', exact: true }).click();
  await page.getByRole('tab', { name: 'Decisão' }).click();
  await expect(approve).toBeEnabled();
  await approve.click();
  await expect(page.getByRole('button', { name: 'Ações de Console para revisão' })).toHaveCount(0);
});

test('card 512: controle aprovado com conexão que não encerrou mostra o aviso', async ({ page }) => {
  const prefix = '/api/owner/consoles/console';
  const now = new Date().toISOString();
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: now, is_owner: true });
    if (path === '/api/owner/consoles') return reply([{ id: 'console', code: 'PS5-01', name: 'PS5 de teste', platform_code: 'PS5', review_status: 'approved', is_published: false, approved_at: now }]);
    if (path === `${prefix}/review`) return reply({
      status: 'approved', approved_at: now, is_published: false, tests_validated: false, pending: {}, missing: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true },
      detections: { total: 0, approved: 0, missing: 0, submitted: 0, unsent: 0 },
      publication_games: { offered_count: 0, excluded_games: [] }, network: { passed: true }, notes: '', pending_windows: [],
    });
    if (path === `${prefix}/diagnostics`) return reply({
      run: { id: 'run', status: 'completed', error: null, finished_at: now, results: [
        { test_type: 'controls', result: 'passed', message: 'Controle aprovado. A conexão não encerrou a tempo.', metrics: { close_warning: true } },
        { test_type: 'video_audio', result: 'passed', message: 'Imagem e áudio medidos.', metrics: null },
      ] },
      validation: { validated_at: null, network_route: 'internet_psn' },
    });
    if (path === `${prefix}/games`) return reply({ games: [], drafts: [], assignments: [] });
    if (path === `${prefix}/launch-scripts`) return reply({ games: [], buttons: [] });
    if (path === `${prefix}/hours`) return reply({ hours: [], pending: null });
    return reply([]);
  });

  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Teste de conexão com o console' }).click();
  const results = page.locator('#validacao .owner-test-grid');
  await expect(results.getByText('A conexão não encerrou a tempo.')).toBeVisible();
  await expect(results.getByText('Aprovado com aviso', { exact: true })).toBeVisible();
  // Aprovado sem ressalva continua sem texto extra.
  await expect(results.getByText('Imagem e áudio medidos.')).toHaveCount(0);
});
