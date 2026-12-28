/** Card 582: modal ConnectionTerms (MEL-0015-v3), alvos >= 44 px em 390/844x390/820/1440, sem bloco extra e toggle superadmin. */
import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

test.beforeEach(() => assertNotProduction('card582-termo-psn-save'));

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

const MEL0015_V3 = {
  title: 'Regras da Sessão, Conexão e Pagamento',
  version: 'MEL-0015-v3:deadbeef',
  body: [
    'Estas regras integram a contratação realizada na plataforma Time de Fora.',
    '',
    '## 1. Conta PSN do proprietário e progresso dos jogos',
    'A sessão é executada exclusivamente na conta PlayStation Network (PSN) do proprietário do console. Você não pode fazer login, vincular ou utilizar sua própria conta PSN, trocar de perfil no console, acessar dados da conta do proprietário nem realizar compras ou resgates.',
    '',
    'Os jogos não ficam salvos para você: o progresso, saves, configurações e demais dados gerados durante a sessão não são mantidos entre sessões e não são salvos nem transferidos para a sua conta.',
    '',
    '## 2. Requisitos de conexão e teste de rede',
    'Para melhor experiência, recomendamos download de 50 Mbps ou mais, latência de até 100 ms e variação de até 30 ms no teste de conexão da plataforma.',
    '',
    '## 3. Pagamento, cancelamento e reembolso',
    'O pagamento por Pix ocorre pelo intermediador identificado no checkout (Mercado Pago).',
    '',
    '## 4. Registro de ciência',
    'Ao pagar, registramos a versão deste texto, o hash do conteúdo exibido e a categoria do resultado do teste.',
  ].join('\n'),
};

async function openCheckout(page: Page) {
  const reservation = {
    id: 'r1',
    code: 'LP-582TST',
    status: 'pending_payment',
    mode: 'queue',
    minutes: 30,
    starts_at: at(60),
    ends_at: at(90),
    server_time: at(0),
    hold_expires_at: at(5),
    price_cents: 2500,
    discount_cents: 0,
    total_cents: 2500,
    refund_min_minutes: 120,
    game: { title: 'Astro Bot', slug: 'astro-bot', cover_url: null },
    console_name: 'PS5-01',
    payment: null,
    connection_policy: MEL0015_V3,
  };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/reservations/r1') return false;
    await route.fulfill({ json: reservation });
    return true;
  });
  await page.goto('/checkout/r1');
}

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  return box!;
}

const noSideScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

