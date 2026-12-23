import { expect, test, type Page } from '@playwright/test';

/** Card 514: L3/R3 por dois toques no celular. Toda a API é simulada. */

async function mockApi(page: Page, features: Record<string, boolean> = { controls_menu_enabled: true }) {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_s514', 'fake-token');
    const sent: string[][] = [];
    Object.assign(window, { __buttons: sent });
    Object.defineProperty(HTMLHtmlElement.prototype, 'requestFullscreen', { value: undefined, configurable: true });
    Object.defineProperty(window, 'RTCPeerConnection', {
      value: class {
        iceGatheringState = 'complete';
        connectionState = 'connected';
        localDescription = { sdp: 'v=0' };
        onconnectionstatechange?: () => void;
        createDataChannel() {
          return {
            readyState: 'open', bufferedAmount: 0, addEventListener() {}, removeEventListener() {},
            send(data: string) { const m = JSON.parse(data); if (m.type === 'state') sent.push(m.buttons ?? []); },
          };
        }
        addTransceiver() {}
        async createOffer() { return this.localDescription; }
        async setLocalDescription() {}
        ontrack?: (e: { track: MediaStreamTrack; receiver: object }) => void;
        async setRemoteDescription() {
          this.onconnectionstatechange?.();
          // Imagem de mentira (canvas) para a tela entrar em "ao vivo" e mostrar o botão de som do vídeo.
          const canvas = document.createElement('canvas');
          canvas.width = 640; canvas.height = 360;
          const ctx = canvas.getContext('2d')!;
          let n = 0;
          setInterval(() => { ctx.fillStyle = n++ % 2 ? '#142446' : '#152547'; ctx.fillRect(0, 0, 640, 360); }, 100);
          this.ontrack?.({ track: canvas.captureStream(10).getVideoTracks()[0], receiver: {} });
        }
        async getStats() { return new Map([['video', { type: 'inbound-rtp', kind: 'video', framesPerSecond: 30 }]]); }
        close() {}
      },
    });
  });
  await page.route('**/api/**', (route) => {
    const p = new URL(route.request().url()).pathname;
    const now = new Date();
    const json = p.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : p.endsWith('/features') ? features
        : p.endsWith('/me/bindings') ? { bindings: { keys: {}, mouse_look: false, mouse_sensitivity: 1, show_stream_stats: false } }
          : p.endsWith('/sessions/s514') ? { id: 's514', status: 'active', game: 'Jogo de Teste', console: 'PS5', remaining_seconds: 3600,
            server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(), input_device: 'gamepad', simulated: false, metrics: null, end_reason: null }
            : p.endsWith('/webrtc-config') ? { ice_servers: [] }
              : p.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
    return route.fulfill({ json });
  });
}

const pad = (page: Page) => page.locator('.touch-gamepad');
const stick = (page: Page, side: 'left' | 'right') => page.locator(`.tg-stick-${side}`);
const pressed = (page: Page) => page.evaluate(() => (window as unknown as { __buttons: string[][] }).__buttons.at(-1) ?? []);

async function open(page: Page, features?: Record<string, boolean>) {
  await mockApi(page, features);
  await page.goto('/jogar/s514');
  const rotate = page.getByRole('dialog', { name: 'Vire o aparelho para jogar' });
  if (await rotate.waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
    await rotate.getByRole('button', { name: 'Continuar assim mesmo' }).click();
  }
  await expect(pad(page)).toBeVisible();
  await expect(pad(page)).not.toHaveAttribute('data-disabled', 'true');
}

async function center(page: Page, side: 'left' | 'right') {
  await stick(page, side).scrollIntoViewIfNeeded();
  const box = (await stick(page, side).boundingBox())!;
  return { x: box.x + box.width / 2, y: box.y + box.height / 2, r: box.width / 2 };
}

async function doubleTap(page: Page, side: 'left' | 'right') {
  const c = await center(page, side);
  await page.touchscreen.tap(c.x, c.y);
  await page.touchscreen.tap(c.x, c.y);
}

