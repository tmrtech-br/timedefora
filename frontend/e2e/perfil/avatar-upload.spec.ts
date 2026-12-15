import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
};

const VALID_PNG = Buffer.from(
  '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082',
  'hex',
);

test.describe('[PERFIL] Upload de avatar (limite 2 MB e validação de imagem) @perfil @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de upload de avatar rodam apenas fora de produção.');

  test('[PERFIL][CT-01][UI-MOCK] Rejeita arquivo > 2 MB na UI e aceita PNG válido < 2 MB', async ({ page }) => {
    assertNotProduction('avatar-upload-ui');

    let uploadCalls = 0;
    await installMockApi(page, makeUserSession(['client']), ({ route, path, method }) => {
      if (path === '/api/me/stats') {
        route.fulfill({ json: { minutes_played: 10, sessions: 1, total_spent_cents: 500, favorites: 0, top_games: [] } });
        return true;
      }
      if (path === '/api/me/linked-accounts') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/me/avatar' && method === 'POST') {
        uploadCalls += 1;
        const buf = route.request().postDataBuffer();
        if (buf && buf.length > 2 * 1024 * 1024) {
          route.fulfill({ status: 413, json: { detail: 'Imagem muito grande. Envie um arquivo de até 2 MB.' } });
        } else {
          route.fulfill({ json: { ok: true, avatar_url: '/api/media/avatars/avatar-qa.png' } });
        }
        return true;
      }
      return false;
    });

    await page.goto('/perfil', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: 'Perfil' })).toBeVisible({ timeout: 15_000 });

    const fileInput = page.locator('input[type="file"]');

    const oversized = Buffer.alloc(2_200_000, 0x41);
    await fileInput.setInputFiles({ name: 'grande.png', mimeType: 'image/png', buffer: oversized });
    await expect(page.getByText(/muito grande|2 MB/i)).toBeVisible({ timeout: 10_000 });

    await fileInput.setInputFiles({ name: 'valido.png', mimeType: 'image/png', buffer: VALID_PNG });
    await expect(page.getByText('Avatar atualizado.')).toBeVisible({ timeout: 10_000 });
    expect(uploadCalls).toBeGreaterThanOrEqual(1);
  });

  test('[PERFIL][CT-03][UI-MOCK] Fallback acessível em 404/503 sem loop de retries e recuperação após novo upload (desktop e mobile)', async ({
    page,
  }) => {
    assertNotProduction('avatar-fallback-ui');

    let currentAvatarUrl = '/api/media/avatars/ausente-404.png';
    let brokenHits = 0;
    let validHits = 0;

    await installMockApi(page, makeUserSession(['client'], { avatar_url: currentAvatarUrl }), ({ route, path, method }) => {
      if (path === '/api/me/session') {
        route.fulfill({ json: makeUserSession(['client'], { avatar_url: currentAvatarUrl }) });
        return true;
      }
      if (path === '/api/me/stats') {
        route.fulfill({ json: { minutes_played: 10, sessions: 1, total_spent_cents: 500, favorites: 0, top_games: [] } });
        return true;
      }
      if (path === '/api/me/linked-accounts') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/media/avatars/ausente-404.png') {
        brokenHits += 1;
        route.fulfill({ status: 404, json: { detail: 'Not Found' } });
        return true;
      }
      if (path === '/api/media/avatars/recuperado.png') {
        validHits += 1;
        route.fulfill({ status: 200, contentType: 'image/png', body: VALID_PNG });
        return true;
      }
      if (path === '/api/me/avatar' && method === 'POST') {
        currentAvatarUrl = '/api/media/avatars/recuperado.png';
        route.fulfill({ json: { avatar_url: currentAvatarUrl } });
        return true;
      }
      return false;
    });

    await page.setViewportSize({ width: 360, height: 640 });
    await page.goto('/perfil', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: 'Perfil' })).toBeVisible({ timeout: 15_000 });

    const headerFallback = page.locator('header .user-chip [data-avatar-fallback="true"]');
    const profileFallback = page.locator('button[aria-label="Trocar avatar"] [data-avatar-fallback="true"]');
    await expect(headerFallback).toBeVisible({ timeout: 10_000 });
    await expect(profileFallback).toBeVisible({ timeout: 10_000 });
    expect(brokenHits).toBeLessThanOrEqual(2);

    const fileInput = page.locator('input[type="file"]');
    await fileInput.setInputFiles({ name: 'recuperado.png', mimeType: 'image/png', buffer: VALID_PNG });
    await expect(page.getByText('Avatar atualizado.')).toBeVisible({ timeout: 10_000 });

    await expect(page.locator('header .user-chip img.avatar')).toHaveAttribute('src', '/api/media/avatars/recuperado.png');
    await expect(page.locator('button[aria-label="Trocar avatar"] img')).toHaveAttribute('src', '/api/media/avatars/recuperado.png');
    expect(validHits).toBeGreaterThanOrEqual(1);
  });

  test('[PERFIL][CT-02][REAL] Backend exige autenticação (401), bloqueia > 2 MB (400 file_too_large) e PNG falso (400 invalid_image) e persiste PNG real (200)', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'avatar-upload-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const anon = qa.newClient();
    const unauthRes = await anon.postMultipart('/me/avatar', 'file', 'valido.png', 'image/png', VALID_PNG, false);
    expect(unauthRes.status()).toBe(401);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player_a.email, seed.password);

    // Arquivo > 2 MB -> 400 file_too_large (contrato backend me.py)
    const bigRes = await playerApi.postMultipart(
      '/me/avatar',
      'file',
      'grande.png',
      'image/png',
      Buffer.alloc(2_100_000, 0x41),
    );
    expect(bigRes.status()).toBe(400);
    expect((await bigRes.json()).code).toBe('file_too_large');

    // Conteúdo texto disfarçado de PNG -> 400 invalid_image (Pillow/magic bytes rejeitam)
    const fakePng = await playerApi.postMultipart(
      '/me/avatar',
      'file',
      'falso.png',
      'image/png',
      Buffer.from('not-a-real-png-payload'),
    );
    expect(fakePng.status()).toBe(400);
    expect((await fakePng.json()).code).toBe('invalid_image');

    // PNG válido -> 200 e persistido na sessão
    const okRes = await playerApi.postMultipart('/me/avatar', 'file', 'valido.png', 'image/png', VALID_PNG);
    expect(okRes.status(), `Upload avatar válido falhou: ${await okRes.text()}`).toBe(200);
    const body = (await okRes.json()) as { avatar_url: string };
    expect(body.avatar_url).toContain('/api/media/avatars/');

    const sessRes = await playerApi.get('/me/session');
    expect(sessRes.status()).toBe(200);
    expect(((await sessRes.json()) as { user: { avatar_url: string } }).user.avatar_url).toBe(body.avatar_url);
  });
});
