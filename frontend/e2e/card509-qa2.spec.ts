import { expect, test, type Page } from '@playwright/test';
// Respostas REAIS do backend (banco descartável): Fortnite no PS5-TDF-0001 do proprietário tma, R$ 1,00/min,
// console alugável até as 22:00, jogo e tarifa com máximo de 480 min, "agora" = 10:00.
import real from './fixtures/card509-dono-fortnite-dia.json';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

type Limit = { status?: number; body?: unknown; hang?: boolean };

async function open(page: Page, width = 1440, height = 900, limit?: Limit, hangQuote = false) {
  await page.setViewportSize({ width, height });
  await installMockApi(page, makeUserSession(), async ({ route, path, url }) => {
    if (path === '/api/catalog/games/fortnite') { await route.fulfill({ json: { ...real.detail, public_stream: null } }); return true; }
    if (path !== '/api/catalog/games/fortnite/quote') return false;
    if (url.searchParams.get('duration_limit')) {
      if (limit?.hang) return true;
      if (limit) { await route.fulfill({ status: limit.status ?? 200, json: limit.body }); return true; }
      const start = url.searchParams.get('start_at')!;
      const known = real.limits[start.slice(11, 16) as keyof typeof real.limits];
      await route.fulfill({ json: known ?? { start_at: start, max_minutes: Math.max(0, (Date.parse('2026-12-02T22:00:00-03:00') - Date.parse(start)) / 60000) } });
      return true;
    }
    if (hangQuote) return true;
    const minutes = Number(url.searchParams.get('minutes'));
    await route.fulfill({ json: { available: true, price_cents: minutes * 100, console_name: 'PS5-TDF-0001', starts_at: real.detail.availability.server_time, ends_at: real.detail.availability.server_time } });
    return true;
  });
  await page.goto('/jogos/fortnite');
}

