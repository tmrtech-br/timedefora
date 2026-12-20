import { expect, test } from '@playwright/test';

for (const viewport of [{ width: 1920, height: 1080 }, { width: 390, height: 844 }]) {
  test(`card 445: ações e painéis em ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      const now = Date.now();
      const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
        : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Sessão de teste', console: 'Console', reservation_id: 'reserva', remaining_seconds: 3600, server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(), input_device: 'keyboard_mouse', simulated: true, metrics: null, end_reason: null }
        : {};
      await route.fulfill({ json });
    });
    await page.goto('/jogar/layout');
    const rail = page.locator('.play-rail');
    await expect(rail.getByRole('button', { name: 'Ver comandos' })).toBeVisible();
    const player = page.locator('.player');
    const widthBefore = (await player.boundingBox())!.width;
    const commands = rail.getByRole('button', { name: 'Ver comandos' });
    await commands.focus();
    await expect(commands.locator('span')).toHaveCSS('opacity', '1');
    await commands.click();
    await expect(page.getByRole('dialog', { name: 'Comandos do jogo' })).toBeVisible();
    expect(Math.abs((await player.boundingBox())!.width - widthBefore)).toBeLessThan(1);
    await page.screenshot({ path: `../output/card-445-${viewport.width}-comandos.png`, fullPage: true });
    await page.getByRole('button', { name: 'Fechar comandos' }).click();
    await rail.getByRole('button', { name: 'Encerrar sessão' }).click();
    const dialog = page.getByRole('dialog', { name: 'Encerrar a sessão agora?' });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText(/o tempo restante não é transferido/)).toBeVisible();
    await page.screenshot({ path: `../output/card-445-${viewport.width}-modal.png`, fullPage: true });
    await dialog.getByRole('button', { name: 'Continuar jogando' }).click();
    await expect(dialog).toHaveCount(0);
  });
}
