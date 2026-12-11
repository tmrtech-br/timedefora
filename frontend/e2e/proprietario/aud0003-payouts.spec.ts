import { randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper, type QaApiClient } from '../helpers/qaBackend';

type SeedAud0003 = {
  owner: { id: string; email: string; password: string };
  player: { id: string; email: string; password: string };
  admin: { id: string; email: string; password: string };
  console_id: string;
  game_id: string;
  slot_start_iso: string;
};

type Aud0003Inspect = {
  settlement: { id: string; status: string; owner_cents: number; base_cents: number } | null;
  payout: { id: string; status: string; amount_cents: number; provider: string } | null;
  audits: Array<{ action: string; table_name: string; record_id: string; details: Record<string, unknown> }>;
};

async function loginAdminWithMfa(adminApi: QaApiClient, seed: SeedAud0003, databaseUrl: string): Promise<void> {
  await adminApi.login(seed.admin.email, seed.admin.password);
  const setupRes = await adminApi.post('/me/mfa/setup', {});
  expect(setupRes.status(), `MFA setup falhou: ${await setupRes.text()}`).toBe(200);
  const { secret } = (await setupRes.json()) as { secret: string };
  const { code } = runDbHelper<{ code: string }>('totp', [secret], databaseUrl);
  const mfaRes = await adminApi.post('/me/mfa/confirm', { code });
  expect(mfaRes.status(), `MFA confirm falhou: ${await mfaRes.text()}`).toBe(200);
}

async function createScheduledPayout20Brl(
  qa: Awaited<ReturnType<typeof createQaBackendContext>>,
  seed: SeedAud0003,
): Promise<{
  ownerApi: QaApiClient;
  playerApi: QaApiClient;
  adminApi: QaApiClient;
  reservationId: string;
  paymentId: string;
  sessionId: string;
  payoutId: string;
}> {
  const ownerApi = qa.newClient();
  await ownerApi.login(seed.owner.email, seed.owner.password);
  const destRes = await ownerApi.put('/owner/payout-destination', {
    kind: 'pix',
    pix_key: 'aud0003@qa.local',
    current_password: seed.owner.password,
  });
  expect(destRes.status()).toBe(200);

  const playerApi = qa.newClient();
  await playerApi.login(seed.player.email, seed.player.password);

  const resCreate = await playerApi.post('/reservations', {
    game_id: seed.game_id,
    minutes: 20,
    mode: 'queue',
    accept_policy: true,
    console_id: seed.console_id,
  });
  expect(resCreate.status(), `Reserva 20 min falhou: ${await resCreate.text()}`).toBe(201);
  const reservation = (await resCreate.json()) as { id: string; total_cents: number };
  expect(reservation.total_cents).toBe(2000);

  const checkoutRes = await playerApi.post(`/reservations/${reservation.id}/checkout`, { method: 'pix' });
  expect(checkoutRes.status()).toBe(200);
  const checkout = (await checkoutRes.json()) as { payment_id: string };

  const notifyRes = await playerApi.post(`/payments/simulated/${checkout.payment_id}/notify`, { outcome: 'approved' });
  expect(notifyRes.status()).toBe(200);

  runDbHelper('aud0003-action', ['start_ready', reservation.id], qa.databaseUrl);

  const joinRes = await playerApi.post(`/reservations/${reservation.id}/join`, { input_device: 'gamepad' });
  expect(joinRes.status(), `Join falhou: ${await joinRes.text()}`).toBe(200);
  const joined = (await joinRes.json()) as { session_id: string };

  const endRes = await playerApi.post(`/sessions/${joined.session_id}/end`, {});
  expect(endRes.status()).toBe(200);

  runDbHelper('worker-tick', ['12'], qa.databaseUrl);

  const state = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservation.id], qa.databaseUrl);
  expect(state.settlement?.status).toBe('eligible');
  expect(state.settlement?.owner_cents).toBe(2000);
  expect(state.payout?.status).toBe('awaiting_manual');
  expect(state.payout?.amount_cents).toBe(2000);

  const adminApi = qa.newClient();
  await loginAdminWithMfa(adminApi, seed, qa.databaseUrl);

  return {
    ownerApi,
    playerApi,
    adminApi,
    reservationId: reservation.id,
    paymentId: checkout.payment_id,
    sessionId: joined.session_id,
    payoutId: state.payout!.id,
  };
}