for (const [width, height] of [[360, 800], [390, 844], [414, 896], [844, 390], [820, 1180], [1440, 900]] as const) {
  test(`checkout ${width}x${height}: MEL-0015-v3 somente no termo e alvos >= 44 px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openCheckout(page);

    const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
    await expect(pay).toBeVisible();

    // Ajuste do dono: aviso somente dentro do termo (sem bloco extra na tela de checkout).
    await expect(page.getByText(/Importante antes de pagar/i)).toHaveCount(0);
    await expect(page.getByText(/Os jogos não ficam salvos para você/i)).toHaveCount(0);
    await expect(page.getByText(/conta PlayStation Network \(PSN\) do proprietário/i)).toHaveCount(0);

    // Links existentes no checkout e botão de termo com alvo >= 44 px.
    const cancelLink = pay.getByRole('link', { name: 'política de cancelamento e reembolso' });
    const inlineTermsBtn = pay.getByRole('button', { name: 'regras da sessão, conexão e pagamento' });
    const cardTermsBtn = page.getByRole('button', { name: 'Regras da Sessão, Conexão e Pagamento', exact: true });

    const cancelBtn = pay.getByRole('button', { name: 'Cancelar reserva provisória' });

    await expect(cancelLink).toBeVisible();
    await expect(inlineTermsBtn).toBeVisible();
    await expect(cardTermsBtn).toBeVisible();

    // Prova real com document.elementFromPoint: centro e bordas superior/inferior (e esquerda/direita)
    // dos DOIS links (e do botão Cancelar) resolvem para o elemento certo, sem sobreposição,
    // sem largura 0px e com alvo real contínuo >= 44 px em todos os viewports (360/390/414/844x390/820/1440).
    const probeHitbox = async (locator: Locator) => locator.evaluate((el) => {
      el.scrollIntoView({ block: 'center' });
      const rect = el.getBoundingClientRect();
      const hitsOwn = (x: number, y: number) => {
        const topEl = document.elementFromPoint(x, y);
        return Boolean(topEl && (topEl === el || el.contains(topEl)));
      };
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const allPointsOk = rect.width > 0 && rect.height > 0
        && hitsOwn(cx, cy)
        && hitsOwn(cx, rect.top + 2)
        && hitsOwn(cx, rect.bottom - 2)
        && hitsOwn(rect.left + 4, cy)
        && hitsOwn(rect.right - 4, cy);
      // Mede a altura real contínua (em px) onde elementFromPoint resolve para este elemento.
      const startY = Math.round(cy);
      let topY = startY;
      while (topY > 0 && hitsOwn(cx, topY - 1)) topY -= 1;
      let botY = startY;
      while (botY < window.innerHeight - 1 && hitsOwn(cx, botY + 1)) botY += 1;
      return {
        width: rect.width,
        height: rect.height,
        allPointsOk,
        realHitHeight: hitsOwn(cx, startY) ? (botY - topY + 1) : 0,
      };
    });

    const cancelLinkHit = await probeHitbox(cancelLink);
    const inlineTermsHit = await probeHitbox(inlineTermsBtn);
    const cancelBtnHit = await probeHitbox(cancelBtn);

    expect(cancelLinkHit.width).toBeGreaterThan(0);
    expect(inlineTermsHit.width).toBeGreaterThan(0);
    expect(cancelLinkHit.allPointsOk).toBe(true);
    expect(inlineTermsHit.allPointsOk).toBe(true);
    expect(cancelBtnHit.allPointsOk).toBe(true);
    expect(cancelLinkHit.height).toBeGreaterThanOrEqual(44);
    expect(inlineTermsHit.height).toBeGreaterThanOrEqual(44);
    expect(cancelLinkHit.realHitHeight).toBeGreaterThanOrEqual(44);
    expect(inlineTermsHit.realHitHeight).toBeGreaterThanOrEqual(44);

    // Garante ausência de sobreposição entre os retângulos dos dois links.
    const aBox = await boxOf(cancelLink);
    const bBox = await boxOf(inlineTermsBtn);
    const overlaps = !(aBox.x + aBox.width <= bBox.x + 0.5 || bBox.x + bBox.width <= aBox.x + 0.5
      || aBox.y + aBox.height <= bBox.y + 0.5 || bBox.y + bBox.height <= aBox.y + 0.5);
    expect(overlaps).toBe(false);

    expect((await boxOf(cardTermsBtn)).height).toBeGreaterThanOrEqual(44);
    await noSideScroll(page);

    // Abre o modal ConnectionTerms pelo link existente no checkout.
    await inlineTermsBtn.click();
    const dialog = page.getByRole('dialog', { name: MEL0015_V3.title });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('conta PlayStation Network (PSN) do proprietário do console');
    await expect(dialog).toContainText('Os jogos não ficam salvos para você');

    const okBtn = dialog.getByRole('button', { name: 'Entendi!', exact: true });
    await expect(okBtn).toBeVisible();
    const okBox = await boxOf(okBtn);
    expect(okBox.height).toBeGreaterThanOrEqual(44);
    expect(okBox.y + okBox.height).toBeLessThanOrEqual(height + 1);
    await noSideScroll(page);

    await okBtn.click();
    await expect(dialog).toBeHidden();
  });
}

test('tela de reserva não exibe bloco extra de resumo de PSN/saves', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/catalog/games/astro-bot') return false;
    await route.fulfill({
      json: {
        id: 'g1',
        slug: 'astro-bot',
        title: 'Astro Bot',
        short_description: 'Aventura',
        description: 'Aventura em plataforma.',
        cover_url: null,
        banner_url: null,
        platforms: [{ code: 'PS5', name: 'PlayStation 5' }],
        genres: ['Aventura'],
        age_rating: 'L',
        requirements: '',
        status: 'available',
        status_label: 'Disponível',
        is_demo: false,
        coming_soon: false,
        rate_cents_per_minute: 50,
        min_minutes: 10,
        max_minutes: 120,
        packages: [{ minutes: 10, price_cents: 500, promotion: false }],
        availability: {
          server_time: at(0),
          notice: 'Disponível agora.',
          consoles: [{
            console_id: 'c1',
            console_name: 'PS5-01',
            messages: [],
            queue_size: 0,
            playing_now: null,
            current_window: null,
            next_window: null,
            queue_max_minutes: 120,
            packages: [{ minutes: 10, price_cents: 500, fits: true, estimated_start_at: at(0), estimated_end_at: at(10) }],
            queue: [],
          }],
        },
        public_stream: null,
        is_favorite: false,
        commercially_licensed: true,
        cancellation_policy: { title: 'Política de Cancelamento', body: 'Texto.', version: '2.0' },
        cancellation_accepted: true,
      },
    });
    return true;
  });

  await page.goto('/jogos/astro-bot');
  await expect(page.getByRole('heading', { name: 'Astro Bot' })).toBeVisible();
  await expect(page.getByText(/Aviso da sessão/i)).toHaveCount(0);
  await expect(page.getByText(/não ficam salvos/i)).toHaveCount(0);
  await expect(page.getByText(/conta PSN do proprietário/i)).toHaveCount(0);
});

test('Parâmetros: toggle checkout_connection_consent_enabled fica desabilitado para admin comum e ativo só para superadmin', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const settingsPayload = {
    values: {
      checkout_connection_consent_enabled: false,
      checkout_connection_policy_version: 'MEL-0015-v3',
    },
    defaults: {
      checkout_connection_consent_enabled: false,
      checkout_connection_policy_version: 'MEL-0015-v1-minuta',
    },
    critical: ['checkout_connection_consent_enabled', 'checkout_connection_policy_version'],
  };
  const paymentAccountPayload = {
    account: null, provider: 'mercadopago', environment: 'test', token_configured: false,
    webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago',
    last_webhook: null, payments_live: false,
  };

  // 1) Admin comum: toggle aparece desabilitado (não pode ligar).
  await installMockApi(page, makeUserSession(['admin']), async ({ route, path, method }) => {
    if (method !== 'GET') return false;
    if (path === '/api/admin/settings') { await route.fulfill({ json: settingsPayload }); return true; }
    if (path === '/api/admin/settings/payment-account') { await route.fulfill({ json: paymentAccountPayload }); return true; }
    if (path.startsWith('/api/admin/')) { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  const adminSwitch = page.getByRole('switch', { name: /Termo de sessão e conexão no checkout/i });
  await expect(adminSwitch).toBeVisible();
  await expect(adminSwitch).toBeDisabled();

  // 2) Superadmin: toggle habilitado e envia PUT /api/admin/settings/checkout_connection_consent_enabled.
  let putBody: Record<string, unknown> | null = null;
  let enabledState = false;
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (path === '/api/admin/settings' && method === 'GET') {
      await route.fulfill({
        json: {
          ...settingsPayload,
          values: { ...settingsPayload.values, checkout_connection_consent_enabled: enabledState },
        },
      });
      return true;
    }
    if (path === '/api/admin/settings/checkout_connection_consent_enabled' && method === 'PUT') {
      putBody = route.request().postDataJSON() as Record<string, unknown>;
      enabledState = Boolean(putBody.value);
      await route.fulfill({ json: { ok: true } });
      return true;
    }
    if (path === '/api/admin/settings/payment-account' && method === 'GET') {
      await route.fulfill({ json: paymentAccountPayload });
      return true;
    }
    if (path.startsWith('/api/admin/') && method === 'GET') {
      await route.fulfill({ json: [] });
      return true;
    }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  const superSwitch = page.getByRole('switch', { name: /Termo de sessão e conexão no checkout/i });
  await expect(superSwitch).toBeEnabled();
  await superSwitch.click();
  const confirmDialog = page.getByRole('dialog', { name: 'Confirmar alteração' });
  await expect(confirmDialog).toBeVisible();
  await confirmDialog.getByRole('button', { name: 'Confirmar' }).click();
  await expect(confirmDialog).toBeHidden();
  expect(putBody).toEqual({ value: true, reason: '' });
  await expect(superSwitch).toHaveAttribute('aria-checked', 'true');
});
