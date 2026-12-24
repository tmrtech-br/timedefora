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

async function setupMocks(
  page: Page,
  mode: 'good' | 'poor' | 'inconclusive' | 'high_latency' | 'edge_fail' | 'slow_platform',
  opts?: { mockDownload?: boolean; connectionPolicy?: boolean; stallPlatform?: boolean },
) {
  let savedTests = 0;
  const postedPayloads: Array<Record<string, unknown>> = [];
  let checkoutCalls = 0;
  const checkoutPayloads: Array<Record<string, unknown>> = [];
  let pingCount = 0;
  let edgePingCount = 0;
  let downloadCount = 0;
  let pingsInFlight = 0;
  let edgePingsInFlight = 0;
  let parallelMeasurement = false;

  if (opts?.mockDownload !== false) {
    await page.exposeFunction('__onSpeedDownload', () => {
      downloadCount++;
      if (pingsInFlight > 0 || edgePingsInFlight > 0) parallelMeasurement = true;
    });
    await page.exposeFunction('__onEdgePing', (delta: number) => {
      if (delta > 0) edgePingCount++;
      edgePingsInFlight += delta;
    });

    const chunkBytes = mode === 'poor' ? 50_000 : 250_000;
    const edgeDelayMs = mode === 'high_latency' ? 130 : 10;
    const edgeFail = mode === 'inconclusive' || mode === 'edge_fail';
    const downloadFail = mode === 'inconclusive';
    await page.addInitScript(
      ({ bytes, failDownload, failEdge, edgeMs }) => {
        const origFetch = window.fetch.bind(window);
        window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
          if (!url.startsWith('https://speed.cloudflare.com/__down')) {
            return origFetch(input, init);
          }
          const parsedUrl = new URL(url);
          if (parsedUrl.searchParams.get('bytes') === '0') {
            const onEdgePing = (window as unknown as { __onEdgePing?: (d: number) => Promise<void> }).__onEdgePing;
            void onEdgePing?.(1);
            if (failEdge) {
              void onEdgePing?.(-1);
              return Promise.reject(new TypeError('Failed to fetch'));
            }
            return new Promise<Response>((resolve) => {
              window.setTimeout(() => {
                void onEdgePing?.(-1);
                resolve(new Response(new ArrayBuffer(0), { status: 200 }));
              }, edgeMs);
            });
          }
          void (window as unknown as { __onSpeedDownload?: () => void }).__onSpeedDownload?.();
          if (failDownload) {
            return Promise.reject(new TypeError('Failed to fetch'));
          }
          const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);
          if (signal?.aborted) {
            return Promise.reject(new DOMException('Aborted', 'AbortError'));
          }
          let timerId: number | undefined;
          let onAbort: (() => void) | undefined;
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              let sent = 0;
              const totalTicks = 30;
              const cleanup = () => {
                if (timerId !== undefined) {
                  window.clearInterval(timerId);
                  timerId = undefined;
                }
                if (signal && onAbort) {
                  signal.removeEventListener('abort', onAbort);
                }
              };
              onAbort = () => {
                cleanup();
                try {
                  controller.error(new DOMException('Aborted', 'AbortError'));
                } catch {
                  // stream já encerrado
                }
              };
              signal?.addEventListener('abort', onAbort, { once: true });
              timerId = window.setInterval(() => {
                if (signal?.aborted) {
                  onAbort?.();
                  return;
                }
                controller.enqueue(new Uint8Array(bytes));
                sent += 1;
                if (sent >= totalTicks) {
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
              if (signal && onAbort) {
                signal.removeEventListener('abort', onAbort);
              }
            },
          });
          return Promise.resolve(new Response(stream, { status: 200 }));
        };
      },
      { bytes: chunkBytes, failDownload: downloadFail, failEdge: edgeFail, edgeMs: edgeDelayMs },
    );
  }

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
        // Segura a última etapa (tempo até a plataforma) para o teste ficar "em andamento".
        if (opts?.stallPlatform) await new Promise((r) => setTimeout(r, 30_000));
        if (mode === 'poor') await new Promise((r) => setTimeout(r, 120));
        if (mode === 'slow_platform') await new Promise((r) => setTimeout(r, 200));
        return await route.fulfill({ status: 204 });
      } finally {
        pingsInFlight--;
      }
    }
    if (path === `/api/reservations/${RES_ID}`) return route.fulfill({ json: {
      ...makeReservation('pending_payment'),
      connection_policy: opts?.connectionPolicy ? {
        title: 'Requisitos de conexão e pagamento', version: 'MEL-0015-teste',
        body: 'MINUTA\n## 1. Requisitos\nDownload de 80 Mbps, até 120 ms de resposta e até 40 ms de variação.\n## 2. Atendimento\nDúvidas passam por análise humana.',
      } : null,
    } });
    if (path === `/api/reservations/${RES_ID}/waiting-room`) return route.fulfill({ json: makeReservation('confirmed') });
    if (path === `/api/reservations/${RES_ID}/network-test`) {
      savedTests++;
      postedPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({ json: { ok: true } });
    }
    if (path === `/api/reservations/${RES_ID}/checkout`) {
      checkoutCalls++;
      checkoutPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({ json: { checkout_url: `/sessoes/${RES_ID}` } });
    }
    return route.fulfill({ json: [] });
  });

  return {
    savedTests: () => savedTests,
    postedPayloads: () => postedPayloads,
    checkoutCalls: () => checkoutCalls,
    checkoutPayloads: () => checkoutPayloads,
    pingCount: () => pingCount,
    edgePingCount: () => edgePingCount,
    downloadCount: () => downloadCount,
    parallelMeasurement: () => parallelMeasurement,
  };
}

