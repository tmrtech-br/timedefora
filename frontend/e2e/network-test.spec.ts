import { expect, test, type Page } from '@playwright/test';
import { classifyDownload, windowedMbps, type DownloadChunk } from '../src/lib/networkMeasure';

const NOW = '2026-12-01T15:00:00Z';
const RES_ID = '11111111-1111-1111-1111-111111111111';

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

function makeReservation(status: 'pending_payment' | 'confirmed') {
  return {
    id: RES_ID,
    code: 'RES-M002',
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
    game: { title: 'GTA VI', slug: 'gta-vi', cover_url: null },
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
  };
}

const GOOD_CHUNK = Buffer.alloc(10_000_000, 120);
const STAGGER_MS = [10, 600, 850, 1100];

async function setupMocks(page: Page, mode: 'good' | 'poor' | 'inconclusive' | 'high_latency') {
  let savedTests = 0;
  const postedPayloads: Array<Record<string, unknown>> = [];
  let checkoutCalls = 0;
  let pingCount = 0;
  let downloadCount = 0;
  let pingsInFlight = 0;
  let parallelMeasurement = false;

  if (mode === 'poor') {
    await page.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.startsWith('https://speed.cloudflare.com/')) return origFetch(input, init);
        const chunk = new Uint8Array(50_000);
        let timer: number | undefined;
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(chunk);
            let sent = 1;
            timer = window.setInterval(() => {
              if (sent >= 18) {
                window.clearInterval(timer);
                try { controller.close(); } catch {}
                return;
              }
              sent++;
              try { controller.enqueue(chunk); } catch { window.clearInterval(timer); }
            }, 125);
            init?.signal?.addEventListener('abort', () => {
              window.clearInterval(timer);
              try { controller.error(new DOMException('Aborted', 'AbortError')); } catch {}
            });
          },
          cancel() {
            window.clearInterval(timer);
          },
        });
        return Promise.resolve(new Response(stream, { status: 200 }));
      };
    });
  }

  await page.route('https://speed.cloudflare.com/**', async (route) => {
    const slot = downloadCount % 4;
    downloadCount++;
    if (pingsInFlight > 0) parallelMeasurement = true;
    if (mode === 'inconclusive') return route.abort('failed');
    await new Promise((r) => setTimeout(r, STAGGER_MS[slot]));
    return route.fulfill({ status: 200, body: GOOD_CHUNK });
  });

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
    if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
    if (path.endsWith('/net/ping')) {
      pingCount++;
      pingsInFlight++;
      try {
        if (mode === 'inconclusive') return await route.abort('failed');
        if (mode === 'poor') await new Promise((r) => setTimeout(r, 120));
        if (mode === 'high_latency') await new Promise((r) => setTimeout(r, 130));
        return await route.fulfill({ status: 204 });
      } finally {
        pingsInFlight--;
      }
    }
    if (path === `/api/reservations/${RES_ID}`) return route.fulfill({ json: makeReservation('pending_payment') });
    if (path === `/api/reservations/${RES_ID}/waiting-room`) return route.fulfill({ json: makeReservation('confirmed') });
    if (path === `/api/reservations/${RES_ID}/network-test`) {
      savedTests++;
      postedPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({ json: { ok: true } });
    }
    if (path === `/api/reservations/${RES_ID}/checkout`) {
      checkoutCalls++;
      return route.fulfill({ json: { checkout_url: `/sessoes/${RES_ID}` } });
    }
    return route.fulfill({ json: [] });
  });

  return {
    savedTests: () => savedTests,
    postedPayloads: () => postedPayloads,
    checkoutCalls: () => checkoutCalls,
    pingCount: () => pingCount,
    downloadCount: () => downloadCount,
    parallelMeasurement: () => parallelMeasurement,
  };
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('resultado ótimo no checkout e sala de espera, com reteste manual', async ({ page }) => {
      const m = await setupMocks(page, 'good');
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByText('Ótima para jogar')).toBeVisible();
      await expect(page.getByText(/Perda de pacotes: não medida/)).toBeVisible();
      await expect(page.getByRole('button', { name: 'Testar de novo' })).toBeVisible();
      expect(m.savedTests()).toBeGreaterThanOrEqual(1);
      expect(m.parallelMeasurement()).toBe(false);

      const pingsAfterFirst = m.pingCount();
      const downloadsAfterFirst = m.downloadCount();
      expect(pingsAfterFirst).toBeGreaterThan(0);
      expect(downloadsAfterFirst).toBeGreaterThan(0);

      const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
      expect(overflow).toBe(true);

      await page.getByRole('button', { name: 'Testar de novo' }).click();
      await expect(page.getByText('Ótima para jogar')).toBeVisible();
      expect(m.savedTests()).toBeGreaterThanOrEqual(2);
      expect(m.pingCount()).toBeGreaterThan(pingsAfterFirst);
      expect(m.downloadCount()).toBeGreaterThan(downloadsAfterFirst);
      expect(m.parallelMeasurement()).toBe(false);

      const savedBeforeWaitingRoom = m.savedTests();
      const lastCheckoutPayload = m.postedPayloads().at(-1);
      const pingsBeforeWaitingRoom = m.pingCount();
      const downloadsBeforeWaitingRoom = m.downloadCount();

      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutCalls()).toBe(1);
      await expect(page.getByText('Ótima para jogar')).toBeVisible();
      await expect.poll(() => m.savedTests()).toBe(savedBeforeWaitingRoom + 1);
      expect(m.postedPayloads().at(-1)).toEqual({
        ...lastCheckoutPayload,
        source: 'waiting_room',
      });
      expect(m.pingCount()).toBe(pingsBeforeWaitingRoom);
      expect(m.downloadCount()).toBe(downloadsBeforeWaitingRoom);
    });

    test('ótimo com latência alta simulada não vira "poor"', async ({ page }) => {
      const m = await setupMocks(page, 'high_latency');
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByText('Download ok · tempo de resposta alto')).toBeVisible();
      await expect(page.getByText(/inclui o servidor/i)).toBeVisible();
      await expect(page.getByText('Abaixo do recomendado')).toHaveCount(0);

      const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
      await expect(payBtn).toBeEnabled();
      await payBtn.click();
      await expect(page.getByRole('dialog', { name: 'Conexão abaixo do recomendado' })).toHaveCount(0);
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutCalls()).toBe(1);
    });

    test('resultado ruim pede confirmação e nunca bloqueia o pagamento', async ({ page }) => {
      const m = await setupMocks(page, 'poor');
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByText('Abaixo do recomendado', { exact: true })).toBeVisible();

      const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
      await expect(payBtn).toBeEnabled();
      await payBtn.click();

      const dialog = page.getByRole('dialog', { name: 'Conexão abaixo do recomendado' });
      await expect(dialog).toBeVisible();
      await dialog.getByRole('button', { name: 'Voltar' }).click();
      expect(m.checkoutCalls()).toBe(0);

      await payBtn.click();
      await page.getByRole('button', { name: 'Continuar mesmo assim' }).click();
      expect(m.checkoutCalls()).toBe(1);
    });

    test('teste inconclusivo avisa impacto e permite compra direta', async ({ page }) => {
      const m = await setupMocks(page, 'inconclusive');
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByText('Teste inconclusivo')).toBeVisible();
      await expect(page.getByText(/não significa que sua internet esteja ruim/i)).toBeVisible();

      const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
      await expect(payBtn).toBeEnabled();
      await payBtn.click();
      expect(m.checkoutCalls()).toBe(1);
    });
  });
}