async function shot(page: Page, name: string) {
  const dir = process.env.CARD509_CAPTURAS;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png`, fullPage: true });
}

const reserveButton = (page: Page) => page.getByRole('button', { name: 'Reservar e ir para o pagamento' });

async function scheduled(page: Page, start?: string, end?: string) {
  await page.getByRole('radio', { name: /Digitar início e fim/ }).check();
  const group = page.getByRole('group', { name: 'Digitar início e fim' });
  if (start) {
    await group.getByLabel('Data inicial', { exact: true }).fill('02/12/2026');
    await group.getByLabel('Hora inicial').fill(start);
  }
  if (end) {
    await group.getByLabel('Data final', { exact: true }).fill('02/12/2026');
    await group.getByLabel('Hora final').fill(end);
  }
  return group;
}

test('quantidade passa de 120 até o máximo que o servidor oferece', async ({ page }) => {
  await open(page);
  const fields = page.getByRole('group', { name: 'Informar minutos' });
  await expect(fields).toContainText('De 10 a 480 minutos, de 5 em 5.');
  await fields.getByRole('spinbutton').fill('300');
  await expect(page.locator('.checkout-total')).toContainText('Total: R$ 300,00');
  await expect(reserveButton(page)).toBeEnabled();
});

for (const [width, height] of [[390, 844], [820, 1180], [1101, 900], [1440, 900]] as const) {
  test(`${width}px: Data estreita e quantidade com mais espaço`, async ({ page }) => {
    await open(page, width, height);
    const fields = page.getByRole('group', { name: 'Informar minutos' });
    const date = (await fields.locator('.date-input').boundingBox())!;
    const block = (await fields.locator('.booking-minutes').boundingBox())!;
    expect(date.width).toBeLessThanOrEqual(152);
    expect(block.width).toBeGreaterThanOrEqual(date.width + 10);
    if (width === 1440) expect((await fields.getByRole('spinbutton').boundingBox())!.width).toBeGreaterThanOrEqual(90);
    // A data inteira cabe no campo estreito.
    const input = fields.getByLabel('Data', { exact: true });
    expect(await input.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await shot(page, `qa2-minutos-${width}`);
  });
}

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
  test(`${width}px: início e fim mostra o próximo horário livre do dia e preenche`, async ({ page }) => {
    await open(page, width, height);
    const group = await scheduled(page);
    await expect(group).toContainText('Próximo horário disponível hoje: 10:10');
    await shot(page, `qa2-inicio-fim-${width}`);
    await group.getByRole('button', { name: 'Usar esse horário' }).click();
    await expect(group.getByLabel('Hora inicial')).toHaveValue('10:10');
    await expect(group.getByLabel('Hora final')).toHaveValue('10:40');
    await expect(page.locator('.checkout-total')).toContainText('30 minutos');
  });
}

for (const start of ['07:00', '22:30', '21:58']) {
  test(`início ${start}, fora do horário, diz quando o console pode ser alugado`, async ({ page }) => {
    await open(page);
    const group = await scheduled(page, start);
    await expect(group).toContainText('Nesse dia o console pode ser alugado das 10:10 às 22:00 (horário de Brasília). O último início é 21:50.');
    await expect(group).not.toContainText('Consultando');
    await expect(group).not.toContainText('escolha outro início');
    await shot(page, `qa2-fora-${start.replace(':', '')}`);
  });
}

test('fim 21:58 no console de proprietário explica o passo de 5 e sugere horários', async ({ page }) => {
  await open(page);
  const group = await scheduled(page, '21:30', '21:58');
  await expect(group).toContainText('A duração precisa ser de 5 em 5 minutos: termine às 21:55 ou 22:00.');
  await expect(group).not.toContainText('Consultando');
  await expect(page.locator('.checkout-total')).toHaveCount(0);
  await expect(reserveButton(page)).toBeDisabled();
  await shot(page, 'qa2-fim-2158');
  await group.getByLabel('Hora final').fill('21:55');
  await expect(page.locator('.checkout-total')).toContainText('25 minutos');
});

test('resposta sem limite (vendas pausadas) mostra o motivo em vez de ficar consultando', async ({ page }) => {
  await open(page, 1440, 900, { body: { available: false, message: 'Reservas neste modo estão temporariamente indisponíveis.' } });
  const group = await scheduled(page, '14:00');
  await expect(group).toContainText('Reservas neste modo estão temporariamente indisponíveis.');
  await expect(group).not.toContainText('Consultando');
});

test('erro na consulta do horário tem aviso e nova tentativa', async ({ page }) => {
  await open(page, 1440, 900, { status: 500, body: { detail: 'falhou' } });
  const group = await scheduled(page, '14:00');
  await expect(group).toContainText('Não foi possível consultar a disponibilidade.');
  await expect(group.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
  await expect(group).not.toContainText('Consultando');
});

test('cotação que não responde sai de "consultando" com aviso', async ({ page }) => {
  await open(page, 1440, 900, undefined, true);
  await expect(page.locator('.checkout-total')).toContainText('Consultando');
  // O aviso de erro abre fora do formulário.
  await expect(page.getByText('Não foi possível consultar o próximo horário disponível.')).toBeVisible({ timeout: 20000 });
  await expect(page.locator('#reservar')).not.toContainText('Consultando');
});

test('quem escolheu a quantidade leva esse tempo para o horário clicado', async ({ page }) => {
  await open(page);
  await page.getByRole('group', { name: 'Informar minutos' }).getByRole('button', { name: '60 min' }).click();
  const group = await scheduled(page);
  await group.getByRole('button', { name: 'Usar esse horário' }).click();
  await expect(group.getByLabel('Hora final')).toHaveValue('11:10');
});

// Revisão do PR 716: a data não pode ser cortada em nenhuma largura, com mouse ou toque (fonte de 16px).
async function cutDates(page: Page) {
  const cut: string[] = [];
  for (let width = 320; width <= 2560; width += 2) {
    await page.setViewportSize({ width, height: 900 });
    cut.push(...await page.locator('#reservar .date-input input').evaluateAll((inputs, width) => inputs.flatMap((el) => {
      const input = el as HTMLInputElement;
      return input.value && input.scrollWidth <= input.clientWidth ? [] : [`${width}px: ${input.clientWidth} para ${input.scrollWidth}`];
    }), width));
  }
  return cut;
}

for (const touch of [false, true]) {
  test.describe(touch ? 'toque' : 'mouse', () => {
    test.use({ hasTouch: touch, isMobile: touch });
    test('a data cabe inteira de 320 a 2560 px nas duas abas', async ({ page }) => {
      test.setTimeout(180000);
      await open(page);
      await expect(page.getByRole('group', { name: 'Informar minutos' }).getByLabel('Data', { exact: true })).toHaveValue('02/12/2026');
      expect(await cutDates(page)).toEqual([]);
      await page.setViewportSize({ width: 1440, height: 900 });
      await scheduled(page, '21:00', '21:30');
      expect(await cutDates(page)).toEqual([]);
    });
  });
}

// Intervalo livre menor que 30 min: o clique preenche o que cabe, sem erro.
for (const [free, end, total] of [[27, '10:35', '25 minutos'], [12, '10:20', '10 minutos'], [480, '10:40', '30 minutos']] as const) {
  test(`"Usar esse horário" com ${free} min livres preenche até ${end} sem erro`, async ({ page }) => {
    await open(page, 1440, 900, { body: { start_at: '2026-12-02T10:10:00-03:00', max_minutes: free } });
    const group = await scheduled(page);
    await group.getByRole('button', { name: 'Usar esse horário' }).click();
    await expect(group.getByLabel('Hora final')).toHaveValue(end);
    await expect(page.locator('.checkout-total')).toContainText(total);
    await expect(group.getByRole('alert')).toHaveCount(0);
    await expect(reserveButton(page)).toBeEnabled();
  });
}
