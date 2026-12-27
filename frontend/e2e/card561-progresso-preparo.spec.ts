import { expect, test, type Page } from '@playwright/test';

const NOW = '2026-12-01T15:00:00Z';
const RES_ID = '56100000-0000-4000-8000-000000000561';
const ESTIMATE_TEXT = 'O preparo costuma levar 30 a 45 s';

const SESSION = {
  authenticated: true,
  user: {
    id: 'u-561',
    full_name: 'Jogador Progresso',
    username: 'jogador561',
    email: 'jogador561@teste.com',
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

const KNOWN_PHRASES = [
  'Prepare o controle para a partida.',
  'Confira o volume dos seus fones.',
  'Ajeite o assento e fique à vontade.',
  'Deixe o controle por perto.',
  'Vale dar uma pausa para beber água.',
  'Que tal alongar os dedos?',
  'Escolha um volume confortável.',
  'Aproveite para ajustar a posição da tela.',
  'Deixe tudo ao alcance das mãos.',
  'Confira a bateria do controle.',
  'Tudo pronto do seu lado?',
  'Seu tempo de jogo ainda não começou.',
  'Dica: use uma conexão estável para evitar travamentos.',
  'Dica: se puder, prefira cabo de rede em vez de Wi-Fi.',
  'Dica: no Wi-Fi, fique perto do roteador.',
  'Dica: use Wi-Fi 5 GHz ou 6 GHz com bom sinal.',
  'Dica: evite downloads e transmissões simultâneas na rede.',
  'Dica: feche apps em segundo plano que consomem banda.',
  'Dica: conecte e teste o controle antes de entrar.',
  'Dica: mantenha o navegador sempre atualizado.',
];

const STAGES: Array<[string, string]> = [
  ['device_validated', 'Verificando o console'],
  ['session_created', 'Chamando o console'],
  ['console_join', 'Console respondeu, conectando'],
  ['control_ack', 'Estabelecendo a conexão'],
  ['media_video', 'Recebendo a imagem e abrindo o jogo'],
];

function makePreparingRoom(preparation?: Record<string, unknown>, overrides?: Record<string, unknown>) {
  const room: Record<string, unknown> = {
    id: RES_ID,
    code: 'RES-561',
    status: 'confirmed',
    mode: 'scheduled',
    minutes: 30,
    starts_at: NOW,
    ends_at: '2026-12-01T15:30:00Z',
    price_cents: 1500,
    discount_cents: 0,
    total_cents: 1500,
    hold_expires_at: null,
    created_at: '2026-12-01T14:50:00Z',
    cancel_reason: null,
    resolution_notes: null,
    server_time: NOW,
    game: { title: 'Spider-Man 2', slug: 'spider-man-2', cover_url: null },
    console_name: 'PS5-01',
    queue: null,
    session: null,
    payment: null,
    cancellation_request: null,
    seconds_to_start: 0,
    can_join: false,
    allocation_policy: 'Intervalo exclusivo.',
    console_ready: false,
    recovery: null,
    ...overrides,
  };
  if (preparation !== undefined) room.preparation = preparation;
  return room;
}

async function setupRoom(page: Page, getPayload: () => Record<string, unknown>) {
  const errors: string[] = [];
  page.on('pageerror', (err) => errors.push(err.message));
  await page.addInitScript(() => localStorage.setItem('lp_controller_notice_v1', 'hidden'));
  await page.route('https://speed.cloudflare.com/**', (route) => route.fulfill({ status: 200, body: '' }));
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/maintenance')) return route.fulfill({ json: { state: 'off' } });
    if (path.endsWith('/me/session')) return route.fulfill({ json: SESSION });
    if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
    if (path.endsWith('/net/ping')) return route.fulfill({ status: 204 });
    if (path === `/api/reservations/${RES_ID}/network-test`) return route.fulfill({ json: { ok: true } });
    if (path === `/api/reservations/${RES_ID}/waiting-room`) return route.fulfill({ json: getPayload() });
    return route.fulfill({ json: [] });
  });
  return errors;
}

async function expectCurrentPhraseVisible(page: Page) {
  const phraseEl = page.locator('.waiting-card-countdown [class*="phrase"] span');
  await expect(phraseEl).toBeVisible();
  const text = (await phraseEl.textContent())?.trim() ?? '';
  expect(KNOWN_PHRASES).toContain(text);
  return text;
}

