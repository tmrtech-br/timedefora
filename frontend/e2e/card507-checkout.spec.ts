import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 507: redesenho da tela de pagamento e do retorno (só layout). Tudo mockado.
test.beforeEach(() => assertNotProduction('card507-checkout'));

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

async function open(page: Page, url: string, overrides: object = {}) {
  const reservation = { id: 'r1', code: 'LP-EX4MPL', status: 'pending_payment', mode: 'queue', minutes: 10, starts_at: at(60), ends_at: at(70),
    server_time: at(0), hold_expires_at: at(5), price_cents: 1000, discount_cents: 0, total_cents: 1000, refund_min_minutes: 120,
    game: { title: 'Nome do jogo reservado', slug: 'jogo', cover_url: null }, console_name: 'PS5-0001', payment: null,
    connection_policy: { title: 'Requisitos de conexão e pagamento', body: 'Texto.', version: 'v1' },
    checkout_provider: { name: 'mercadopago', environment: 'live' }, ...overrides };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/reservations/r1') return false;
    await route.fulfill({ json: reservation });
    return true;
  });
  await page.goto(url);
}

const noSideScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

// Card 659: selo, aviso do prazo e rodapé seguem quem cobra de verdade.
for (const [label, checkout_provider, seal, note] of [
  ['Stripe de teste', { name: 'stripe', environment: 'test' }, 'Processado por Stripe (ambiente de teste)', 'processado pelo Stripe, em ambiente de teste'],
  ['simulado', { name: 'simulated', environment: 'test' }, 'Pagamento simulado', 'Pagamento simulado: nenhuma cobrança real é feita.'],
  ['API sem a informação', null, null, 'Fechar esta página não cancela um pagamento em andamento.'],
] as const) {
  test(`pagamento com ${label}: nenhum texto atribui a cobrança ao Mercado Pago`, async ({ page }) => {
    await open(page, '/checkout/r1', { checkout_provider });
    const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
    await expect(pay).toContainText('Depois disso, o horário é liberado.');
    if (seal) await expect(pay.getByText(seal, { exact: true })).toBeVisible();
    else await expect(pay).not.toContainText('Processado por');
    await expect(page.getByText(note)).toBeVisible();
    await expect(pay.locator('img')).toHaveCount(0);
    await expect(page.getByRole('main')).not.toContainText('Mercado Pago');
  });
}

for (const width of [390, 820, 1440]) {
  test(`pagamento em ${width}px: prazo, total, Pagar e Cancelar num cartão só`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page, '/checkout/r1');
    const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
    await expect(pay).toContainText(/Reserva provisória\s*•\s*[\d:]+ restantes/);
    await expect(pay).toContainText('Depois disso, o horário é liberado.');
    await expect(pay).toContainText('Total a pagar');
    await expect(pay.getByText('Processado por Mercado Pago', { exact: true })).toBeVisible();
    // Correção do dono: o símbolo do Mercado Pago vai junto do texto, servido daqui.
    await expect(pay.locator('img')).toHaveCount(1);
    await expect(pay.locator('img')).toHaveAttribute('src', '/assets/mercado-pago.svg');
    expect(await pay.locator('img').evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0)).toBe(true);
    await expect(pay.getByRole('button', { name: 'requisitos de conexão e pagamento' })).toBeVisible();
    await expect(page.getByText('Fechar esta página não cancela um pagamento em andamento.')).toBeVisible();

    const cancel = (await pay.getByRole('button', { name: 'Cancelar reserva provisória' }).boundingBox())!;
    const card = (await pay.boundingBox())!;
    // Correção do dono: botão menor e no vermelho de perigo do sistema.
    expect(cancel.width).toBeLessThan(card.width * 0.8);
    await expect(pay.getByRole('button', { name: 'Cancelar reserva provisória' })).toHaveClass(/\bdanger\b/);
    expect(cancel.height).toBeGreaterThanOrEqual(44);

    const summary = page.getByRole('region', { name: 'Nome do jogo reservado' });
    await expect(summary.getByRole('listitem')).toHaveText(['Console: PS5-0001', 'Tempo: 10 minutos']);
    const box = (await summary.boundingBox())!;
    // Abaixo de 860px o pagamento vem primeiro; acima, ao lado do resumo.
    if (width < 860) expect(card.y).toBeLessThan(box.y);
    else {
      expect(card.x).toBeGreaterThan(box.x + box.width - 1);
      // Correção do dono: as duas colunas terminam na mesma altura.
      const net = (await page.getByRole('region', { name: 'Teste de conexão' }).boundingBox())!;
      expect(Math.abs((net.y + net.height) - (card.y + card.height))).toBeLessThanOrEqual(1);
    }
    await noSideScroll(page);
  });

  test(`retorno em ${width}px: cartão no mesmo visual, resumo em linhas`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page, '/checkout/retorno?reserva=r1', { status: 'confirmed', hold_expires_at: null });
    await expect(page.getByText('Reserva LP-EX4MPL', { exact: true }).first()).toBeVisible();
    const card = page.locator('[data-state="paid"]');
    await expect(card).toHaveCSS('border-radius', '14px');
    const rows = await card.locator('dt').evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().x)));
    expect(new Set(rows).size).toBe(1);
    await noSideScroll(page);
  });
}

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900], [844, 390]] as const) {
  test(`janela de cancelar em ${width}x${height}: sem "Fechar"; Esc e clique fora mantêm a reserva`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    let cancels = 0;
    page.on('request', (request) => { if (request.url().endsWith('/reservations/r1/cancel')) cancels += 1; });
    await open(page, '/checkout/r1');
    const start = page.getByRole('button', { name: 'Cancelar reserva provisória' });
    const dialog = page.getByRole('dialog', { name: 'Cancelar a reserva provisória?' });
    await start.click();
    await expect(dialog.getByRole('button')).toHaveText(['Cancelar reserva', 'Voltar']);
    await expect(dialog.getByRole('button', { name: 'Voltar' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await start.click();
    await page.mouse.click(5, 5);
    await expect(dialog).toHaveCount(0);
    expect(cancels).toBe(0);
    await noSideScroll(page);
  });
}

test('prazo vencido: aviso de expirada e o total no mesmo cartão', async ({ page }) => {
  await open(page, '/checkout/r1', { status: 'expired' });
  const pay = page.getByRole('region', { name: 'Pagamento da reserva' });
  await expect(pay.getByRole('alert')).toContainText('A reserva provisória expirou');
  await expect(pay.getByRole('link', { name: 'Fazer nova reserva' })).toBeVisible();
  await expect(pay.getByRole('button')).toHaveCount(0);
});
