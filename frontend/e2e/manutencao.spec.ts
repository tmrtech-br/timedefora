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

  test(`permite concluir o MFA durante a manutenção em ${device}`, async ({ browser, baseURL }) => {
    const page = await browser.newPage({ ...devices[device], baseURL });
    let verified = false;
    try {
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/auth/mfa/verify') verified = true;
        const json = path === '/api/maintenance' ? { state: 'active' }
          : path === '/api/me/session' ? { authenticated: true, user: {
            roles: ['superadmin'], username: 'admin_teste', email_verified: true, mfa_enabled: true, mfa_verified: verified,
            maintenance_access: verified,
          } } : [];
        await route.fulfill({ json });
      });

      await page.goto('/mfa?proximo=/');
      await expect(page.getByRole('heading', { name: 'Verificação em duas etapas' })).toBeVisible();
      for (const [i, digit] of [...'123456'].entries()) await page.getByLabel(`Dígito ${i + 1} de 6`).fill(digit);
      await page.getByRole('button', { name: 'Confirmar', exact: true }).click();
      await expect(page).toHaveURL(/\/$/);
      await expect(page.getByRole('link', { name: 'Perfil de admin_teste' })).toBeVisible();
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeHidden();
    } finally {
      await page.close();
    }
  });

  test(`permite cadastrar MFA durante a manutenção em ${device}`, async ({ browser, baseURL }) => {
    const page = await browser.newPage({ ...devices[device], baseURL });
    let enrolled = false;
    try {
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/me/mfa/confirm') enrolled = true;
        const json = path === '/api/maintenance' ? { state: 'active' }
          : path === '/api/me/session' ? { authenticated: true, user: {
            roles: ['superadmin'], username: 'admin_teste', email_verified: true,
            mfa_enabled: enrolled, mfa_verified: enrolled, maintenance_access: enrolled,
          } } : path === '/api/me/mfa/setup' ? {
            secret: 'TESTE', otpauth_uri: 'otpauth://totp/teste?secret=TESTE',
          } : path === '/api/me/mfa/confirm' ? { recovery_codes: ['RECUPERACAO-TESTE'] } : [];
        await route.fulfill({ json });
      });
      await page.goto('/');
      await page.getByRole('link', { name: 'Ativar autenticação em dois fatores' }).click();
      await page.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
      for (const [i, digit] of [...'123456'].entries()) await page.getByLabel(`Dígito ${i + 1} de 6`).fill(digit);
      await page.getByRole('button', { name: 'Confirmar', exact: true }).click();
      await expect(page.getByText('RECUPERACAO-TESTE')).toBeVisible();
      await page.getByRole('button', { name: 'Continuar', exact: true }).click();
      await expect(page).toHaveURL(/\/admin$/, { timeout: 30_000 });
    } finally {
      await page.close();
    }
  });
}