test.describe('cenários complementares de NetworkTest', () => {
  test('saveData ativado pula teste automático e permite disparo manual', async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'connection', {
        configurable: true,
        value: { saveData: true, effectiveType: '4g' },
      });
    });
    const m = await setupMocks(page, 'good');
    await page.goto(`/checkout/${RES_ID}`);

    const startBtn = page.getByRole('button', { name: 'Testar conexão' });
    await expect(startBtn).toBeVisible();
    await expect(startBtn).toBeEnabled();
    expect(m.pingCount()).toBe(0);
    expect(m.downloadCount()).toBe(0);
    expect(m.savedTests()).toBe(0);

    await startBtn.click();
    await expect(page.getByText('Ótima para jogar')).toBeVisible();
    expect(m.pingCount()).toBeGreaterThan(0);
    expect(m.downloadCount()).toBeGreaterThan(0);
    expect(m.savedTests()).toBe(1);
  });

  test('botão desabilita durante execução e erro ao salvar não bloqueia checkout', async ({ page }) => {
    let releasePing!: () => void;
    const pingGate = new Promise<void>((resolve) => {
      releasePing = resolve;
    });
    let checkoutCalls = 0;
    let networkTestCalls = 0;

    await page.route('https://speed.cloudflare.com/**', async (route) => {
      return route.fulfill({ status: 200, body: 'x'.repeat(1_500_000) });
    });

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/net/ping')) {
        await pingGate;
        return route.fulfill({ status: 204 });
      }
      if (path === `/api/reservations/${RES_ID}`) return route.fulfill({ json: makeReservation('pending_payment') });
      if (path === `/api/reservations/${RES_ID}/waiting-room`) return route.fulfill({ json: makeReservation('confirmed') });
      if (path === `/api/reservations/${RES_ID}/network-test`) {
        networkTestCalls++;
        return route.fulfill({ status: 500, json: { detail: 'Erro interno' } });
      }
      if (path === `/api/reservations/${RES_ID}/checkout`) {
        checkoutCalls++;
        return route.fulfill({ json: { checkout_url: `/sessoes/${RES_ID}` } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(`/checkout/${RES_ID}`);
    const runningBtn = page.getByRole('button', { name: 'Testando conexão…' });
    await expect(runningBtn).toBeVisible();
    await expect(runningBtn).toBeDisabled();

    releasePing();
    await expect(page.getByRole('button', { name: 'Testar de novo' })).toBeVisible();
    await expect.poll(() => networkTestCalls).toBe(1);

    const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();
    await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
    expect(checkoutCalls).toBe(1);
  });
});

