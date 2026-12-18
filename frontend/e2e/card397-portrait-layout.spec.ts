import { devices, expect, test } from '@playwright/test';

const overlap = (a: { x: number; y: number; width: number; height: number }, b: { x: number; y: number; width: number; height: number }) =>
  Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > 1 &&
  Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > 1;

test.use({ ...devices['Pixel 7'] });
test('card 397: controles cabem ao passar de retrato para tela cheia e paisagem', async ({ page }) => {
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
              send(data: string) { void data; },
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
      // celular em pé: aparece a animação para girar o aparelho; no computador ela não existe
      const rotateDialog = page.getByRole('dialog', { name: 'Vire o aparelho para jogar' });
      {
        await expect(rotateDialog).toBeVisible();
        await rotateDialog.getByRole('button', { name: 'Continuar assim mesmo' }).click();
      }
      await expect(rotateDialog).toHaveCount(0);
        // Em retrato sem tela cheia, todos os controles devem caber no player e não se sobrepor.
      for (const viewport of [{ width: 320, height: 568 }, { width: 360, height: 640 }, { width: 412, height: 915 }]) {
        await page.setViewportSize(viewport);
        const gamepad = (await page.locator('.touch-gamepad').boundingBox())!;
        const controls = await page.locator('.touch-gamepad button:visible, .touch-gamepad .tg-stick:visible').all();
        const boxes = await Promise.all(controls.map(control => control.boundingBox()));
        for (const [i, box] of boxes.entries()) {
          expect(box).not.toBeNull();
          expect(box!.x).toBeGreaterThanOrEqual(gamepad.x - 1);
          expect(box!.y).toBeGreaterThanOrEqual(gamepad.y - 1);
          expect(box!.x + box!.width).toBeLessThanOrEqual(gamepad.x + gamepad.width + 1);
          expect(box!.y + box!.height).toBeLessThanOrEqual(gamepad.y + gamepad.height + 1);
          for (const other of boxes.slice(i + 1)) expect(overlap(box!, other!)).toBe(false);
        }
      }
      await page.setViewportSize({ width: 412, height: 915 });
      await page.evaluate(() => {
        Object.defineProperty(window.visualViewport!, 'height', { configurable: true, value: 700 });
      });
      await page.getByRole('button', { name: 'Tela cheia', exact: true }).first().click();
      await expect(page.locator('.play-area.mobile-full')).toBeVisible();
      await expect.poll(async () => (await page.locator('.play-area.mobile-full').boundingBox())!.height).toBeCloseTo(700, 0);
      await page.evaluate(() => {
        window.dispatchEvent(new Event('orientationchange'));
        Object.defineProperty(window.visualViewport!, 'height', { configurable: true, value: 680 });
      });
      await expect.poll(async () => (await page.locator('.play-area.mobile-full').boundingBox())!.height).toBeCloseTo(680, 0);
      const portrait = (await page.locator('.play-area.mobile-full .player').boundingBox())!;
      const portraitControls = await page.locator('.touch-gamepad button:visible, .touch-gamepad .tg-stick:visible').all();
      expect(portraitControls.length).toBeGreaterThan(0);
      for (const control of portraitControls) {
        const box = (await control.boundingBox())!;
        expect(box.y).toBeGreaterThanOrEqual(portrait.y - 1);
        expect(box.y + box.height).toBeLessThanOrEqual(portrait.y + portrait.height + 1);
      }
      await page.setViewportSize({ width: 915, height: 412 });
      await page.evaluate(() => {
        Object.defineProperty(window.visualViewport!, 'height', { configurable: true, value: 412 });
        window.dispatchEvent(new Event('orientationchange'));
        window.visualViewport!.dispatchEvent(new Event('resize'));
      });
      await expect.poll(async () => (await page.locator('.play-area.mobile-full').boundingBox())!.height).toBeCloseTo(412, 0);
      const player = (await page.locator('.play-area.mobile-full .player').boundingBox())!;
      const controls = await page.locator('.touch-gamepad button:visible, .touch-gamepad .tg-stick:visible').all();
      expect(controls.length).toBeGreaterThan(0);
      for (const control of controls) {
        const box = (await control.boundingBox())!;
        expect(box.y).toBeGreaterThanOrEqual(player.y - 1);
        expect(box.y + box.height).toBeLessThanOrEqual(player.y + player.height + 1);
      }
});
