import { expect, test, type Page } from '@playwright/test';

// Card 655: só API simulada. Sem aceite, o site leva ao aceite, o menu fica apagado e um botão aceita tudo.
async function mock(page: Page, onAccept: (body: Record<string, unknown>) => void) {
  let pending = true;
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'u1', username: 'jogador', full_name: 'Jogador',
      roles: ['client'], email_verified: true, has_password: true, is_streamer: false, unread_notifications: 0,
      terms_pending: pending, active_session: false } });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path.startsWith('/api/policies/')) return reply({ text_hash: path.split('/').pop(), title: 'Documento', body: 'Texto.', version: '1' });
    if (path === '/api/me/accept-terms') {
      onAccept(route.request().postDataJSON());
      pending = false;
      return reply({ ok: true });
    }
    return reply([]);
  });
}

for (const width of [390, 1440]) {
  test(`acesso restrito e aceite com um botão (${width}px)`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    let sent: Record<string, unknown> | undefined;
    await mock(page, (body) => { sent = body; });
    await page.goto('/sessoes');
    await expect(page.getByRole('heading', { name: 'Acesso restrito' })).toBeVisible();
    await expect(page.locator('.terms-locked')).toHaveCount(1);
    for (const name of ['Falar com o suporte', 'Pedir reembolso de valor pago']) {
      await expect(page.getByRole('link', { name })).toBeVisible();
    }
    await expect(page.getByRole('button', { name: 'Excluir minha conta' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Sair da conta' })).toBeVisible();
    await expect(page.getByRole('switch')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`restrito-${width}.png`), fullPage: true });
    await page.getByRole('button', { name: 'Aceitar', exact: true }).click();
    await expect(page).toHaveURL(/\/sessoes$/);
    expect(sent).toEqual({ accept_terms: true, accept_privacy: true, confirm_adult: true,
      documents: { terms: 'terms', privacy: 'privacy', cancellation: 'cancellation' } });
  });
}