test.describe('[AUD-0003] Repasses financeiros: visual + integração real em banco descartável @proprietario @admin @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de repasse são proibidos contra produção.');

  test('[AUD-0003][CT-01][UI-MOCK] Exibe repasse cancelado sem botão de pagar e confirma repasse awaiting_manual', async ({ page }) => {
    assertNotProduction('aud0003-payouts-visual');
    const paidRequests: Array<{ path: string; body: Record<string, unknown> }> = [];

    const payouts = [
      {
        id: 'pay-1',
        amount_cents: 2000,
        status: 'awaiting_manual',
        destination_kind: 'pix',
        destination_masked: '***.111.222-**',
        destination: { pix_key: 'prop@teste.local' },
        scheduled_for: '2026-12-09T12:00:00Z',
        owner_username: 'dono_um',
        owner_email: 'prop@teste.local',
        game: 'Gran Turismo 7',
        session_ended_at: '2026-12-09T11:30:00Z',
        reservation_code: 'RES-101',
        last_error: null,
      },
      {
        id: 'pay-2',
        amount_cents: 900,
        status: 'cancelled',
        destination_kind: 'pix',
        destination_masked: '***.111.222-**',
        destination: { pix_key: 'prop@teste.local' },
        scheduled_for: '2026-12-09T10:00:00Z',
        owner_username: 'dono_dois',
        owner_email: 'prop2@teste.local',
        game: 'Astro Bot',
        session_ended_at: '2026-12-09T09:30:00Z',
        reservation_code: 'RES-099',
        last_error: null,
      },
    ];

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/owner-payouts') {
        route.fulfill({ json: payouts });
        return true;
      }
      if (path === '/api/admin/owner-payouts/pay-1/mark-paid' && method === 'POST') {
        const body = (route.request().postDataJSON() || {}) as Record<string, unknown>;
        paidRequests.push({ path, body });
        payouts[0].status = 'paid';
        route.fulfill({ json: { ok: true } });
        return true;
      }
      return false;
    });

    await page.goto('/admin/repasses', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: /Repasses a proprietários/i })).toBeVisible({ timeout: 15_000 });

    await expect(page.getByRole('cell', { name: 'Cancelado (apuração mudou)' })).toBeVisible();
    const cancelledRow = page.locator('tr').filter({ hasText: 'RES-099' });
    await expect(cancelledRow.getByRole('button', { name: /Marcar como pago/i })).toHaveCount(0);

    const openRow = page.locator('tr').filter({ hasText: 'RES-101' });
    await openRow.getByRole('button', { name: /Marcar como pago/i }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: /Confirmar pagamento/i }).click();

    await expect.poll(() => paidRequests.length).toBe(1);
    await expect(page.getByText('Repasse marcado como pago.')).toBeVisible();
  });

  test('[AUD-0003][CT-02][REAL] Fluxo válido R$20, concorrência/lock no mark-paid, duplicidade e auditoria', async ({ request }) => {
    const qa = await createQaBackendContext(request, 'aud0003-valid-concurrency');
    const seed = runDbHelper<SeedAud0003>('seed-aud0003', [], qa.databaseUrl);
    const { ownerApi, adminApi, reservationId, payoutId } = await createScheduledPayout20Brl(qa, seed);

    // Concorrência: duas confirmações simultâneas só podem liquidar uma vez (lock FOR UPDATE)
    const payload = { proof_url: 'https://banco.local/comprovante-20', notes: 'Pix QA concorrencia' };
    const [r1, r2] = await Promise.all([
      adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, payload),
      adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, payload),
    ]);
    const statuses = [r1.status(), r2.status()].sort((a, b) => a - b);
    expect(statuses).toEqual([200, 409]);

    // Duplicidade sequencial também deve ser bloqueada com 409 already_paid
    const dupRes = await adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, payload);
    expect(dupRes.status()).toBe(409);
    expect((await dupRes.json()).code).toBe('already_paid');

    // Estado final e trilha de auditoria no banco descartável
    const after = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservationId], qa.databaseUrl);
    expect(after.settlement?.status).toBe('paid');
    expect(after.payout?.status).toBe('paid');
    expect(after.payout?.amount_cents).toBe(2000);
    expect(after.audits.some((a) => a.action === 'owner.payout_paid' && a.details?.amount_cents === 2000)).toBe(true);

    const ownerPayoutsRes = await ownerApi.get('/owner/payouts');
    expect(ownerPayoutsRes.status()).toBe(200);
    const ownerRows = (await ownerPayoutsRes.json()) as Array<{ id: string; status: string; amount_cents: number }>;
    expect(ownerRows.find((r) => r.id === payoutId)).toMatchObject({ status: 'paid', amount_cents: 2000 });
  });

  test('[AUD-0003][CT-03][REAL] Retido/cancelado bloqueia pagamento, reativa com estorno R$20 -> R$10 via incidente e liquida R$10', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'aud0003-hold-cancel-adjust');
    const seed = runDbHelper<SeedAud0003>('seed-aud0003', [], qa.databaseUrl);
    const { adminApi, reservationId, payoutId } = await createScheduledPayout20Brl(qa, seed);

    // 1. Abrir incidente retém a apuração (held) e o worker cancela o repasse de R$20
    const incRes = await adminApi.post('/admin/incidents', {
      reservation_id: reservationId,
      kind: 'console_failure',
      description: 'Queda parcial simulada para QA AUD-0003',
    });
    expect(incRes.status()).toBe(201);
    const incident = (await incRes.json()) as { id: string };

    runDbHelper('worker-tick', ['0'], qa.databaseUrl);
    const heldState = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservationId], qa.databaseUrl);
    expect(heldState.settlement?.status).toBe('held');
    expect(heldState.payout?.status).toBe('cancelled');
    expect(heldState.audits.some((a) => a.action === 'owner.payout_cancelled')).toBe(true);

    // Repasse cancelado nunca pode ser pago (409 payout_cancelled)
    const payCancelled = await adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, { notes: 'Tentativa cancelado' });
    expect(payCancelled.status()).toBe(409);
    expect((await payCancelled.json()).code).toBe('payout_cancelled');

    // 2. Resolver incidente com estorno parcial de R$10 (1000) e valor aprovado ao dono de R$10 (1000)
    const resolveRes = await adminApi.post(`/admin/incidents/${incident.id}/resolve`, {
      compensation: 'refund',
      compensation_notes: 'Estorno parcial de R$10 e repasse ajustado para R$10.',
      refund_cents: 1000,
      owner_fault: 'console',
      owner_approved_cents: 1000,
    });
    expect(resolveRes.status(), `Resolução do incidente falhou: ${await resolveRes.text()}`).toBe(200);

    runDbHelper('worker-tick', ['0'], qa.databaseUrl);
    const adjusted = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservationId], qa.databaseUrl);
    expect(adjusted.settlement?.status).toBe('eligible');
    expect(adjusted.settlement?.owner_cents).toBe(1000);
    expect(adjusted.payout?.status).toBe('awaiting_manual');
    expect(adjusted.payout?.amount_cents).toBe(1000);
    expect(adjusted.audits.some((a) => a.action === 'owner.payout_adjusted' && a.details?.amount_cents === 1000)).toBe(true);

    // 3. Liquidação final agora paga exatamente R$10 (1000 cents)
    const payAdjusted = await adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, {
      proof_url: 'https://banco.local/comprovante-10',
      notes: 'Pix R$10 ajustado',
    });
    expect(payAdjusted.status()).toBe(200);
    const finalState = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservationId], qa.databaseUrl);
    expect(finalState.payout?.status).toBe('paid');
    expect(finalState.payout?.amount_cents).toBe(1000);
  });

  test('[AUD-0003][CT-04][REAL] Lock settlement_changed impede pagar R$20 desatualizado e valida idempotência de estorno (intent_id)', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'aud0003-lock-idempotency');
    const seed = runDbHelper<SeedAud0003>('seed-aud0003', [], qa.databaseUrl);
    const { adminApi, reservationId, paymentId, payoutId } = await createScheduledPayout20Brl(qa, seed);

    // Reduz apuração para R$10 antes do worker rodar: mark-paid não pode pagar R$20 desatualizado
    runDbHelper('aud0003-action', ['adjust_cents', reservationId, '1000'], qa.databaseUrl);
    const stalePay = await adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, { notes: 'Tentativa valor antigo' });
    expect(stalePay.status()).toBe(409);
    expect((await stalePay.json()).code).toBe('settlement_changed');

    // Idempotência do estorno via intent_id (não gera estorno duplicado em retry)
    const intentId = randomUUID();
    const ref1 = await adminApi.post(`/admin/payments/${paymentId}/refund`, {
      amount_cents: 500,
      reason: 'Estorno parcial idempotente QA',
      intent_id: intentId,
    });
    expect(ref1.status()).toBe(200);
    const ref1Body = (await ref1.json()) as { id: string; status: string; amount_cents: number };
    expect(ref1Body.status).toBe('completed');
    expect(ref1Body.amount_cents).toBe(500);

    const ref2 = await adminApi.post(`/admin/payments/${paymentId}/refund`, {
      amount_cents: 500,
      reason: 'Estorno parcial idempotente QA',
      intent_id: intentId,
    });
    expect(ref2.status()).toBe(200);
    expect(((await ref2.json()) as { id: string }).id).toBe(ref1Body.id);

    // Mesmo intent_id com valor divergente deve ser rejeitado (409 refund_intent_changed)
    const refConflict = await adminApi.post(`/admin/payments/${paymentId}/refund`, {
      amount_cents: 600,
      reason: 'Estorno parcial idempotente QA',
      intent_id: intentId,
    });
    expect(refConflict.status()).toBe(409);
    expect((await refConflict.json()).code).toBe('refund_intent_changed');
  });

  test('[AUD-0003][CT-05][REAL] Estorno parcial direto de R$10 após agendar R$20 deve reduzir apuração e repasse para R$10', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'aud0003-direct-partial-refund');
    const seed = runDbHelper<SeedAud0003>('seed-aud0003', [], qa.databaseUrl);
    const { adminApi, reservationId, paymentId, payoutId } = await createScheduledPayout20Brl(qa, seed);

    const refundRes = await adminApi.post(`/admin/payments/${paymentId}/refund`, {
      amount_cents: 1000,
      reason: 'Estorno parcial direto após agendar repasse de R$20',
      intent_id: randomUUID(),
    });
    expect(refundRes.status()).toBe(200);
    expect((await refundRes.json()).status).toBe('completed');

    // Recalcula e verifica se apuração e repasse acompanharam a redução para R$10 (1000 cents)
    runDbHelper('worker-tick', ['0'], qa.databaseUrl);
    const after = runDbHelper<Aud0003Inspect>('aud0003-action', ['inspect', reservationId], qa.databaseUrl);
    expect(after.settlement?.owner_cents, 'Apuração deveria cair de 2000 para 1000 após estorno parcial de R$10').toBe(1000);
    expect(after.payout?.amount_cents, 'Repasse deveria ajustar de 2000 para 1000 após estorno parcial de R$10').toBe(1000);

    const payRes = await adminApi.post(`/admin/owner-payouts/${payoutId}/mark-paid`, { notes: 'Pix R$10' });
    expect(payRes.status()).toBe(200);
  });
});
