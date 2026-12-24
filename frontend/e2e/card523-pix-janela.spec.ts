import { expect, test, type Page } from '@playwright/test';
import { continueOwnerRegistration } from './helpers/ownerActions';

/** Card 523: a chave Pix é cadastrada numa janela, sem sair do cadastro do console. */
async function setup(page: Page) {
  const prefix = '/api/owner/consoles/console';
  const state = { pix: false, puts: 0 };
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true, has_password: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
    if (path === '/api/owner/consoles') return reply([{ id: 'console', code: 'PS4-01', name: 'PS4 de teste', platform_code: 'PS4', review_status: 'approved', is_published: false, approved_at: new Date().toISOString() }]);
    if (path === `${prefix}/review`) return reply({ status: 'approved', approved_at: new Date().toISOString(), is_published: false, tests_validated: true, pending: {}, pending_windows: [], missing: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true }, network: { passed: true }, detections: { total: 1, approved: 1, missing: 0, submitted: 0, unsent: 0 },
      publication_games: { offered_count: 1, excluded_games: [] } });
    if (path === `${prefix}/diagnostics`) return reply({ run: null, validation: { validated_at: new Date().toISOString() } });
    if (path === `${prefix}/launch-scripts`) return reply({ games: [], buttons: [] });
    if (path === '/api/owner/payout-destination') {
      if (route.request().method() === 'PUT') { state.puts += 1; state.pix = true; return reply({ ok: true }); }
      return reply(state.pix ? { kind: 'pix', masked: '***', updated_at: new Date().toISOString() } : null);
    }
    return reply([]);
  });
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  const steps = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  await steps.getByRole('button', { name: 'Detectar jogo' }).click();
  return { state, steps, open: page.getByRole('button', { name: 'Cadastrar Pix' }).first(), dialog: page.getByRole('dialog', { name: 'Cadastrar chave Pix' }) };
}

for (const [name, size] of [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const) {
  test(`Pix em janela, ${name}: salva, fecha e continua na mesma etapa`, async ({ page }) => {
    await page.setViewportSize(size);
    const { state, steps, open, dialog } = await setup(page);
    await open.click();
    await expect(dialog).toBeVisible();
    await expect(page).toHaveURL(/#cadastro/);
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/card523-pix-${name}.png` });
    await dialog.getByLabel('Chave Pix', { exact: true }).fill('123.456.789-09');
    await dialog.getByLabel('Senha atual').fill('Senha-de-teste-1');
    await dialog.getByRole('button', { name: 'Salvar chave Pix' }).dblclick();   // clique duplo = 1 pedido
    await expect(dialog).toHaveCount(0);
    expect(state.puts).toBe(1);
    await expect(open).toHaveCount(0);
    await expect(steps.getByRole('button', { name: 'Detectar jogo' })).toHaveAttribute('aria-current', 'step');
    await expect(page.getByRole('button', { name: 'Publicar para aluguel' })).toBeEnabled();
  });
}

test('Esc fecha a janela do Pix sem salvar', async ({ page }) => {
  const { state, open, dialog } = await setup(page);
  await open.click();
  await dialog.getByLabel('Chave Pix', { exact: true }).fill('123');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(state.puts).toBe(0);
  await expect(open).toBeVisible();
});
