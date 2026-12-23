import { expect, test, type Page } from '@playwright/test';
import type { Me, Reservation } from '../src/lib/types';

const RESERVATION_ID = 'res-mel-0111';
const NOW_ISO = '2026-12-07T15:00:00.000Z';
const FUTURE_HOLD_ISO = '2026-12-07T15:10:00.000Z';
const PAST_HOLD_ISO = '2026-12-07T14:55:00.000Z';

const MOCK_USER: Me = {
  id: 'user-mel-0111',
  full_name: 'Jogador Teste',
  username: 'jogador_teste',
  email: 'jogador@example.com',
  status: 'active',
  avatar_url: null,
  email_verified: true,
  roles: ['player'],
  mfa_enabled: false,
  mfa_verified: false,
  has_password: true,
  unread_notifications: 0,
  marketing_opt_in: false,
  created_at: '2026-01-01T00:00:00.000Z',
};

function makeReservation(overrides: Partial<Reservation>): Reservation {
  return {
    id: RESERVATION_ID,
    code: 'LP-0111',
    status: 'pending_payment',
    mode: 'scheduled',
    minutes: 60,
    starts_at: '2026-12-07T18:00:00.000Z',
    ends_at: '2026-12-07T19:00:00.000Z',
    price_cents: 2500,
    discount_cents: 0,
    total_cents: 2500,
    hold_expires_at: FUTURE_HOLD_ISO,
    created_at: NOW_ISO,
    cancel_reason: null,
    resolution_notes: null,
    server_time: NOW_ISO,
    game: {
      title: 'God of War Ragnarök',
      slug: 'god-of-war-ragnarok',
      cover_url: null,
    },
    console_name: 'PS5-01',
    queue: null,
    session: null,
    payment: {
      id: 'pay-0111',
      status: 'pending',
      method: 'pix',
      checkout_url: null,
      provider: 'mercadopago',
    },
    cancellation_request: null,
    ...overrides,
  };
}

async function mockCheckoutReturn(page: Page, reservation: Reservation) {
  await page.route('**/api/maintenance', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ state: 'off' }) });
  });

  await page.route('**/api/me/session', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ authenticated: true, user: MOCK_USER }),
    });
  });

  await page.route(`**/api/reservations/${RESERVATION_ID}`, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(reservation),
    });
  });
}

test.describe('Retorno do pagamento (/checkout/retorno)', () => {
  test('estado pago exibe ícone de confirmação, resumo e botão Ver minha reserva', async ({ page }) => {
    await mockCheckoutReturn(
      page,
      makeReservation({
        status: 'confirmed',
        hold_expires_at: null,
        payment: { id: 'pay-0111', status: 'approved', method: 'pix', checkout_url: null, provider: 'mercadopago' },
      }),
    );

    await page.goto(`/checkout/retorno?reserva=${RESERVATION_ID}`);

    const card = page.locator('[data-state="paid"]');
    await expect(card).toBeVisible();
    await expect(card.getByText('Pago', { exact: true })).toBeVisible();
    await expect(card.getByRole('status')).toHaveText('Pagamento confirmado!');
    await expect(card.getByText('God of War Ragnarök')).toBeVisible();
    await expect(card.getByText('R$ 25,00')).toBeVisible();
    await expect(card.getByText(/15:00\s*–\s*16:00/)).toBeVisible();

    const primary = card.getByRole('link', { name: 'Ver minha reserva' });
    await expect(primary).toHaveAttribute('href', `/sessoes/${RESERVATION_ID}`);
  });

  test('estado pendente exibe status pendente, resumo e botão Voltar ao pagamento', async ({ page }) => {
    await mockCheckoutReturn(
      page,
      makeReservation({
        status: 'pending_payment',
        hold_expires_at: FUTURE_HOLD_ISO,
        payment: { id: 'pay-0111', status: 'pending', method: 'pix', checkout_url: null, provider: 'mercadopago' },
      }),
    );

    await page.goto(`/checkout/retorno?reserva=${RESERVATION_ID}`);

    const card = page.locator('[data-state="pending"]');
    await expect(card).toBeVisible();
    await expect(card.getByText('Pendente', { exact: true })).toBeVisible();
    await expect(card.getByRole('status')).toHaveText('Estamos confirmando seu pagamento');
    await expect(card.getByText('God of War Ragnarök')).toBeVisible();
    await expect(card.getByText('R$ 25,00')).toBeVisible();

    const primary = card.getByRole('link', { name: 'Voltar ao pagamento' });
    await expect(primary).toHaveAttribute('href', `/checkout/${RESERVATION_ID}`);
  });

  test('estado recusado exibe alerta, resumo e botão Tentar de novo', async ({ page }) => {
    await mockCheckoutReturn(
      page,
      makeReservation({
        status: 'pending_payment',
        hold_expires_at: FUTURE_HOLD_ISO,
        payment: { id: 'pay-0111', status: 'rejected', method: 'card', checkout_url: null, provider: 'mercadopago' },
      }),
    );

    await page.goto(`/checkout/retorno?reserva=${RESERVATION_ID}`);

    const card = page.locator('[data-state="refused"]');
    await expect(card).toBeVisible();
    await expect(card.getByText('Recusado', { exact: true })).toBeVisible();
    await expect(card.getByRole('alert')).toHaveText('Pagamento recusado');
    await expect(card.getByText('God of War Ragnarök')).toBeVisible();
    await expect(card.getByText('R$ 25,00')).toBeVisible();

    const primary = card.getByRole('link', { name: 'Tentar de novo' });
    await expect(primary).toHaveAttribute('href', `/checkout/${RESERVATION_ID}`);
  });

  test('estado expirado exibe aviso, resumo e botão Fazer nova reserva', async ({ page }) => {
    await mockCheckoutReturn(
      page,
      makeReservation({
        status: 'pending_payment',
        hold_expires_at: PAST_HOLD_ISO,
      }),
    );

    await page.goto(`/checkout/retorno?reserva=${RESERVATION_ID}`);

    const card = page.locator('[data-state="expired"]');
    await expect(card).toBeVisible();
    await expect(card.getByText('Expirado', { exact: true })).toBeVisible();
    await expect(card.getByRole('status')).toHaveText('O prazo para pagar terminou');
    await expect(card.getByText('God of War Ragnarök')).toBeVisible();
    await expect(card.getByText('R$ 25,00')).toBeVisible();

    const primary = card.getByRole('link', { name: 'Fazer nova reserva' });
    await expect(primary).toHaveAttribute('href', '/jogos/god-of-war-ragnarok');
  });

  test('não gera rolagem lateral em viewport mobile de 320px', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 700 });
    await mockCheckoutReturn(
      page,
      makeReservation({
        status: 'confirmed',
        hold_expires_at: null,
        payment: { id: 'pay-0111', status: 'approved', method: 'pix', checkout_url: null, provider: 'mercadopago' },
      }),
    );

    await page.goto(`/checkout/retorno?reserva=${RESERVATION_ID}`);
    await expect(page.locator('[data-state="paid"]')).toBeVisible();

    const hasHorizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    );
    expect(hasHorizontalOverflow).toBe(false);
  });
});
