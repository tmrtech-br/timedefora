import { chromium, devices, expect, test, webkit, type Browser } from '@playwright/test';

const overlap = (a: { x: number; y: number; width: number; height: number },
                 b: { x: number; y: number; width: number; height: number }) =>
  Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > 1 &&
  Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > 1;

for (const [engine, deviceName] of [['webkit', 'iPhone 13'], ['chromium', 'Pixel 7'], ['chromium', 'Desktop Chrome']] as const) {
  test.describe(deviceName, () => {
    let browser: Browser | undefined;
    test.afterEach(async () => { await browser?.close(); });
    test('aviso, mouse e controles do player', async ({ baseURL }, info) => {
      browser = await (engine === 'webkit' ? webkit : chromium).launch();
      const page = await browser.newPage({ ...devices[deviceName], baseURL });
      const mobile = deviceName !== 'Desktop Chrome';
      const phase = process.env.PLAYER_LAYOUT_PHASE || 'after';
      const inputs: { name: string; pressed: boolean }[] = [];
      let prevButtons = new Set<string>();
      await page.exposeFunction('__onWebRtcControl', (raw: string) => {
        const msg = JSON.parse(raw) as { type?: string; buttons?: string[] };
        if (msg.type !== 'state' || !Array.isArray(msg.buttons)) return;
        const next = new Set(msg.buttons);
        for (const name of next) if (!prevButtons.has(name)) inputs.push({ name, pressed: true });
        for (const name of prevButtons) if (!next.has(name)) inputs.push({ name, pressed: false });
        prevButtons = next;
      });
      await page.addInitScript(() => {
        sessionStorage.setItem('lp_input_layout', 'fake');
        Object.defineProperty(HTMLHtmlElement.prototype, 'requestFullscreen', { value: undefined, configurable: true });
        Object.defineProperty(window, 'RTCPeerConnection', { value: class {
          iceGatheringState = 'complete';
          connectionState = 'connected';
          localDescription = { sdp: 'v=0' };
          onconnectionstatechange?: () => void;
          createDataChannel() {
            return {
              readyState: 'open',
              bufferedAmount: 0,
              addEventListener() {},
              removeEventListener() {},
              send(data: string) { (window as unknown as { __onWebRtcControl?: (d: string) => void }).__onWebRtcControl?.(data); },
            };
          }
          addTransceiver() {}
          async createOffer() { return this.localDescription; }
          async setLocalDescription() {}
          async setRemoteDescription() { this.onconnectionstatechange?.(); }
          async getStats() { return new Map([['video', { type: 'inbound-rtp', kind: 'video', framesPerSecond: 30 }]]); }
          close() {}
        }});
      });
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path.endsWith('/input')) {
          inputs.push(route.request().postDataJSON().command);
        }
        const now = new Date();
        const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
          : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Sessão de teste', console: 'Console',
              remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
              input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
          : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
        await route.fulfill({ json });
      });
      await page.goto('/jogar/layout');
      await expect(page.getByRole('button', { name: 'Ativar som' }).first()).toBeVisible();
      await page.waitForTimeout(2200);
      const screenshot = async (view: string) => {
        await page.screenshot({ path: info.outputPath(`${phase}-${view}.png`), fullPage: true });
      };
      // celular em pé: aparece a animação para girar o aparelho; no computador ela não existe
      const rotateDialog = page.getByRole('dialog', { name: 'Vire o aparelho para jogar' });
      if (mobile && phase !== 'before') {
        await expect(rotateDialog).toBeVisible();
        await rotateDialog.getByRole('button', { name: 'Continuar assim mesmo' }).click();
      }
      await expect(rotateDialog).toHaveCount(0);
      await screenshot(mobile ? 'retrato' : 'desktop');
      const hint = page.getByText('Clique na imagem para usar o mouse como câmera');
      if (!mobile) {
        await expect(hint).toBeVisible();
        return;
      }

      const banner = page.getByText('Para jogar no celular,', { exact: false }).locator('..');
      const box = await banner.boundingBox();
      const clock = await page.locator('.countdown').boundingBox();
      const player = await page.locator('.player').boundingBox();
      if (phase !== 'before') {
        expect(overlap(box!, clock!) || overlap(box!, player!)).toBe(false);
        expect(await banner.evaluate(el => getComputedStyle(el).position)).toBe('static');
        await expect(hint).toBeHidden();
        await expect(page.locator('.touch-gamepad')).toBeVisible();
      }
      await page.getByRole('button', { name: 'Tela cheia', exact: true }).first().click();
      if (phase !== 'before') {
        await expect(page.locator('.mobile-full .touch-gamepad')).toBeVisible();
        const rotate = await page.getByText('Gire o celular para jogar na horizontal.').boundingBox();
        const portraitPlayer = await page.locator('.player').boundingBox();
        expect(overlap(rotate!, portraitPlayer!)).toBe(false);
      }
      const { width, height } = page.viewportSize()!;
      await page.setViewportSize({ width: height, height: width });
      await expect(page.locator('.mobile-full .touch-gamepad')).toBeVisible();
      await screenshot('paisagem');
      if (phase === 'before') return;
      const controls = await page.locator('.touch-gamepad button, .touch-gamepad .tg-stick, .tg-exit, .cv-sound:visible').all();
      const boxes = await Promise.all(controls.map(control => control.boundingBox()));
      for (const [i, a] of boxes.entries()) {
        expect(a).not.toBeNull();
        for (const b of boxes.slice(i + 1)) expect(overlap(a!, b!)).toBe(false);
      }
      for (const name of ['PS', 'TOUCHPAD', 'SHARE']) {
        await expect(page.locator('.touch-gamepad').getByRole('button', { name, exact: true })).toHaveCount(0);
      }
      const left = page.locator('.touch-gamepad .tg-left button').first();
      if (engine === 'chromium') {
        const right = page.locator('.touch-gamepad .tg-right button').first();
        const points = await Promise.all([left.boundingBox(), right.boundingBox()]);
        const touchPoints = points.map((point, id) => ({
          id, x: point!.x + point!.width / 2, y: point!.y + point!.height / 2,
        }));
        const cdp = await page.context().newCDPSession(page);
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints });
        await expect.poll(() => inputs.filter(input => input.pressed).map(input => input.name).sort()).toEqual(['l2', 'r2']);
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
        await expect.poll(() => inputs.filter(input => !input.pressed).map(input => input.name).sort()).toEqual(['l2', 'r2']);
      } else {
        await left.tap();
        await expect.poll(() => inputs.some(input => input.name === 'l2' && input.pressed)).toBe(true);
      }
    });
  });
}
