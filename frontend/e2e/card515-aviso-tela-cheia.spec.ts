// Card 515 — celular em tela cheia: o aviso do último minuto fica à frente do jogo e do controle virtual.
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

test.use({ hasTouch: true, isMobile: true });

async function openFull(page: Page) {
  const at = (seconds: number) => new Date(Date.now() + seconds * 1000).toISOString();
  const end = at(66);   // fim fixo: cada consulta devolve o mesmo, e o aviso chega aos 60 s
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/sessions/jogo') return false;
    await route.fulfill({ json: { id: 'jogo', status: 'active', game: 'Astro Bot', console: 'PS5 da Casa', remaining_seconds: 66,
      server_time: at(0), contract_ends_at: end, input_device: 'gamepad', simulated: false, metrics: null, end_reason: null } });
    return true;
  });
  await page.goto('/jogar/jogo');
  const rotate = page.getByRole('button', { name: 'Continuar assim mesmo' });
  await expect(page.getByTestId('session-clock')).toBeVisible();
  if (await rotate.isVisible()) await rotate.click();
  await page.getByRole('button', { name: /tela cheia/i }).first().click();
  await expect(page.locator('.play-area.mobile-full')).toBeVisible();
}

for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1180, 820]] as const) {
  test(`${width}x${height}: aviso à frente do jogo sem cobrir controles`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openFull(page);
    const notice = page.locator('.toast.alert', { hasText: 'Falta menos de 1 minuto.' });
    await expect(notice).toBeVisible({ timeout: 15_000 });   // aparece aos 60 s, já em tela cheia
    await page.waitForTimeout(300);   // animação de entrada
    expect(await notice.evaluate((el) => getComputedStyle(el).fontFamily)).toContain('Poppins');
    const box = (await notice.boundingBox())!;
    // Nada na frente do aviso: o ponto central dele é dele mesmo.
    expect(await notice.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
    })).toBe(true);
    // Não cobre gatilhos, botões do controle, barra, saída nem o relógio.
    const critical = page.locator('.play-area.mobile-full :is(.tg-btn, .tg-bar, .tg-exit, .tg-stick, .session-clock--compact)');
    expect(await critical.count()).toBeGreaterThan(3);
    for (const other of await critical.all()) {
      const o = await other.boundingBox();
      if (!o) continue;
      const overlaps = o.x < box.x + box.width && o.x + o.width > box.x && o.y < box.y + box.height && o.y + o.height > box.y;
      expect(overlaps, await other.evaluate((el) => el.className)).toBe(false);
    }
    // Fora do aviso o toque continua indo para o jogo.
    expect(await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('.play-area'),
      [width / 2, height / 2])).toBe(true);
    if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/card515-${width}x${height}.png` });
  });
}