// MEL-0129/MEL-0139: o teste continua montado fora da janela; o card só abre as janelas.
async function openNetTest(page: Page) {
  await page.getByRole('button', { name: 'Abrir teste de conexão' }).click();
  const dialog = page.getByRole('dialog', { name: 'Teste de conexão' });
  await expect(dialog).toBeVisible();
  return dialog;
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('MEL-0126: pagar é o aceite, sem janela, e o resultado do teste automático vai junto', async ({ page }) => {
      const m = await setupMocks(page, 'inconclusive', { connectionPolicy: true });
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.locator('.net-test .pill')).toHaveText('Teste inconclusivo');
      await expect(page.getByText(/Ao pagar, você declara ciência/)).toBeVisible();
      await page.getByRole('button', { name: 'Requisitos de conexão e pagamento', exact: true }).click();
      await expect(page.getByText(/Download de 80 Mbps/)).toBeVisible();
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutPayloads()).toEqual([{
        method: 'pix', connection_consent: {
          accepted: true, version: 'MEL-0015-teste', connection_test: {
            status: 'inconclusive', download_mbps: null, rtt_ms: null, jitter_ms: null, source: 'checkout',
          },
        },
      }]);
    });

    test('resultado ótimo no checkout e sala de espera, com reteste manual', async ({ page }) => {
      const m = await setupMocks(page, 'good');
      await page.goto(`/checkout/${RES_ID}`);
      await page.waitForLoadState('networkidle');
      await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      await openNetTest(page);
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
      await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      expect(m.savedTests()).toBeGreaterThanOrEqual(2);
      expect(m.pingCount()).toBeGreaterThan(pingsAfterFirst);
      expect(m.downloadCount()).toBeGreaterThan(downloadsAfterFirst);
      expect(m.parallelMeasurement()).toBe(false);
      await page.keyboard.press('Escape');

      const savedBeforeWaitingRoom = m.savedTests();
      const lastCheckoutPayload = m.postedPayloads().at(-1);
      const pingsBeforeWaitingRoom = m.pingCount();
      const downloadsBeforeWaitingRoom = m.downloadCount();

      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutCalls()).toBe(1);
      await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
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
      await page.waitForLoadState('networkidle');
      await expect(page.locator('.net-test .pill')).toHaveText('Download ok · tempo de resposta alto', { timeout: 20_000 });
      await openNetTest(page);
      await expect(page.getByText(/acima do recomendado/i).first()).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(page.getByText('Abaixo do recomendado')).toHaveCount(0);

      const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
      await expect(payBtn).toBeEnabled();
      await payBtn.click();
      await expect(page.getByRole('dialog', { name: 'Conexão abaixo do recomendado' })).toBeVisible();
      expect(m.checkoutCalls()).toBe(0);
      await page.getByRole('button', { name: 'Continuar mesmo assim' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutCalls()).toBe(1);
    });

    test('resultado ruim pede confirmação e nunca bloqueia o pagamento', async ({ page }) => {
      const m = await setupMocks(page, 'poor');
      await page.goto(`/checkout/${RES_ID}`);
      await page.waitForLoadState('networkidle');
      await expect(page.locator('.net-test .pill')).toHaveText('Abaixo do recomendado');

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
      await page.waitForLoadState('networkidle');
      await expect(page.locator('.net-test .pill')).toHaveText('Teste inconclusivo');
      await openNetTest(page);
      await expect(page.getByText(/não significa que sua internet esteja ruim/i)).toBeVisible();
      await page.keyboard.press('Escape');

      const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
      await expect(payBtn).toBeEnabled();
      await payBtn.click();
      expect(m.checkoutCalls()).toBe(1);
    });
  });
}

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
        if (new URL(url).searchParams.get('bytes') === '0') {
          return Promise.resolve(new Response(new ArrayBuffer(0), { status: 200 }));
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

    const m = await setupMocks(page, 'good', { mockDownload: false });
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    const downloadMetric = page.locator('.net-test-metric').first();
    await expect(downloadMetric).toContainText('Download');
    await expect(downloadMetric).toContainText(/mais de \d+(?:\.\d+)? Mbps/);
    await openNetTest(page);
    await expect(page.getByText(/o teste termina cedo para não gastar dados/i)).toBeVisible();
    await page.keyboard.press('Escape');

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
        if (new URL(url).searchParams.get('bytes') === '0') {
          return Promise.resolve(new Response(new ArrayBuffer(0), { status: 200 }));
        }
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            const delays = [50, 550, 800, 1050, 1300, 1550, 1800, 2050, 2300];
            let pending = delays.length;
            for (const delay of delays) {
              setTimeout(() => {
                try {
                  // Mantém o cenário sem teto também quando os fluxos são repostos.
                  controller.enqueue(new Uint8Array(500_000));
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

    await setupMocks(page, 'good', { mockDownload: false });
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    const downloadMetric = page.locator('.net-test-metric').first();
    await expect(downloadMetric).toContainText('Download');
    await expect(downloadMetric).toContainText(/\d+(?:\.\d+)? Mbps/);
    await expect(downloadMetric).not.toContainText(/mais de/i);
    await expect(page.getByText(/mais de \d+(?:\.\d+)? Mbps/)).toHaveCount(0);
    await expect(page.getByText(/o teste termina cedo para não gastar dados/i)).toHaveCount(0);
  });
});

test.describe('BUG-0099: falhas independentes na sala de espera', () => {
  test('ping 429 não apaga download confiável e deixa plataforma como Não medido', async ({ page }) => {
    await setupMocks(page, 'good');
    await page.route('**/api/net/ping?*', route => route.fulfill({ status: 429 }));
    await page.goto(`/sessoes/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    await expect(page.locator('.net-test-metric').first()).toContainText(/\d+(\.\d+)? Mbps/);
    await expect(page.locator('.net-test')).toContainText('Tempo até a plataforma: Não medido');
    await expect(page.locator('.net-test-alert')).toHaveCount(0);
  });
  test('download bloqueado informa etapa e preserva latência da borda', async ({ page }) => {
    await setupMocks(page, 'inconclusive');
    await page.route('**/api/net/ping?*', route => route.fulfill({ status: 204 }));
    await page.goto(`/sessoes/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Teste inconclusivo');
    await expect(page.locator('.net-test')).toContainText('Download:');
    await expect(page.locator('.net-test')).not.toContainText('Abaixo do recomendado');
  });
  test('falha ao salvar não altera medição e informa etapa', async ({ page }) => {
    await setupMocks(page, 'good');
    await page.route('**/api/reservations/*/network-test', route => route.fulfill({ status: 429, json: { detail: 'Limite' } }));
    await page.goto(`/sessoes/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    await expect(page.locator('.net-test')).toContainText('Envio do resultado:');
    await expect(page.locator('.net-test-metric').first()).toContainText('Mbps');
  });
  test('ping pendente tem prazo e download ainda é medido', async ({ page }) => {
    await setupMocks(page, 'good');
    await page.addInitScript(() => {
      const original = window.fetch.bind(window);
      window.fetch = (input, init) => {
        if (String(input).startsWith('/api/net/ping')) {
          return new Promise((_, reject) => init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))));
        }
        return original(input, init);
      };
    });
    await page.goto(`/sessoes/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar', { timeout: 20000 });
    await expect(page.locator('.net-test')).toContainText('Tempo até a plataforma: Não medido');
  });
});

test.describe('MEL-0103: borda Cloudflare vs plataforma', () => {
  test('borda rápida exibe latência baixa sem aviso e libera pagamento', async ({ page }) => {
    const m = await setupMocks(page, 'good');
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    await expect(page.locator('.net-test-alert')).toHaveCount(0);
    await expect(page.locator('.net-test')).toContainText(/Tempo até a plataforma: \d+ ms/);
    expect(m.edgePingCount()).toBeGreaterThan(0);
    await expect(page.getByRole('button', { name: 'Pagar com Pix' })).toBeEnabled();
  });

  test('borda lenta gera aviso de tempo de resposta alto e não bloqueia pagamento', async ({ page }) => {
    const m = await setupMocks(page, 'high_latency');
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Download ok · tempo de resposta alto', { timeout: 20_000 });
    await openNetTest(page);
    await expect(page.locator('.net-test-alert')).toBeVisible();
    await page.keyboard.press('Escape');
    const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();
    await page.getByRole('button', { name: 'Continuar mesmo assim' }).click();
    expect(m.checkoutCalls()).toBe(1);
  });

  test('borda falhando resulta em inconclusivo (nunca ruim) e não bloqueia pagamento', async ({ page }) => {
    const m = await setupMocks(page, 'edge_fail');
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Teste inconclusivo');
    await expect(page.getByText('Abaixo do recomendado')).toHaveCount(0);
    await openNetTest(page);
    await expect(page.getByText(/não significa que sua internet esteja ruim/i)).toBeVisible();
    await page.keyboard.press('Escape');
    const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();
    expect(m.checkoutCalls()).toBe(1);
  });

  test('plataforma lenta com borda boa não gera aviso e mostra tempo até a plataforma separado', async ({ page }) => {
    const m = await setupMocks(page, 'slow_platform');
    await page.goto(`/checkout/${RES_ID}`);
    await page.waitForLoadState('networkidle');
    await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
    await expect(page.locator('.net-test-alert')).toHaveCount(0);
    await expect(page.locator('.net-test')).toContainText(/Tempo até a plataforma: \d{3,} ms/);
    const payBtn = page.getByRole('button', { name: 'Pagar com Pix' });
    await expect(payBtn).toBeEnabled();
    await payBtn.click();
    expect(m.checkoutCalls()).toBe(1);
  });
});

for (const viewport of [{ width: 1280, height: 800 }, { width: 820, height: 1180 }, { width: 390, height: 844 }]) {
  test.describe(`MEL-0129 janelas do checkout ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

    test('MEL-0139 desconto mantém ícone e resumo anuncia atualizações com janela fechada', async ({ page }) => {
      await setupMocks(page, 'good');
      await page.route(`**/api/reservations/${RES_ID}`, route => route.fulfill({ json: {
        ...makeReservation('pending_payment'), discount_cents: 300, total_cents: 1200,
      } }));
      await page.goto(`/checkout/${RES_ID}`);
      const summary = page.getByRole('region', { name: 'GTA VI', exact: true }).locator('dl');
      await expect(summary).toHaveAttribute('aria-live', 'polite');
      await expect(summary.locator('dt').filter({ hasText: 'Desconto' }).locator('svg')).toHaveCount(1);
      await expect(summary.locator('dd').last()).toContainText('3,00');
      const announcement = page.locator('[role="status"].sr-only');
      await expect(announcement).toHaveAttribute('aria-live', 'polite');
      await expect(announcement).toHaveText('Conexão ótima para jogar', { timeout: 20_000 });
      await expect(page.getByRole('dialog', { name: 'Teste de conexão' })).toBeHidden();
    });

    test('teste roda sozinho; botão abre, fecha e reabre a janela sem repetir a medição', async ({ page }) => {
      const m = await setupMocks(page, 'good', { connectionPolicy: true });
      await page.goto(`/checkout/${RES_ID}`);
      const card = page.getByRole('region', { name: 'Teste de conexão', exact: true });
      await expect(card.getByRole('button')).toHaveText(['Abrir teste de conexão', 'Requisitos de conexão e pagamento']);
      await expect(card.locator('p, .pill, [data-testid="net-summary"]')).toHaveCount(0);
      await expect(page.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      await expect(page.getByRole('dialog', { name: 'Teste de conexão' })).toBeHidden();
      await expect(page.locator('details')).toHaveCount(0);
      expect(await noSideScroll(page)).toBe(true);
      const downloads = m.downloadCount();
      expect(downloads).toBeGreaterThan(0);
      expect(m.savedTests()).toBe(1);
      const reservationSummary = page.getByRole('region', { name: 'GTA VI', exact: true });
      await expect(reservationSummary.locator('dt svg')).toHaveCount(3);
      await expect(reservationSummary.getByRole('listitem')).toHaveText(['Console: PS5-01', 'Tempo: 30 minutos']);
      await expect(reservationSummary.locator('dt')).toHaveText(['Início reservado', 'Término', 'Preço']);
      await expect(reservationSummary.locator('dd')).toHaveText(['01/12/2026, 12:10', '01/12/2026, 12:40 (horário de Brasília)', 'R$ 15,00']);
      for (const term of await reservationSummary.locator('dt').all()) {
        expect(await term.evaluate(el => getComputedStyle(el).fontFamily)).toBe(await reservationSummary.locator('dd').first().evaluate(el => getComputedStyle(el).fontFamily));
      }
      for (const term of (await reservationSummary.locator('dt').all()).slice(0, 2)) {
        await expect(term).toHaveCSS('border-bottom-style', 'solid');
        await expect(term).toHaveCSS('border-bottom-width', '1px');
      }

      const opener = page.getByRole('button', { name: 'Abrir teste de conexão' });
      let dialog = await openNetTest(page);
      await expect(dialog.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      await expect(dialog.getByRole('button', { name: 'Fechar' })).toBeFocused();
      expect(await noSideScroll(page)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(dialog).toBeHidden();
      await expect(opener).toBeFocused();

      dialog = await openNetTest(page);
      await expect(dialog.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      expect(m.downloadCount()).toBe(downloads);
      expect(m.savedTests()).toBe(1);

      await dialog.getByRole('button', { name: 'Testar de novo' }).click();
      await expect(dialog.locator('.net-test .pill')).toHaveText('Ótima para jogar');
      expect(m.downloadCount()).toBeGreaterThan(downloads);
      await dialog.getByRole('button', { name: 'Fechar' }).click();
      await expect(dialog).toBeHidden();
      await expect(card.locator('.pill, [data-testid="net-summary"]')).toHaveCount(0);

      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      const consent = m.checkoutPayloads()[0].connection_consent as Record<string, unknown>;
      expect(consent).toMatchObject({ accepted: true, version: 'MEL-0015-teste', connection_test: { status: 'good', source: 'checkout' } });
    });

    test('fechar a janela com o teste em andamento não aprova a conexão nem bloqueia o pagamento', async ({ page }) => {
      const m = await setupMocks(page, 'good', { connectionPolicy: true, stallPlatform: true });
      await page.goto(`/checkout/${RES_ID}`);
      const dialog = await openNetTest(page);
      await expect(dialog.getByText('Testando sua conexão')).toBeVisible();
      await dialog.getByRole('button', { name: 'Fechar' }).click();
      await expect(page.getByTestId('net-summary')).toHaveCount(0);
      await openNetTest(page);
      await expect(dialog.getByText('Testando sua conexão')).toBeVisible();
      await expect(dialog.getByRole('progressbar')).toHaveCount(0);
      await expect(dialog.locator('.net-hero[data-running="true"]')).toBeVisible();
      await dialog.getByRole('button', { name: 'Fechar' }).click();

      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutPayloads()).toEqual([{
        method: 'pix', connection_consent: {
          accepted: true, version: 'MEL-0015-teste', connection_test: { status: 'inconclusive', source: 'checkout' },
        },
      }]);
    });

    test('teste reprovado aparece na janela, preservando confirmação antes de pagar', async ({ page }) => {
      const m = await setupMocks(page, 'poor', { connectionPolicy: true });
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByTestId('net-summary')).toHaveCount(0);
      await expect(page.locator('.net-test .pill')).toHaveText('Abaixo do recomendado', { timeout: 20_000 });
      const dialog = await openNetTest(page);
      await expect(dialog.locator('.net-test .pill')).toHaveText('Abaixo do recomendado');
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Pagar com Pix' }).click();
      await expect(page.getByRole('dialog', { name: 'Conexão abaixo do recomendado' })).toBeVisible();
      await page.getByRole('button', { name: 'Continuar mesmo assim' }).click();
      await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}`));
      expect(m.checkoutCalls()).toBe(1);
    });

    test('minuta abre em janela própria, com texto justificado', async ({ page }) => {
      const m = await setupMocks(page, 'good', { connectionPolicy: true });
      await page.goto(`/checkout/${RES_ID}`);
      await expect(page.getByText(/Download de 80 Mbps/)).toHaveCount(0);
      const opener = page.getByRole('button', { name: 'Requisitos de conexão e pagamento', exact: true });
      await opener.click();
      const dialog = page.getByRole('dialog', { name: 'Requisitos de conexão e pagamento' });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByRole('region')).toBeFocused();
      await expect(dialog.locator('p')).toHaveText(['MINUTA', 'Download de 80 Mbps, até 120 ms de resposta e até 40 ms de variação.', 'Dúvidas passam por análise humana.']);
      const paragraph = dialog.getByText(/Download de 80 Mbps/);
      await expect(paragraph).toBeVisible();
      expect(await paragraph.evaluate((el) => getComputedStyle(el).textAlign)).toBe('start');
      expect(await noSideScroll(page)).toBe(true);
      await page.keyboard.press('Tab');
      await expect(dialog.getByRole('button', { name: 'Entendi!', exact: true })).toBeFocused();
      await dialog.getByRole('button', { name: 'Entendi!', exact: true }).click();
      await expect(dialog).toBeHidden();
      await expect(opener).toBeFocused();
      expect(m.checkoutCalls()).toBe(0);
      await opener.click();
      await page.keyboard.press('Escape');
      await expect(dialog).toBeHidden();
      await expect(opener).toBeFocused();
    });

    test('MEL-0139 expiração permanece ativa com requisitos abertos', async ({ page }) => {
      const m = await setupMocks(page, 'good', { connectionPolicy: true });
      await page.route(`**/api/reservations/${RES_ID}`, async route => {
        await route.fulfill({ json: { ...makeReservation('pending_payment'), hold_expires_at: '2026-12-01T15:00:03Z',
          connection_policy: { title: 'Requisitos de conexão e pagamento', version: 'expiração-qa', body: 'Texto atual dos requisitos.' } } });
      });
      await page.goto(`/checkout/${RES_ID}`);
      await page.getByRole('button', { name: 'Requisitos de conexão e pagamento', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Requisitos de conexão e pagamento' });
      await expect(dialog).toBeVisible();
      await expect(page.getByText('A reserva provisória expirou', { exact: true })).toBeAttached({ timeout: 10_000 });
      await dialog.getByRole('button', { name: 'Entendi!' }).click();
      await expect(page.getByRole('button', { name: 'Pagar com Pix' })).toHaveCount(0);
      await expect(page.getByText('A reserva provisória expirou', { exact: true })).toBeVisible();
      expect(m.checkoutCalls()).toBe(0);
    });
  });
}