test('Card 562: falha antes do início preserva a contagem e avisa com acessibilidade', async ({ page }) => {
  let issue: string | null = null;
  const errors = await setupRoom(page, () => makePreparingRoom(
    { status: 'pending', message: '', issue },
    { starts_at: '2026-12-01T15:10:00Z', ends_at: '2026-12-01T15:40:00Z' },
  ));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText('Começa em')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Fale com o suporte' })).toHaveCount(0);
  const enter = page.getByRole('button', { name: 'O botão será liberado no horário de início' });
  await expect(enter).toBeDisabled();
  issue = 'O console não respondeu. Vamos tentar novamente.';
  await expect(page.getByRole('status').filter({ hasText: issue })).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole('link', { name: 'Fale com o suporte' })).toHaveAttribute('href', '/suporte');
  await expect(page.getByText('Começa em')).toBeVisible();
  await expect(enter).toBeDisabled();
  issue = null;
  await expect(page.getByRole('link', { name: 'Fale com o suporte' })).toHaveCount(0, { timeout: 10000 });
  await expect(page.getByText('Começa em')).toBeVisible();
  expect(errors).toEqual([]);
});

test('Card 562: console em uso antes da vez é informação, após o início é aviso', async ({ page }) => {
  let started = false;
  const errors = await setupRoom(page, () => makePreparingRoom(
    { status: 'pending', message: '', occupied: true, issue: 'O console está ocupado. Vamos tentar novamente.' },
    { starts_at: started ? NOW : '2026-12-01T15:10:00Z', ends_at: '2026-12-01T15:40:00Z' },
  ));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText('O console está em uso até sua vez.')).toBeVisible();
  await expect(page.getByText('O console está ocupado. Vamos tentar novamente.')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Fale com o suporte' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'O botão será liberado no horário de início' })).toBeDisabled();
  started = true;
  await expect(page.getByText('O console está ocupado. Vamos tentar novamente.')).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('O console está em uso até sua vez.')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 562: falha transitória aparece sem frases aleatórias e some ao retomar', async ({ page }) => {
  let issue: string | null = 'O console não respondeu. Vamos tentar novamente.';
  const errors = await setupRoom(page, () => makePreparingRoom({ status: 'pending', message: '', issue }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText(issue)).toBeVisible();
  await expect(page.getByRole('link', { name: 'Fale com o suporte' })).toHaveAttribute('href', '/suporte');
  await expect(page.locator('.waiting-card-countdown [class*="phrase"] span')).toHaveCount(0);
  issue = null;
  await expectCurrentPhraseVisible(page);
  expect(errors).toEqual([]);
});

test('Card 562: tentativa anterior falhou sem esconder a etapa atual', async ({ page }) => {
  let stage = 'console_join';
  const warning = 'A tentativa anterior falhou: o console não respondeu. Tentando novamente.';
  const errors = await setupRoom(page, () => makePreparingRoom({ status: 'pending', message: '', previous_issue: warning, stage }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText(warning)).toBeVisible();
  await expect(page.getByText('Console respondeu, conectando')).toBeVisible();
  await expect(page.locator('.waiting-card-countdown [class*="phrase"]')).toBeHidden();
  stage = 'media_video';
  await expect(page.getByText('Recebendo a imagem e abrindo o jogo')).toBeVisible({ timeout: 10000 });
  await expect(page.getByText(warning)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 562: falha terminal elegível mantém a remarcação existente', async ({ page }) => {
  const errors = await setupRoom(page, () => makePreparingRoom(
    { status: 'failed', message: 'O prazo para preparar o console terminou.' },
    { status: 'needs_resolution', recovery: { minutes: 30, refund_cents: 0 } },
  ));
  const option = { game_id: 'game', title: 'Spider-Man 2', starts_at: '2026-12-01T16:00:00Z', console: 'PS5-02', console_id: 'console-2' };
  await page.route(`**/api/reservations/${RES_ID}/recovery`, route => route.fulfill({
    json: { minutes: 30, refund_cents: 0, same_game: option, other_games: [], suggestions: [option] },
  }));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText('O prazo para preparar o console terminou.')).toBeVisible();
  await expect(page.getByRole('button', { name: /Remarcar Spider-Man 2/ })).toBeVisible();
  expect(errors).toEqual([]);
});

test('Card 561: ausência de preparation exibe apenas as frases atuais sem erro', async ({ page }) => {
  const errors = await setupRoom(page, () => makePreparingRoom(undefined));
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText('Preparando o jogo no console');
  await expectCurrentPhraseVisible(page);
  await expect(page.locator('.waiting-card-countdown [aria-live="polite"]')).toHaveCount(1);
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  await expect(page.locator('[data-stage]')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 561: ausência de preparation.stage mantém aria-live montado e mostra etapa real quando chega', async ({ page }) => {
  let currentStage: string | undefined;
  const errors = await setupRoom(page, () =>
    makePreparingRoom({
      status: 'pending',
      message: '',
      deadline_at: '2026-12-01T15:03:00Z',
      ...(currentStage ? { stage: currentStage } : {}),
    }),
  );
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText('Preparando o jogo no console');
  await expectCurrentPhraseVisible(page);
  const liveRegion = page.locator('.waiting-card-countdown [aria-live="polite"]');
  await expect(liveRegion).toHaveCount(1);
  await expect(liveRegion).toHaveText('');
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  await expect(page.locator('[data-stage]')).toHaveCount(0);

  // Chega etapa real no polling seguinte sem remontar a região viva
  currentStage = 'session_created';
  await expect(liveRegion.locator('[data-stage="session_created"]')).toBeVisible({ timeout: 8000 });
  await expect(liveRegion.getByText('Chamando o console', { exact: true })).toBeVisible();
  await expect(liveRegion.getByText(ESTIMATE_TEXT, { exact: true })).toBeVisible();
  await expectCurrentPhraseVisible(page);
  expect(errors).toEqual([]);
});

for (const [stage, expectedLabel] of STAGES) {
  test(`Card 561: etapa ${stage} exibe "${expectedLabel}" e estimativa junto das frases`, async ({ page }) => {
    const errors = await setupRoom(page, () =>
      makePreparingRoom({
        status: 'pending',
        message: '',
        deadline_at: '2026-12-01T15:03:00Z',
        stage,
      }),
    );
    await page.goto(`/sessoes/${RES_ID}`);
    await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText('Preparando o jogo no console');
    const stageBox = page.locator(`[data-stage="${stage}"]`);
    await expect(stageBox).toBeVisible();
    await expect(stageBox.getByText(expectedLabel, { exact: true })).toBeVisible();
    await expect(stageBox.getByText(ESTIMATE_TEXT, { exact: true })).toBeVisible();
    await expect(page.getByText(stage, { exact: true })).toHaveCount(0);
    await expectCurrentPhraseVisible(page);
    expect(errors).toEqual([]);
  });
}

for (const unknownStage of ['network_firewall', 'etapa_futura_desconhecida']) {
  test(`Card 561: etapa desconhecida (${unknownStage}) cai em fallback seguro só com as frases`, async ({ page }) => {
    const errors = await setupRoom(page, () =>
      makePreparingRoom({
        status: 'pending',
        message: '',
        deadline_at: '2026-12-01T15:03:00Z',
        stage: unknownStage,
      }),
    );
    await page.goto(`/sessoes/${RES_ID}`);
    await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText('Preparando o jogo no console');
    await expectCurrentPhraseVisible(page);
    await expect(page.locator('[data-stage]')).toHaveCount(0);
    await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
    await expect(page.getByText(unknownStage)).toHaveCount(0);
    expect(errors).toEqual([]);
  });
}

test('Card 561 (RV813): stage junto de prazo vencido não exibe etapa nem estimativa', async ({ page }) => {
  const errors = await setupRoom(page, () =>
    makePreparingRoom({
      status: 'pending',
      message: '',
      deadline_at: '2026-12-01T14:59:00Z',
      stage: 'console_join',
    }),
  );
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText(/O prazo para preparar o console terminou/)).toBeVisible();
  await expect(page.locator('[data-stage]')).toHaveCount(0);
  await expect(page.getByText('Console respondeu, conectando')).toHaveCount(0);
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 561 (RV813): stage junto de blocked não exibe etapa nem estimativa', async ({ page }) => {
  const publicMessage = 'O console está em uma pausa de segurança até 12:10.';
  const errors = await setupRoom(page, () =>
    makePreparingRoom({
      status: 'blocked',
      message: publicMessage,
      retry_at: '2026-12-01T15:10:00Z',
      deadline_at: '2026-12-01T15:13:00Z',
      stage: 'console_join',
    }),
  );
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText(publicMessage);
  await expect(page.locator('[data-stage]')).toHaveCount(0);
  await expect(page.getByText('Console respondeu, conectando')).toHaveCount(0);
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 561 (RV813): stage junto de failed não exibe etapa nem estimativa', async ({ page }) => {
  const failureMessage = 'Não foi possível preparar o console a tempo.';
  const errors = await setupRoom(page, () =>
    makePreparingRoom(
      {
        status: 'failed',
        message: failureMessage,
        deadline_at: '2026-12-01T15:03:00Z',
        stage: 'media_video',
      },
      { status: 'needs_resolution' },
    ),
  );
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByText(failureMessage, { exact: true })).toBeVisible();
  await expect(page.locator('[data-stage]')).toHaveCount(0);
  await expect(page.getByText('Recebendo a imagem e abrindo o jogo')).toHaveCount(0);
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Card 561 (RV813): stage junto de error não exibe etapa nem estimativa', async ({ page }) => {
  const errors = await setupRoom(page, () =>
    makePreparingRoom({
      status: 'error',
      message: '',
      deadline_at: '2026-12-01T15:03:00Z',
      stage: 'control_ack',
    }),
  );
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.locator('.waiting-card-countdown').getByRole('status')).toHaveText('Preparando o jogo no console');
  await expect(page.locator('[data-stage]')).toHaveCount(0);
  await expect(page.getByText('Estabelecendo a conexão')).toHaveCount(0);
  await expect(page.getByText(ESTIMATE_TEXT)).toHaveCount(0);
  expect(errors).toEqual([]);
});

