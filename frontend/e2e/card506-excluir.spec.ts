import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.8: excluir pelo menu "•••" mostra andamento enquanto o DELETE não responde. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-excluir'));

const rows: Record<string, unknown[]> = {
  '/api/admin/packages': [{ id: 'p1', name: 'Hora', minutes: 60, price_cents: 1000, active: true }],
  '/api/admin/coupons': [{ id: 'c1', code: 'PROMO', description: '', discount_type: 'percent', discount_value: 10, max_redemptions: null,
    per_user_limit: 1, min_minutes: null, game_id: null, valid_from: null, valid_until: null, active: true, used: 0, pending: 0, state: 'active' }],
  '/api/admin/channels': [{ id: 'ch1', channel_name: 'canal1', provider: 'twitch', status: 'active', issues: [], shown_on: [] }],
  '/api/admin/capture-devices': [{ id: 'd1', agent_name: 'Agente', manufacturer: 'Marca', model: 'X1' }],
  '/api/admin/control-adapters': [{ id: 'k1', agent_name: 'Agente', adapter_type: 'esp32', identifier: 'ad1' }],
};

for (const item of [
  { url: '/admin/precos', menu: 'Ações do pacote Hora', api: '/api/admin/packages/p1' },
  { url: '/admin/precos', menu: /Ações .*PROMO/, api: '/api/admin/coupons/c1' },
  { url: '/admin/transmissoes', menu: 'Ações do canal canal1', api: '/api/admin/channels/ch1' },
  { url: '/admin/agentes', menu: 'Ações da capturadora X1', api: '/api/admin/capture-devices/d1' },
  { url: '/admin/agentes', menu: 'Ações do adaptador ad1', api: '/api/admin/control-adapters/k1' },
]) {
  for (const status of [200, 409]) {
    test(`${item.api} (${status}): mostra "Excluindo…" até a resposta`, async ({ page }) => {
      let release = () => {};
      const answered = new Promise<void>((resolve) => { release = resolve; });
      await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
        if (route.request().method() === 'DELETE' && path === item.api) {
          await answered;
          await route.fulfill({ status, json: status === 200 ? {} : { detail: 'Recusado.' } });
          return true;
        }
        if (path === '/api/admin/permission-profiles') { await route.fulfill({ json: { profiles: [], catalog: [] } }); return true; }
        if (!path.startsWith('/api/admin/')) return false;
        await route.fulfill({ json: rows[path] ?? [] });
        return true;
      });
      await page.goto(item.url);
      await page.getByRole('button', { name: item.menu }).click();
      await page.getByRole('menuitem', { name: 'Excluir' }).click();
      await page.getByLabel(/^Motivo da exclusão/).fill('Motivo de teste');
      await page.getByRole('dialog').getByRole('button', { name: 'Excluir' }).click();
      const progress = page.getByText('Excluindo…', { exact: true });
      await expect(progress).toBeVisible();
      release();
      await expect(progress).toHaveCount(0);
    });
  }
}
