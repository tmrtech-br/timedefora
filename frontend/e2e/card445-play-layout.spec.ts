import { expect, test } from '@playwright/test';

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1919, height: 1080 }, { width: 1536, height: 900 }, { width: 1366, height: 768 }, { width: 601, height: 844 }, { width: 390, height: 844 }, { width: 320, height: 700 }]) {
  test(`card 445: ações e painéis em ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      const now = Date.now();
      const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
        : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Sessão de teste', console: 'Console', reservation_id: 'reserva', remaining_seconds: 3600, server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(), input_device: 'keyboard_mouse', simulated: true, metrics: null, end_reason: null }
        : path.endsWith('/support/tickets') ? [{ id: 'ticket', status: 'open', reservation_id: 'reserva' }]
        : path.endsWith('/support/tickets/ticket') ? { id: 'ticket', status: 'open', reservation_id: 'reserva', messages: [{ id: '1', is_staff: true }, { id: '2', is_staff: true }] }
        : {};
      await route.fulfill({ json });
    });
    await page.goto('/jogar/layout');
    const rail = page.locator('.play-rail');
    await expect(rail.getByRole('button', { name: 'Ver comandos' })).toBeVisible();
    const player = page.locator('.player');
    const widthBefore = (await player.boundingBox())!.width;
    if (viewport.width === 1366 || viewport.width === 1536) {
      const available = (await page.locator('.play-area').boundingBox())!.width - 22;
      expect(widthBefore).toBeCloseTo(Math.min(960, available, (viewport.height - 230) * 16 / 9), 0);
      const playerBox = (await player.boundingBox())!;
      const areaBox = (await page.locator('.play-area').boundingBox())!;
      expect(playerBox.x + playerBox.width / 2).toBeCloseTo(areaBox.x + areaBox.width / 2, 0);
    }
    if (viewport.width > 600) {
      const railBox = (await rail.boundingBox())!;
      const playerBox = (await player.boundingBox())!;
      expect(railBox.x + railBox.width).toBeLessThanOrEqual(playerBox.x);
      const playerMargin = await player.evaluate(el => parseFloat(getComputedStyle(el).marginTop));
      expect(Math.abs(railBox.y + playerMargin - playerBox.y)).toBeLessThanOrEqual(1);
      expect(railBox.y).toBeLessThan(viewport.height);
    }
    const support = rail.getByRole('button', { name: /Suporte/ });
    await expect(support.locator('.badge-dot')).toHaveText('2');
    await expect(support).toHaveAttribute('aria-label', 'Suporte, 2 resposta(s) nova(s)');
    if (viewport.width <= 390) {
      for (const button of await rail.getByRole('button').all()) {
        await button.focus();
        const tip = await button.locator('span').boundingBox();
        expect(tip!.x).toBeGreaterThanOrEqual(0);
        expect(tip!.x + tip!.width).toBeLessThanOrEqual(viewport.width);
      }
    }
    const commands = rail.getByRole('button', { name: 'Ver comandos' });
    await commands.focus();
    await expect(commands.locator('span')).toHaveCSS('opacity', '1');
    await commands.click();
    await expect(page.getByRole('dialog', { name: 'Comandos do jogo' })).toBeVisible();
    if (viewport.width === 1920 || viewport.width < 1101) expect(Math.abs((await player.boundingBox())!.width - widthBefore)).toBeLessThan(1);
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