for (const viewport of [
  { name: 'mobile-390', width: 390, height: 844 },
  { name: 'tablet-820', width: 820, height: 1180 },
  { name: 'desktop-1440', width: 1440, height: 900 },
  { name: 'landscape-844x390', width: 844, height: 390 },
]) {
  test.describe(`Card 561 layout responsivo (${viewport.name})`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    test('etapa real + estimativa + frases sem corte, sobreposição ou rolagem lateral', async ({ page }) => {
      const errors = await setupRoom(page, () =>
        makePreparingRoom({
          status: 'pending',
          message: '',
          deadline_at: '2026-12-01T15:03:00Z',
          stage: 'media_video',
        }),
      );
      await page.goto(`/sessoes/${RES_ID}`);

      const stageBox = page.locator('[data-stage="media_video"]');
      const btn = page.getByRole('button', { name: 'Preparando o console…', exact: true });

      await expect(stageBox).toBeVisible();
      await expect(stageBox.getByText('Recebendo a imagem e abrindo o jogo', { exact: true })).toBeVisible();
      await expect(stageBox.getByText(ESTIMATE_TEXT, { exact: true })).toBeVisible();
      await expectCurrentPhraseVisible(page);
      await expect(btn).toBeDisabled();

      const layout = await page.evaluate(() => {
        const doc = document.documentElement;
        const card = document.querySelector('.waiting-card-countdown') as HTMLElement | null;
        const stage = card?.querySelector('[data-stage]') as HTMLElement | null;
        const phrase = card?.querySelector('[class*="phrase"]') as HTMLElement | null;
        const button = card?.querySelector('button.btn.primary') as HTMLElement | null;
        if (!card || !stage || !phrase || !button) return null;

        const cardRect = card.getBoundingClientRect();
        const stageRect = stage.getBoundingClientRect();
        const phraseRect = phrase.getBoundingClientRect();
        const buttonRect = button.getBoundingClientRect();

        return {
          pageOverflow: doc.scrollWidth > doc.clientWidth,
          cardOverflow: card.scrollWidth > card.clientWidth + 1,
          stageFitsCard: stageRect.left >= cardRect.left - 1 && stageRect.right <= cardRect.right + 1,
          stageAbovePhrase: stageRect.bottom <= phraseRect.top + 1,
          phraseAboveButton: phraseRect.bottom <= buttonRect.top + 1,
        };
      });

      expect(layout).not.toBeNull();
      expect(layout!.pageOverflow).toBe(false);
      expect(layout!.cardOverflow).toBe(false);
      expect(layout!.stageFitsCard).toBe(true);
      expect(layout!.stageAbovePhrase).toBe(true);
      expect(layout!.phraseAboveButton).toBe(true);
      expect(errors).toEqual([]);

      if (process.env.CARD561_SHOT_DIR) {
        await page.locator('.waiting-card-countdown').screenshot({
          path: `${process.env.CARD561_SHOT_DIR}/card561-rv813-${viewport.name}.png`,
        });
      }
    });
  });
}
