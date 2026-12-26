import { expect, test } from '@playwright/test';

test('aguarda capacidade sem reiniciar prazo e permite nova tentativa manual', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_layout', 'fake');
    sessionStorage.setItem('lp_input_capacity', 'fake-token');
    let attempts = 0;
    let currentChannel: any;
    window.addEventListener('repeat-capacity', () => currentChannel?.onmessage?.({ data: JSON.stringify({ reason: 'capacidade_esgotada' }) }));
    Object.defineProperty(window, 'RTCPeerConnection', { value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'connected'; connectionState = 'connected'; localDescription = { sdp: 'v=0' };
      onconnectionstatechange?: () => void;
      channel = { readyState: 'open', bufferedAmount: 0, onmessage: null as null | ((e: {data: string}) => void),
        addEventListener() {}, removeEventListener() {}, send() {} };
      createDataChannel() { currentChannel = this.channel; return this.channel; }
      addTransceiver() {}
      async createOffer() { return this.localDescription; }
      async setLocalDescription() {}
      async setRemoteDescription() {
        attempts++;
        if (attempts === 1) setTimeout(() => { this.connectionState = 'failed'; this.onconnectionstatechange?.(); }, 50);
        if (attempts === 2) setTimeout(() => this.channel.onmessage?.({ data: JSON.stringify({ reason: 'capacidade_esgotada' }) }), 50);
      }
      async getStats() { return new Map(); }
      close() {}
    }});
  });
  let offers = 0;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/webrtc')) offers++;
    const now = new Date();
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : path.endsWith('/sessions/capacity') ? { id: 'capacity', status: 'active', game: 'Sessão de teste', console: 'Console',
          remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
          input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
      : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
    await route.fulfill({ json });
  });
  await page.clock.install();
  await page.goto('/jogar/capacity');
  await expect.poll(() => offers).toBe(1);
  await page.clock.runFor(100);
  await page.clock.runFor(6100);
  await expect.poll(() => offers).toBe(2);
  await page.clock.runFor(100);
  await expect(page.getByText('O vídeo está indisponível. Estamos tentando recuperá-lo.', { exact: true })).toBeVisible();
  await page.clock.runFor(10000);
  await page.evaluate(() => window.dispatchEvent(new Event('repeat-capacity')));
  await page.clock.runFor(10001);
  await expect(page.getByText('O vídeo continua indisponível. Toque em Tentar de novo.', { exact: true })).toBeVisible();
  await expect(page.locator('.cv-overlay')).not.toContainText(/ICE |DTLS|candidatos|RTP/);
  await page.getByRole('button', { name: 'Tentar de novo' }).click();
  await expect.poll(() => offers).toBe(3);
  await expect(page.getByText('O vídeo continua indisponível. Toque em Tentar de novo.', { exact: true })).toHaveCount(0);
});


