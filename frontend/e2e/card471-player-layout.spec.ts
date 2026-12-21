import { test, expect, devices } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const css = readFileSync(resolve(__dirname, '../src/app/globals.css'), 'utf8');

test('card 471: limites no desktop, cobertura, painel e exceções', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.setContent(`<style>${css}</style><div class="play-stage"><div class="play-rail"><button>ação</button></div><div class="play-area with-support"><div class="player" tabindex="0"><div class="screen-cover">aviso</div></div><aside class="support-panel">suporte</aside></div></div>`);
  const player = page.locator('.player');
  const area = page.locator('.play-area');
  const cover = page.locator('.screen-cover');
  const box = async () => (await player.boundingBox())!;
  let p = await box();
  expect(p.width).toBeCloseTo(960, 0);
  expect(p.height).toBeCloseTo(540, 0);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).not.toBe('none');
  const a = (await area.boundingBox())!;
  expect(p.x + p.width / 2).toBeCloseTo(a.x + (a.width - 374) / 2, 0);
  const rail = (await page.locator('.play-rail').boundingBox())!;
  expect(p.x - 11 - (rail.x + rail.width)).toBeCloseTo(12, 0);
  await expect.poll(async () => (await page.locator('.support-panel').boundingBox())!.x - (p.x + p.width + 11)).toBeCloseTo(14, 0);
  const c = (await cover.boundingBox())!;
  expect(c.x).toBeCloseTo(p.x + 1, 0);
  expect(c.y).toBeCloseTo(p.y + 1, 0);
  expect(c.width).toBeCloseTo(p.width - 2, 0);
  expect(c.height).toBeCloseTo(p.height - 2, 0);
  expect((await page.locator('.support-panel').boundingBox())!.x).toBeGreaterThanOrEqual(p.x + p.width);
  await player.focus();
  await expect(player).toBeFocused();
  await page.setViewportSize({ width: 1920, height: 400 });
  p = await box();
  expect(p.height).toBeLessThanOrEqual(400);
  expect(p.width / p.height).toBeCloseTo(16 / 9, 2);
  await page.evaluate(() => document.querySelector('.play-area')!.requestFullscreen());
  await expect.poll(async () => page.evaluate(() => !!document.fullscreenElement)).toBe(true);
  expect((await box()).width).toBeGreaterThan(960);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).toBe('none');
  await page.evaluate(() => document.exitFullscreen());
  await area.evaluate(el => el.classList.remove('with-support'));
  await page.locator('.support-panel').evaluate(el => el.remove());
  await page.setViewportSize({ width: 1920, height: 1080 });
  p = await box();
  const wide = (await area.boundingBox())!;
  expect(p.x + p.width / 2).toBeCloseTo(wide.x + wide.width / 2, 0);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).not.toBe('none');
  await page.setViewportSize({ width: 1366, height: 768 });
  p = await box();
  expect(p.width).toBeLessThanOrEqual(960);
  const solo = (await area.boundingBox())!;
  expect(p.x + p.width / 2).toBeCloseTo(solo.x + solo.width / 2, 0);
  await page.locator('.play-area').evaluate(el => el.classList.add('touch-device'));
  await page.setViewportSize({ width: 1920, height: 1080 });
  expect((await box()).width).toBeGreaterThan(960);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).toBe('none');
});

test.describe('celular e sessão sem reserva', () => {
  const { defaultBrowserType: _browser, ...pixel } = devices['Pixel 7'];
  void _browser;
  test.use(pixel);
  test('métricas permanecem acessíveis no suporte mesmo sem reserva', async ({ page }) => {
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      const now = new Date();
      await route.fulfill({ json: path === '/api/me/session' ? { authenticated: true, user: { roles: ['client'], username: 'Jogador' } }
        : path === '/api/maintenance' ? { state: 'off' }
        : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Jogo de exemplo', console: 'Console', remaining_seconds: 3600,
          server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(), input_device: 'gamepad', simulated: true, metrics: null, end_reason: null }
        : [] });
    });
    await page.goto('/jogar/layout');
    const rotate = page.getByRole('button', { name: 'Continuar assim mesmo' });
    await expect(rotate).toBeVisible();
    await rotate.click();
    await expect(page.locator('.play-area')).toHaveClass(/touch-device/);
    await expect(page.locator('.player')).toHaveCSS('box-shadow', 'none');
    if (process.env.CARD471_CAPTURE_DIR) await page.screenshot({ path: `${process.env.CARD471_CAPTURE_DIR}/celular.png` });
    await page.getByRole('button', { name: 'Suporte', exact: true }).click();
    const support = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await expect(support.getByRole('region', { name: 'Métricas da conexão' })).toContainText('não disponível');
    await expect(support).toContainText('Jitter');
  });
});

