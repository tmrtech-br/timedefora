import { expect, test, type Page } from '@playwright/test';

const BASE_URL = process.env.E2E_BASE_URL || 'http://localhost:3000';

function isLocalBaseUrl(rawUrl: string): boolean {
  try {
    const { hostname } = new URL(rawUrl);
    return hostname === 'localhost' || hostname === '127.0.0.1' || hostname === '::1' || hostname === '[::1]';
  } catch {
    return false;
  }
}

test.skip(
  !isLocalBaseUrl(BASE_URL),
  `Suíte de fluxos simulados executa apenas em localhost (E2E_BASE_URL=${BASE_URL}).`,
);

const NOW = '2026-12-01T15:00:00Z';
const GAME_SLUG = 'gta-vi';
const RES_ID = '22222222-2222-2222-2222-222222222222';

const SESSION = {
  authenticated: true,
  user: {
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
  },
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
  share_button_enabled: false,
  card_payments_enabled: false,
  disabled_platforms: [],
  min_download_mbps: 50,
  max_rtt_ms: 100,
  max_jitter_ms: 30,
  max_packet_loss_pct: 2,
};

function makeGameDetail(cancellationAccepted: boolean) {
  return {
    id: 'g-1',
    slug: GAME_SLUG,
    title: 'GTA VI',
    short_description: 'Jogo simulado para regressão.',
    description: 'Descrição simulada.',
    cover_url: null,
    banner_url: null,
    platforms: [{ code: 'ps5', name: 'PS5' }],
    genres: ['Ação'],
    status: 'available',
    status_label: 'Disponível',
    queue_size: 0,
    estimated_wait_minutes: 0,
    starting_price_cents: 500,
    coming_soon: false,
    is_demo: false,
    is_favorite: false,
    commercially_licensed: true,
    rate_cents_per_minute: 50,
    age_rating: '18',
    requirements: '50 Mbps recomendados',
    min_minutes: 10,
    max_minutes: 120,
    packages: [{ minutes: 30, price_cents: 1500, promotion: false }],
    availability: {
      server_time: NOW,
      notice: 'Disponibilidade simulada.',
      consoles: [
        {
          console_id: 'c-1',
          console_name: 'PS5-01',
          owner_label: null,
          messages: [],
          queue_size: 0,
          playing_now: null,
          current_window: {
            starts_at: '2026-12-01T15:00:00Z',
            ends_at: '2026-12-01T20:00:00Z',
            remaining_minutes: 300,
          },
          next_window: null,
          scheduled_windows: [
            { starts_at: '2026-12-01T15:00:00Z', ends_at: '2026-12-01T20:00:00Z' },
          ],
          last_free_minutes: 300,
          queue_max_minutes: 120,
          packages: [
            {
              minutes: 30,
              price_cents: 1500,
              fits: true,
              estimated_start_at: '2026-12-01T15:10:00Z',
              estimated_end_at: '2026-12-01T15:40:00Z',
            },
          ],
          queue: [],
        },
      ],
    },
    public_stream: null,
    cancellation_policy: {
      title: 'Política de cancelamento e reembolso',
      version: 'reg-v1',
      body: 'Resumo da política.\n## 1. Reembolso\nCancelamento integral com antecedência.',
    },
    cancellation_accepted: cancellationAccepted,
  };
}

function makeReservation(status: 'pending_payment' | 'confirmed') {
  return {
    id: RES_ID,
    code: 'RES-REG1',
    status,
    mode: 'scheduled',
    minutes: 30,
    starts_at: '2026-12-01T15:10:00Z',
    ends_at: '2026-12-01T15:40:00Z',
    price_cents: 1500,
    discount_cents: 0,
    total_cents: 1500,
    hold_expires_at: '2026-12-01T15:05:00Z',
    created_at: '2026-12-01T14:59:00Z',
    cancel_reason: null,
    resolution_notes: null,
    server_time: NOW,
    game: { title: 'GTA VI', slug: GAME_SLUG, cover_url: null },
    console_name: 'PS5-01',
    queue: null,
    session: null,
    payment: null,
    cancellation_request: null,
    seconds_to_start: 600,
    can_join: false,
    allocation_policy: 'Intervalo exclusivo.',
    console_ready: false,
    preparation: { status: 'waiting', message: '' },
    recovery: null,
    connection_policy: {
      title: 'Requisitos de conexão e pagamento',
      version: 'reg-conn-v1',
      body: 'Requisitos.\n## 1. Conexão\nDownload de 50 Mbps, até 100 ms de resposta e até 30 ms de variação.',
    },
  };
}

