import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

// Card 503, pacote 1 (A3, A15, A22, O5): só API simulada, sem backend.
const review = {
  id: 'r1', created_at: '2026-12-20T12:00:00Z', rating: 4, comment: 'Boa', hidden_at: null, hidden_reason: '', username: 'jogador',
  game: 'Jogo', console: 'PS5 1', reservation_code: 'LP-AAAAAA', end_reason: 'time_up', seconds_used: 600, input_device: null,
};

async function admin(page: Page, handler: (path: string) => unknown) {
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    const body = method === 'GET' ? handler(path) : undefined;
    if (body === undefined) return false;
    route.fulfill({ json: body });
    return true;
  });
}

test('A15: partida sem controle registrado não mostra "null"', async ({ page }) => {
  await admin(page, (path) => path === '/api/admin/feedback'
    ? { summary: { total: 1, average: 4, with_comment: 1, by_rating: { 4: 1 } }, items: [review] } : undefined);
  await page.goto('/admin/avaliacoes');
  await expect(page.getByText(/10:00 jogados/).filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByText(/· null/)).toHaveCount(0);
});

test('A22: Parâmetros cabe na largura do celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  // campo longo de "Avançado" é o que alargava a grade
  const values = { support_hours: 'em até 2 dias úteis após o encerramento', payout_mode: 'manual' };
  await admin(page, (path) => path === '/api/admin/settings/payment-account' ? {
    account: { nickname: 'Loja Exemplo', email_masked: 'l•••@•••' }, provider: 'mercadopago', environment: 'test', token_configured: true,
    webhook_secret_configured: true, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false,
  } : path === '/api/admin/settings' ? { values, defaults: values, critical: [] }
    : path === '/api/admin/consoles' || path === '/api/admin/platforms' || path === '/api/admin/games' ? [] : undefined);
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  await expect(page.getByText('Conta conectada')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('A3: Repasses avisa que a revisão mostra todas as origens', async ({ page }) => {
  await admin(page, (path) => path.startsWith('/api/admin/owner-payouts') ? [] : undefined);
  await page.goto('/admin/repasses');
  await expect(page.getByText(/todas as origens.*o filtro Origem vale só para a lista de repasses/)).toBeVisible();
});

for (const [previously, title] of [[false, 'Aceite os termos do proprietário'], [true, 'Os termos do proprietário foram atualizados']] as const) {
  test(`O5: aviso de termos (aceite anterior: ${previously})`, async ({ page }) => {
    await installMockApi(page, makeUserSession(['client', 'owner']), ({ route, path }) => {
      if (path !== '/api/owner/program-terms') return false;
      route.fulfill({ json: { id: 't1', version: '2', title: 'Termos', body: '1. Objeto\nTexto.', published_at: '2026-12-01T12:00:00Z',
        sections: ['1. Objeto'], text_hash: 'a'.repeat(64), is_owner: true, is_staff: false, accepted_at: null, previously_accepted: previously, notice: null } });
      return true;
    });
    await page.goto('/proprietario');
    await expect(page.getByRole('status', { name: title })).toBeVisible();
  });
}
