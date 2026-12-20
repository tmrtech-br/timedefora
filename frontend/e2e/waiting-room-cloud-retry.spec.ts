import { expect, test, type Page } from '@playwright/test';

const RESERVATION_ID = '00000000-0000-4000-8000-000000000089';

function buildWaitingRoom(opts: {
  serverTime: string;
  deadlineAt: string | null;
  retryAt?: string | null;
}) {
  return {
    id: RESERVATION_ID,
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
  await page.route(`**/api/reservations/${RESERVATION_ID}/waiting-room`, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(payload),
    }),
  );
}

test.describe('Sala de espera - aviso de nova tentativa automática (BUG-0089)', () => {
  test('mostra mensagem e horário da pausa quando retry_at < deadline_at', async ({ page }) => {
    const payload = buildWaitingRoom({
      serverTime: '2026-12-05T10:00:00.000Z',
      retryAt: '2026-12-05T10:00:15.000Z',
      deadlineAt: '2026-12-05T10:01:00.000Z',
    });
    await mockRoom(page, payload);
    await page.goto(`/sessoes/${RESERVATION_ID}`);

    const status = page.getByRole('status');
    await expect(status).toHaveText(payload.preparation.message);
    const button = page.getByRole('button', { name: 'Pausa de segurança até 07:00' });
    await expect(button).toBeDisabled();
  });

  test('mostra "Tentando novamente..." ao chegar a zero sem número negativo', async ({ page }) => {
    const payload = buildWaitingRoom({
      serverTime: '2026-12-05T10:00:20.000Z',
      retryAt: '2026-12-05T10:00:15.000Z',
      deadlineAt: '2026-12-05T10:01:00.000Z',
    });
    await mockRoom(page, payload);
    await page.goto(`/sessoes/${RESERVATION_ID}`);

    await expect(page.getByRole('status')).toHaveText(payload.preparation.message);
    await expect(page.getByRole('button', { name: 'Tentando novamente...' })).toBeDisabled();
  });

  test('não promete nova tentativa quando retry_at >= deadline_at', async ({ page }) => {
    const payload = buildWaitingRoom({
      serverTime: '2026-12-05T10:00:00.000Z',
      retryAt: '2026-12-05T10:01:00.000Z',
      deadlineAt: '2026-12-05T10:01:00.000Z',
    });
    await mockRoom(page, payload);
    await page.goto(`/sessoes/${RESERVATION_ID}`);

    await expect(page.getByRole('status')).toHaveText(payload.preparation.message);
    await expect(page.getByRole('button', { name: 'Pausa de segurança até 07:01' })).toBeDisabled();
    await expect(page.getByText(/Nova tentativa automática/)).toHaveCount(0);
  });

  test('não promete nova tentativa quando retry_at está ausente', async ({ page }) => {
    const payload = buildWaitingRoom({
      serverTime: '2026-12-05T10:00:00.000Z',
      deadlineAt: '2026-12-05T10:01:00.000Z',
    });
    await mockRoom(page, payload);
    await page.goto(`/sessoes/${RESERVATION_ID}`);

    await expect(page.getByRole('status')).toHaveText(payload.preparation.message);
    await expect(page.getByRole('button', { name: 'Preparação pausada' })).toBeDisabled();
  });
});
