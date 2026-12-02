import { expect, test } from '@playwright/test';

const SESSION_ID = 'sess-1';
const RES_ID = 'res-1';

const USER = {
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
  created_at: '2026-11-01T00:00:00Z',
};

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

const ACTIVE_SESSION = {
  id: SESSION_ID,
  status: 'active',
  game: 'GTA VI',
  slug: 'gta-vi',
  console: 'PS5-01',
  reservation_id: RES_ID,
  contract_ends_at: '2026-12-01T16:00:00Z',
  server_time: '2026-12-01T15:30:00Z',
  remaining_seconds: 1800,
  input_device: 'gamepad',
  simulated: true,
  metrics: { fps: 60, rtt_ms: 25, jitter_ms: 3, bitrate_kbps: 6000, packet_loss_pct: 0 },
  end_reason: null,
  console_connection: { state: 'connected', since: null, deadline: null, video_generation: 0, uncredited_seconds: 0, recovery_available: false },
};

test.describe('SupportPanel e diagnóstico da sessão', () => {
  test('exibe diagnóstico, evita clique repetido no ping e envia chamado com contexto técnico e anexo', async ({ page }) => {
    let pingRelease!: () => void;
    let pingGate = new Promise<void>((r) => {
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
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: USER } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: ACTIVE_SESSION });
      if (path.endsWith('/net/ping')) {
        pingCount++;
        if (pingCount >= 2) await pingGate;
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
            messages: [{ id: 'm-1', body: 'Imagem travando muito', is_staff: false, author: 'Jogador', created_at: '2026-12-01T15:31:00Z' }],
            attachments: [{ id: 'att-1', mime_type: 'image/png', size_bytes: 2048, created_at: '2026-12-01T15:31:00Z' }],
          },
        });
      }
      if (path.endsWith('/support/tickets/t-1/attachments') && req.method() === 'POST') {
        attachmentUploads++;
        return route.fulfill({ json: { id: 'att-1' } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();

    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await expect(panel).toBeVisible();
    await expect(panel.getByText('Diagnóstico em tempo real')).toBeVisible();
    await expect(panel.getByText('Simulador conectado')).toBeVisible();

    const refreshPingBtn = panel.getByRole('button', { name: 'Atualizar' });
    await refreshPingBtn.click();
    await expect(panel.getByRole('button', { name: 'Medindo…' })).toBeDisabled();
    pingRelease();
    await expect(panel.getByRole('button', { name: 'Atualizar' })).toBeEnabled();
    expect(pingCount).toBe(2);

    await panel.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();
    await expect(panel.getByText('Dados técnicos enviados automaticamente (obrigatório nesta sessão)')).toBeVisible();

    await panel.getByLabel('Mensagem ao suporte').fill('Imagem travando muito');
    await panel.locator('input[type="file"]').setInputFiles({
      name: 'print.png',
      mimeType: 'image/png',
      buffer: Buffer.from('fake-png-content'),
    });
    await expect(panel.getByText('print.png')).toBeVisible();

    await panel.getByRole('button', { name: 'Enviar' }).click();
    await expect.poll(() => attachmentUploads).toBe(1);
    expect(createdPayload).not.toBeNull();
    expect(createdPayload!.category).toBe('sessao');
    expect(createdPayload!.technical_context).toBeTruthy();
    await expect(panel.getByText('Imagem travando muito')).toBeVisible();
  });

  test('valida mensagem curta, tipo/tamanho/limite de anexos e erro de envio', async ({ page }) => {
    await page.addInitScript((sid) => {
      window.sessionStorage.setItem(`lp_input_${sid}`, 'tok-123');
      window.sessionStorage.setItem(`lp_conn_${sid}`, 'conn-123');
    }, SESSION_ID);

    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: USER } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: ACTIVE_SESSION });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path.endsWith('/support/tickets') && req.method() === 'GET') return route.fulfill({ json: [] });
      if (path.endsWith('/support/tickets') && req.method() === 'POST') {
        return route.fulfill({ status: 500, json: { detail: 'Falha ao abrir chamado.' } });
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
      { name: '1.png', mimeType: 'image/png', buffer: Buffer.from('1') },
      { name: '2.png', mimeType: 'image/png', buffer: Buffer.from('2') },
      { name: '3.png', mimeType: 'image/png', buffer: Buffer.from('3') },
      { name: '4.png', mimeType: 'image/png', buffer: Buffer.from('4') },
    ]);
    await expect(page.getByText('Você pode enviar no máximo 3 imagens por chamado.')).toBeVisible();

    await panel.getByLabel('Mensagem ao suporte').fill('Erro no envio do chamado');
    await panel.getByRole('button', { name: 'Enviar' }).click();
    await expect(page.getByText('Falha ao abrir chamado.')).toBeVisible();
    await expect(panel.getByLabel('Mensagem ao suporte')).toHaveValue('Erro no envio do chamado');
  });

  test('mobile 390px sem overflow e aviso quando anexos estão desativados', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript((sid) => {
      window.sessionStorage.setItem(`lp_input_${sid}`, 'tok-123');
      window.sessionStorage.setItem(`lp_conn_${sid}`, 'conn-123');
    }, SESSION_ID);

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: USER } });
      if (path.endsWith('/features')) return route.fulfill({ json: { ...FEATURES, support_attachments_enabled: false } });
      if (path.endsWith(`/sessions/${SESSION_ID}`)) return route.fulfill({ json: ACTIVE_SESSION });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path.endsWith('/support/tickets')) return route.fulfill({ json: [] });
      return route.fulfill({ json: [] });
    });

    await page.goto(`/jogar/${SESSION_ID}`);
    await page.getByRole('button', { name: 'Suporte' }).click();
    const panel = page.getByRole('dialog', { name: 'Suporte durante a partida' });
    await panel.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();

    await expect(panel.getByText('Anexos de imagem estão desativados no momento.')).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
    expect(overflow).toBe(true);

    await panel.getByRole('button', { name: 'Fechar suporte' }).click();
    await expect(panel).toHaveCount(0);
  });
});
