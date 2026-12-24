import { expect, test, type Page } from '@playwright/test';
// Resposta REAL do backend (banco descartável) para o caso do dono: Fortnite no PS5-TDF-0001 do proprietário TMA,
// R$ 1,00/min pelo console dele e sem tarifa por minuto da plataforma (rate_cents_per_minute = 0).
import real from './fixtures/card509-dono-fortnite.json';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

async function open(page: Page, width: number, height: number, limit = 480, durations?: number[]) {
  await page.setViewportSize({ width, height });
  const data = structuredClone(real);
  // Janela mais curta: só as durações que ainda cabem.
  for (const c of data.availability.consoles) {
    // Outras faixas de proprietário: troca só a lista de durações ofertadas.
    if (durations) c.packages = durations.map((minutes) => ({ ...c.packages[0], minutes, price_cents: minutes * 100, fits: true }));
    c.packages = c.packages.map((p) => ({ ...p, fits: p.fits && p.minutes <= limit }));
  }
  await installMockApi(page, makeUserSession(), async ({ route, path, url }) => {
    if (path === '/api/catalog/games/fortnite') { await route.fulfill({ json: { ...data, public_stream: null } }); return true; }
    if (path === '/api/catalog/games/fortnite/quote') {
      const minutes = Number(url.searchParams.get('minutes'));
      await route.fulfill({ json: { available: true, price_cents: minutes * 100, console_name: 'PS5-TDF-0001', starts_at: data.availability.server_time, ends_at: data.availability.server_time } });
      return true;
    }
    return false;
  });
  await page.goto('/jogos/fortnite');
  await page.getByRole('radio', { name: /Informar minutos/ }).check();
  return page.getByRole('group', { name: 'Informar minutos' });
}

