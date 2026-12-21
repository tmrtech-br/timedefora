import { expect, test } from '@playwright/test';

const SESSION_ID = 'sess-1';
const RES_ID = 'res-1';

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
  'base64',
);

function isoOffset(minutes: number) {
  return new Date(Date.now() + minutes * 60_000).toISOString();
}

function makeUser() {
  return {
    id: 'u-1',
    full_name: 'Jogador Teste',
    username: 'jogador',
    email: 'jogador@teste.com',
    status: 'active',
    avatar_url: null,
    email_verified: true,
    roles: ['client'],
    mfa_enabled: false,
    mfa_verified: false,
    has_password: true,
    unread_notifications: 0,
    marketing_opt_in: false,
    created_at: isoOffset(-30 * 24 * 60),
  };
}

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: true,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: true,
  keyboard_mouse_enabled: true,
  controls_menu_enabled: true,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  support_attachments_enabled: true,
  share_button_enabled: false,
  card_payments_enabled: false,
  disabled_platforms: [],
};

function makeActiveSession() {
  const nowMs = Date.now();
  return {
    id: SESSION_ID,
    status: 'active',
    game: 'GTA VI',
    slug: 'gta-vi',
    console: 'PS5-01',
    reservation_id: RES_ID,
    contract_ends_at: new Date(nowMs + 30 * 60_000).toISOString(),
    server_time: new Date(nowMs).toISOString(),
    remaining_seconds: 1800,
    input_device: 'gamepad',
    simulated: true,
    metrics: { fps: 60, rtt_ms: 25, jitter_ms: 3, bitrate_kbps: 6000, packet_loss_pct: 0 },
    end_reason: null,
    console_connection: { state: 'connected', since: null, deadline: null, video_generation: 0, uncredited_seconds: 0, recovery_available: false },
  };
}

