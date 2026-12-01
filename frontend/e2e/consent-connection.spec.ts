import { expect, test, type Page } from '@playwright/test';

const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile', width: 390, height: 844 },
];

const RESERVATION_ID = '00000000-0000-0000-0000-000000000001';

async function mockApi(page: Page) {
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    let json: unknown = [];

    if (path.endsWith('/me/session')) {
      json = {
        authenticated: true,
        user: {
          id: 'u1',
          full_name: 'Jogador Teste',
          username: 'jogador1',
          email: 'jogador1@teste.com',
          status: 'active',
          avatar_url: null,
          email_verified: true,
          roles: ['client'],
          mfa_enabled: false,
          mfa_verified: false,
          has_password: true,
          unread_notifications: 0,
          marketing_opt_in: false,
          created_at: new Date().toISOString(),
        },
      };
    } else if (path === '/api/features') {
      json = {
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
        share_button_enabled: false,
        card_payments_enabled: false,
        disabled_platforms: [],
        min_download_mbps: 50,
      };
    } else if (path === '/api/policies/cancellation') {
      json = {
        title: 'Política de cancelamento e reembolso',
        version: '0.1-rascunho-conexao',
        published_at: new Date().toISOString(),
        requires_legal_review: true,
        body: '## 9. Requisitos de conexão\n\nVelocidade mínima recomendada de 50 Mbps.\n\nO pagamento não é bloqueado por causa da conexão.',
      };
    } else if (path === `/api/reservations/${RESERVATION_ID}`) {
      json = {
        id: RESERVATION_ID,
        code: 'LP-TESTE1',
        status: 'pending_payment',
        mode: 'queue',
        minutes: 10,
        starts_at: new Date(Date.now() + 3600_000).toISOString(),
        ends_at: new Date(Date.now() + 4200_000).toISOString(),
        hold_expires_at: new Date(Date.now() + 300_000).toISOString(),
        price_cents: 3000,
        discount_cents: 0,
        total_cents: 3000,
        cancel_reason: null,
        resolution_notes: null,
        created_at: new Date().toISOString(),
        server_time: new Date().toISOString(),
        game: { title: 'GTA VI', slug: 'gta-vi', cover_url: null },
        console_name: 'PS5 nº 01',
        queue: null,
        session: null,
        payment: null,
        cancellation_request: null,
      };
    } else if (path === `/api/reservations/${RESERVATION_ID}/checkout` && req.method() === 'POST') {
      json = {
        payment_id: 'p1',
        checkout_url: `/sessoes/${RESERVATION_ID}`,
        provider: 'simulated',
        simulated: true,
      };
    }

    await route.fulfill({ json });
  });
}

for (const vp of VIEWPORTS) {
  test.describe(`Consentimento e requisitos de conexão (${vp.name})`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test('política exibe mínimo de 50 Mbps sem estourar largura', async ({ page }) => {
      await mockApi(page);
      await page.goto('/politica-cancelamento');
      await expect(page.getByText('50 Mbps')).toBeVisible();
      await expect(page.getByText(/O pagamento não é bloqueado por causa da conexão/i)).toBeVisible();

      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      expect(overflow).toBeFalsy();
    });

    test('checkout exige ciência dos requisitos de conexão para liberar pagamento', async ({ page }) => {
      await mockApi(page);
      await page.goto(`/checkout/${RESERVATION_ID}`);
      await expect(page.getByRole('heading', { name: 'Requisitos mínimos de conexão' })).toBeVisible();
      await expect(page.getByText('50 Mbps', { exact: false }).first()).toBeVisible();

      const payBtn = page.getByRole('button', { name: /Pagar com Pix/i });
      await expect(payBtn).toBeDisabled();

      const checkbox = page.getByRole('checkbox');
      await checkbox.check();
      await expect(payBtn).toBeEnabled();

      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      expect(overflow).toBeFalsy();

      const checkoutReq = page.waitForRequest(
        (req) => new URL(req.url()).pathname === `/api/reservations/${RESERVATION_ID}/checkout` && req.method() === 'POST',
      );
      await payBtn.click();
      const req = await checkoutReq;
      expect(req.postDataJSON()).toMatchObject({ method: 'pix', accept_policy: true });
    });
  });
}