test('recupera quadro antes do prazo e cancela temporizador ao sair', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_layout', 'fake');
    sessionStorage.setItem('lp_input_capacity', 'fake-token');
    let frame: (() => void) | null = null;
    let currentChannel: any;
    Object.defineProperty(HTMLMediaElement.prototype, 'srcObject', { configurable: true, get() { return null; }, set() {} });
    Object.defineProperty(HTMLMediaElement.prototype, 'play', { configurable: true, value: () => Promise.resolve() });
    Object.defineProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: (cb: () => void) => { frame = cb; return 1; } });
    Object.defineProperty(HTMLVideoElement.prototype, 'cancelVideoFrameCallback', { configurable: true, value: () => { frame = null; } });
    Object.defineProperty(window, 'MediaStream', { configurable: true, value: class { getTracks() { return []; } } });
    window.addEventListener('fake-frame', () => { const cb = frame; frame = null; cb?.(); });
    window.addEventListener('fake-capacity', () => currentChannel?.onmessage?.({ data: JSON.stringify({ reason: 'capacidade_esgotada' }) }));
    Object.defineProperty(window, 'RTCPeerConnection', { configurable: true, value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'connected'; connectionState = 'connected'; localDescription = { sdp: 'v=0' };
      ontrack?: (event: any) => void;
      channel = { readyState: 'open', bufferedAmount: 0, onmessage: null as null | ((e: {data: string}) => void),
        addEventListener() {}, removeEventListener() {}, send() {} };
      createDataChannel() { currentChannel = this.channel; return this.channel; }
      addTransceiver() {}
      async createOffer() { return this.localDescription; }
      async setLocalDescription() {}
      async setRemoteDescription() { setTimeout(() => this.ontrack?.({ receiver: {}, track: { kind: 'video', stop() {} } }), 50); }
      async getStats() { return new Map(); }
      close() {}
    }});
  });
  let offers = 0;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/webrtc')) offers++;
    const now = new Date();
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : path.endsWith('/sessions/capacity') ? { id: 'capacity', status: 'active', game: 'Sessão de teste', console: 'Console',
          remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
          input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
      : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
    await route.fulfill({ json });
  });
  await page.clock.install();
  await page.goto('/jogar/capacity');
  await expect.poll(() => offers).toBe(1);
  await page.clock.runFor(200);
  await page.evaluate(() => window.dispatchEvent(new Event('fake-frame')));
  await expect(page.getByLabel('Imagem do console')).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event('fake-capacity')));
  await expect(page.getByText('O vídeo está indisponível. Estamos tentando recuperá-lo.')).toBeVisible();
  await page.clock.runFor(5000);
  await page.evaluate(() => window.dispatchEvent(new Event('fake-frame')));
  await expect(page.getByText('O vídeo está indisponível. Estamos tentando recuperá-lo.')).toHaveCount(0);
  await page.clock.runFor(21000);
  await expect(page.getByText('O vídeo continua indisponível. Toque em Tentar de novo.')).toHaveCount(0);
  expect(offers).toBe(1);
  await page.evaluate(() => window.dispatchEvent(new Event('fake-capacity')));
  await expect(page.getByText('O vídeo está indisponível. Estamos tentando recuperá-lo.')).toBeVisible();
  await page.goto('/');
  await page.clock.runFor(21000);
  await expect(page.getByText('O vídeo continua indisponível. Toque em Tentar de novo.')).toHaveCount(0);
});


test('PC sem vaga na entrada mostra texto simples, sem culpar a rede', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_layout', 'fake');
    sessionStorage.setItem('lp_input_capacity', 'fake-token');
    Object.defineProperty(window, 'RTCPeerConnection', { value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'new'; connectionState = 'new'; localDescription = { sdp: 'v=0' };
      createDataChannel() { return { readyState: 'connecting', addEventListener() {}, removeEventListener() {}, send() {} }; }
      addTransceiver() {}
      async createOffer() { return this.localDescription; }
      async setLocalDescription() {}
      async setRemoteDescription() {}
      async getStats() { return new Map(); }
      close() {}
    }});
  });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/webrtc')) {
      await route.fulfill({ status: 503, json: { code: 'n12_capacidade_host', message: 'cheio' } });
      return;
    }
    const now = new Date();
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : path.endsWith('/sessions/capacity') ? { id: 'capacity', status: 'active', game: 'Sessão de teste', console: 'Console',
          remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
          input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
      : {};
    await route.fulfill({ json });
  });
  await page.goto('/jogar/capacity');
  await expect(page.getByText('O vídeo está ocupado no momento. Tente novamente em instantes.')).toBeVisible();
  await expect(page.locator('.cv-overlay')).not.toContainText(/Suporte|Wi-Fi|VPN/);
});