async function mockFastCloudflareDownload(page: Page) {
  await page.addInitScript(() => {
    const origFetch = window.fetch.bind(window);
    window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (!url.startsWith('https://speed.cloudflare.com/__down')) {
        return origFetch(input, init);
      }
      const parsed = new URL(url);
      if (parsed.searchParams.get('bytes') === '0') {
        return new Promise<Response>((resolve) => {
          window.setTimeout(() => resolve(new Response(new ArrayBuffer(0), { status: 200 })), 10);
        });
      }
      const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);
      let timerId: number | undefined;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          let sent = 0;
          const cleanup = () => {
            if (timerId !== undefined) {
              window.clearInterval(timerId);
              timerId = undefined;
            }
          };
          signal?.addEventListener(
            'abort',
            () => {
              cleanup();
              try {
                controller.error(new DOMException('Aborted', 'AbortError'));
              } catch {
                // stream já encerrado
              }
            },
            { once: true },
          );
          timerId = window.setInterval(() => {
            if (signal?.aborted) return;
            controller.enqueue(new Uint8Array(250_000));
            sent += 1;
            if (sent >= 30) {
              cleanup();
              controller.close();
            }
          }, 100);
        },
        cancel() {
          if (timerId !== undefined) {
            window.clearInterval(timerId);
            timerId = undefined;
          }
        },
      });
      return Promise.resolve(new Response(stream, { status: 200 }));
    };
  });
}

