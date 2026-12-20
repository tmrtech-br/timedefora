import { expect, test } from '@playwright/test';

test('avisa capacidade esgotada e permite nova tentativa', async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_layout', 'fake');
    sessionStorage.setItem('lp_input_capacity', 'fake-token');
    let attempts = 0;
    Object.defineProperty(window, 'RTCPeerConnection', { value: class {
      iceGatheringState = 'complete'; iceConnectionState = 'connected'; connectionState = 'connected'; localDescription = { sdp: 'v=0' };
      onconnectionstatechange?: () => void;
      channel = { readyState: 'open', bufferedAmount: 0, onmessage: null as null | ((e: {data: string}) => void),
        addEventListener() {}, removeEventListener() {}, send() {} };
      createDataChannel() { return this.channel; }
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
  await page.goto('/jogar/capacity');
  await expect(page.getByText(/ICE connected; DTLS/)).toBeVisible();
  await expect(page.getByText('Console ocupado. Tente novamente em alguns minutos.', { exact: true })).toBeVisible({ timeout: 12000 });
  await expect(page.locator('.cv-overlay')).not.toContainText(/ICE |DTLS|candidatos|RTP/);
  await page.getByRole('button', { name: 'Tentar de novo' }).click();
  await expect.poll(() => offers).toBe(3);
  await expect(page.getByText('Console ocupado. Tente novamente em alguns minutos.', { exact: true })).toHaveCount(0);
});

