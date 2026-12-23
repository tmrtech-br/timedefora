import { expect, test, type Page } from '@playwright/test';

const NOW = '2026-12-01T15:00:00Z';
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

function makeWaitingRoom() {
  return {
    id: RES_ID,
    code: 'RES-W062',
    status: 'confirmed',
    mode: 'scheduled',
    minutes: 30,
    starts_at: '2026-12-01T15:10:00Z',
    ends_at: '2026-12-01T15:40:00Z',
    price_cents: 1500,
    discount_cents: 0,
    total_cents: 1500,
    hold_expires_at: null,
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

async function setupMocks(page: Page, mode: 'high_latency' | 'poor') {
  const chunkBytes = mode === 'poor' ? 50_000 : 250_000;
  // Card 510: este teste é de outra parte da sala; o aviso "use um controle" fica dispensado.
  await page.addInitScript(() => localStorage.setItem('lp_controller_notice_v1', 'hidden'));
  await page.addInitScript(({ bytes }) => {
    const origFetch = window.fetch.bind(window);
    window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (!url.startsWith('https://speed.cloudflare.com/__down')) {
        return origFetch(input, init);
      }
      // A medição da borda consulta bytes=0; o fluxo de download é usado só para bytes>0.
      if (new URL(url).searchParams.get('bytes') === '0') {
        return new Promise((resolve) => window.setTimeout(() => resolve(new Response(null, { status: 200 })), 130));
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
  }, { bytes: chunkBytes });

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
    if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
    if (path.endsWith('/net/ping')) {
      if (mode === 'high_latency' || mode === 'poor') {
        await new Promise((r) => setTimeout(r, 130));
      }
      return route.fulfill({ status: 204 });
    }
    if (path === `/api/reservations/${RES_ID}/waiting-room`) return route.fulfill({ json: makeWaitingRoom() });
    if (path === `/api/reservations/${RES_ID}/network-test`) return route.fulfill({ json: { ok: true } });
    return route.fulfill({ json: [] });
  });
}

test('BUG-0082: preparando com mensagem não exibe aviso intermediário na sala', async ({ page }) => {
  await setupMocks(page, 'high_latency');
  const message = 'Não foi possível reconhecer a tela inicial do console. A equipe precisa verificar a tela inicial de Jogos.';
  await page.route(`**/api/reservations/${RES_ID}/waiting-room`, (route) => route.fulfill({ json: {
    ...makeWaitingRoom(),
    status: 'confirmed',
    starts_at: NOW,
    preparation: { status: 'pending', message, deadline_at: '2026-12-01T15:03:00Z' },
  } }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByRole('status')).toHaveText('Preparando o jogo no console');
  await expect(page.getByText(message, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Começar a jogar', exact: true })).toHaveCount(0);
});

test('BUG-0079: falha final exibe motivo seguro fora da sala de espera', async ({ page }) => {
  await setupMocks(page, 'high_latency');
  const message = 'Não foi possível reconhecer a tela inicial do console. A equipe precisa verificar a tela inicial de Jogos.';
  await page.route(`**/api/reservations/${RES_ID}/waiting-room`, (route) => route.fulfill({ json: {
    ...makeWaitingRoom(),
    status: 'needs_resolution',
    starts_at: NOW,
    preparation: { status: 'failed', message, deadline_at: '2026-12-01T15:03:00Z' },
  } }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText(message, { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Começar a jogar', exact: true })).toHaveCount(0);
});

test('BUG-0082: prazo vencido exibe aviso final e botões de sair e suporte', async ({ page }) => {
  await setupMocks(page, 'high_latency');
  const message = 'Conectando ao console pelo Remote Play.';
  await page.route(`**/api/reservations/${RES_ID}/waiting-room`, (route) => route.fulfill({ json: {
    ...makeWaitingRoom(),
    status: 'confirmed',
    starts_at: NOW,
    preparation: { status: 'pending', message, deadline_at: '2026-12-01T14:59:00Z' },
  } }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText('O prazo para preparar o console terminou. Seus minutos de jogo não começaram. Você já pode sair da sala.')).toBeVisible();
  await expect(page.getByText(message, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Voltar para sessões', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Abrir suporte', exact: true })).toBeVisible();
});

test('BUG-0079: falha recebida pelo polling mantém o motivo visível', async ({ page }) => {
  await setupMocks(page, 'high_latency');
  let failed = false;
  const message = 'Não foi possível reconhecer a tela inicial do console. A equipe precisa verificar a tela inicial de Jogos.';
  await page.route(`**/api/reservations/${RES_ID}/waiting-room`, (route) => route.fulfill({ json: {
    ...makeWaitingRoom(), starts_at: NOW, status: failed ? 'needs_resolution' : 'confirmed',
    preparation: { status: failed ? 'failed' : 'pending', message: failed ? message : '',
      deadline_at: '2026-12-01T15:03:00Z' },
  } }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByRole('status')).toContainText('Preparando o jogo no console');
  failed = true;
  await expect(page.getByText(message, { exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}$`));
});

for (const beforeStart of [true, false]) {
  test(`BUG-0069: bloqueio cloud mostra prazo sem repetir preparo (antes do início=${beforeStart})`, async ({ page }) => {
    await setupMocks(page, 'high_latency');
    const room = makeWaitingRoom();
    const publicMessage = 'O console está em uma pausa de segurança até 12:10. Tentar antes desse horário não funciona. O botão volta sozinho.';
    const writes: string[] = [];
    page.on('request', (request) => {
      if (request.method() !== 'GET') writes.push(request.url());
    });
    await page.route(`**/api/reservations/${RES_ID}/waiting-room`, (route) => route.fulfill({ json: {
      ...room,
      starts_at: beforeStart ? room.starts_at : NOW,
      preparation: {
        status: 'blocked',
        message: publicMessage,
        retry_at: '2026-12-01T15:10:00Z',
        deadline_at: '2026-12-01T15:13:00Z',
      },
    } }));
    await page.goto(`/sessoes/${RES_ID}`);
    await expect(page.getByText(/tentativas automáticas suspensas|abertura inconclusiva/i)).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Pausa de segurança até 12:10', exact: true })).toBeDisabled();
    if (!beforeStart) await expect(page.locator('p[role="status"]')).toHaveText(publicMessage);
    await expect(page.locator('.waiting-card-countdown > div[aria-hidden="true"]')).toHaveCount(0);
    // Avança além de dois ciclos de polling: consultar estado não deve disparar POST.
    await page.clock.install();
    await page.clock.fastForward(7000);
    await expect(page.getByText(/tentativas automáticas suspensas|abertura inconclusiva/i)).toHaveCount(0);
    expect(writes).toEqual([]);
  });
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 320, height: 640 },
]) {
  test.describe(`sala de espera Prepare-se (${viewport.width}x${viewport.height})`, () => {
    test.use({ viewport });

    for (const scenario of [
      { mode: 'high_latency' as const, pillText: 'Download ok · tempo de resposta alto' },
      { mode: 'poor' as const, pillText: 'Abaixo do recomendado' },
    ]) {
      test(`cartões empilhados sem quebra ou rolagem lateral (${scenario.mode})`, async ({ page }) => {
        await setupMocks(page, scenario.mode);
        await page.goto(`/sessoes/${RES_ID}`);
        // Card 500 (L5): no celular o bloco começa recolhido.
        if (viewport.width <= 760) await page.locator('.waiting-card-tests .waiting-collapse > summary').click();

        const testsCard = page.locator('.waiting-card-tests');
        const audioCard = testsCard.locator('.prep-audio');
        const netCard = testsCard.locator('.net-test');

        const pill = netCard.locator('.pill');
        const metrics = netCard.locator('.net-test-metrics');
        const alert = netCard.locator('.alert');
        const recs = netCard.locator('.net-test-recs');

        await expect(pill).toBeVisible({ timeout: 15_000 });
        await expect(pill).toHaveText(scenario.pillText);
        await expect(metrics.getByText('Download', { exact: true })).toBeVisible();
        await expect(metrics.getByText('Tempo de resposta', { exact: true })).toBeVisible();
        await expect(metrics.getByText('Variação', { exact: true })).toBeVisible();
        await expect(alert.getByText(/Você pode jogar mesmo assim/)).toBeVisible();
        await expect(recs.getByText(/Valores recomendados/)).toBeVisible();
        await expect(netCard.getByRole('button', { name: 'Testar de novo' })).toBeVisible();

        const noHorizontalOverflow = await page.evaluate(
          () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
        );
        expect(noHorizontalOverflow).toBe(true);

        const audioBox = await audioCard.boundingBox();
        const netBox = await netCard.boundingBox();
        expect(audioBox).not.toBeNull();
        expect(netBox).not.toBeNull();

        // Cartões empilhados em largura total e cartão de áudio compacto (não esticado)
        expect(netBox!.y).toBeGreaterThanOrEqual(audioBox!.y + audioBox!.height - 1);
        expect(Math.abs(audioBox!.width - netBox!.width)).toBeLessThanOrEqual(2);
        expect(audioBox!.height).toBeLessThan(netBox!.height);

        // Nenhum conteúdo interno dos cartões corta ou ultrapassa a largura do contêiner
        const clipped = await testsCard.evaluate((root) => {
          const vw = document.documentElement.clientWidth;
          const items = root.querySelectorAll('.prep-audio, .net-test, .net-test .pill, .net-test .alert, .net-test-metric');
          return Array.from(items).some((el) => {
            const rect = el.getBoundingClientRect();
            return rect.right > vw + 1 || el.scrollWidth > el.clientWidth + 1;
          });
        });
        expect(clipped).toBe(false);
      });
    }
  });
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 430, height: 932 },
  { width: 320, height: 640 },
]) {
  test.describe(`sala de espera Prepare-se sem vazio (${viewport.width}x${viewport.height})`, () => {
    test.use({ viewport });

    test('sem vazio grande abaixo do título ou no rodapé de .waiting-card-prep', async ({ page }) => {
      await setupMocks(page, 'high_latency');
      await page.goto(`/sessoes/${RES_ID}`);
      if (viewport.width <= 760) {
        await page.locator('.waiting-card-prep .waiting-collapse > summary').click();
        await page.locator('.waiting-card-tests .waiting-collapse > summary').click();
      }

      const prepCard = page.locator('.waiting-card-prep');
      await expect(prepCard).toBeVisible();
      await expect(page.locator('.waiting-card-tests .net-test .pill')).toBeVisible({ timeout: 15_000 });

      const metrics = await page.evaluate(() => {
        const doc = document.documentElement;
        const card = document.querySelector('.waiting-card-prep') as HTMLElement | null;
        const title = card?.querySelector('h2') as HTMLElement | null;
        const radios = card?.querySelector('[role="radiogroup"]') as HTMLElement | null;
        const lastChild = card?.lastElementChild as HTMLElement | null;
        if (!card || !title || !radios || !lastChild) return null;

        const cardRect = card.getBoundingClientRect();
        const titleRect = title.getBoundingClientRect();
        const radiosRect = radios.getBoundingClientRect();
        const lastRect = lastChild.getBoundingClientRect();

        return {
          pageOverflow: doc.scrollWidth > doc.clientWidth,
          cardOverflow: card.scrollWidth > card.clientWidth,
          titleToRadiosGap: radiosRect.top - titleRect.bottom,
          bottomEmptySpace: cardRect.bottom - lastRect.bottom,
        };
      });

      expect(metrics).not.toBeNull();
      expect(metrics!.pageOverflow).toBe(false);
      expect(metrics!.cardOverflow).toBe(false);
      expect(metrics!.titleToRadiosGap).toBeLessThanOrEqual(24);
      expect(metrics!.bottomEmptySpace).toBeLessThanOrEqual(32);
    });
  });
}
