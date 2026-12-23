import { expect, test, type Page } from '@playwright/test';

const longGameTitle = "Tom Clancy's Ghost Recon Wildlands Edição Especial";
const longConsole = 'TESTEPROPRIETARIO_CONSOLE_SEM_ESPACO_MUITO_LONGO_01';
const longAltConsole = 'CONSOLE_SECUNDARIO_SEM_ESPACO_MUITO_LONGO_02';

async function openRecoveryRoom(page: Page) {
  await page.clock.install({ time: new Date('2026-12-01T17:15:00Z') });
  await page.route('https://speed.cloudflare.com/**', route => route.abort());
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (path.endsWith('/me/session')) {
      json = {
        authenticated: true,
        user: {
          id: 'user-1',
          full_name: 'Jogador Teste',
          username: 'jogador',
          email: 'jogador@example.com',
          status: 'active',
          avatar_url: null,
          email_verified: true,
          roles: ['customer'],
          mfa_enabled: false,
          mfa_verified: false,
          has_password: true,
          unread_notifications: 0,
          marketing_opt_in: false,
          created_at: '2026-12-01T12:00:00Z',
        },
      };
    } else if (path === '/api/features') {
      json = {
        sales_paused: false,
        sales_paused_reason: '',
        signup_enabled: true,
        google_login_enabled: true,
        queue_mode_enabled: true,
        scheduled_mode_enabled: true,
        coupons_enabled: true,
        keyboard_mouse_enabled: true,
        controls_menu_enabled: true,
        public_streams_enabled: false,
        support_tickets_enabled: true,
        share_button_enabled: true,
        disabled_platforms: [],
      };
    } else if (path === '/api/reservations/res-1/waiting-room') {
      json = {
        id: 'res-1',
        code: 'RES-9999',
        status: 'needs_resolution',
        mode: 'scheduled',
        minutes: 60,
        starts_at: '2026-12-01T17:17:00Z',
        ends_at: '2026-12-01T18:17:00Z',
        price_cents: 1500,
        discount_cents: 0,
        total_cents: 1500,
        hold_expires_at: null,
        created_at: '2026-12-01T17:00:00Z',
        cancel_reason: null,
        resolution_notes: null,
        server_time: '2026-12-01T17:15:00Z',
        game: { title: longGameTitle, slug: 'ghost-recon-wildlands', cover_url: null },
        console_name: longConsole,
        queue: null,
        session: null,
        payment: null,
        cancellation_request: null,
        seconds_to_start: 120,
        can_join: false,
        allocation_policy: 'Se houver falha técnica da plataforma, você pode remarcar ou pedir estorno.',
        recovery: { minutes: 60, refund_cents: 1500 },
      };
    } else if (path === '/api/reservations/res-1/recovery') {
      json = {
        minutes: 60,
        refund_cents: 1500,
        same_game: {
          game_id: 'game-1',
          title: longGameTitle,
          starts_at: '2026-12-01T17:17:00Z',
          console: longConsole,
          console_id: 'console-1',
        },
        other_games: [],
        suggestions: [
          {
            game_id: 'game-1',
            title: longGameTitle,
            starts_at: '2026-12-01T17:17:00Z',
            console: longConsole,
            console_id: 'console-1',
          },
          {
            game_id: 'game-1',
            title: longGameTitle,
            starts_at: '2026-12-01T18:00:00Z',
            console: longAltConsole,
            console_id: 'console-2',
          },
        ],
      };
    } else if (path.startsWith('/api/net/ping')) {
      json = { ok: true };
    }
    await route.fulfill({ json });
  });

  await page.goto('/sessoes/res-1');
}

test('desktop mantém as ações compactas e centralizadas sem rolagem lateral', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openRecoveryRoom(page);
  const panel = page.getByRole('region', { name: 'Remarcar ou receber estorno' });
  const actions = panel.locator('.recovery-actions');
  await expect(actions).toHaveCSS('justify-content', 'center');
  await expect(actions.getByRole('button')).toHaveCount(3);
  const refund = actions.getByRole('button', { name: /Receber estorno de R\$\s*15 via Pix/ });
  await expect(refund).toBeVisible();
  expect((await refund.boundingBox())!.height).toBeGreaterThanOrEqual(34);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});

