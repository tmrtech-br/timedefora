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

async function assertValidDl(page: Page) {
  const valid = await page.evaluate(() => {
    const dl = document.querySelector('dl[aria-label="Dados da candidatura"]');
    if (!dl) return false;
    const groups = Array.from(dl.children);
    if (groups.length !== 2) return false;
    return groups.every((group) => {
      if (group.tagName !== 'DIV') return false;
      const tags = Array.from(group.children).map((el) => el.tagName);
      return tags.length === 2 && tags[0] === 'DT' && tags[1] === 'DD';
    });
  });
  expect(valid).toBe(true);
}

async function resetPage(page: Page) {
  await page.goto('about:blank');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
}

test('Card 611: estados da tela Confirmar candidatura, erro temporário com retry, dl válido e foco (1440 e 390)', async ({ page }) => {
  test.setTimeout(150_000);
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
    await expect(page.locator('section[aria-busy="true"]')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Confirmar candidatura' })).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-carregando-${vp.tag}`);
    releasePreview?.();

    // 2) Preview com falha temporária (rede, 500, 429) -> NÃO vira "Link indisponível", oferece "Tentar novamente" e recupera
    let stage: 'network' | '500' | '429' | 'ok' = 'network';
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        if (stage === 'network') {
          await route.abort('failed');
          return true;
        }
        if (stage === '500') {
          await route.fulfill({ status: 500, json: { code: 'service_unavailable', detail: 'Serviço temporariamente indisponível.' } });
          return true;
        }
        if (stage === '429') {
          await route.fulfill({ status: 429, json: { code: 'rate_limited', detail: 'Muitas tentativas. Aguarde e tente novamente.' } });
          return true;
        }
        await route.fulfill({ json: SAMPLE });
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_retry_12345678901234567890', { waitUntil: 'domcontentloaded' });
    // Falha de rede
    await expect(page.getByRole('heading', { name: 'Confirmar candidatura', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Link indisponível' })).toHaveCount(0);
    await expect(page.getByText('Sem conexão com o servidor. Verifique sua internet.')).toBeVisible();
    const retryBtn = page.getByRole('button', { name: 'Tentar novamente' });
    await expect(retryBtn).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-erro-temporario-${vp.tag}`);

    // Retry -> 500
    stage = '500';
    await retryBtn.click();
    await expect(page.getByText('Serviço temporariamente indisponível.')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Link indisponível' })).toHaveCount(0);

    // Retry -> 429
    stage = '429';
    await retryBtn.click();
    await expect(page.getByText('Muitas tentativas. Aguarde e tente novamente.')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Link indisponível' })).toHaveCount(0);

    // Retry -> recupera para pronta para confirmar
    stage = 'ok';
    await retryBtn.click();
    await expect(page.getByText('Se não foi você que enviou, apenas feche esta página.')).toBeVisible();

    // 3) Pronta para confirmar + validação HTML de <dl> + foco visível por teclado + erro temporário e sucesso no POST /confirm
    let confirmCalls = 0;
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await route.fulfill({ json: SAMPLE });
        return true;
      }
      if (api === '/api/streamer-applications/confirm') {
        confirmCalls += 1;
        if (confirmCalls === 1) {
          await route.fulfill({ status: 500, json: { code: 'service_unavailable', detail: 'Serviço temporariamente indisponível.' } });
          return true;
        }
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
    await assertValidDl(page);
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

    // Foco por teclado (Tab até o botão principal) + verificação de contorno visível (:focus-visible)
    await page.locator('main').focus();
    for (let step = 0; step < 6; step += 1) {
      await page.keyboard.press('Tab');
      if (await confirmBtn.evaluate((el) => document.activeElement === el)) break;
    }
    await expect(confirmBtn).toBeFocused();
    const outline = await confirmBtn.evaluate((el) => {
      const style = getComputedStyle(el);
      return { style: style.outlineStyle, width: parseFloat(style.outlineWidth), matches: el.matches(':focus-visible') };
    });
    expect(outline.matches).toBe(true);
    expect(outline.style).not.toBe('none');
    expect(outline.width).toBeGreaterThanOrEqual(2);

    // 1º clique no POST /confirm falha com 500: mantém os dados na tela e mostra erro
    await confirmBtn.click();
    await expect(page.getByText('Serviço temporariamente indisponível.')).toBeVisible();
    await expect(dl).toBeVisible();

    // 2º clique no POST /confirm sucede -> foco move para o novo título e região viva persistente anuncia
    await confirmBtn.click();
    const doneHeading = page.getByRole('heading', { name: 'E-mail confirmado', exact: true });
    await expect(doneHeading).toBeVisible();
    await expect(doneHeading).toBeFocused();
    await expect(page.locator('[role="status"][aria-live="polite"]')).toContainText('E-mail confirmado');
    await expect(page.getByText('Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.', { exact: true })).toBeVisible();
    await assertValidDl(page);
    expect(confirmCalls).toBe(2);
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-sucesso-${vp.tag}`);

    // 4) POST /confirm devolve 404 invalid_link após preview carregado -> vai para "Link indisponível" e move foco
    await resetPage(page);
    await installMockApi(page, ANON, async ({ route, path: api }) => {
      if (api === '/api/streamer-applications/confirm/preview') {
        await route.fulfill({ json: SAMPLE });
        return true;
      }
      if (api === '/api/streamer-applications/confirm') {
        await route.fulfill({ status: 404, json: { code: 'invalid_link', detail: 'Este link não vale mais. Envie a candidatura de novo.' } });
        return true;
      }
      return false;
    });
    await page.goto('/parceiro-streamer/confirmar#codigo=token_expirou_ao_clicar_12345', { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: 'Confirmar meu e-mail' }).click();
    const expiredHeading = page.getByRole('heading', { name: 'Link indisponível', exact: true });
    await expect(expiredHeading).toBeVisible();
    await expect(expiredHeading).toBeFocused();

    // 5) Estado: Já confirmada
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
    await assertValidDl(page);
    await expect(page.getByRole('button', { name: 'Confirmar meu e-mail' })).toHaveCount(0);
    await assertNoHorizontalOverflow(page);
    await snap(page, `depois-ja-confirmada-${vp.tag}`);

    // 6) Estado: Link incompleto (sem #codigo ou código truncado < 20 caracteres)
    await resetPage(page);
    await installMockApi(page, ANON);
    await page.goto('/parceiro-streamer/confirmar', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: 'Link indisponível', exact: true })).toBeVisible();
    await expect(page.getByText('Este link está incompleto. Abra o link direto do e-mail.')).toBeVisible();

    await resetPage(page);
    await installMockApi(page, ANON);
    await page.goto('/parceiro-streamer/confirmar#codigo=curto123', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: 'Link indisponível', exact: true })).toBeVisible();
    await expect(page.getByText('Este link está incompleto. Abra o link direto do e-mail.')).toBeVisible();

    // 7) Estado: Link inválido / expirado (404 invalid_link)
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
