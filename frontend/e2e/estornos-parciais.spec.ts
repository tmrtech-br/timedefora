import { devices, expect, test } from '@playwright/test';

for (const device of ['Desktop Chrome', 'Pixel 7'] as const) {
  test(`envia intenções diferentes para novos estornos parciais em ${device}`, async ({ browser, baseURL }) => {
    const page = await browser.newPage({ ...devices[device], baseURL });
    const refunds: { amount_cents: number; reason: string; intent_id: string }[] = [];
    try {
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/admin/payments/payment/refund') {
          refunds.push(route.request().postDataJSON());
          return route.fulfill({ json: { status: 'completed' } });
        }
        const json = path === '/api/me/session' ? { authenticated: true, user: {
          username: 'admin_teste', roles: ['superadmin'], email_verified: true, mfa_enabled: true,
          mfa_verified: true, maintenance_access: true,
        } } : path === '/api/maintenance' ? { state: 'off' }
          : path === '/api/admin/payments' ? [{ id: 'payment', status: 'approved', amount_cents: 1000,
            reservation_code: 'LP-TESTE', username: 'jogador_teste', provider: 'simulated', created_at: new Date().toISOString() }]
          : path === '/api/admin/reports/summary' ? { revenue_by_game: [], revenue_by_console: [], gross_cents: 0,
            refunds_cents: 0, net_cents: 0, chargebacks: 0, minutes_played: 0, sessions: 0, no_shows: 0 } : [];
        await route.fulfill({ json });
      });
      await page.goto('/admin/financeiro');
      for (let i = 0; i < 2; i++) {
        await page.getByRole('button', { name: /^Ações do pagamento / }).first().click();
        await page.getByRole('menuitem', { name: 'Reembolsar', exact: true }).click();
        await page.getByLabel('Valor do reembolso (R$)').fill('1,00');
        await page.getByRole('button', { name: 'Continuar', exact: true }).click();
        await page.getByLabel('Motivo (registrado na auditoria)').fill('Estorno parcial de teste');
        await page.getByRole('button', { name: 'Reembolsar R$ 1,00', exact: true }).click();
        await expect.poll(() => refunds.length).toBe(i + 1);
      }
      expect(refunds[0].amount_cents).toBe(100);
      expect(refunds[1].amount_cents).toBe(100);
      expect(refunds[0].intent_id).toMatch(/^[0-9a-f-]{36}$/);
      expect(refunds[1].intent_id).not.toBe(refunds[0].intent_id);
    } finally {
      await page.close();
    }
  });

}
