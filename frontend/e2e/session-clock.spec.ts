import { expect, test, type Page } from '@playwright/test';

const SESSION_ID = 'sess-mel0112';
const RESERVATION_ID = 'res-mel0112';
const BASE_TIME_MS = Date.parse('2026-12-07T15:00:00.000Z');

async function mockSessionApi(
  page: Page,
  options: { remainingSeconds?: number; status?: string; endReason?: string | null } = {},
) {
  const { remainingSeconds = 120, status = 'active', endReason = null } = options;
  const serverTime = new Date(BASE_TIME_MS).toISOString();
  const contractEndsAt = new Date(BASE_TIME_MS + remainingSeconds * 1000).toISOString();

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api/, '');

    if (path === '/me/session') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: true,
          user: { id: 'u-1', name: 'Jogador Teste', email: 'jogador@example.com', roles: ['customer'] },
        }),
      });
    }

    if (path === `/sessions/${SESSION_ID}`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: SESSION_ID,
          status,
          game: 'God of War',
          slug: 'god-of-war',
          console: 'PS5 #01',
          reservation_id: RESERVATION_ID,
          contract_ends_at: contractEndsAt,
          server_time: serverTime,
          remaining_seconds: remainingSeconds,
          input_device: 'gamepad',
          simulated: true,
          metrics: null,
          end_reason: endReason,
        }),
      });
    }

    if (path === `/reservations/${RESERVATION_ID}/recovery`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          minutes: 30,
          refund_cents: 1500,
          same_game: null,
          other_games: [],
          suggestions: [
            {
              game_id: 'g-1',
              title: 'God of War',
              starts_at: '2026-12-07T16:00:00.000Z',
              console: 'PS5 #01',
              console_id: 'c-1',
            },
          ],
        }),
      });
    }

    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({}),
    });
  });
}

test.describe('MEL-0112: relógio da sessão de jogo e botões de recuperação', () => {
  test('muda cor para roxo (>1 min), aviso (1 min) e vermelho (30 s) sem mensagem regressiva aos 30 s', async ({ page }) => {
    await page.clock.install({ time: BASE_TIME_MS });
    await page.setViewportSize({ width: 390, height: 844 });
    await mockSessionApi(page, { remainingSeconds: 120 });

    await page.goto(`/jogar/${SESSION_ID}`);

    const clock = page.getByTestId('session-clock');
    const timeText = clock.locator('.session-clock-time');
    await expect(clock).toBeVisible();

    // Mais de 1 min: roxo padrão (--purple: #b13cff -> rgb(177, 60, 255))
    await expect(clock).toHaveAttribute('data-urgency', 'normal');
    await expect(timeText).toHaveCSS('color', 'rgb(177, 60, 255)');
    const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
    expect(noOverflow).toBe(true);

    // Restando 1 minuto (aviso: --amber: #ffbf3c -> rgb(255, 191, 60))
    await page.clock.runFor(65_000); // 55 s restantes
    await expect(clock).toHaveAttribute('data-urgency', 'warn');
    await expect(timeText).toHaveCSS('color', 'rgb(255, 191, 60)');

    // Restando 30 segundos (vermelho: --red: #ff4b5c -> rgb(255, 75, 92)) e sem mensagem regressiva
    await page.clock.runFor(25_000); // 30 s restantes
    await expect(clock).toHaveAttribute('data-urgency', 'critical');
    await expect(timeText).toHaveCSS('color', 'rgb(255, 75, 92)');
    await expect(page.getByText(/Restam \d+ segundos!/i)).toHaveCount(0);
  });

  test('botões de remarcar e reembolsar ficam menores e centralizados após falha', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await mockSessionApi(page, { remainingSeconds: 0, status: 'ended', endReason: 'failure' });

    await page.goto(`/jogar/${SESSION_ID}`);

    const actions = page.locator('.recovery-actions');
    await expect(actions).toBeVisible();
    await expect(actions).toHaveCSS('justify-content', 'center');

    const rescheduleBtn = actions.getByRole('button', { name: /Remarcar/i });
    const refundBtn = actions.getByRole('button', { name: /estorno/i });
    await expect(rescheduleBtn).toBeVisible();
    await expect(refundBtn).toBeVisible();
    await expect(rescheduleBtn).toHaveCSS('text-align', 'center');
    await expect(refundBtn).toHaveCSS('text-align', 'center');

    const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
    expect(noOverflow).toBe(true);
  });
});
