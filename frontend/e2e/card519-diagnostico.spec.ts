import { expect, test, type Page } from '@playwright/test';
import { continueOwnerRegistration } from './helpers/ownerActions';
import { payoutReady } from './helpers/payout';

/** Card 519: a janela do diagnóstico em etapas (proprietário). */
async function setup(page: Page) {
  const prefix = '/api/owner/consoles/console';
  const state = { run: null as null | { id: string; status: string; error?: string; results: unknown[] } };
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
    if (path === '/api/owner/consoles') return reply([{ id: 'console', code: 'PS4-01', name: 'PS4 de teste', platform_code: 'PS4', review_status: 'approved', is_published: false, approved_at: new Date().toISOString() }]);
    if (path === `${prefix}/review`) return reply({ status: 'approved', approved_at: new Date().toISOString(), is_published: false, tests_validated: false, pending: {}, pending_windows: [], missing: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true }, network: { passed: true } });
    if (path === `${prefix}/diagnostics`) {
      if (route.request().method() === 'POST') state.run = { id: 'run', status: 'running', results: [{ test_type: 'discover', result: 'passed' }] };
      return reply({ run: state.run, validation: { validated_at: null } });
    }
    if (path === `${prefix}/launch-scripts`) return reply({ games: [], buttons: [] });
    return reply([]);
  });
  // Card 525: o teste de conexão é a etapa 9; o rascunho já abre nela (no celular o menu de etapas é outro).
  await page.addInitScript(() => window.localStorage.setItem('lp-owner-registration:owner', JSON.stringify({ console: { version: 2, split: true, step: 8, furthest: 6, fields: {} } })));
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  const review = page.locator('#validacao');
  await review.getByRole('button', { name: 'Como deixar seu console para o teste' }).dispatchEvent('click');
  await page.getByRole('switch', { name: /Li e entendi/ }).check();
  await page.getByRole('button', { name: 'Entendi, testar a conexão' }).click();
  return { state, review, start: review.getByRole('button', { name: 'Aplicar configuração e testar' }), dialog: page.getByRole('dialog', { name: 'Diagnóstico do console' }) };
}