test('card 471: página real mostra moldura completa e tela cheia sem moldura', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('lp_input_layout', 'token-ficticio'));
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const now = new Date();
    const json = path === '/api/me/session' ? { authenticated: true, user: { roles: ['client'], username: 'Jogador', unread_notifications: 0 } }
      : path === '/api/maintenance' ? { state: 'off' }
      : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Jogo de exemplo', console: 'Console', reservation_id: 'reserva-ficticia', remaining_seconds: 3600,
        server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(), input_device: 'gamepad', simulated: true, metrics: { fps: 60, rtt_ms: 28, jitter_ms: 3, bitrate_kbps: 12000, packet_loss_pct: 0 }, end_reason: null }
      : [];
    await route.fulfill({ json });
  });
  const player = page.locator('.player');
  for (const size of [{ width: 1920, height: 1080 }, { width: 1366, height: 768 }]) {
    await page.setViewportSize(size);
    await page.goto('/jogar/layout');
    await expect(page.getByText('Stream simulado')).toBeVisible();
    const box = (await player.boundingBox())!;
    expect(box.x - 11).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width + 11).toBeLessThanOrEqual(size.width);
    expect(box.y + box.height + 11).toBeLessThanOrEqual(size.height);
    expect(box.width).toBeLessThanOrEqual(960);
    const areaBox = (await page.locator('.play-area').boundingBox())!;
    expect(box.x + box.width / 2).toBeCloseTo(areaBox.x + areaBox.width / 2, 0);
    expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).not.toBe('none');
    if (process.env.CARD471_CAPTURE_DIR) await page.screenshot({ path: `${process.env.CARD471_CAPTURE_DIR}/${size.width}x${size.height}.png` });
    await page.getByRole('button', { name: 'Suporte', exact: true }).click();
    const support = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await expect(support.getByRole('region', { name: 'Métricas da conexão' })).toContainText('60');
    await expect(support).toContainText('12000 kbps');
    await expect(support).toContainText('28 ms');
    await expect(support).toContainText('3 ms');
    await expect(support).toContainText('0%');
    if (process.env.CARD471_CAPTURE_DIR) await page.screenshot({ path: `${process.env.CARD471_CAPTURE_DIR}/${size.width}x${size.height}-suporte.png` });
    await page.getByRole('button', { name: 'Fechar suporte' }).click();
    if (size.width === 1920) {
      await page.getByRole('button', { name: 'Ver comandos' }).click();
      await expect(page.getByRole('dialog', { name: 'Comandos do jogo' })).toBeVisible();
      if (process.env.CARD471_CAPTURE_DIR) await page.screenshot({ path: `${process.env.CARD471_CAPTURE_DIR}/1920x1080-comandos.png` });
      await page.getByRole('button', { name: 'Fechar comandos' }).click();
    }
  }
  await page.getByRole('button', { name: 'Tela cheia', exact: true }).click();
  await expect.poll(() => page.evaluate(() => !!document.fullscreenElement)).toBe(true);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).toBe('none');
  if (process.env.CARD471_CAPTURE_DIR) await page.screenshot({ path: `${process.env.CARD471_CAPTURE_DIR}/tela-cheia.png` });
  await page.keyboard.press('Alt+F9');
  await expect.poll(() => page.evaluate(() => !!document.fullscreenElement)).toBe(false);
  await page.keyboard.press('Alt+F9');
  await expect.poll(() => page.evaluate(() => !!document.fullscreenElement)).toBe(true);
  expect(await player.evaluate(el => getComputedStyle(el).boxShadow)).toBe('none');
});
