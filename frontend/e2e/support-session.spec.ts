import { expect, test, type Page } from '@playwright/test';

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
  'base64',
);

async function setupSessionPage(page: Page) {
  let createdPayload: Record<string, unknown> | null = null;
  let attachmentUploads = 0;
  let sessionEnded = false;
  let sessionDisconnected = false;

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/me/session')) {
      return route.fulfill({
        json: { authenticated: true, user: { id: 'u-1', username: 'jogador1', roles: ['client'], mfa_enabled: false } },
      });
    }
    if (path.endsWith('/features')) {
      return route.fulfill({
        json: {
          sales_paused: false,
          sales_paused_reason: '',
          signup_enabled: true,
          google_login_enabled: true,
          queue_mode_enabled: true,
          scheduled_mode_enabled: true,
          coupons_enabled: true,
          keyboard_mouse_enabled: true,
          controls_menu_enabled: true,
          public_streams_enabled: true,
          support_tickets_enabled: true,
          support_attachments_enabled: true,
          share_button_enabled: false,
          disabled_platforms: [],
        },
      });
    }
    if (path === '/api/net/ping') {
      return route.fulfill({ status: 204, body: '' });
    }
    if (path === '/api/sessions/sessao-1') {
      return route.fulfill({
        json: {
          id: 'sessao-1',
          status: 'active',
          game: 'GTA VI',
          slug: 'gta-vi',
          console: 'PS5 nº 01',
          reservation_id: 'res-1',
          contract_ends_at: new Date(Date.now() + 25 * 60000).toISOString(),
          server_time: new Date().toISOString(),
          remaining_seconds: 1500,
          input_device: 'gamepad',
          simulated: true,
          metrics: null,
          end_reason: null,
          console_connection: { state: 'connected', since: null, deadline: null, video_generation: 0, uncredited_seconds: 0, recovery_available: false },
        },
      });
    }
    if (path === '/api/sessions/sessao-1/end') {
      sessionEnded = true;
      return route.fulfill({ json: { ok: true } });
    }
    if (path === '/api/sessions/sessao-1/disconnect') {
      sessionDisconnected = true;
      return route.fulfill({ json: { ok: true } });
    }
    if (path === '/api/support/tickets' && req.method() === 'GET') {
      return route.fulfill({
        json: createdPayload ? [{ id: 'tick-1', subject: 'Sessão: GTA VI em PS5 nº 01', status: 'open', reservation_id: 'res-1' }] : [],
      });
    }
    if (path === '/api/support/tickets' && req.method() === 'POST') {
      createdPayload = req.postDataJSON() as Record<string, unknown>;
      return route.fulfill({ status: 201, json: { id: 'tick-1', subject: createdPayload.subject, status: 'open' } });
    }
    if (path === '/api/support/tickets/tick-1' && req.method() === 'GET') {
      return route.fulfill({
        json: {
          id: 'tick-1',
          subject: 'Sessão: GTA VI em PS5 nº 01',
          status: 'open',
          reservation_id: 'res-1',
          messages: [{ id: 'm-1', body: 'Imagem travando muito.', is_staff: false, author: 'jogador1', created_at: new Date().toISOString() }],
          attachments: attachmentUploads > 0 ? [{ id: 'att-1', mime_type: 'image/png', size_bytes: PNG_1X1.length, created_at: new Date().toISOString() }] : [],
        },
      });
    }
    if (path === '/api/support/tickets/tick-1/attachments' && req.method() === 'POST') {
      attachmentUploads += 1;
      return route.fulfill({ status: 201, json: { id: 'att-1', mime_type: 'image/png', size_bytes: PNG_1X1.length, created_at: new Date().toISOString() } });
    }
    if (path === '/api/support/attachments/att-1') {
      return route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/jogar/sessao-1');
  return {
    createdPayload: () => createdPayload,
    attachmentUploads: () => attachmentUploads,
    sessionEnded: () => sessionEnded,
    sessionDisconnected: () => sessionDisconnected,
  };
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('diagnóstico em sessão, aviso de dados técnicos e envio de anexo sem encerrar sessão', async ({ page }) => {
      const state = await setupSessionPage(page);

      await page.getByRole('button', { name: /Suporte/ }).click();
      const dialog = page.getByRole('dialog', { name: 'Suporte durante a partida' });
      await expect(dialog).toBeVisible();

      const diag = dialog.getByRole('region', { name: 'Diagnóstico da sessão' }).or(dialog.locator('section[aria-label="Diagnóstico da sessão"]'));
      await expect(diag.getByText('Rede', { exact: true })).toBeVisible();
      await expect(diag.getByText('Vídeo', { exact: true })).toBeVisible();
      await expect(diag.getByText('Áudio', { exact: true })).toBeVisible();
      await expect(diag.getByText('Controles', { exact: true })).toBeVisible();
      await expect(diag.getByText('Console', { exact: true })).toBeVisible();
      await expect(diag.getByText('não disponível').first()).toBeVisible();

      const overflow = await dialog.evaluate((el) => el.scrollWidth > el.clientWidth);
      expect(overflow).toBe(false);

      await dialog.getByRole('button', { name: 'Ainda com problema? Abrir chamado' }).click();
      await expect(dialog.getByText('Dados técnicos enviados automaticamente (obrigatório nesta sessão)')).toBeVisible();

      await dialog.getByLabel('Mensagem ao suporte').fill('Imagem travando muito.');
      await dialog.locator('input[type="file"]').setInputFiles({
        name: 'captura.png',
        mimeType: 'image/png',
        buffer: PNG_1X1,
      });
      await dialog.getByRole('button', { name: 'Enviar' }).click();

      await expect(dialog.getByText('Imagem travando muito.')).toBeVisible();
      await expect(dialog.getByRole('img', { name: 'Anexo 1' })).toBeVisible();

      const sent = state.createdPayload();
      expect(sent).not.toBeNull();
      expect(sent!.reservation_id).toBe('res-1');
      expect(sent!.technical_context).toBeTruthy();
      expect(JSON.stringify(sent!.technical_context)).not.toContain('input_token');
      expect(state.attachmentUploads()).toBe(1);
      expect(state.sessionEnded()).toBe(false);
      expect(state.sessionDisconnected()).toBe(false);
    });
  });
}