for (const [name, size] of [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const) {
  test(`diagnóstico em etapas, ${name}: ações visíveis e sem rolagem lateral`, async ({ page }) => {
    await page.setViewportSize(size);
    const { start, dialog } = await setup(page);
    await start.click();
    await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
    await expect(dialog.getByRole('progressbar', { name: 'Progresso do diagnóstico' })).toBeVisible();
    await expect(dialog.getByText('Durante os testes, não mexa no console nem no controle.')).toBeVisible();
    await expect(dialog.getByRole('listitem').filter({ hasText: 'Parear' })).toHaveAttribute('aria-current', 'step');
    await expect(dialog.getByRole('button', { name: 'Cancelar', exact: true })).toBeInViewport({ ratio: 1 });
    await page.keyboard.press('Escape');
    await expect(dialog).toBeVisible();
    expect(await dialog.evaluate((node) => [...node.querySelectorAll('*')].filter((el) => getComputedStyle(el).overflowX !== 'hidden' && el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0 && getComputedStyle(el).overflowX !== 'visible').length)).toBe(0);
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await expect(dialog.locator('img')).toHaveCount(0);   // ilustração própria, sem logotipo
    await page.screenshot({ path: `test-results/card519-${name}.png` });
  });
}

test('o resultado fica na janela até a pessoa fechar; reprovado oferece testar de novo', async ({ page }) => {
  const { state, start, dialog } = await setup(page);
  await start.click();
  await expect(dialog).toBeVisible();
  state.run = { id: 'run', status: 'failed', results: [{ test_type: 'discover', result: 'passed' }, { test_type: 'pair', result: 'failed', message: 'PIN recusado.' }] };
  await expect(dialog.getByText('Reprovado', { exact: true })).toBeVisible();
  await expect(dialog.getByRole('alert')).toContainText('Parear: PIN recusado.');
  await expect(dialog.getByText('Durante os testes, não mexa no console nem no controle.')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Testar de novo' })).toBeEnabled();
  await page.screenshot({ path: 'test-results/card519-reprovado.png' });
  await dialog.getByRole('button', { name: 'Fechar', exact: true }).click();
  await expect(dialog).toHaveCount(0);
});

test('teste que já tinha terminado não abre a janela ao entrar na tela', async ({ page }) => {
  const { state, start, dialog } = await setup(page);
  state.run = { id: 'velho', status: 'failed', results: [] };
  await expect(start).toBeEnabled();
  await page.waitForTimeout(2000);
  await expect(dialog).toHaveCount(0);
});

test('avisa quando uma etapa passa de 90 s sem mudar', async ({ page }) => {
  await page.clock.install();
  const { state, start, dialog } = await setup(page);
  await start.click();
  await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
  const late = dialog.getByText(/demorando mais que o normal/);
  await page.clock.runFor(80_000);
  await expect(late).toHaveCount(0);
  await expect(dialog.getByText(/1 min \d+ s/)).toBeVisible();
  await page.clock.runFor(15_000);
  await expect(late).toBeVisible();
  state.run = { id: 'run', status: 'running', results: [{ test_type: 'discover', result: 'passed' }, { test_type: 'pair', result: 'passed' }] };
  await page.clock.runFor(2_000);
  await expect(late).toHaveCount(0);
});

test('cancelado não mostra 100%: conta só o que rodou', async ({ page }) => {
  const { state, start, dialog } = await setup(page);
  await start.click();
  await expect(dialog).toBeVisible();
  state.run = { id: 'run', status: 'cancelled', results: [{ test_type: 'discover', result: 'passed' }] };
  await expect(dialog.getByText('Cancelado', { exact: true })).toBeVisible();
  await expect(dialog.getByText('14%', { exact: true })).toBeVisible();
});

test('admin: o resultado fica aberto na mesma janela e fecha no botão', async ({ page }) => {
  const id = '11111111-1111-4111-8111-111111111111';
  const item = { id, code: 'PS4-TESTE', name: 'PS4 Teste', platform_code: 'PS4', status: 'online', is_published: true, model: 'CUH-2215', serial_number: null, location: '', description: '',
    connection: { method: 'remote_play_native', method_label: 'Remote Play nativo', network_route: 'internet_psn', connection_status: 'online', agent_id: 'agent-1', psn_account_id: 'psn-1', version: 1 },
    tests: [], last_health: null, current_assignment: null, active_session: null, pairing: null, method_history: [], hours: [] };
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin-1', username: 'admin', roles: ['admin'], email_verified: true, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } });
    if (path === '/api/admin/consoles') return reply([item]);
    if (path === `/api/admin/consoles/${id}`) return reply(item);
    if (path === `/api/admin/consoles/${id}/diagnostic-runs`) return reply({ id: 'run', status: 'queued' });
    if (path === `/api/admin/consoles/${id}/diagnostic-runs/run`) return reply({ id: 'run', status: 'completed', test_type: 'video_audio', results: [{ test_type: 'video_audio', result: 'passed', message: 'OK' }] });
    if (path === '/api/admin/agents') return reply([{ id: 'agent-1', name: 'Agente 1', is_simulated: false }]);
    if (path === `/api/admin/consoles/${id}/launch-scripts`) return reply({ console: { id, name: 'PS4 Teste', platform_code: 'PS4' }, games: [], agent_ready: true, buttons: [] });
    return reply([]);
  });
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.getByRole('button', { name: /Testes e diagnóstico/i }).first().click();
  await page.getByRole('button', { name: 'Selecionar teste' }).click();
  await page.getByRole('menuitem', { name: 'Testar imagem e áudio', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Diagnóstico do console' });
  await expect(dialog.getByText('Diagnóstico concluído.')).toBeVisible();
  await expect(dialog.getByRole('listitem')).toHaveText(/Testar imagem e áudio\s*Aprovado/);
  await expect(dialog.getByRole('button', { name: 'Testar de novo' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Fechar', exact: true }).click();
  await expect(dialog).toHaveCount(0);
});

test('clique duplo em "Testar de novo" faz um pedido só', async ({ page }) => {
  const { state, start, dialog } = await setup(page);
  let posts = 0;
  page.on('request', (request) => { if (request.method() === 'POST' && request.url().endsWith('/diagnostics')) posts += 1; });
  await start.click();
  await expect(dialog).toBeVisible();
  state.run = { id: 'run', status: 'failed', results: [] };
  await expect(dialog.getByText('Reprovado', { exact: true })).toBeVisible();
  posts = 0;
  await dialog.getByRole('button', { name: 'Testar de novo' }).dblclick();
  await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
  expect(posts).toBe(1);
});

for (const width of [701, 820]) {
  test(`${width}: o radar girando não cria rolagem lateral em nenhum ponto da varredura`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1180 });
    const { start, dialog } = await setup(page);
    await start.click();
    await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
    // Leva as animações a cada instante da volta: medir uma vez só dependeria de onde o radar está.
    const worst = await dialog.locator('footer').evaluate((footer) => {
      const body = footer.previousElementSibling as HTMLElement;
      const animations = body.getAnimations({ subtree: true });
      let most = 0;
      for (let step = 0; step < 48; step += 1) {
        for (const animation of animations) {
          animation.pause();
          animation.currentTime = step / 48 * Number(animation.effect!.getTiming().duration);
        }
        most = Math.max(most, body.scrollWidth - body.clientWidth);
      }
      return { most, count: animations.length };
    });
    expect(worst.count).toBeGreaterThan(0);
    expect(worst.most).toBe(0);
  });
}