test.describe('cálculo puro (windowedMbps / classifyDownload)', () => {
  test('link rápido (357 Mbps) com rampa de 400 ms atinge teto de 40 MB e classifica como good', () => {
    // 357 Mbps = 44.625.000 B/s = 44.625 B/ms.
    // Rampa linear de 0 a 44.625 B/ms em 400 ms (8.925.000 B), depois taxa plena.
    const chunks: DownloadChunk[] = [];
    let total = 0;
    for (let t = 50; t <= 400; t += 50) {
      const bytes = Math.round(44_625 * ((t - 25) / 400) * 50);
      chunks.push({ t, bytes });
      total += bytes;
    }
    for (let t = 450; total < 40_000_000; t += 50) {
      const bytes = Math.min(2_231_250, 40_000_000 - total);
      chunks.push({ t, bytes });
      total += bytes;
    }

    const res = windowedMbps(chunks, 0, 500, 250, true);
    expect(res.capReached).toBe(true);
    expect(res.windowCount).toBe(2);
    expect(res.mbps).toBe(357);
    expect(classifyDownload(res, 50)).toBe('good');
  });

  test('link rápido com rampa de 600 ms e encerramento desigual das 4 conexões reporta piso abaixo de 357 Mbps', () => {
    // Simula 4 conexões de 10 MB: uma termina cedo no aquecimento e as restantes
    // sustentam ~200 Mbps nas 2 janelas úteis antes de bater o teto de 40 MB em 1150 ms.
    const chunks: DownloadChunk[] = [
      { t: 100, bytes: 3_000_000 },
      { t: 300, bytes: 5_000_000 },
      { t: 450, bytes: 4_000_000 },
      { t: 550, bytes: 3_125_000 },
      { t: 650, bytes: 3_125_000 },
      { t: 800, bytes: 3_125_000 },
      { t: 900, bytes: 3_125_000 },
      { t: 1050, bytes: 10_000_000 },
      { t: 1150, bytes: 5_500_000 },
    ];

    const res = windowedMbps(chunks, 0, 500, 250, true);
    expect(res.capReached).toBe(true);
    expect(res.windowCount).toBe(2);
    expect(res.mbps).toBe(200);
    expect(res.mbps!).toBeLessThan(357);
    expect(classifyDownload(res, 50)).toBe('good');
  });

  test('link sem capReached mantém cálculo normal e classifica abaixo do mínimo como poor', () => {
    const chunks: DownloadChunk[] = [
      { t: 500, bytes: 375_000 },
      { t: 750, bytes: 375_000 },
      { t: 1000, bytes: 375_000 },
      { t: 1250, bytes: 375_000 },
      { t: 1500, bytes: 375_000 },
      { t: 1750, bytes: 375_000 },
      { t: 2000, bytes: 375_000 },
    ];

    const res = windowedMbps(chunks, 0, 500, 250, false);
    expect(res.capReached).toBe(false);
    expect(res.windowCount).toBe(6);
    expect(res.mbps).toBe(12);
    expect(classifyDownload(res, 50)).toBe('poor');
  });
});