test.describe('SupportPanel e diagnóstico da sessão', () => {
  test('sessão não simulada mantém as cinco métricas no quadro e no diagnóstico', async ({ page }) => {
    await page.addInitScript((sid) => {
      sessionStorage.setItem(`lp_input_${sid}`, 'token-ficticio');
      class Peer {
        iceGatheringState = 'complete';
        connectionState = 'connected';
        localDescription = { type: 'offer', sdp: 'v=0' };
        ontrack?: (event: { track: MediaStreamTrack; receiver: object }) => void;
        createDataChannel() { return { readyState: 'open', bufferedAmount: 0, addEventListener() {}, removeEventListener() {}, send() {}, close() {} }; }
        addTransceiver() {}
        async createOffer() { return this.localDescription; }
        async setLocalDescription() {}
        async setRemoteDescription() {
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 32;
          const ctx = canvas.getContext('2d')!;
          const draw = () => { ctx.fillStyle = `rgb(${Math.floor(performance.now() % 255)},0,0)`; ctx.fillRect(0, 0, 32, 32); requestAnimationFrame(draw); };
          draw();
          const track = canvas.captureStream(10).getVideoTracks()[0];
          this.ontrack?.({ track, receiver: {} });
        }
        async getStats() {
          const now = performance.now();
          return new Map<string, object>([
            ['video', { type: 'inbound-rtp', kind: 'video', framesPerSecond: 60, framesDecoded: Math.floor(now / 16), bytesReceived: Math.floor(now * 1500), packetsLost: 0, packetsReceived: Math.floor(now), jitter: 0.003 }],
            ['pair', { type: 'candidate-pair', state: 'succeeded', nominated: true, currentRoundTripTime: 0.028 }],
          ]);
        }
        close() {}
      }
      Object.defineProperty(window, 'RTCPeerConnection', { value: Peer });
    }, SESSION_ID);
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: makeUser() } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: { ...makeActiveSession(), simulated: false, metrics: null } });
      if (path.endsWith('/webrtc')) return route.fulfill({ json: { answer: { type: 'answer', sdp: 'v=0' } } });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      return route.fulfill({ json: [] });
    });
    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();
    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    const metrics = panel.getByRole('region', { name: 'Métricas da conexão' });
    await expect(panel.getByText('Diagnóstico em tempo real')).toBeVisible();
    await expect(panel.getByText(/latência 28 ms/)).toBeVisible({ timeout: 15000 });
    await expect(panel.getByText(/variação 3 ms/)).toBeVisible();
    await expect(panel.getByText(/60 FPS/)).toBeVisible();
    await expect(panel.getByText(/perda 0%/)).toBeVisible();
    for (const label of ['FPS', 'Atraso (RTT)', 'Jitter', 'Taxa', 'Perda']) await expect(metrics.getByText(label, { exact: true })).toBeVisible();
    await expect(metrics).toContainText('60');
    await expect(metrics).toContainText('28 ms');
    await expect(metrics).toContainText('3 ms');
    await expect(metrics).toContainText('kbps');
    await expect(metrics).toContainText('0%');
  });
  test('exibe diagnóstico, evita clique repetido no ping e envia chamado com contexto técnico e anexo', async ({ page }) => {
    let holdPing = false;
    let pingRelease!: () => void;
    const pingGate = new Promise<void>((r) => {
      pingRelease = r;
    });
    let pingCount = 0;
    let createdPayload: Record<string, unknown> | null = null;
    let attachmentUploads = 0;
    let createdTicket = false;

    await page.addInitScript((sid) => {
      window.sessionStorage.setItem(`lp_input_${sid}`, 'tok-123');
      window.sessionStorage.setItem(`lp_conn_${sid}`, 'conn-123');
    }, SESSION_ID);

    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: makeUser() } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: makeActiveSession() });
      if (path.endsWith('/net/ping')) {
        pingCount++;
        if (holdPing) await pingGate;
        return route.fulfill({ status: 204 });
      }
      if (path.endsWith('/support/tickets') && req.method() === 'GET') {
        return route.fulfill({
          json: createdTicket
            ? [{ id: 't-1', subject: 'Sessão: GTA VI em PS5-01', status: 'open', reservation_id: RES_ID }]
            : [],
        });
      }
      if (path.endsWith('/support/tickets') && req.method() === 'POST') {
        createdPayload = req.postDataJSON() as Record<string, unknown>;
        createdTicket = true;
        return route.fulfill({ json: { id: 't-1' } });
      }
      if (path.endsWith('/support/tickets/t-1') && req.method() === 'GET') {
        return route.fulfill({
          json: {
            id: 't-1',
            subject: 'Sessão: GTA VI em PS5-01',
            status: 'open',
            reservation_id: RES_ID,
            messages: [{ id: 'm-1', body: 'Imagem travando muito', is_staff: false, author: 'Jogador', created_at: new Date().toISOString() }],
            attachments: [{ id: 'att-1', mime_type: 'image/png', size_bytes: PNG_1X1.length, created_at: new Date().toISOString() }],
          },
        });
      }
      if (path.endsWith('/support/tickets/t-1/attachments') && req.method() === 'POST') {
        attachmentUploads++;
        return route.fulfill({ json: { id: 'att-1', mime_type: 'image/png', size_bytes: PNG_1X1.length, created_at: new Date().toISOString() } });
      }
      if (path.endsWith('/support/attachments/att-1') && req.method() === 'GET') {
        return route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();

    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await expect(panel).toBeVisible();
    await expect(panel.getByText('Diagnóstico em tempo real')).toBeVisible();
    await expect(panel.getByText('Simulador conectado')).toBeVisible();
    const metrics = panel.getByRole('region', { name: 'Métricas da conexão' });
    await expect(metrics).toContainText('60');
    await expect(metrics).toContainText('6000 kbps');
    await expect(metrics).toContainText('25 ms');
    await expect(metrics).toContainText('3 ms');
    await expect(metrics).toContainText('0%');

    // Aguarda a medição inicial concluir (compatível com StrictMode) antes de ativar a trava do ping.
    const refreshPingBtn = panel.getByRole('button', { name: 'Atualizar' });
    await expect(panel.getByText(/latência \d+ ms/)).toBeVisible();
    await expect(refreshPingBtn).toBeEnabled();

    const pingsBeforeClick = pingCount;
    holdPing = true;
    await refreshPingBtn.click();
    const measuringBtn = panel.getByRole('button', { name: 'Medindo…' });
    await expect(measuringBtn).toBeDisabled();
    await expect.poll(() => pingCount).toBe(pingsBeforeClick + 1);
    // Tenta clicar novamente enquanto mede para validar bloqueio contra disparo duplo.
    await measuringBtn.click({ force: true });
    expect(pingCount).toBe(pingsBeforeClick + 1);

    holdPing = false;
    pingRelease();
    await expect(panel.getByRole('button', { name: 'Atualizar' })).toBeEnabled();
    expect(pingCount).toBe(pingsBeforeClick + 1);

    await panel.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();
    await expect(panel.getByText('Dados técnicos enviados automaticamente (obrigatório nesta sessão)')).toBeVisible();

    await panel.getByLabel('Mensagem ao suporte').fill('Imagem travando muito');
    await panel.locator('input[type="file"]').setInputFiles({
      name: 'print.png',
      mimeType: 'image/png',
      buffer: PNG_1X1,
    });
    await expect(panel.getByText('print.png')).toBeVisible();

    await panel.getByRole('button', { name: 'Enviar' }).click();
    await expect.poll(() => attachmentUploads).toBe(1);
    expect(createdPayload).not.toBeNull();
    expect(createdPayload!.category).toBe('sessao');
    expect(createdPayload!.reservation_id).toBe(RES_ID);
    expect(createdPayload!.message).toBe('Imagem travando muito');

    const techCtx = createdPayload!.technical_context as Record<string, unknown>;
    expect(techCtx).toMatchObject({
      session_id: SESSION_ID,
      reservation_id: RES_ID,
      console_name: 'PS5-01',
      game: 'GTA VI',
      input_device: 'gamepad',
      simulated: true,
      console_connection_state: 'connected',
      net_ping_ms: expect.any(Number),
      client: {
        browser_family: expect.any(String),
        os_family: expect.any(String),
      },
      diagnostic: {
        summary: expect.any(String),
        axes: {
          rede: expect.any(Object),
          video: expect.any(Object),
          audio: expect.any(Object),
          controles: expect.any(Object),
          console: expect.any(Object),
        },
      },
    });
    const serializedCtx = JSON.stringify(techCtx);
    expect(serializedCtx).not.toContain('tok-123');
    expect(serializedCtx).not.toContain('conn-123');
    expect(serializedCtx).not.toContain('input_token');

    await expect(panel.getByText('Imagem travando muito')).toBeVisible();
    await expect(metrics).toContainText('6000 kbps');
    await expect(metrics).toContainText('25 ms');
    const attachImg = panel.getByRole('img', { name: 'Anexo 1' });
    await expect(attachImg).toBeVisible();
    await expect.poll(() => attachImg.evaluate((el) => el instanceof HTMLImageElement && el.complete && el.naturalWidth > 0)).toBe(true);
  });

  test('valida mensagem curta, tipo/tamanho/limite de anexos e erro de envio', async ({ page }) => {
    let attachmentUploads = 0;

    await page.addInitScript((sid) => {
      window.sessionStorage.setItem(`lp_input_${sid}`, 'tok-123');
      window.sessionStorage.setItem(`lp_conn_${sid}`, 'conn-123');
    }, SESSION_ID);

    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: makeUser() } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: makeActiveSession() });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path.endsWith('/support/tickets') && req.method() === 'GET') return route.fulfill({ json: [] });
      if (path.endsWith('/support/tickets') && req.method() === 'POST') {
        return route.fulfill({ status: 500, json: { detail: 'Falha ao abrir chamado.' } });
      }
      if (path.includes('/support/tickets/') && path.endsWith('/attachments') && req.method() === 'POST') {
        attachmentUploads++;
        return route.fulfill({ json: { id: 'att-unexpected' } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();
    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await panel.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();

    await panel.getByLabel('Mensagem ao suporte').fill('ab');
    await panel.getByRole('button', { name: 'Enviar' }).click();
    await expect(page.getByText('Descreva o problema (mínimo 3 caracteres).')).toBeVisible();

    const fileInput = panel.locator('input[type="file"]');
    await fileInput.setInputFiles({ name: 'log.txt', mimeType: 'text/plain', buffer: Buffer.from('abc') });
    await expect(page.getByText('Envie apenas imagens PNG, JPEG ou WebP.')).toBeVisible();

    await fileInput.setInputFiles({
      name: 'grande.png',
      mimeType: 'image/png',
      buffer: Buffer.alloc(1024 * 1024 + 10, 1),
    });
    await expect(page.getByText(/passa de 1 MB/)).toBeVisible();

    await fileInput.setInputFiles([
      { name: '1.png', mimeType: 'image/png', buffer: PNG_1X1 },
      { name: '2.png', mimeType: 'image/png', buffer: PNG_1X1 },
      { name: '3.png', mimeType: 'image/png', buffer: PNG_1X1 },
      { name: '4.png', mimeType: 'image/png', buffer: PNG_1X1 },
    ]);
    await expect(page.getByText('Você pode enviar no máximo 3 imagens por chamado.')).toBeVisible();
    await expect(panel.getByText('1.png')).toBeVisible();
    await expect(panel.getByText('2.png')).toBeVisible();
    await expect(panel.getByText('3.png')).toBeVisible();
    await expect(panel.getByText('4.png')).toHaveCount(0);

    await panel.getByLabel('Mensagem ao suporte').fill('Erro no envio do chamado');
    await panel.getByRole('button', { name: 'Enviar' }).click();
    await expect(page.getByText('Falha ao abrir chamado.')).toBeVisible();
    await expect(panel.getByLabel('Mensagem ao suporte')).toHaveValue('Erro no envio do chamado');
    expect(attachmentUploads).toBe(0);
    await expect(panel.getByText('1.png')).toBeVisible();
    await expect(panel.getByText('2.png')).toBeVisible();
    await expect(panel.getByText('3.png')).toBeVisible();
  });

  test('mobile 390px sem overflow e aviso quando anexos estão desativados', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript((sid) => {
      window.sessionStorage.setItem(`lp_input_${sid}`, 'tok-123');
      window.sessionStorage.setItem(`lp_conn_${sid}`, 'conn-123');
    }, SESSION_ID);

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: makeUser() } });
      if (path.endsWith('/features')) return route.fulfill({ json: { ...FEATURES, support_attachments_enabled: false } });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: makeActiveSession() });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path.endsWith('/support/tickets')) return route.fulfill({ json: [] });
      return route.fulfill({ json: [] });
    });

    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();
    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await panel.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();

    await expect(panel.getByText('Anexos de imagem estão desativados no momento.')).toBeVisible();
    const pageNoOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
    expect(pageNoOverflow).toBe(true);
    const panelNoOverflow = await panel.evaluate((el) => el.scrollWidth <= el.clientWidth);
    expect(panelNoOverflow).toBe(true);

    await panel.getByRole('button', { name: 'Fechar suporte' }).click();
    await expect(panel).toHaveCount(0);
  });
});
