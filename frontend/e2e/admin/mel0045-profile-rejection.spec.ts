import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
  admin_only: { email: string };
  superadmin: { email: string };
  console_id: string;
  profile_id: string;
  profile_version: number;
};

test.describe('[MEL-0045] Recusa de perfil do console, permissões e concorrência de versões @admin @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de revisão de perfil rodam apenas fora de produção.');

  test('[MEL-0045][CT-01][UI-MOCK] Exige motivo >= 10 caracteres na recusa, valida payload enviado e trata 409 stale_profile', async ({
    page,
  }) => {
    assertNotProduction('mel0045-profile-rejection');

    let returnStale = false;
    const reviews: Array<Record<string, unknown>> = [];

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/owner-registrations') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/admin/owner-requests') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/admin/consoles') {
        route.fulfill({ json: [{ id: 'c-ps5', name: 'PS5 Alpha', code: 'PS5-A', platform_code: 'PS5' }] });
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/profile' && method === 'GET') {
        route.fulfill({
          json: {
            version: 3,
            profile: {
              id: 'prof-1',
              state: 'proposto',
              display_name: 'TimeDeFora_A',
              psn_online_id: 'TimeDeFora_PSN',
              version: 3,
            },
          },
        });
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/profile/review' && method === 'POST') {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        reviews.push(body);
        if (returnStale) {
          route.fulfill({ status: 409, json: { code: 'stale_profile', detail: 'Perfil atualizado por outro operador.' } });
        } else {
          route.fulfill({ json: { ok: true } });
        }
        return true;
      }
      return false;
    });

    await page.goto('/admin/aprovacoes', { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: 'Recarregar fila de perfis' }).click();
    await expect(page.getByText('PS5 Alpha · PS5-A')).toBeVisible({ timeout: 15_000 });

    // 1. Motivo curto (< 10 caracteres) não envia POST e mostra validação ao operador
    await page.getByRole('button', { name: 'Recusar perfil' }).click();
    const textarea = page.getByLabel(/Motivo da recusa/i);
    await textarea.fill('Curto');
    await page.getByRole('button', { name: 'Confirmar recusa' }).click();
    expect(reviews).toHaveLength(0);
    await expect(page.getByText(/10 caracteres|motivo/i).first()).toBeVisible();

    // 2. Recusa válida com concorrência (409 stale_profile) envia motivo completo e versão esperada
    returnStale = true;
    const reason = 'Nome na PSN diverge do exibido na barra do console.';
    await textarea.fill(reason);
    await page.getByRole('button', { name: 'Confirmar recusa' }).click();
    await expect.poll(() => reviews.length).toBe(1);
    expect(reviews[0]).toMatchObject({ action: 'recusar', version: 3, reason });
    await expect(page.getByText(/O perfil mudou\. Recarregue a fila antes de analisar novamente/i)).toBeVisible();
  });

  test('[MEL-0045][CT-02][REAL] Backend exige papel admin, motivo >= 10 caracteres (422), recusa perfil (200) e bloqueia versão obsoleta (409 stale_profile)', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'mel0045-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player_a.email, seed.password);
    const clientTry = await playerApi.post(`/admin/consoles/${seed.console_id}/profile/review`, {
      profile_id: seed.profile_id,
      version: seed.profile_version,
      action: 'recusar',
      reason: 'Tentativa não autorizada por cliente.',
    });
    expect(clientTry.status()).toBe(403);

    const adminApi = qa.newClient();
    await adminApi.loginWithMfa(seed.admin_only.email, seed.password, qa.databaseUrl);

    // Motivo curto (< 10 chars) -> 422
    const shortRes = await adminApi.post(`/admin/consoles/${seed.console_id}/profile/review`, {
      profile_id: seed.profile_id,
      version: seed.profile_version,
      action: 'recusar',
      reason: 'Curto',
    });
    expect(shortRes.status()).toBe(422);

    // Concorrência / versão obsoleta antes da revisão -> 409 stale_profile
    const staleRes = await adminApi.post(`/admin/consoles/${seed.console_id}/profile/review`, {
      profile_id: seed.profile_id,
      version: seed.profile_version + 99,
      action: 'recusar',
      reason: 'Tentativa com versão desatualizada antes da revisão.',
    });
    expect(staleRes.status()).toBe(409);
    expect((await staleRes.json()).code).toBe('stale_profile');

    // Recusa válida -> 200 e estado passa a 'recusado'
    const okRes = await adminApi.post(`/admin/consoles/${seed.console_id}/profile/review`, {
      profile_id: seed.profile_id,
      version: seed.profile_version,
      action: 'recusar',
      reason: 'Nome na PSN diverge do exibido na barra do console.',
    });
    expect(okRes.status(), `Recusa falhou: ${await okRes.text()}`).toBe(200);
    expect((await okRes.json()).state).toBe('recusado');

    // Segunda tentativa após já recusado -> 409 profile_reviewed
    const alreadyReviewed = await adminApi.post(`/admin/consoles/${seed.console_id}/profile/review`, {
      profile_id: seed.profile_id,
      version: seed.profile_version,
      action: 'recusar',
      reason: 'Segunda tentativa em proposta já analisada.',
    });
    expect(alreadyReviewed.status()).toBe(409);
    expect((await alreadyReviewed.json()).code).toBe('profile_reviewed');
  });
});
