import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const captureDir = process.env.CARD611_CAPTURE_DIR ? path.resolve(process.env.CARD611_CAPTURE_DIR) : '';

const VIEWPORTS = [
  { tag: '1440', width: 1440, height: 900 },
  { tag: '390', width: 390, height: 844 },
] as const;

const ANON = { authenticated: false, user: null };
const SAMPLE = {
  name: 'Teste Streamer',
  channel_url: 'https://twitch.tv/testestreamer_ao_vivo_2026',
  confirmed: false,
};

async function snap(page: Page, name: string) {
  if (!captureDir) return;
  fs.mkdirSync(captureDir, { recursive: true });
  await page.screenshot({ path: path.join(captureDir, `${name}.png`), fullPage: true });
}

async function assertNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
}

async function resetPage(page: Page) {
  await page.goto('about:blank');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
}

test('Card 611: estados da tela Confirmar candidatura, acessibilidade e responsividade (1440 e 390)', async ({ page }) => {
  test.setTimeout(120_000);
  assertNotProduction('card611-confirmar-candidatura');

  for (const vp of VIEWPORTS) {
    await page.setViewportSize({ width: vp.width, height: vp.height });

    // 1) Estado: Carregando
    let releasePreview: (() => void) | null = null;
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await new Promise<void>((resolve) => { releasePreview = resolve; });
        await route.fulfill({ json: SAMPLE }).catch(() => {});
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_carregando_1234567890', { waitUntil: 'domcontentloaded' });
    const loadingCard = page.locator('section[aria-busy="true"]');
    await expect(loadingCard).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Confirmar candidatura' })).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-carregando-${vp.tag}`);
    releasePreview?.();

    // 2) Estado: Pronta para confirmar + 3) Sucesso após confirmar
    let confirmCalls = 0;
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await route.fulfill({ json: SAMPLE });
        return true;
      }
      if (api === '/api/streamer-applications/confirm') {
        confirmCalls += 1;
        await route.fulfill({ json: { ok: true } });
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_valido_12345678901234567890', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: 'Confirmar candidatura' })).toBeVisible();
    await expect(page.getByText('Se não foi você que enviou, apenas feche esta página.')).toBeVisible();
    const dl = page.locator('dl[aria-label="Dados da candidatura"]');
    await expect(dl).toBeVisible();
    await expect(dl.locator('dt', { hasText: 'Nome' })).toBeVisible();
    await expect(dl.locator('dd', { hasText: SAMPLE.name })).toBeVisible();
    await expect(dl.locator('dt', { hasText: 'Link do canal' })).toBeVisible();
    await expect(dl.locator('dd', { hasText: SAMPLE.channel_url })).toBeVisible();
    await expect(dl.getByText('Twitch', { exact: true })).toBeVisible();
    await expect(dl.locator('a')).toHaveCount(0);
    expect(confirmCalls).toBe(0);

    const confirmBtn = page.getByRole('button', { name: 'Confirmar meu e-mail' });
    const secondaryLink = page.getByRole('link', { name: 'Enviar uma nova candidatura' });
    await expect(confirmBtn).toBeVisible();
    await expect(secondaryLink).toBeVisible();

    if (vp.width <= 390) {
      const btnBox = await confirmBtn.boundingBox();
      const linkBox = await secondaryLink.boundingBox();
      expect(btnBox?.height ?? 0).toBeGreaterThanOrEqual(44);
      expect(linkBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    }

    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-pendente-${vp.tag}`);

    // Foco por teclado no botão principal
    await confirmBtn.focus();
    await expect(confirmBtn).toBeFocused();

    // Confirma pelo clique -> estado Sucesso após confirmar
    await confirmBtn.click();
    await expect(page.getByRole('heading', { name: 'E-mail confirmado', exact: true })).toBeVisible();
    await expect(page.getByText('Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.')).toBeVisible();
    await expect(page.locator('dl[aria-label="Dados da candidatura"]')).toBeVisible();
    expect(confirmCalls).toBe(1);
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-sucesso-${vp.tag}`);

    // 4) Estado: Já confirmada
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await route.fulfill({ json: { ...SAMPLE, confirmed: true } });
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_ja_confirmado_1234567890', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: 'E-mail já confirmado', exact: true })).toBeVisible();
    await expect(page.locator('dl[aria-label="Dados da candidatura"]')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Confirmar meu e-mail' })).toHaveCount(0);
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-ja-confirmada-${vp.tag}`);

    // 5) Estado: Link inválido / expirado
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await route.fulfill({
          status: 404,
          json: { code: 'invalid_link', detail: 'Este link não vale mais. Envie a candidatura de novo.' },
        });
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_expirado_1234567890', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: 'Link indisponível', exact: true })).toBeVisible();
    await expect(page.getByText('Este link não vale mais. Envie a candidatura de novo.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Enviar uma nova candidatura' })).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-invalido-${vp.tag}`);
  }
});