test.describe('Fluxos simulados · aceite da política na página do jogo', () => {
  async function setupGameMocks(page: Page, cancellationAccepted: boolean) {
    const reservationPayloads: Array<Record<string, unknown>> = [];

    await page.route('**/api/**', async (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      const method = route.request().method().toUpperCase();

      if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/health')) return route.fulfill({ json: { payment_provider: 'mercadopago', payments_simulated: true } });
      if (path === `/api/catalog/games/${GAME_SLUG}`) {
        return route.fulfill({ json: makeGameDetail(cancellationAccepted) });
      }
      if (path === `/api/catalog/games/${GAME_SLUG}/quote`) {
        return route.fulfill({
          json: {
            available: true,
            console_name: 'PS5-01',
            starts_at: '2026-12-01T15:10:00Z',
            ends_at: '2026-12-01T15:40:00Z',
            price_cents: 1500,
            timezone: 'America/Fortaleza',
          },
        });
      }
      if (path === '/api/reservations' && method === 'POST') {
        reservationPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
        return route.fulfill({ json: makeReservation('pending_payment') });
      }
      if (path === `/api/reservations/${RES_ID}`) {
        return route.fulfill({ json: makeReservation('pending_payment') });
      }
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path === `/api/reservations/${RES_ID}/network-test`) return route.fulfill({ json: { ok: true } });
      return route.fulfill({ json: [] });
    });

    return { reservationPayloads: () => reservationPayloads };
  }

  async function selectQueue30Minutes(page: Page) {
    await page.goto(`/jogos/${GAME_SLUG}`);
    await expect(page.getByRole('heading', { level: 1, name: 'GTA VI' })).toBeVisible();
    await page.getByRole('radio', { name: /Informar minutos/i }).check();
    await page.getByLabel(/Quantidade de minutos/i).fill('30');
    const reserveButton = page.getByRole('button', { name: 'Reservar e ir para o pagamento' });
    await expect(reserveButton).toBeEnabled();
    return reserveButton;
  }

  test('pede aceite da política quando cancellation_accepted é false', async ({ page }) => {
    const mocks = await setupGameMocks(page, false);
    const reserveButton = await selectQueue30Minutes(page);

    await reserveButton.click();

    const dialog = page.getByRole('dialog', { name: /Política de cancelamento e reembolso/i });
    await expect(dialog).toBeVisible();
    expect(mocks.reservationPayloads()).toHaveLength(0);

    const policyRegion = dialog.getByRole('region', { name: /Política de cancelamento e reembolso/i });
    await policyRegion.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
      el.dispatchEvent(new Event('scroll'));
    });

    const acceptSwitch = dialog.getByRole('switch', { name: /Li e aceito a política/i });
    await expect(acceptSwitch).toBeEnabled();
    await acceptSwitch.check();

    await dialog.getByRole('button', { name: 'Reservar e ir para o pagamento' }).click();
    await expect(page).toHaveURL(new RegExp(`/checkout/${RES_ID}`));
    expect(mocks.reservationPayloads()).toHaveLength(1);
    expect(mocks.reservationPayloads()[0]).toMatchObject({
      game_id: 'g-1',
      minutes: 30,
      mode: 'queue',
      accept_policy: true,
    });
  });

  test('não reabre a política quando cancellation_accepted é true', async ({ page }) => {
    const mocks = await setupGameMocks(page, true);
    const reserveButton = await selectQueue30Minutes(page);

    await reserveButton.click();

    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/checkout/${RES_ID}`));
    expect(mocks.reservationPayloads()).toHaveLength(1);
    expect(mocks.reservationPayloads()[0]).toMatchObject({
      game_id: 'g-1',
      minutes: 30,
      mode: 'queue',
      accept_policy: true,
    });
  });
});

test.describe('Fluxos simulados · pagamento sem janela com teste automático', () => {
  test('executa teste automático e envia consentimento sem abrir janela ao pagar', async ({ page }) => {
    const savedTests: Array<Record<string, unknown>> = [];
    const checkoutPayloads: Array<Record<string, unknown>> = [];

    await mockFastCloudflareDownload(page);
    await page.route('**/api/**', async (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname;

      if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/health')) return route.fulfill({ json: { payment_provider: 'mercadopago', payments_simulated: true } });
      if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
      if (path === `/api/reservations/${RES_ID}`) {
        return route.fulfill({ json: makeReservation('pending_payment') });
      }
      if (path === `/api/reservations/${RES_ID}/network-test`) {
        savedTests.push(route.request().postDataJSON() as Record<string, unknown>);
        return route.fulfill({ json: { ok: true } });
      }
      if (path === `/api/reservations/${RES_ID}/checkout`) {
        checkoutPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
        return route.fulfill({ json: { checkout_url: `/sessoes/${RES_ID}` } });
      }
      if (path === `/api/reservations/${RES_ID}/waiting-room`) {
        return route.fulfill({ json: makeReservation('confirmed') });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(`/checkout/${RES_ID}`);
    await expect(page.getByRole('heading', { level: 1, name: 'Pagamento' })).toBeVisible();
    await expect(page.getByText('Ótima para jogar')).toBeVisible({ timeout: 15_000 });
    await expect.poll(() => savedTests.length).toBeGreaterThanOrEqual(1);

    await expect(page.getByText(/Ao pagar, você aceita/)).toBeVisible();
    await page.getByText('Requisitos de conexão e pagamento').click();
    await expect(page.getByText(/Download de 50 Mbps/)).toBeVisible();

    await page.getByRole('button', { name: 'Pagar com Pix' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));

    expect(checkoutPayloads).toHaveLength(1);
    expect(checkoutPayloads[0]).toMatchObject({
      method: 'pix',
      connection_consent: {
        accepted: true,
        version: 'reg-conn-v1',
        connection_test: {
          status: 'good',
          source: 'checkout',
        },
      },
    });
  });
});

test.describe('Fluxos simulados · tela de cadastro (botão e chaves obrigatórias)', () => {
  test('exige senha forte, confirmação e as duas chaves obrigatórias antes de cadastrar', async ({ page }) => {
    const registerPayloads: Array<Record<string, unknown>> = [];

    await page.route('**/api/**', async (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      const method = route.request().method().toUpperCase();

      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: false } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/health')) return route.fulfill({ json: { payment_provider: 'mercadopago', payments_simulated: true } });
      if (path.endsWith('/auth/register') && method === 'POST') {
        registerPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
        return route.fulfill({ json: { ok: true } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto('/cadastrar');
    await expect(page.getByRole('heading', { level: 1, name: 'Criar conta' })).toBeVisible();

    const submitButton = page.getByRole('button', { name: 'Cadastrar', exact: true });
    const termsSwitch = page.getByRole('switch', { name: /termos de uso/i });
    const privacySwitch = page.getByRole('switch', { name: /política de privacidade/i });

    await expect(submitButton).toBeDisabled();
    await expect(termsSwitch).not.toBeChecked();
    await expect(privacySwitch).not.toBeChecked();

    await page.getByLabel('Nome completo').fill('Maria Jogadora');
    await page.getByLabel('Nome de usuário público').fill('maria_jogadora');
    await page.getByRole('textbox', { name: /^E-mail/ }).fill('maria@exemplo.com');
    await page.getByLabel(/^Senha( \*)?$/).fill('SenhaForte!2026');
    await page.getByLabel(/^Confirmar senha( \*)?$/).fill('SenhaDiferente!2026');

    await expect(page.getByText('As senhas ainda não conferem.')).toBeVisible();
    await expect(submitButton).toBeDisabled();

    await page.getByLabel(/^Confirmar senha( \*)?$/).fill('SenhaForte!2026');
    await expect(page.getByText('As senhas conferem.')).toBeVisible();
    await expect(submitButton).toBeEnabled();

    await submitButton.click();
    await expect(page.getByText('Aceite os termos de uso e a política de privacidade para continuar.')).toBeVisible();
    expect(registerPayloads).toHaveLength(0);

    await termsSwitch.check();
    await submitButton.click();
    await expect(page.getByText('Aceite os termos de uso e a política de privacidade para continuar.')).toBeVisible();
    expect(registerPayloads).toHaveLength(0);

    await privacySwitch.check();
    await submitButton.click();
    await expect(page).toHaveURL(/\/verificar-email$/);

    expect(registerPayloads).toHaveLength(1);
    expect(registerPayloads[0]).toMatchObject({
      full_name: 'Maria Jogadora',
      username: 'maria_jogadora',
      email: 'maria@exemplo.com',
      accept_terms: true,
      accept_privacy: true,
      marketing_opt_in: false,
      owner_interest: false,
    });
  });
});