test('card 505: a escolha aparece uma vez, sem o cartão "Tivemos um problema técnico"', async ({ page }) => {
  await openRecoveryRoom(page);
  await expect(page.getByRole('button', { name: /^Receber estorno/ })).toHaveCount(1);
  await expect(page.getByRole('button', { name: /^Remarcar/ })).toHaveCount(2);
  await expect(page.getByText(/Tivemos um problema técnico/)).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'Remarcar ou receber estorno' })).not.toHaveClass(/\bcard\b/);
});

for (const { viewport, touch } of [
  { viewport: { width: 320, height: 720 }, touch: true },
  { viewport: { width: 390, height: 844 }, touch: true },
  { viewport: { width: 1280, height: 800 }, touch: true },
  { viewport: { width: 320, height: 720 }, touch: false },
  { viewport: { width: 390, height: 844 }, touch: false },
]) {
  test.describe(`${viewport.width}x${viewport.height} ${touch ? 'com toque' : 'sem toque'}`, () => {
    // Card 400 garante alvos de 44px em dispositivos de toque; desktop usa botões compactos (MEL-0112).
    test.use({ viewport, hasTouch: touch, isMobile: touch });

    test('botões de recuperação quebram o texto sem vazar, sem sobrepor e sem rolagem horizontal', async ({ page }) => {
      await openRecoveryRoom(page);

      const panel = page.getByRole('region', { name: 'Remarcar ou receber estorno' });
      const rescheduleButtons = panel.getByRole('button', { name: new RegExp(`Remarcar ${longGameTitle}`) });
      const firstReschedule = rescheduleButtons.nth(0);
      const secondReschedule = rescheduleButtons.nth(1);
      const refundButton = panel.getByRole('button', { name: /Receber estorno de R\$\s*15 via Pix/ });

      await expect(firstReschedule).toBeVisible();
      await expect(secondReschedule).toBeVisible();
      await expect(refundButton).toBeVisible();

      const metrics = await panel.evaluate(el => {
        const intro = el.querySelector('p')!.getBoundingClientRect();
        const buttons = Array.from(el.querySelectorAll('button')).map(btn => {
          const rect = btn.getBoundingClientRect();
          return {
            clientHeight: btn.clientHeight,
            scrollHeight: btn.scrollHeight,
            clientWidth: btn.clientWidth,
            scrollWidth: btn.scrollWidth,
            top: rect.top,
            bottom: rect.bottom,
            left: rect.left,
            right: rect.right,
            width: rect.width,
            height: rect.height,
          };
        });
        return {
          introBottom: intro.bottom,
          docClientWidth: document.documentElement.clientWidth,
          docScrollWidth: document.documentElement.scrollWidth,
          overflowElements: Array.from(document.querySelectorAll('body *')).filter(node => node.getBoundingClientRect().right > document.documentElement.clientWidth + 1).map(node => `${node.tagName}.${node.className}`),
          buttons,
        };
      });

      expect(metrics.docScrollWidth, `Elementos fora da tela: ${metrics.overflowElements.join(', ')}`).toBeLessThanOrEqual(metrics.docClientWidth);
      expect(metrics.buttons).toHaveLength(3);
      expect(metrics.introBottom).toBeLessThanOrEqual(metrics.buttons[0].top);

      for (const btn of metrics.buttons) {
        expect(btn.height).toBeGreaterThanOrEqual(touch ? 44 : 34);
        expect(btn.scrollHeight).toBeLessThanOrEqual(btn.clientHeight);
        expect(btn.scrollWidth).toBeLessThanOrEqual(btn.clientWidth);
      }

      // A MEL-0112 permite botões compactos lado a lado ou em linhas diferentes.
      for (let i = 0; i < metrics.buttons.length; i++) {
        for (let j = i + 1; j < metrics.buttons.length; j++) {
          const a = metrics.buttons[i];
          const b = metrics.buttons[j];
          expect(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top).toBe(true);
        }
      }
    });
  });
}
