import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { DEFAULT_FEATURES, installMockApi, makeUserSession } from '../fixtures/mockApi';

type VideoRequests = { head: string[]; get: string[] };

async function setupOwnerWizardMock(
  page: Page,
  options: {
    videosAvailable: boolean;
    account?: Record<string, unknown>;
  },
): Promise<VideoRequests> {
  const requests: VideoRequests = { head: [], get: [] };
  const consoleRecord = {
    id: 'con-ps5-1',
    code: 'PS5-QA',
    name: 'PS5 Sala Teste',
    platform_code: 'PS5',
    status: 'offline',
    review_status: 'draft',
    is_published: false,
    approved_at: null,
    agent_id: 'agent-1',
    agent_state: 'assigned',
    psn_account_id: 'psn-1',
    owner_requested_psn_account_id: 'psn-1',
  };
  const psnAccount = {
    id: 'psn-1',
    label: 'Conta Teste',
    online_id: 'ContaTestePSN',
    status: 'linked',
    sony_tested: true,
    app_link_status: 'active',
    app_link_cleanup_pending: false,
    ps5_queried: false,
    agent_id: 'agent-1',
    ...options.account,
  };

  await installMockApi(
    page,
    makeUserSession(['owner']),
    ({ route, path, method }) => {
      if (path === '/api/owner/program-terms') {
        route.fulfill({
          json: {
            id: 'terms-1',
            version: '1',
            title: 'Termos',
            body: '1. Cláusula\nTexto.',
            published_at: '2026-11-01T00:00:00Z',
            sections: ['1. Cláusula'],
            accepted_at: '2026-11-02T00:00:00Z',
            is_owner: true,
            is_staff: false,
          },
        });
        return true;
      }
      if (path === '/api/owner/consoles') {
        route.fulfill({ json: [consoleRecord] });
        return true;
      }
      if (path === '/api/owner/psn-accounts') {
        route.fulfill({ json: [psnAccount] });
        return true;
      }
      if (path === '/api/owner/consoles/con-ps5-1/review') {
        route.fulfill({
          json: {
            status: 'draft',
            missing: [],
            agent_state: 'assigned',
            step2: {
              account_selected: true,
              sony_linked: psnAccount.status === 'linked',
              sony_tested: psnAccount.sony_tested,
              psapp_linked: psnAccount.app_link_status === 'active',
              ps5_queried: psnAccount.ps5_queried,
              can_continue: false,
            },
            setup: { connection: false, psn: false, games: false, price: false, availability: false },
          },
        });
        return true;
      }
      if (path === '/api/owner/consoles/con-ps5-1/profile') {
        route.fulfill({ json: { profile: null, version: 1 } });
        return true;
      }
      if (path === '/api/owner/psn-accounts/psn-1/app-link/notice' && method === 'GET') {
        route.fulfill({
          json: {
            version: 'ps-app-link-security-v1',
            text: 'Aviso de teste para autorização do vínculo do PlayStation App.',
            hash: 'hash-teste',
          },
        });
        return true;
      }
      return false;
    },
    { ...DEFAULT_FEATURES, psapp_link_enabled: true, ps5_psn_enabled: true },
  );

  await page.route('**/assets/videos/*.mp4*', async (route) => {
    const req = route.request();
    const pathname = new URL(req.url()).pathname;
    const method = req.method().toUpperCase();
    if (method === 'HEAD') requests.head.push(pathname);
    else if (method === 'GET') requests.get.push(pathname);

    if (!options.videosAvailable) {
      await route.fulfill({ status: 404, contentType: 'text/html', body: 'Not Found' });
      return;
    }
    await route.continue();
  });

  return requests;
}

async function openPsnLinkWizard(page: Page) {
  await page.goto('/proprietario#cadastro', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: /Meus cadastros/i })).toBeVisible({ timeout: 15_000 });
  await page.getByRole('button', { name: /Ações de PS5 Sala Teste/i }).click();
  await page.getByRole('menuitem', { name: /Continuar cadastro/i }).click();
  await expect(page.getByRole('heading', { name: /Contas PSN/i })).toBeVisible({ timeout: 15_000 });
  await page.getByRole('button', { name: /Ações da conta Conta Teste/i }).click();
  await page.getByRole('menuitem', { name: /Ver vínculo|Continuar vínculo|Vincular conta/i }).click();
  const wizardDialog = page.getByRole('dialog', { name: 'Vínculo da conta Conta Teste' });
  await expect(wizardDialog).toBeVisible();
  return wizardDialog;
}

