import { devices, expect, test } from '@playwright/test';

for (const device of ['Desktop Chrome', 'Pixel 7'] as const) {
  test(`retoma a operação PSN pendente em ${device}`, async ({ browser, baseURL }) => {
    const page = await browser.newPage({ ...devices[device], baseURL });
    let action: string | null = 'disabled';
    let resumed = 0;
    try {
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/admin/psn-accounts/psn' && route.request().method() === 'PATCH') {
          expect(route.request().postDataJSON()).toEqual({ status: 'disabled' });
          action = null;
          resumed++;
          return route.fulfill({ json: { id: 'psn' } });
        }
        const json = path === '/api/me/session' ? { authenticated: true, user: {
          username: 'admin_teste', roles: ['superadmin'], email_verified: true, mfa_enabled: true,
          mfa_verified: true, maintenance_access: true,
        } } : path === '/api/maintenance' ? { state: 'off' }
          : path === '/api/admin/psn-accounts' ? [{ id: 'psn', label: 'Conta de teste', status: 'linked',
            agent_id: 'pc', agent_name: 'PC de teste', last_error: '', agent_action: action }]
          : path === '/api/admin/psn-accounts/options' ? { chiaki_import_enabled: false } : [];
        await route.fulfill({ json });
      });
      await page.goto('/admin/contas-psn');
      await expect(page.getByText('Aguardando confirmação do agente.', { exact: false })).toBeVisible();
      await page.getByRole('button', { name: 'Retomar desvinculação' }).click();
      await expect.poll(() => resumed).toBe(1);
      await expect(page.getByRole('button', { name: 'Retomar desvinculação' })).toHaveCount(0);
    } finally {
      await page.close();
    }
  });
}