async function shot(page: Page, name: string) {
  const dir = process.env.CARD509_CAPTURAS;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png`, fullPage: true });
}

const couponBox = async (page: Page) => (await page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input').boundingBox())!;

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
  test(`${width}px: console de proprietário mostra campo numérico e atalhos, sem lista suspensa`, async ({ page }) => {
    const fields = await open(page, width, height);
    const input = fields.getByRole('spinbutton', { name: /Quantidade de minutos/ });
    await expect(input).toBeVisible();
    await expect(fields.getByRole('combobox')).toHaveCount(0);
    await expect(fields).toContainText('De 10 a 120 minutos, de 5 em 5.');
    const chips = fields.getByRole('group', { name: 'Atalhos de duração' }).getByRole('button');
    await expect(chips).toHaveText(['10 min', '30 min', '60 min', '120 min']);
    // Os atalhos ficam ao lado do campo, na mesma linha.
    const box = (await input.boundingBox())!;
    for (const chip of await chips.all()) {
      const c = (await chip.boundingBox())!;
      expect(c.x).toBeGreaterThanOrEqual(box.x + box.width);
      expect(Math.abs((c.y + c.height / 2) - (box.y + box.height / 2))).toBeLessThanOrEqual(3);
      if (width < 600) expect(c.height).toBeGreaterThanOrEqual(44);
      // O texto do atalho cabe inteiro.
      expect(await chip.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    }
    const date = (await fields.locator('.date-input').boundingBox())!;
    const coupon = await couponBox(page);
    if (width >= 600) {
      // Data estreita (QA do dono), na mesma linha da quantidade e do cupom.
      expect(date.width).toBeLessThanOrEqual(152);
      expect(Math.abs(date.y - box.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.y - box.y)).toBeLessThanOrEqual(1);
    }
    await chips.nth(1).click();
    await expect(input).toHaveValue('30');
    await expect(page.locator('.checkout-total')).toContainText('Total: R$ 30,00');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await shot(page, `dono-fortnite-${width}`);
  });
}

test('atalho acima do limite fica desabilitado e valor fora dos passos não reserva', async ({ page }) => {
  const fields = await open(page, 1440, 900, 60);
  const input = fields.getByRole('spinbutton', { name: /Quantidade de minutos/ });
  await expect(fields).toContainText('De 10 a 60 minutos, de 5 em 5.');
  await expect(fields.getByRole('button', { name: '120 min' })).toBeDisabled();
  await expect(fields.getByRole('button', { name: '60 min' })).toBeEnabled();
  // O servidor só aceita a reserva nas durações ofertadas: 11 não pode seguir.
  for (const value of ['11', '65', '9']) {
    await input.fill(value);
    await expect(input).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('.checkout-total')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeDisabled();
  }
  await input.fill('15');
  await expect(page.locator('.checkout-total')).toContainText('Total: R$ 15,00');
});

const fives = (from: number, to: number) => Array.from({ length: (to - from) / 5 + 1 }, (_, i) => from + i * 5);

test('o campo abre com 10 e já mostra o total', async ({ page }) => {
  const fields = await open(page, 1440, 900);
  const input = fields.getByRole('spinbutton', { name: /Quantidade de minutos/ });
  await expect(input).toHaveValue('10');
  await expect(fields.getByRole('button', { name: '10 min' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.checkout-total')).toContainText('Total: R$ 10,00');
  // Apagar deixa vazio; o 10 não volta sozinho.
  await input.fill('');
  await expect(input).toHaveValue('');
  await expect(page.locator('.checkout-total')).toHaveCount(0);
  await shot(page, 'dono-vazio-1440');
});

test('mínimo do dono fora de 5: setas e texto só oferecem o que o servidor aceita', async ({ page }) => {
  const fields = await open(page, 1440, 900, 480, [12, ...fives(15, 60)]);
  const input = fields.getByRole('spinbutton', { name: /Quantidade de minutos/ });
  await expect(input).toHaveValue('');
  await expect(fields).toContainText('De 12 a 60 minutos: 12 ou de 5 em 5.');
  await input.press('ArrowUp');
  await expect(input).toHaveValue('15');
  await input.press('ArrowUp');
  await expect(input).toHaveValue('20');
  await input.press('ArrowDown');
  await input.press('ArrowDown');
  await expect(input).toHaveValue('15');
  await input.fill('12');
  await expect(page.locator('.checkout-total')).toContainText('Total: R$ 12,00');
  await input.press('ArrowUp');
  await expect(input).toHaveValue('15');
});

test('valor fora de 5 em 5 explica o passo no erro', async ({ page }) => {
  const fields = await open(page, 1440, 900);
  await fields.getByRole('spinbutton', { name: /Quantidade de minutos/ }).fill('11');
  await expect(fields).toContainText('Valor indisponível. De 10 a 120 minutos, de 5 em 5.');
});

for (const [width, height] of [[390, 844], [1440, 900]] as const) {
  test(`${width}px: duas faixas de proprietários viram uma dica curta`, async ({ page }) => {
    const fields = await open(page, width, height, 480, [...fives(10, 60), ...fives(90, 180)]);
    await expect(fields).toContainText('De 10 a 60 ou de 90 a 180 minutos, de 5 em 5.');
    await expect(fields).not.toContainText('Disponíveis:');
    await shot(page, `dono-duas-faixas-${width}`);
  });
}

type Box = { x: number; y: number; width: number; height: number };
const overlaps = (a: Box, b: Box) => a.x < b.x + b.width - 0.5 && b.x < a.x + a.width - 0.5 && a.y < b.y + b.height - 0.5 && b.y < a.y + a.height - 0.5;

// Uma única ida ao navegador por largura: caixas dos controles, limite da linha e texto cortado.
const measure = (page: Page) => page.locator('#reservar .booking-line').evaluate((line) => ({
  line: line.getBoundingClientRect().toJSON() as Box,
  boxes: [...line.querySelectorAll('.date-input, .booking-minutes input, .booking-chips .btn, .booking-line > .field input')]
    .map((el) => el.getBoundingClientRect().toJSON() as Box),
  cut: [...line.querySelectorAll('.booking-chips .btn')].some((el) => el.scrollWidth > el.clientWidth),
}));

test('1440px: campo curto, atalhos logo ao lado e cupom com largura própria na mesma linha', async ({ page }) => {
  const fields = await open(page, 1440, 900);
  const input = (await fields.getByRole('spinbutton', { name: /Quantidade de minutos/ }).boundingBox())!;
  expect(input.width).toBeGreaterThanOrEqual(140);
  expect(input.width).toBeLessThanOrEqual(160);
  const chips = fields.getByRole('group', { name: 'Atalhos de duração' }).getByRole('button');
  const first = (await chips.first().boundingBox())!;
  expect(first.x - (input.x + input.width)).toBeLessThanOrEqual(10);
  const coupon = await couponBox(page);
  expect(coupon.width).toBeGreaterThanOrEqual(200);
  expect(coupon.width).toBeLessThanOrEqual(260);
  expect(Math.abs(coupon.y - input.y)).toBeLessThanOrEqual(1);
});

test('nenhuma largura sobrepõe ou corta campo e atalhos', async ({ page }) => {
  test.slow();
  await open(page, 1440, 900);
  const bad: string[] = [];
  for (let width = 320; width <= 2560; width += 10) {
    await page.setViewportSize({ width, height: 900 });
    const { line, boxes, cut } = await measure(page);
    if (boxes.some((a, i) => boxes.slice(i + 1).some((b) => overlaps(a, b)))) bad.push(`${width}: sobreposição`);
    if (boxes.some((b) => b.x < line.x - 0.5 || b.x + b.width > line.x + line.width + 0.5)) bad.push(`${width}: fora do cartão`);
    if (cut) bad.push(`${width}: texto cortado`);
  }
  expect(bad).toEqual([]);
});
