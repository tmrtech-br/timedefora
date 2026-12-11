import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { DEFAULT_FEATURES, installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
  console_id: string;
  game_id: string;
};

test.describe('[CHECKOUT] Pagamento simulado Pix/cartão e flags @checkout', () => {
  test.skip(isProductionTarget(), 'Testes de checkout simulado rodam apenas fora de produção.');

  test('[CHECKOUT][CT-01][UI-MOCK] Oculta pagamento com cartão quando card_payments_enabled é false e exibe quando true', async ({
    page,
  }) => {
    assertNotProduction('checkout-card-flag');
    let cardEnabled = false;

    await installMockApi(
      page,
      makeUserSession(['client']),
      ({ route, path }) => {
        if (path === '/api/features') {
          route.fulfill({ json: { ...DEFAULT_FEATURES, card_payments_enabled: cardEnabled } });
          return true;
        }
        if (path === '/api/reservations/res-chk') {
          route.fulfill({
            json: {
              id: 'res-chk',
              code: 'RES-CHK1',
              status: 'pending_payment',
              mode: 'scheduled',
              minutes: 30,
              starts_at: '2026-12-09T15:00:00Z',
              ends_at: '2026-12-09T15:30:00Z',
              price_cents: 1500,
              discount_cents: 0,
              total_cents: 1500,
              hold_expires_at: '2099-01-01T00:00:00Z',
              game: { title: 'Gran Turismo 7', slug: 'gran-turismo-7' },
              console: { name: 'PS5-01' },
              connection_consent: {
                required: false,
                accepted: true,
                version: 'v1',
                title: 'Requisitos',
                body: '50 Mbps',
              },
            },
          });
          return true;
        }
        return false;
      },
    );

    await page.goto('/checkout/res-chk', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: 'Pagamento' })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole('button', { name: /Pagar com Pix/i })).toBeVisible();
    await expect(page.getByRole('button', { name: /Pagar com cartão/i })).toHaveCount(0);

    cardEnabled = true;
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('button', { name: /Pagar com cartão/i })).toBeVisible({ timeout: 15_000 });
  });

  test('[CHECKOUT][CT-02][REAL] Backend bloqueia cartão quando card_payments_enabled=false e confirma reserva no Pix simulado', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'checkout-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player_a.email, seed.password);

    const resCreate = await playerApi.post('/reservations', {
      game_id: seed.game_id,
      minutes: 10,
      mode: 'queue',
      accept_policy: true,
      console_id: seed.console_id,
    });
    expect(resCreate.status()).toBe(201);
    const reservation = (await resCreate.json()) as { id: string };

    // Tenta forçar method='card' direto na API com flag desligada -> backend deve rejeitar
    const cardBlocked = await playerApi.post(`/reservations/${reservation.id}/checkout`, { method: 'card' });
    expect([400, 403, 422]).toContain(cardBlocked.status());

    // Checkout Pix simulado + confirmação
    const pixRes = await playerApi.post(`/reservations/${reservation.id}/checkout`, { method: 'pix' });
    expect(pixRes.status()).toBe(200);
    const pix = (await pixRes.json()) as { payment_id: string };

    const notifyRes = await playerApi.post(`/payments/simulated/${pix.payment_id}/notify`, { outcome: 'approved' });
    expect(notifyRes.status()).toBe(200);

    const detail = (await (await playerApi.get(`/reservations/${reservation.id}`)).json()) as { status: string };
    expect(detail.status).toBe('confirmed');
  });
});
