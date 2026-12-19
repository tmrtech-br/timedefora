import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
  console_id: string;
  game_id: string;
};

test.describe('[RESERVAS] Minhas sessões, filas, controles e sala de espera @reservas', () => {
  test.skip(isProductionTarget(), 'Fluxos autenticados de reserva rodam apenas fora de produção.');

  test('[RESERVAS][CT-01][UI-MOCK] /minhas-filas e /sessoes renderizam reservas reais do payload e /controles carrega atalhos', async ({
    page,
  }) => {
    assertNotProduction('reservas-list-ui');

    await installMockApi(page, makeUserSession(['client']), ({ route, path }) => {
      if (path === '/api/me/reservations') {
        route.fulfill({
          json: [
            {
              id: 'res-1',
              code: 'RES-QA1',
              status: 'confirmed',
              mode: 'scheduled',
              game: { id: 'g-1', slug: 'gran-turismo-7', title: 'Gran Turismo 7', cover_url: null },
              console_name: 'PS5-01',
              minutes: 30,
              starts_at: '2026-12-09T15:00:00Z',
              ends_at: '2026-12-09T15:30:00Z',
              price_cents: 1500,
              discount_cents: 0,
              total_cents: 1500,
              hold_expires_at: null,
              created_at: '2026-12-09T14:50:00Z',
              cancel_reason: null,
              resolution_notes: null,
              server_time: '2026-12-09T14:55:00Z',
              queue: null,
              session: null,
              payment: null,
              cancellation_request: null,
            },
          ],
        });
        return true;
      }
      if (path === '/api/me/queues') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/me/sessions') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/me/sessions-history') {
        route.fulfill({ json: [] });
        return true;
      }
      return false;
    });

    await page.goto('/sessoes', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('Gran Turismo 7').first()).toBeVisible();
    await expect(page.getByText('RES-QA1').first()).toBeVisible();
    const menu = page.getByRole('button', { name: 'Ações da reserva RES-QA1' });
    await menu.click();
    await expect(page.getByRole('menuitem', { name: 'Sala de espera' })).toBeVisible();
    await expect(page.getByRole('menuitem', { name: 'Sala de espera' })).toHaveAttribute('href', '/sessoes/res-1');
    await page.keyboard.press('Escape');
    await expect(menu).toBeFocused();

    for (const route of ['/minhas-filas', '/sessoes/historico', '/controles']) {
      await page.goto(route, { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
    }
  });

  test('[RESERVAS][CT-02][REAL] Backend exige autenticação (401), cria reserva de fila e lista em /me/reservations', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'reservas-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const anon = qa.newClient();
    expect((await anon.get('/me/reservations')).status()).toBe(401);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player_a.email, seed.password);

    const createRes = await playerApi.post('/reservations', {
      game_id: seed.game_id,
      minutes: 10,
      mode: 'queue',
      accept_policy: true,
      console_id: seed.console_id,
    });
    expect(createRes.status(), `Reserva falhou: ${await createRes.text()}`).toBe(201);
    const created = (await createRes.json()) as { id: string; code: string; status: string };
    expect(created.status).toBe('pending_payment');

    const listRes = await playerApi.get('/me/reservations');
    expect(listRes.status()).toBe(200);
    const rows = (await listRes.json()) as Array<{ id: string; code: string }>;
    expect(rows.some((r) => r.id === created.id && r.code === created.code)).toBe(true);
  });
});