test.describe('[Card 465] Passo a passo em vídeo no vínculo da conta (/proprietario#cadastro) @proprietario', () => {
  test.skip(isProductionTarget(), 'Teste mockado do portal do proprietário não deve rodar contra produção.');

  test('oculta o botão "Ver como fazer" em todas as etapas quando os arquivos MP4 estiverem ausentes', async ({ page }) => {
    assertNotProduction('card465-absent-videos');
    const requests = await setupOwnerWizardMock(page, {
      videosAvailable: false,
      account: { status: 'linked', sony_tested: true, app_link_status: 'incomplete', ps5_queried: false },
    });

    const wizard = await openPsnLinkWizard(page);

    await wizard.getByRole('button', { name: /Etapa 1: Conta Sony/i }).click();
    await expect.poll(() => requests.head.includes('/assets/videos/vinculo-sony.mp4')).toBe(true);
    await expect(wizard.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    await wizard.getByRole('button', { name: /Etapa 2: PlayStation App/i }).click();
    await expect.poll(() => requests.head.includes('/assets/videos/vinculo-app.mp4')).toBe(true);
    await expect(wizard.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    await wizard.getByRole('button', { name: /Vincular PlayStation App/i }).click();
    const appModal = page.getByRole('dialog', { name: 'Vincular PlayStation App · Conta Teste' });
    await expect(appModal).toBeVisible();
    await appModal.getByRole('button', { name: /Começar agora/i }).click();
    await appModal.getByRole('switch').check();
    await appModal.getByRole('button', { name: /Continuar/i }).click();
    await expect(appModal.getByRole('heading', { name: /Código de acesso da PlayStation/i })).toBeVisible();
    await expect(appModal.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    expect(requests.get).toEqual([]);
  });

  test('abre inline sob demanda, carrega MP4 1280x690, amplia com Esc preservando o assistente, aparece no passo 3 e não muda Consultar PS5', async ({ page }) => {
    assertNotProduction('card465-present-videos');
    const requests = await setupOwnerWizardMock(page, {
      videosAvailable: true,
      account: { status: 'linked', sony_tested: true, app_link_status: 'incomplete', ps5_queried: false },
    });

    const wizard = await openPsnLinkWizard(page);

    // 1) Aba Conta Sony
    await wizard.getByRole('button', { name: /Etapa 1: Conta Sony/i }).click();
    const sonyToggle = wizard.getByRole('button', { name: /Ver como fazer/i });
    await expect(sonyToggle).toBeVisible();
    await expect(sonyToggle).toContainText('35 segundos');
    await expect(sonyToggle).toHaveAttribute('aria-expanded', 'false');
    await expect(wizard.locator('video')).toHaveCount(0);
    expect(requests.get).toEqual([]);

    // Abre pelo teclado (Enter) e só então carrega o MP4 real
    await sonyToggle.focus();
    await page.keyboard.press('Enter');
    await expect(sonyToggle).toHaveAttribute('aria-expanded', 'true');
    const inlineSonyVideo = wizard.locator('[data-video-guide="sony"] video');
    await expect(inlineSonyVideo).toBeVisible();
    await expect.poll(() => requests.get.includes('/assets/videos/vinculo-sony.mp4')).toBe(true);
    await expect.poll(() => inlineSonyVideo.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThanOrEqual(1);

    const videoProps = await inlineSonyVideo.evaluate((el: HTMLVideoElement) => ({
      controls: el.controls,
      autoplay: el.autoplay,
      playsInline: el.playsInline,
      paused: el.paused,
      muted: el.muted,
      volume: el.volume,
      videoWidth: el.videoWidth,
      videoHeight: el.videoHeight,
      src: new URL(el.currentSrc || el.src).pathname,
    }));
    expect(videoProps).toEqual({
      controls: true,
      autoplay: false,
      playsInline: true,
      paused: true,
      muted: false,
      volume: 1,
      videoWidth: 1280,
      videoHeight: 690,
      src: '/assets/videos/vinculo-sony.mp4',
    });

    // Ao tocar, o navegador decodifica a faixa de áudio (o vídeo tem som)
    await inlineSonyVideo.evaluate((el: HTMLVideoElement) => el.play());
    await expect
      .poll(() => inlineSonyVideo.evaluate((el) => (el as HTMLVideoElement & { webkitAudioDecodedByteCount: number }).webkitAudioDecodedByteCount))
      .toBeGreaterThan(0);
    await inlineSonyVideo.evaluate((el: HTMLVideoElement) => el.pause());

    // Amplia e fecha só o diálogo de ampliação com Esc (sem fechar o assistente)
    const enlargeBtn = wizard.getByRole('button', { name: /Ampliar vídeo: Conta Sony/i });
    await enlargeBtn.click();
    const zoomDialog = page.getByRole('dialog', { name: 'Passo a passo em vídeo · Conta Sony' });
    await expect(zoomDialog).toBeVisible();
    await expect(zoomDialog.locator('video')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(zoomDialog).toHaveCount(0);
    await expect(wizard).toBeVisible();
    await expect(enlargeBtn).toBeFocused();

    // Fecha o vídeo inline
    await wizard.getByRole('button', { name: /Fechar vídeo: Conta Sony/i }).click();
    await expect(sonyToggle).toHaveAttribute('aria-expanded', 'false');
    await expect(wizard.locator('video')).toHaveCount(0);

    // 2) Aba PlayStation App (ainda sem GET do segundo vídeo antes de abrir)
    await wizard.getByRole('button', { name: /Etapa 2: PlayStation App/i }).click();
    const appToggle = wizard.getByRole('button', { name: /Ver como fazer/i });
    await expect(appToggle).toBeVisible();
    await expect(appToggle).toContainText('44 segundos');
    await expect(appToggle).toHaveAttribute('aria-expanded', 'false');
    expect(requests.get.includes('/assets/videos/vinculo-app.mp4')).toBe(false);

    await appToggle.click();
    const inlineAppVideo = wizard.locator('[data-video-guide="app"] video');
    await expect(inlineAppVideo).toBeVisible();
    await expect.poll(() => requests.get.includes('/assets/videos/vinculo-app.mp4')).toBe(true);
    await expect.poll(() => inlineAppVideo.evaluate((el: HTMLVideoElement) => el.readyState)).toBeGreaterThanOrEqual(1);
    const appProps = await inlineAppVideo.evaluate((el: HTMLVideoElement) => {
      const url = new URL(el.currentSrc || el.src);
      return { w: el.videoWidth, h: el.videoHeight, pathname: url.pathname, search: url.search };
    });
    expect(appProps).toEqual({ w: 1280, h: 690, pathname: '/assets/videos/vinculo-app.mp4', search: '?v=4' });
    await wizard.getByRole('button', { name: /Fechar vídeo: PlayStation App/i }).click();
    await expect(appToggle).toHaveAttribute('aria-expanded', 'false');

    // 3) Assistente do PlayStation App: ausente nos passos 1 e 2, presente no passo 3 (Obter o código)
    await wizard.getByRole('button', { name: /Vincular PlayStation App/i }).click();
    const appModal = page.getByRole('dialog', { name: 'Vincular PlayStation App · Conta Teste' });
    await expect(appModal).toBeVisible();
    await expect(appModal.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    await appModal.getByRole('button', { name: /Começar agora/i }).click();
    await expect(appModal.getByRole('heading', { name: /Aviso e autorização/i })).toBeVisible();
    await expect(appModal.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    await appModal.getByRole('switch').check();
    await appModal.getByRole('button', { name: /Continuar/i }).click();
    await expect(appModal.getByRole('heading', { name: /Código de acesso da PlayStation/i })).toBeVisible();

    const step3Toggle = appModal.getByRole('button', { name: /Ver como fazer/i });
    await expect(step3Toggle).toBeVisible();
    await expect(step3Toggle).toContainText('44 segundos');
    await expect(step3Toggle).toHaveAttribute('aria-expanded', 'false');
    await step3Toggle.click();
    await expect(appModal.locator('[data-video-guide="app"] video')).toBeVisible();

    await appModal.getByRole('button', { name: /Ampliar vídeo: PlayStation App/i }).click();
    const appZoom = page.getByRole('dialog', { name: 'Passo a passo em vídeo · PlayStation App' });
    await expect(appZoom).toBeVisible();
    await appZoom.getByRole('button', { name: /Fechar vídeo/i }).click();
    await expect(appZoom).toHaveCount(0);
    await expect(appModal).toBeVisible();
    await appModal.getByRole('button', { name: 'Fechar', exact: true }).click();
    await expect(appModal).toHaveCount(0);
  });

  test('aba Consultar PS5 não exibe botão de vídeo e layout é responsivo no mobile', async ({ page }) => {
    assertNotProduction('card465-query-and-mobile');
    await page.setViewportSize({ width: 375, height: 812 });
    await setupOwnerWizardMock(page, {
      videosAvailable: true,
      account: { status: 'linked', sony_tested: true, app_link_status: 'active', ps5_queried: false },
    });

    const wizard = await openPsnLinkWizard(page);

    // Abre direto em Consultar PS5 (Sony e App já concluídos): sem botão de vídeo
    await expect(wizard.getByRole('heading', { name: /Consultar PS5/i })).toBeVisible();
    await expect(wizard.locator('[data-video-guide]')).toHaveCount(0);
    await expect(wizard.getByRole('button', { name: /Ver como fazer/i })).toHaveCount(0);

    // Volta para Conta Sony no mobile, abre e amplia sem overflow horizontal
    await wizard.getByRole('button', { name: /Etapa 1: Conta Sony/i }).click();
    await wizard.getByRole('button', { name: /Ver como fazer/i }).click();
    await expect(wizard.locator('[data-video-guide="sony"] video')).toBeVisible();

    const inlineOverflow = await wizard.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(inlineOverflow).toBeLessThanOrEqual(2);

    await wizard.getByRole('button', { name: /Ampliar vídeo: Conta Sony/i }).click();
    const zoomDialog = page.getByRole('dialog', { name: 'Passo a passo em vídeo · Conta Sony' });
    await expect(zoomDialog).toBeVisible();
    const zoomOverflow = await zoomDialog.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(zoomOverflow).toBeLessThanOrEqual(2);
  });
});