// coarse: o ponteiro principal é o dedo; fine: existe também caneta ou mouse.
for (const [name, ua, touch, coarse, fine, expected] of [
  ['tablet em modo computador', 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130', 5, true, false, true],
  ['tablet em modo computador com caneta ou mouse', 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130', 5, true, true, true],
  ['computador Linux com mouse e tela de toque', 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130', 10, false, true, undefined],
  ['computador Windows com toque', 'Mozilla/5.0 (Windows NT 10.0) Chrome/130', 10, true, false, undefined],
] as const) {
  test(`indicação de tablet na oferta: ${name}`, async ({ page }) => {
    await page.addInitScript(({ ua, touch, coarse, fine }) => {
      sessionStorage.setItem('lp_input_layout', 'fake');
      sessionStorage.setItem('lp_input_capacity', 'fake-token');
      Object.defineProperty(navigator, 'userAgent', { configurable: true, value: ua });
      Object.defineProperty(navigator, 'maxTouchPoints', { configurable: true, value: touch });
      const original = window.matchMedia.bind(window);
      const pointers: Record<string, boolean> = { '(pointer: coarse)': coarse, '(any-pointer: fine)': fine };
      window.matchMedia = query => query in pointers
        ? { ...original(query), matches: pointers[query] } as MediaQueryList : original(query);
      Object.defineProperty(window, 'RTCPeerConnection', { value: class {
        iceGatheringState = 'complete'; localDescription = { sdp: 'v=0' };
        createDataChannel() { return { readyState: 'connecting', addEventListener() {}, removeEventListener() {}, send() {} }; }
        addTransceiver() {}
        async createOffer() { return this.localDescription; }
        async setLocalDescription() {}
        async setRemoteDescription() {}
        async getStats() { return new Map(); }
        close() {}
      }});
    }, { ua, touch, coarse, fine });
    let offer: Record<string, unknown> | undefined;
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/webrtc')) offer = route.request().postDataJSON().offer;
      const now = new Date();
      const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
        : path.endsWith('/sessions/capacity') ? { id: 'capacity', status: 'active', game: 'Sessão de teste', console: 'Console',
            remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
            input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
        : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
      await route.fulfill({ json });
    });
    await page.goto('/jogar/capacity', { waitUntil: 'domcontentloaded' });
    await expect.poll(() => offer).toBeTruthy();
    expect(offer?.video_android_tablet).toBe(expected);
  });
}


test('navegador sem requestVideoFrameCallback cancela o prazo quando o vídeo volta', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_layout', 'fake');
    sessionStorage.setItem('lp_input_capacity', 'fake-token');
    Object.defineProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: undefined });
    Object.defineProperty(HTMLMediaElement.prototype, 'srcObject', { configurable: true, get() { return null; }, set() {} });
    Object.defineProperty(HTMLMediaElement.prototype, 'play', { configurable: true, value: () => Promise.resolve() });
    Object.defineProperty(window, 'MediaStream', { configurable: true, value: class { getTracks() { return []; } } });
    Object.defineProperty(HTMLVideoElement.prototype, 'videoWidth', { configurable: true, get: () => 1280 });
    let decoded = 10, decoding = false, channel: any;
    window.addEventListener('fake-capacity', () => channel?.onmessage?.({ data: JSON.stringify({ reason: 'capacidade_esgotada' }) }));
    window.addEventListener('fake-recovery', () => { decoding = true; });
    Object.defineProperty(window, 'RTCPeerConnection', { configurable: true, value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'connected'; connectionState = 'connected'; localDescription = { sdp: 'v=0' };
      ontrack?: (event: any) => void;
      createDataChannel() { channel = { readyState: 'open', bufferedAmount: 0, onmessage: null, addEventListener() {}, removeEventListener() {}, send() {} }; return channel; }
      addTransceiver() {}
      async createOffer() { return this.localDescription; }
      async setLocalDescription() {}
      async setRemoteDescription() { setTimeout(() => this.ontrack?.({ receiver: {}, track: { kind: 'video', stop() {} } }), 50); }
      async getStats() { if (decoding) decoded += 30; return new Map([['v', { type: 'inbound-rtp', kind: 'video', framesDecoded: decoded }]]); }
      close() {}
    }});
  });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const now = new Date();
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : path.endsWith('/sessions/capacity') ? { id: 'capacity', status: 'active', game: 'Sessão de teste', console: 'Console',
          remaining_seconds: 3600, server_time: now.toISOString(), contract_ends_at: new Date(+now + 3600000).toISOString(),
          input_device: 'keyboard_mouse', simulated: false, metrics: null, end_reason: null }
      : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {};
    await route.fulfill({ json });
  });
  await page.clock.install();
  const answered = page.waitForResponse(r => r.url().endsWith('/webrtc'));
  await page.goto('/jogar/capacity');
  await answered;
  await page.clock.runFor(200);
  await page.locator('video').evaluate(v => v.dispatchEvent(new Event('loadeddata')));
  await expect(page.getByLabel('Imagem do console')).toBeVisible();
  const warning = page.getByText('O vídeo está indisponível. Estamos tentando recuperá-lo.');
  await page.evaluate(() => window.dispatchEvent(new Event('fake-capacity')));
  await expect(warning).toBeVisible();
  await page.clock.runFor(3000);
  await expect(warning).toBeVisible();  // sem quadro novo, o aviso fica
  await page.evaluate(() => window.dispatchEvent(new Event('fake-recovery')));
  await page.clock.runFor(3000);
  await expect(warning).toHaveCount(0);
  await page.clock.runFor(21000);
  await expect(page.getByText('O vídeo continua indisponível. Toque em Tentar de novo.')).toHaveCount(0);
});