test.describe('exibição de piso quando capReached (sem rede real)', () => {
  test('exibe "mais de X Mbps" e explicação quando capReached é verdadeiro, sem bloquear pagamento', async ({ page }) => {
    await page.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        if (!url.startsWith('https://speed.cloudflare.com/')) {
          return origFetch(input, init);
        }
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            const schedule = [
              { delay: 50, size: 2_500_000 },
              { delay: 550, size: 2_500_000 },
              { delay: 800, size: 2_500_000 },
              { delay: 1050, size: 2_500_000 },
            ];
            let pending = schedule.length;
            for (const item of schedule) {
              setTimeout(() => {
                try {
                  controller.enqueue(new Uint8Array(item.size));
                } catch {
                  // Stream abortado ao atingir o teto.
                }
                pending -= 1;
                if (pending === 0) {
                  try {
                    controller.close();
                  } catch {
                    // Já fechado.
                  }
                }
              }, item.delay);
            }
          },
        });
        return Promise.resolve(new Response(stream, { status: 200 }));
      };
    });

    const m = await setupMocks(page, 'good');
    await page.goto(`/checkout/${RES_ID}`);
    await expect(page.getByText('Ótima para jogar')).toBeVisible();
    await expect(page.getByText(/mais de \d+(?:\.\d+)? Mbps/)).toBeVisible();
    await expect(page.getByText(/o teste termina cedo para não gastar dados/i)).toBeVisible();

    const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();
    expect(m.checkoutCalls()).toBe(1);
  });

  test('exibe valor normal (sem "mais de") quando capReached é falso', async ({ page }) => {
    await page.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        if (!url.startsWith('https://speed.cloudflare.com/')) {
          return origFetch(input, init);
        }
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            const delays = [50, 550, 800, 1050, 1300, 1550, 1800, 2050, 2300];
            let pending = delays.length;
            for (const delay of delays) {
              setTimeout(() => {
                try {
                  controller.enqueue(new Uint8Array(1_000_000));
                } catch {
                  // Stream abortado.
                }
                pending -= 1;
                if (pending === 0) {
                  try {
                    controller.close();
                  } catch {
                    // Já fechado.
                  }
                }
              }, delay);
            }
          },
        });
        return Promise.resolve(new Response(stream, { status: 200 }));
      };
    });

    await setupMocks(page, 'good');
    await page.goto(`/checkout/${RES_ID}`);
    await expect(page.getByText('Ótima para jogar')).toBeVisible();
    await expect(page.getByText(/Download \d+(?:\.\d+)? Mbps/)).toBeVisible();
    await expect(page.getByText(/mais de \d+(?:\.\d+)? Mbps/)).toHaveCount(0);
    await expect(page.getByText(/o teste termina cedo para não gastar dados/i)).toHaveCount(0);
  });
});
