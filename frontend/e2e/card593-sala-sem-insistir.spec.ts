import { expect, test } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

// Card 593: a sala de espera para de insistir em erro permanente. Tudo mockado.
test.beforeEach(() => assertNotProduction('card593-sala-sem-insistir'));

const ID = '00000000-0000-4000-8000-000000000593';

function buildWaitingRoom(opts: {
  serverTime: string;
  deadlineAt: string | null;
  retryAt?: string | null;
}) {
  return {
    id: ID,
    code: 'RES-0089',
    status: 'confirmed',
    mode: 'fixed',
    minutes: 60,
    starts_at: '2026-12-05T09:55:00.000Z',
    ends_at: '2026-12-05T10:55:00.000Z',
    price_cents: 1000,
    discount_cents: 0,
    total_cents: 1000,
    hold_expires_at: null,
    confirmed_at: '2026-12-05T09:50:00.000Z',
    cancel_reason: null,
    resolution_notes: null,
    created_at: '2026-12-05T09:45:00.000Z',
    game: { title: 'Jogo Teste', slug: 'jogo-teste', cover_url: null },
    console_name: 'PS5-01',
    queue: null,
    session: null,
    payment: null,
    cancellation_request: null,
    server_time: opts.serverTime,
    seconds_to_start: 0,
    can_join: false,
    console_ready: false,
    allocation_policy: 'Política de alocação.',
    recovery: null,
    preparation: {
      status: 'blocked',
      message: 'Ainda não foi possível confirmar se o jogo abriu no console. As tentativas automáticas estão pausadas.',
      deadline_at: opts.deadlineAt,
      ...(opts.retryAt !== undefined ? { retry_at: opts.retryAt } : {}),
    },
  };
}

async function mockRoom(page: Page, payload: ReturnType<typeof buildWaitingRoom>) {
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: { state: 'off' } }));
  await page.route('**/api/me/session', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        authenticated: true,
        user: {
          id: 'u1',
          username: 'cliente',
          email: 'cliente@example.com',
          roles: ['client'],
          email_verified: true,
          mfa_enabled: false,
        },
      }),
    }),
  );
  await page.route('**/api/features', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ keyboard_mouse_enabled: false, public_streams_enabled: false }),
    }),
  );
  await page.route(`**/api/reservations/${ID}/waiting-room`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(payload),
    }),
  );
}

for (const width of [390, 1440]) {
  test(`erro permanente para a consulta e oferece tentar de novo (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await mockRoom(page, buildWaitingRoom({ serverTime: '2026-12-05T10:00:00.000Z', deadlineAt: null }));
    let calls = 0;
    let broken = false;
    await page.route(`**/api/reservations/${ID}/waiting-room`, (route) => {
      calls += 1;
      return broken
        ? route.fulfill({ status: 403, json: { detail: 'Acesso encerrado.', code: 'forbidden' } })
        : route.fulfill({ json: buildWaitingRoom({ serverTime: '2026-12-05T10:00:00.000Z', deadlineAt: null }) });
    });
    await page.goto(`/sessoes/${ID}`);
    await expect.poll(() => calls).toBeGreaterThan(0);
    await expect(page.getByText('Jogo Teste').first()).toBeVisible();
    broken = true;
    await expect(page.getByText('Não foi possível atualizar esta reserva: Acesso encerrado.')).toBeVisible();
    const stopped = calls;
    await page.waitForTimeout(8000);
    expect(calls).toBe(stopped);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/card-593-${width}.png`, fullPage: true });
    broken = false;
    await page.getByRole('button', { name: 'Tentar de novo' }).click();
    await expect(page.getByText('Não foi possível atualizar esta reserva')).toHaveCount(0);
    await expect.poll(() => calls, { timeout: 8000 }).toBeGreaterThan(stopped + 1);
  });
}
