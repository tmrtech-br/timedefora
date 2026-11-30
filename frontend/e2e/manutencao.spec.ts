import { devices, expect, test } from '@playwright/test';

for (const device of ['Desktop Chrome', 'Pixel 7'] as const) {
  test(`recupera a autenticação ao sair da manutenção em ${device}`, async ({ browser, baseURL }) => {
    const page = await browser.newPage({ ...devices[device], baseURL });
    let active = true;
    let sessionReads = 0;
    try {
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/maintenance') {
          await route.fulfill({ json: { state: active ? 'active' : 'off' } });
        } else if (path === '/api/me/session') {
          sessionReads++;
          await route.fulfill({ json: active ? { authenticated: true } : {
            authenticated: true, user: { roles: ['client'], username: 'jogador_teste', email_verified: true },
          } });
        } else {
          await route.fulfill({ json: [] });
        }
      });
      await page.goto('/entrar');
      await page.goto('/');
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
      await expect.poll(() => sessionReads).toBeGreaterThan(0);
      const readsDuringMaintenance = sessionReads;
      active = false;
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeHidden({ timeout: 12_000 });
      await expect.poll(() => sessionReads).toBeGreaterThan(readsDuringMaintenance);
      await expect(page.getByRole('link', { name: 'Perfil de jogador_teste' })).toBeVisible();
    } finally {
      await page.close();
    }
  });
}
