// Card 565 — guia da primeira sessão na sala de espera: controle, teste dos botões e tela cheia. API sempre mockada.
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const RES_ID = '56556556-0565-0565-0565-565565565565';
const NOW = '2026-12-01T15:00:00Z';
const TITLE = 'Para a melhor experiência, use um controle';
const room = () => ({
  id: RES_ID, code: 'RES-565', status: 'confirmed', mode: 'scheduled', minutes: 30,
  starts_at: '2026-12-01T15:10:00Z', ends_at: '2026-12-01T15:40:00Z', price_cents: 1500, discount_cents: 0, total_cents: 1500,
  hold_expires_at: null, created_at: NOW, cancel_reason: null, resolution_notes: null, server_time: NOW,
  game: { title: 'GTA VI', slug: 'gta-vi', cover_url: null }, console_name: 'PS5-01', queue: null, session: null, payment: null,
  cancellation_request: null, seconds_to_start: 600, can_join: false, allocation_policy: 'Intervalo exclusivo.',
  console_ready: false, preparation: { status: 'waiting', message: '' }, recovery: null,
});

async function open(page: Page) {
  const writes: string[] = [];
  page.on('request', (request) => { if (request.method() !== 'GET') writes.push(new URL(request.url()).pathname); });
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== `/api/reservations/${RES_ID}/waiting-room`) return false;
    await route.fulfill({ json: room() }); return true;
  });
  await page.goto(`/sessoes/${RES_ID}`);
  return writes;
}

const pressCross = (page: Page) => page.addInitScript(() => {
  const buttons = Array.from({ length: 16 }, (_, i) => ({ pressed: i === 0 }));
  Object.defineProperty(navigator, 'getGamepads', { value: () => [{ id: 'Controle de teste', index: 0, buttons, axes: [0, 0, 0, 0] }] });
});

for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]] as const) {
  test(`${width}x${height}: três passos por teclado, foco no título e sem entrar na sessão`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await pressCross(page);
    const writes = await open(page);
    const fits = async () => {
      const dialog = page.locator('dialog');
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      if (width > 700 && height > 500) return;   // 44 px só no celular, em pé ou deitado
      for (const button of await dialog.getByRole('button').all()) {
        await button.scrollIntoViewIfNeeded();
        const name = await button.innerText();
        if (/Voltar|Pular|Próximo|Entendi/.test(name)) expect((await button.boundingBox())!.height, name).toBeGreaterThanOrEqual(44);
      }
    };
    await expect(page.getByRole('dialog', { name: 'Controle detectado' })).toBeVisible();
    await expect(page.getByText('Passo 1 de 3')).toBeVisible();
    await fits();
    if (process.env.CARD565_CAPTURAS) await page.screenshot({ path: `${process.env.CARD565_CAPTURAS}/p${await page.locator('dialog [id=controller-guide-step]').innerText().then((t) => t.split(' ')[1])}-${width}.png` });
    await page.getByRole('button', { name: 'Próximo' }).press('Enter');
    await expect(page.getByRole('heading', { name: 'Teste os botões' })).toBeFocused();
    const tester = page.locator('dialog .gamepad-vis > span');
    await expect(tester.first()).toHaveClass('on');
    await expect(tester.nth(1)).toHaveClass('');
    // Pular e Próximo ficam à vista sem rolar, mesmo com o teste comprido.
    for (const name of ['Pular', 'Próximo']) await expect(page.locator('dialog').getByRole('button', { name })).toBeInViewport({ ratio: 1 });
    await fits();
    if (process.env.CARD565_CAPTURAS) await page.screenshot({ path: `${process.env.CARD565_CAPTURAS}/p${await page.locator('dialog [id=controller-guide-step]').innerText().then((t) => t.split(' ')[1])}-${width}.png` });
    await page.getByRole('button', { name: 'Próximo' }).press('Enter');
    await expect(page.getByRole('heading', { name: 'Jogue em tela cheia' })).toBeFocused();
    await expect(page.getByText('Passo 3 de 3')).toBeVisible();
    await fits();
    if (process.env.CARD565_CAPTURAS) await page.screenshot({ path: `${process.env.CARD565_CAPTURAS}/p${await page.locator('dialog [id=controller-guide-step]').innerText().then((t) => t.split(' ')[1])}-${width}.png` });
    await page.locator('dialog').getByRole('button', { name: 'Voltar' }).click();
    await expect(page.getByRole('heading', { name: 'Teste os botões' })).toBeVisible();
    await page.getByRole('button', { name: 'Próximo' }).click();
    await page.getByRole('button', { name: 'Entendi' }).click();
    await expect(page.locator('dialog')).toHaveCount(0);
    expect(writes.filter((path) => path.endsWith('/join'))).toEqual([]);
  });
}

test('pular no meio do guia com "não mostrar de novo" vale para as próximas visitas', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('dialog', { name: TITLE })).toBeVisible();
  await page.getByRole('button', { name: 'Próximo' }).click();
  await page.getByRole('switch', { name: 'Não mostrar este aviso de novo' }).check();
  await page.getByRole('button', { name: 'Pular' }).click();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Sala de espera' })).toBeVisible();
  await expect(page.locator('dialog')).toHaveCount(0);
});

test.describe('celular deitado, sem controle', () => {
  test.use({ viewport: { width: 844, height: 390 }, hasTouch: true, isMobile: true });

  test('passo 2 tem alvo de 44 px e link das teclas; passo 3 fala em toque', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: 'Próximo' }).click();
    const summary = page.locator('dialog summary');
    await expect(summary).toBeVisible();
    expect((await summary.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expect(page.locator('dialog').getByRole('link', { name: /teclado/ })).toHaveAttribute('target', '_blank');
    await page.getByRole('button', { name: 'Próximo' }).click();
    await expect(page.locator('dialog').getByText(/vire o aparelho na horizontal/)).toBeVisible();
  });
});
