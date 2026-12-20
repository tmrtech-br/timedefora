import { expect, test } from '@playwright/test';

test('poll acelera somente na recuperação e volta ao intervalo normal', async ({ page }) => {
  let state = 'connected';
  let requests = 0;
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_poll456', 'token');
    sessionStorage.setItem('lp_conn_poll456', 'conn');
  });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/sessions/poll456')) requests++;
    const now = Date.now();
    await route.fulfill({ json: path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u', roles: ['client'] } }
      : path.endsWith('/sessions/poll456') ? { id: 'poll456', status: 'active', game: 'Jogo', console: 'PS5',
        input_device: 'gamepad', simulated: true, connection_id: 'conn', remaining_seconds: 3600,
        server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(),
        console_connection: { state, video_generation: 1 } }
      : {} });
  });
  await page.goto('/jogar/poll456');
  await expect(page.getByText('Stream simulado')).toBeVisible();
  const normal = requests;
  await page.waitForTimeout(2200);
  expect(requests).toBe(normal);
  state = 'reconnecting';
  await expect.poll(() => requests, { timeout: 5000 }).toBeGreaterThan(normal);
  const recovering = requests;
  await expect.poll(() => requests, { timeout: 3000 }).toBeGreaterThan(recovering);
  state = 'player_connecting';
  const connecting = requests;
  await expect.poll(() => requests, { timeout: 3000 }).toBeGreaterThan(connecting);
  state = 'connected';
  const beforeConnected = requests;
  await expect.poll(() => requests, { timeout: 3000 }).toBeGreaterThan(beforeConnected);
  await page.waitForTimeout(400);
  const afterConnected = requests;
  await page.waitForTimeout(2200);
  expect(requests).toBe(afterConnected);
});

test('aba oculta em recuperação mantém intervalo lento', async ({ page }) => {
  let requests = 0;
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_hidden456', 'token');
    sessionStorage.setItem('lp_conn_hidden456', 'conn');
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/sessions/hidden456')) requests++;
    await route.fulfill({ json: path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u', roles: ['client'] } }
      : path.endsWith('/sessions/hidden456') ? { id: 'hidden456', status: 'active', game: 'Jogo', console: 'PS5',
        input_device: 'gamepad', simulated: true, connection_id: 'conn', remaining_seconds: 3600,
        server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(),
        console_connection: { state: 'reconnecting', video_generation: 1 } }
      : {} });
  });
  await page.goto('/jogar/hidden456');
  await expect(page.getByText('Stream simulado')).toBeVisible();
  const initial = requests;
  await page.waitForTimeout(6500);
  expect(requests).toBe(initial);
  await expect.poll(() => requests, { timeout: 28000 }).toBe(initial + 1);
  await page.waitForTimeout(3000);
  expect(requests).toBe(initial + 1);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect.poll(() => requests, { timeout: 2500 }).toBeGreaterThan(initial + 1);
});

test('registra falha, recriação e origem da recarga sem dados de conexão', async ({ page }) => {
  const events: Record<string, unknown>[] = [];
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_diag456', 'token-secreto');
    sessionStorage.setItem('lp_conn_diag456', 'conn');
    Object.defineProperty(window, 'RTCPeerConnection', { value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'connected'; connectionState = 'connected'; localDescription = { sdp: 'v=0' };
      onconnectionstatechange?: () => void;
      channel = { readyState: 'open', bufferedAmount: 0, addEventListener() {}, removeEventListener() {}, send() {} };
      createDataChannel() { return this.channel; }
      addTransceiver() {}
      async createOffer() { return this.localDescription; }
      async setLocalDescription() {}
      async setRemoteDescription() { setTimeout(() => { this.connectionState = 'failed'; this.onconnectionstatechange?.(); }, 50); }
      async getStats() { return new Map(); }
      close() {}
    }});
  });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reconnect-event')) events.push(route.request().postDataJSON());
    await route.fulfill({ json: path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u', roles: ['client'] } }
      : path.endsWith('/sessions/diag456') ? { id: 'diag456', status: 'active', game: 'Jogo', console: 'PS5',
        input_device: 'gamepad', simulated: false, connection_id: 'conn', remaining_seconds: 3600,
        server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString() }
      : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : {} });
  });
  await page.goto('/jogar/diag456');
  await expect.poll(() => events.some(e => e.event === 'falha' && e.cause === 'conexao_falhou')).toBe(true);
  await expect.poll(() => events.some(e => e.event === 'peer' && e.changes === 1), { timeout: 12000 }).toBe(true);
  await page.evaluate(() => sessionStorage.setItem('locaplay:reload-cause', 'chunk'));
  await page.reload();
  await expect.poll(() => events.some(e => e.event === 'recarga' && e.cause === 'chunk')).toBe(true);
  expect(JSON.stringify(events)).not.toContain('token-secreto');
  expect(JSON.stringify(events)).not.toContain('v=0');
});
