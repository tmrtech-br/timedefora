/** Card 582: ponto único do termo ConnectionTerms (MEL-0015-v3) abaixo da política de cancelamento, remoção do texto de cancelamento no checkout, termo ligado/desligado, alvos >= 44 px via elementFromPoint em 360/390/414/844x390/820/1440 e toggle superadmin. */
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

async function openCheckout(page: Page, opts: { withTerms?: boolean } = {}) {
  const withTerms = opts.withTerms ?? true;
  const checkoutPayloads: Array<Record<string, unknown>> = [];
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
    connection_policy: withTerms ? MEL0015_V3 : null,
  };
  await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
    if (path === '/api/reservations/r1' && method === 'GET') {
      await route.fulfill({ json: reservation });
      return true;
    }
    if (path === '/api/reservations/r1/checkout' && method === 'POST') {
      checkoutPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      await route.fulfill({ json: { free: true } });
      return true;
    }
    return false;
  });
  await page.goto('/checkout/r1');
  return { checkoutPayloads };
}

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  return box!;
}

async function probeHitbox(locator: Locator) {
  return locator.evaluate((el) => {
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
}

function boxesOverlap(
  a: { x: number; y: number; width: number; height: number },
  b: { x: number; y: number; width: number; height: number },
) {
  return !(a.x + a.width <= b.x + 0.5 || b.x + b.width <= a.x + 0.5
    || a.y + a.height <= b.y + 0.5 || b.y + b.height <= a.y + 0.5);
}

const noSideScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

const VIEWPORTS = [[360, 800], [390, 844], [414, 896], [844, 390], [820, 1180], [1440, 900]] as const;

for (const [width, height] of VIEWPORTS) {
  test(`checkout ${width}x${height} (termo ligado): ponto único abaixo da política, sem texto de cancelamento e alvos >= 44 px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openCheckout(page, { withTerms: true });

    const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
    const netCard = page.getByRole('region', { name: 'Teste de conexão', exact: true });
    await expect(pay).toBeVisible();
    await expect(netCard).toBeVisible();

    // Aviso de PSN/saves somente dentro do termo (sem bloco extra na tela de checkout).
    await expect(page.getByText(/Importante antes de pagar/i)).toHaveCount(0);
    await expect(page.getByText(/Os jogos não ficam salvos para você/i)).toHaveCount(0);
    await expect(page.getByText(/conta PlayStation Network \(PSN\) do proprietário/i)).toHaveCount(0);

    // Texto de cancelamento removido da tela de checkout (permanece apenas nas políticas).
    await expect(page.getByText(/Cancelando com pelo menos/i)).toHaveCount(0);
    await expect(page.getByText(/reembolso integral é automático/i)).toHaveCount(0);
    await expect(page.getByText(/art\. 49 do CDC/i)).toHaveCount(0);

    // Frase de aceite coerente com termo ligado.
    await expect(pay).toContainText('Ao pagar, você declara ciência dos documentos abaixo:');

    // Ponto de entrada ÚNICO do termo em toda a página (removido do card de teste de conexão).
    const allTermsButtons = page.getByRole('button', { name: /Regras da Sessão, Conexão e Pagamento/i });
    await expect(allTermsButtons).toHaveCount(1);
    await expect(netCard.getByRole('button')).toHaveCount(1);
    const netBtn = netCard.getByRole('button', { name: 'Abrir teste de conexão', exact: true });
    await expect(netBtn).toBeVisible();
    await expect(netCard.getByRole('button', { name: /Regras da Sessão/i })).toHaveCount(0);

    // Links/botões do card de pagamento com alvo >= 44 px e sem sobreposição.
    const payBtn = pay.getByRole('button', { name: 'Pagar com Pix' });
    const cancelLink = pay.getByRole('link', { name: 'Política de cancelamento e reembolso', exact: true });
    const termsLink = pay.getByRole('button', { name: MEL0015_V3.title, exact: true });
    const cancelBtn = pay.getByRole('button', { name: 'Cancelar reserva provisória' });

    await expect(payBtn).toBeVisible();
    await expect(cancelLink).toBeVisible();
    await expect(termsLink).toBeVisible();
    await expect(cancelBtn).toBeVisible();

    // Prova real com document.elementFromPoint em todos os links/botões do checkout.
    for (const target of [payBtn, cancelLink, termsLink, cancelBtn, netBtn]) {
      const hit = await probeHitbox(target);
      expect(hit.width).toBeGreaterThanOrEqual(44);
      expect(hit.height).toBeGreaterThanOrEqual(44);
      expect(hit.allPointsOk).toBe(true);
      expect(hit.realHitHeight).toBeGreaterThanOrEqual(44);
    }

    // Link do termo fica logo ABAIXO de "Política de cancelamento e reembolso", sem sobreposição.
    const payBox = await boxOf(payBtn);
    const cancelLinkBox = await boxOf(cancelLink);
    const termsLinkBox = await boxOf(termsLink);
    const cancelBtnBox = await boxOf(cancelBtn);

    expect(termsLinkBox.y).toBeGreaterThanOrEqual(cancelLinkBox.y + cancelLinkBox.height - 0.5);
    expect(boxesOverlap(payBox, cancelLinkBox)).toBe(false);
    expect(boxesOverlap(cancelLinkBox, termsLinkBox)).toBe(false);
    expect(boxesOverlap(termsLinkBox, cancelBtnBox)).toBe(false);

    await noSideScroll(page);

    // Abre o modal ConnectionTerms pelo ponto de entrada único no checkout.
    await termsLink.click();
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

  test(`checkout ${width}x${height} (termo desligado): frase coerente, sem botão de termo e sem texto de cancelamento`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openCheckout(page, { withTerms: false });

    const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
    const netCard = page.getByRole('region', { name: 'Teste de conexão', exact: true });
    await expect(pay).toBeVisible();

    await expect(page.getByText(/Cancelando com pelo menos/i)).toHaveCount(0);
    await expect(page.getByText(/art\. 49 do CDC/i)).toHaveCount(0);

    await expect(pay).toContainText('Ao pagar, você declara ciência da política abaixo:');
    await expect(pay).not.toContainText('dos documentos abaixo:');

    await expect(page.getByRole('button', { name: /Regras da Sessão/i })).toHaveCount(0);
    await expect(netCard.getByRole('button')).toHaveCount(1);

    const cancelLink = pay.getByRole('link', { name: 'Política de cancelamento e reembolso', exact: true });
    const cancelBtn = pay.getByRole('button', { name: 'Cancelar reserva provisória' });
    const netBtn = netCard.getByRole('button', { name: 'Abrir teste de conexão', exact: true });

    for (const target of [cancelLink, cancelBtn, netBtn]) {
      const hit = await probeHitbox(target);
      expect(hit.width).toBeGreaterThanOrEqual(44);
      expect(hit.height).toBeGreaterThanOrEqual(44);
      expect(hit.allPointsOk).toBe(true);
      expect(hit.realHitHeight).toBeGreaterThanOrEqual(44);
    }

    expect(boxesOverlap(await boxOf(cancelLink), await boxOf(cancelBtn))).toBe(false);
    await noSideScroll(page);
  });
}

test('aceite do termo continua registrando connection_consent ao pagar com Pix (ligado vs desligado)', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { checkoutPayloads: withTermsPayloads } = await openCheckout(page, { withTerms: true });
  await page.getByRole('button', { name: 'Pagar com Pix' }).click();
  await expect.poll(() => withTermsPayloads.length).toBe(1);
  expect(withTermsPayloads[0]).toMatchObject({
    method: 'pix',
    connection_consent: {
      accepted: true,
      version: MEL0015_V3.version,
    },
  });

  const { checkoutPayloads: withoutTermsPayloads } = await openCheckout(page, { withTerms: false });
  await page.getByRole('button', { name: 'Pagar com Pix' }).click();
  await expect.poll(() => withoutTermsPayloads.length).toBe(1);
  expect(withoutTermsPayloads[0]).toEqual({ method: 'pix' });
});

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