test.describe('celular', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test('padrão: dois toques travam e soltam L3 e R3, sem botões L3/R3', async ({ page }) => {
    await open(page);
    await expect(pad(page).getByRole('button', { name: 'L3', exact: true })).toHaveCount(0);
    await expect(pad(page).getByRole('button', { name: 'R3', exact: true })).toHaveCount(0);
    for (const [side, name] of [['left', 'l3'], ['right', 'r3']] as const) {
      await doubleTap(page, side);
      await expect(stick(page, side)).toHaveClass(/tg-stick-locked/);
      await expect(stick(page, side).getByRole('status')).toHaveText(`${name.toUpperCase()} travado`);
      await expect.poll(() => pressed(page)).toContain(name);
      // o selo não pode sair da área do controle
      const area = (await pad(page).boundingBox())!;
      const badge = (await stick(page, side).getByRole('status').boundingBox())!;
      expect(badge.x).toBeGreaterThanOrEqual(area.x);
      expect(badge.x + badge.width).toBeLessThanOrEqual(area.x + area.width);
      await page.waitForTimeout(400);
      await doubleTap(page, side);
      await expect(stick(page, side)).not.toHaveClass(/tg-stick-locked/);
      await expect.poll(() => pressed(page)).not.toContain(name);
    }
  });

  test('toque simples, toques lentos, na borda e toque seguido de arrasto não travam; analógico responde na hora', async ({ page }) => {
    await open(page);
    const c = await center(page, 'left');
    const cdp = await page.context().newCDPSession(page);
    const touch = (type: 'touchStart' | 'touchMove' | 'touchEnd', x = c.x, y = c.y) =>
      cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x, y, id: 1 }] });
    const knob = stick(page, 'left').locator('.tg-knob');

    await touch('touchStart', c.x + c.r * 0.8);
    await expect(knob).toHaveAttribute('style', /translate/);
    await touch('touchEnd');
    await page.touchscreen.tap(c.x + c.r * 0.8, c.y); // duas vezes na borda
    await page.waitForTimeout(400);
    await page.touchscreen.tap(c.x, c.y);
    await page.waitForTimeout(400);
    await page.touchscreen.tap(c.x, c.y); // lento demais
    await page.waitForTimeout(400);
    await page.touchscreen.tap(c.x, c.y);
    await touch('touchStart');
    await touch('touchMove', c.x + c.r);
    await touch('touchEnd');
    await expect(stick(page, 'left')).not.toHaveClass(/tg-stick-locked/);
    expect(await page.evaluate(() => (window as unknown as { __buttons: string[][] }).__buttons.some((b) => b.includes('l3')))).toBe(false);
  });

  test('locaplay-input-reset solta a trava e esquece o primeiro toque', async ({ page }) => {
    await open(page);
    await doubleTap(page, 'left');
    await expect.poll(() => pressed(page)).toContain('l3');
    await page.evaluate(() => window.dispatchEvent(new Event('locaplay-input-reset')));
    await expect(stick(page, 'left')).not.toHaveClass(/tg-stick-locked/);
    await expect.poll(() => pressed(page)).not.toContain('l3');
    const c = await center(page, 'left');
    await page.touchscreen.tap(c.x, c.y);
    await page.evaluate(() => window.dispatchEvent(new Event('locaplay-input-reset')));
    await page.touchscreen.tap(c.x, c.y);
    await expect(stick(page, 'left')).not.toHaveClass(/tg-stick-locked/);
  });

  test('engrenagem: modos exclusivos, salvos no aparelho; trocar solta a trava', async ({ page }) => {
    await open(page);
    await doubleTap(page, 'left');
    await expect.poll(() => pressed(page)).toContain('l3');
    await pad(page).getByRole('button', { name: 'Opções do controle' }).click();
    const byTap = page.getByRole('radio', { name: /Dois toques/ });
    const byButton = page.getByRole('radio', { name: /Botões L3 e R3/ });
    await expect(byTap).toBeChecked();
    await byButton.check();
    await expect(byTap).not.toBeChecked();
    await expect.poll(() => pressed(page)).not.toContain('l3');
    expect(await page.evaluate(() => localStorage.getItem('tg-l3r3-input'))).toBe('buttons');
    await page.getByRole('button', { name: 'Pronto' }).click();
    await expect(pad(page).getByRole('button', { name: 'L3', exact: true })).toBeVisible();
    await expect(pad(page).getByRole('button', { name: /Modo R3:/ })).toBeVisible();
    await doubleTap(page, 'left');
    await expect(stick(page, 'left')).not.toHaveClass(/tg-stick-locked/);
  });

  for (const features of [{ controls_menu_enabled: true }, { controls_menu_enabled: false }]) {
    test(`/controles no celular (flag ${features.controls_menu_enabled}) mostra a mesma preferência`, async ({ page }) => {
      await mockApi(page, features);
      await page.addInitScript(() => localStorage.setItem('tg-l3r3-input', 'buttons'));
      await page.goto('/controles');
      await expect(page.getByRole('radio', { name: /Botões L3 e R3/ })).toBeChecked();
      await page.getByRole('radio', { name: /Dois toques/ }).check();
      expect(await page.evaluate(() => localStorage.getItem('tg-l3r3-input'))).toBe('doubletap');
      await expect(page.locator('#player-sidebar a[href="/controles"]')).toHaveText('Teclado e mouse');
    });
  }
});

test.describe('computador', () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test('controle na tela aberto no computador mantém botões L3/R3, sem engrenagem', async ({ page }) => {
    await mockApi(page);
    await page.goto('/jogar/s514');
    await page.getByRole('button', { name: 'Controle na tela' }).click();
    await expect(pad(page).getByRole('button', { name: 'L3', exact: true })).toBeVisible();
    await expect(pad(page).getByRole('button', { name: 'Opções do controle' })).toHaveCount(0);
  });
});
