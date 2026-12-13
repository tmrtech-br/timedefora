import { expect, test } from '@playwright/test';
import { mkdir } from 'node:fs/promises';

for (const status of [403, 503]) {
  test(`AUD-0024: recuperação manual sem laço (${status})`, async ({ page }) => {
    let joins = 0;
    let polls = 0;
    let succeed = false;
    await page.addInitScript(() => {
      const events: unknown[] = [];
      Object.assign(window, { continuationToasts: events });
      window.addEventListener('lp-toast', (event) => events.push((event as CustomEvent).detail));
    });
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/reservations/next/join')) {
        joins++;
        await new Promise((resolve) => setTimeout(resolve, 400));
        await route.fulfill(succeed
          ? { json: { session_id: 'new', input_token: 'mock-input', connection_id: 'mock-connection' } }
          : { status, json: { detail: 'Falha de teste' } });
        return;
      }
      if (path.endsWith('/sessions/old')) polls++;
      await route.fulfill({ json: path.endsWith('/me/session')
        ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
        : path.includes('/sessions/') ? {
          id: path.endsWith('/old') ? 'old' : 'new', status: path.endsWith('/old') ? 'expired' : 'active',
          game: 'Jogo de teste', console: 'PS5', remaining_seconds: 0,
          server_time: new Date().toISOString(), contract_ends_at: new Date().toISOString(),
          input_device: 'gamepad', simulated: path.endsWith('/new'), metrics: null, end_reason: 'time_up',
          continued_by: path.endsWith('/old') ? { reservation_id: 'next', session_id: 'new' } : null,
        } : {} });
    });
    const toastCount = () => page.evaluate(() => (window as unknown as { continuationToasts: unknown[] }).continuationToasts.length);
    await page.goto('/jogar/old');
    const card = page.locator('.session-over');
    const retry = card.getByRole('button', { name: 'Tentar de novo' });
    await expect(card.getByRole('alert')).toContainText('Não foi possível continuar');
    await expect(retry).toBeFocused();
    await expect(card.getByRole('link', { name: 'Abrir sala de espera' })).toHaveAttribute('href', '/sessoes/next');
    expect(joins).toBe(1);
    expect(await toastCount()).toBe(1);
    await page.waitForTimeout(10_100);
    expect(polls).toBeGreaterThanOrEqual(3);
    expect(joins).toBe(1);
    expect(await toastCount()).toBe(1);
    await expect(card).not.toContainText('Continuando na sua próxima reserva');
    await mkdir('../output', { recursive: true });
    await page.screenshot({ path: `../output/aud0024-desktop-${status}.png`, fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    const closeMenu = page.getByRole('button', { name: 'Fechar menu', exact: true });
    if (await closeMenu.isVisible()) await closeMenu.click();
    await expect(page.getByRole('complementary', { name: 'Menu do jogador' })).not.toBeInViewport();
    await retry.focus();
    await page.screenshot({ path: `../output/aud0024-mobile-${status}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    // Teclado e duplo acionamento enquanto a resposta está pendente.
    await retry.press('Enter');
    await expect(card.getByRole('button', { name: 'Tentando…' })).toBeDisabled();
    await page.keyboard.press('Enter');
    await expect(retry).toBeEnabled();
    await expect(retry).toBeFocused();
    expect(joins).toBe(2);
    expect(await toastCount()).toBe(2);
    await page.waitForTimeout(10_100);
    expect(joins).toBe(2);
    expect(await toastCount()).toBe(2);
    succeed = true;
    await retry.click();
    await expect(page).toHaveURL(/\/jogar\/new$/);
    expect(joins).toBe(3);
    expect(await toastCount()).toBe(2);
    expect(await page.evaluate(() => sessionStorage.getItem('lp_input_new'))).toBe('mock-input');
  });
}
