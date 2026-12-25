import { expect, test, type Locator, type Page } from '@playwright/test';

/** Card 506: ações de conta, privacidade, sessão e licença fazem um pedido só e mostram que estão em andamento. */
type Me = { roles?: string[]; mfa_enabled?: boolean; email_verified?: boolean };

async function mock(page: Page, me: Me = {}, get: (path: string) => unknown = () => undefined) {
  const sent: string[] = [];
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api/, '');
    if (request.method() !== 'GET') {
      sent.push(`${request.method()} ${path}`);
      await new Promise((resolve) => setTimeout(resolve, 1500));   // o primeiro pedido ainda está em curso no segundo clique
      return route.fulfill({ json: { secret: 'ABCDEFGH', otpauth_uri: 'otpauth://totp/x', recovery_codes: [] } });
    }
    if (path === '/me/session') return route.fulfill({ json: { authenticated: true, user: { id: 'u', username: 'u', full_name: 'Pessoa', email: 'p@example.test', status: 'active', email_verified: true,
      has_password: true, roles: ['owner'], mfa_enabled: false, mfa_verified: false, admin_mfa_required: false, unread_notifications: 0, permission_overrides: {}, ...me } } });
    if (path === '/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/me/sessions') return route.fulfill({ json: [{ id: 's1', ip: '10.0.0.1', user_agent: 'Teste', created_at: '2026-12-01T00:00:00Z', last_seen_at: '2026-12-01T00:00:00Z', current: false }] });
    if (path === '/me/notification-preferences') return route.fulfill({ json: { reminder_minutes: [] } });
    const custom = get(path);
    return route.fulfill({ json: custom ?? [] });
  });
  return sent;
}

async function once(button: Locator, sent: string[], request: string) {
  await button.dblclick();
  await expect.poll(() => sent.filter((item) => item === request).length).toBeGreaterThan(0);
  await expect(button.page().locator('[aria-busy="true"]').first()).toBeVisible();
  await button.page().waitForTimeout(300);
  expect(sent.filter((item) => item === request)).toHaveLength(1);
}

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
  test.describe(`${width}`, () => {
    test.use({ viewport: { width, height } });

    for (const [name, label, request] of [
      ['encerrar sessão de outro aparelho', 'Encerrar', 'DELETE /me/sessions/s1'],
      ['encerrar as outras', 'Encerrar as outras', 'POST /me/sessions/revoke-others'],
      ['enviar solicitação', 'Enviar solicitação', 'POST /me/data-requests'],
      ['ativar MFA', 'Ativar', 'POST /me/mfa/setup'],
    ] as const) {
      test(`configurações: ${name}`, async ({ page }) => {
        const sent = await mock(page, {}, (path) => path === '/me/notification-preferences' ? { reminder_minutes: [] } : undefined);
        await page.goto('/configuracoes');
        await once(page.getByRole('button', { name: label, exact: true }), sent, request);
      });
    }

    for (const [name, label, request] of [['desativar MFA', 'Desativar', 'POST /me/mfa/disable'], ['confirmar MFA', 'Confirmar', 'POST /me/mfa/confirm']] as const) {
      test(`configurações: ${name}`, async ({ page }) => {
        const sent = await mock(page, { mfa_enabled: name === 'desativar MFA' });
        await page.goto('/configuracoes');
        if (name === 'confirmar MFA') await page.getByRole('button', { name: 'Ativar', exact: true }).click();
        const code = page.locator('#mfa').getByRole('textbox').first();
        await code.click();
        await page.keyboard.type('123456', { delay: 80 });
        await once(page.getByRole('button', { name: label, exact: true }), sent, request);
      });
    }

    test('perfil: adicionar perfil público', async ({ page }) => {
      const sent = await mock(page, {}, (path) => path === '/me/stats' ? { top_games: [] } : undefined);
      await page.goto('/perfil');
      await page.getByLabel(/URL|Endereço|Link/i).first().fill('https://twitch.tv/pessoa');
      await once(page.getByRole('button', { name: 'Adicionar', exact: true }), sent, 'POST /me/linked-accounts');
    });

    test('perfil: remover conta vinculada', async ({ page }) => {
      const sent = await mock(page, {}, (path) => path === '/me/stats' ? { top_games: [] } : path === '/me/linked-accounts' ? [{ id: 'l1', provider: 'twitch', public_url: 'https://twitch.tv/pessoa' }] : undefined);
      await page.goto('/perfil');
      await page.getByRole('button', { name: 'Remover', exact: true }).click();
      await page.getByRole('dialog').getByRole('button', { name: 'Remover', exact: true }).click();
      await expect.poll(() => sent).toContain('DELETE /me/linked-accounts/l1');
      await expect(page.getByRole('button', { name: /Remover|Removendo/ }).first()).toBeDisabled();
    });

    test('verificar e-mail: reenviar código', async ({ page }) => {
      const sent = await mock(page, { email_verified: false });
      await page.goto('/verificar-email');
      await once(page.getByRole('button', { name: 'Reenviar código' }), sent, 'POST /auth/resend-code');
    });

    test('sessão: Sair (posso voltar)', async ({ page }) => {
      await page.addInitScript(() => { sessionStorage.setItem('lp_input_s506', 'token'); sessionStorage.setItem('lp_conn_s506', 'conn'); });
      const sent = await mock(page, { roles: ['client'] }, (path) => {
        const now = Date.now();
        return path === '/sessions/s506' ? { id: 's506', status: 'active', game: 'Jogo', console: 'PS5', input_device: 'gamepad', simulated: true, connection_id: 'conn', remaining_seconds: 3600,
          server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(), console_connection: { state: 'connected', video_generation: 1 } } : undefined;
      });
      await page.goto('/jogar/s506');
      await once(page.getByRole('button', { name: 'Sair (posso voltar)' }), sent, 'POST /sessions/s506/disconnect');
    });

    test('jogos: registrar licença', async ({ page }) => {
      const game = { id: 'g1', slug: 'jogo', title: 'Jogo', status: 'draft', platform_codes: ['PS5'], genres: [], platforms: [], categories: [], commercial_license_status: 'pending', min_minutes: 10, max_minutes: 60 };
      const sent = await mock(page, { roles: ['superadmin'] }, (path) => path === '/features' ? { game_image_rights_enabled: true }
        : path === '/admin/games' ? [game] : path === '/admin/games/g1' ? game : undefined);
      await page.goto('/admin/jogos');
      await page.getByRole('button', { name: /^Ações/ }).first().click();
      await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
      await once(page.getByRole('button', { name: 'Registrar', exact: true }), sent, 'POST /admin/games/g1/license');
    });
  });
}
