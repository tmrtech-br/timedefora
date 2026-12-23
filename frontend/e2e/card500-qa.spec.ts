import { expect, test, type Page } from '@playwright/test';
import game from './fixtures/mel0142-143-game.json';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const SIZES = [[390, 844], [820, 1180], [1440, 900]] as const;

// Capturas para o dono aprovar (card 509): só quando a pasta é informada.
async function shot(page: Page, name: string) {
  const dir = process.env.CARD509_CAPTURAS;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png`, fullPage: true });
}

for (const [width, height] of SIZES) {
  test(`${width}px: reserva por minutos com data e quantidade compactas, sem coluna vazia`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path !== '/api/catalog/games/jogo-qa') return false;
      await route.fulfill({ json: { ...game, public_stream: null } }); return true;
    });
    await page.goto('/jogos/jogo-qa');
    await page.getByRole('radio', { name: /Informar minutos/ }).check();
    const fields = page.getByRole('group', { name: 'Informar minutos' });
    const date = (await fields.locator('.date-input').boundingBox())!;
    const minutes = (await fields.getByRole('spinbutton').boundingBox())!;
    const coupon = page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input');
    const couponBox = (await coupon.boundingBox())!;
    const line = (await page.locator('.booking-line').boundingBox())!;
    // A linha usa a largura toda do cartão: o cupom termina na borda direita.
    expect(Math.abs((couponBox.x + couponBox.width) - (line.x + line.width))).toBeLessThanOrEqual(1);
    if (width >= 600) {
      expect(Math.abs(date.y - minutes.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(couponBox.y - date.y)).toBeLessThanOrEqual(1);
    }
    // Card 509: a data é estreita.
    expect(date.width).toBeGreaterThanOrEqual(170);
    expect(date.width).toBeLessThanOrEqual(200);
    // Atalhos de duração preenchem o campo.
    await fields.getByRole('button', { name: '30 min' }).click();
    await expect(fields.getByRole('spinbutton')).toHaveValue('30');
    await expect(fields.getByRole('button', { name: '30 min' })).toHaveAttribute('aria-pressed', 'true');
    await expect(fields.getByRole('button', { name: '120 min' })).toBeDisabled();
    if (width < 600) expect((await fields.getByRole('button', { name: '10 min' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expect(page.locator('.checkout-total')).toContainText('Total: R$');
    // As duas opções são abas lado a lado.
    const tabs = await page.getByRole('radiogroup', { name: 'Tipo de reserva' }).locator('label').evaluateAll((els) => els.map((el) => el.getBoundingClientRect()));
    expect(Math.abs(tabs[0].y - tabs[1].y)).toBeLessThanOrEqual(1);
    expect(tabs[1].x - tabs[0].right).toBeLessThanOrEqual(6);
    // Servidor sem o estado "agora": a reserva fica no centro da linha, sem coluna vazia.
    const card = (await page.locator('#reservar').boundingBox())!;
    const row = (await page.locator('#reservar').locator('..').boundingBox())!;
    expect(Math.abs((card.x - row.x) - (row.x + row.width - card.x - card.width))).toBeLessThanOrEqual(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`jogo-${width}.png`), fullPage: true });

    await page.getByRole('radio', { name: /Digitar início e fim/ }).check();
    const scheduled = page.getByRole('group', { name: 'Digitar início e fim' });
    await expect(scheduled.getByLabel('Data inicial', { exact: true })).toBeVisible();
    const boxes = await scheduled.locator('.booking-dates > .field').evaluateAll((els) => els.map((el) => el.getBoundingClientRect().y));
    expect(boxes).toHaveLength(4);
    expect(Math.abs(boxes[0] - boxes[1])).toBeLessThanOrEqual(1);
    // A data inteira (dd/mm/aaaa) cabe no campo estreito.
    const dateInput = scheduled.getByLabel('Data inicial', { exact: true });
    await dateInput.evaluate((el: HTMLInputElement) => { el.value = '28/08/2088'; });
    expect(await dateInput.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    if (width >= 600) {
      // Os quatro campos e o cupom ficam na mesma linha, até a borda direita.
      const scheduledCoupon = (await coupon.boundingBox())!;
      const fieldBox = (await scheduled.locator('.date-input').first().boundingBox())!;
      expect(Math.abs(scheduledCoupon.y - fieldBox.y)).toBeLessThanOrEqual(1);
      expect(Math.abs((scheduledCoupon.x + scheduledCoupon.width) - (line.x + line.width))).toBeLessThanOrEqual(1);
    }
    await page.screenshot({ path: testInfo.outputPath(`jogo-inicio-fim-${width}.png`), fullPage: true });
  });
}

const at = (minutes: number) => new Date(Date.parse('2099-01-01T15:00:00Z') + minutes * 60000).toISOString();
const STATES = {
  free: { state: 'free', until: null, started_at: null, ends_at: null, slots: [at(30), at(60), at(120)], waiting: 0 },
  busy: { state: 'busy', until: at(40), started_at: at(-60), ends_at: at(40), slots: [at(40), at(70)], waiting: 1 },
  off: { state: 'off', until: at(120), started_at: null, ends_at: null, slots: [at(120), at(150)], waiting: 0 },
} as const;
const TITLES = { free: 'Livre agora', busy: 'Em uso agora', off: 'Fora do ar' };

for (const [width, height] of SIZES) {
  for (const state of ['free', 'busy', 'off'] as const) {
    test(`${width}px: bloco "quando libera" no estado ${state}`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height });
      const availability = { ...game.availability, server_time: at(0), consoles: game.availability.consoles.map((c) => ({ ...c, now_status: STATES[state] })) };
      await installMockApi(page, makeUserSession(), async ({ route, path }) => {
        if (path !== '/api/catalog/games/jogo-qa') return false;
        await route.fulfill({ json: { ...game, availability, public_stream: null } }); return true;
      });
      await page.goto('/jogos/jogo-qa');
      const block = page.getByRole('region', { name: 'Quem está jogando e quando libera' });
      await expect(block.getByText(TITLES[state], { exact: true })).toBeVisible();
      await expect(block).not.toContainText('usuario_qa');
      await expect(block.getByRole('progressbar')).toHaveCount(state === 'busy' ? 1 : 0);
      if (state === 'busy') await expect(block).toContainText('Fila: 1 pessoa esperando');
      // Ordem: capa, disponibilidade e fila, reserva e "quando libera".
      const hero = (await page.locator('.game-hero').boundingBox())!;
      const queueCard = (await page.locator('.game-availability').boundingBox())!;
      if (width > 1100) {
        expect(Math.abs(hero.y - queueCard.y)).toBeLessThanOrEqual(1);
        expect(Math.abs(hero.height - queueCard.height)).toBeLessThanOrEqual(1);
      } else {
        expect(queueCard.y).toBeGreaterThan(hero.y + hero.height);
        expect((await page.locator('#reservar').boundingBox())!.y).toBeGreaterThan(queueCard.y + queueCard.height);
      }
      const form = (await page.locator('#reservar').boundingBox())!;
      const box = (await block.boundingBox())!;
      // Os cartões acompanham o topo da página: lado a lado com o mesmo topo, ou empilhados com a mesma largura.
      if (width > 1100) {
        expect(box.x).toBeGreaterThan(form.x + form.width);
        expect(Math.abs(box.y - form.y)).toBeLessThanOrEqual(1);
        // Card 509: o bloco tem a altura do conteúdo, sem esticar até o fim da reserva.
        expect(box.height).toBeLessThanOrEqual(form.height + 1);
      } else {
        expect(box.y).toBeGreaterThan(form.y + form.height);
        expect(Math.abs(box.width - form.width)).toBeLessThanOrEqual(1);
        expect(Math.abs(box.x - form.x)).toBeLessThanOrEqual(1);
      }
      // Sem vazio dentro do bloco: o quadro do estado abraça o texto e o cartão termina no último item.
      expect(await block.evaluate((el) => {
        const panel = el.querySelector('h2 + div')!;
        const top = panel.firstElementChild!.getBoundingClientRect().top - panel.getBoundingClientRect().top;
        const bottom = panel.getBoundingClientRect().bottom - panel.lastElementChild!.getBoundingClientRect().bottom;
        const spare = el.getBoundingClientRect().bottom - el.lastElementChild!.getBoundingClientRect().bottom;
        return { panel: Math.max(top, bottom) <= 24, card: spare <= 32 };
      })).toEqual({ panel: true, card: true });
      await shot(page, `${state}-${width}`);
      const slot = block.getByRole('button', { name: /^\d{2}:\d{2}$/ }).first();
      if (width < 600) expect((await slot.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      expect(await block.locator('*').evaluateAll((els) => Math.min(...els.filter((el) => el.textContent?.trim()).map((el) => parseFloat(getComputedStyle(el).fontSize))))).toBeGreaterThanOrEqual(12);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await page.screenshot({ path: testInfo.outputPath(`bloco-${state}-${width}.png`), fullPage: true });
      // O horário clicado preenche início e fim (30 minutos) no formulário.
      await slot.click();
      await expect(page.getByRole('radio', { name: /Digitar início e fim/ })).toBeChecked();
      const chosen = new Date(STATES[state].slots[0]).toLocaleTimeString('pt-BR', { timeZone: 'America/Sao_Paulo', hour: '2-digit', minute: '2-digit' });
      await expect(page.getByLabel('Hora inicial')).toHaveValue(chosen);
      await expect(slot).toHaveAttribute('aria-pressed', 'true');
      if (state === 'free') {
        await block.getByRole('button', { name: 'Agora' }).click();
        await expect(page.getByRole('radio', { name: /Informar minutos/ })).toBeChecked();
      }
    });
  }
}

test('ocupado sem sessão em andamento (checkout, reserva próxima ou preparação) não diz fora do ar', async ({ page }) => {
  const occupied = { ...STATES.busy, started_at: null, ends_at: null };
  const availability = { ...game.availability, server_time: at(0), consoles: game.availability.consoles.map((c) => ({ ...c, now_status: occupied })) };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/catalog/games/jogo-qa') return false;
    await route.fulfill({ json: { ...game, availability, public_stream: null } }); return true;
  });
  await page.goto('/jogos/jogo-qa');
  const block = page.getByRole('region', { name: 'Quem está jogando e quando libera' });
  await expect(block.getByText('Ocupado agora', { exact: true })).toBeVisible();
  await expect(block).toContainText('Libera às');
  await expect(block).not.toContainText('Fora do ar');
  await expect(block.getByRole('progressbar')).toHaveCount(0);
});

for (const [width, height] of SIZES) {
  test(`${width}px: jogo com pacotes (lista de durações) mantém a data estreita`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const consoles = game.availability.consoles.map((c) => ({ ...c, now_status: STATES.free, packages: [{ id: 'p10', name: '10 min', minutes: 10, price_cents: 1000, fits: true }] }));
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path !== '/api/catalog/games/jogo-qa') return false;
      await route.fulfill({ json: { ...game, rate_cents_per_minute: null, availability: { ...game.availability, server_time: at(0), consoles }, public_stream: null } }); return true;
    });
    await page.goto('/jogos/jogo-qa');
    const fields = page.getByRole('group', { name: 'Informar minutos' });
    await fields.getByRole('combobox').selectOption('10');
    const date = (await fields.locator('.date-input').boundingBox())!;
    const select = (await fields.getByRole('combobox').boundingBox())!;
    const coupon = (await page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input').boundingBox())!;
    expect(date.width).toBeGreaterThanOrEqual(170);
    expect(date.width).toBeLessThanOrEqual(200);
    if (width >= 600) {
      // Card 509 (volta): a quantidade tem o mesmo tamanho da data.
      expect(Math.abs(select.width - date.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(select.y - date.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.y - date.y)).toBeLessThanOrEqual(1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await shot(page, `pacotes-livre-${width}`);
  });
}

// Revisão do PR 705: entre os tamanhos conferidos, os atalhos passavam por cima do cupom.
for (const width of [320, 390, 690, 820, 1280, 1300, 1440]) {
  test(`${width}px: atalhos de minutos ficam dentro do próprio campo, sem cobrir o cupom`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const availability = { ...game.availability, server_time: at(0), consoles: game.availability.consoles.map((c) => ({ ...c, now_status: STATES.free })) };
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path !== '/api/catalog/games/jogo-qa') return false;
      await route.fulfill({ json: { ...game, availability, public_stream: null } }); return true;
    });
    await page.goto('/jogos/jogo-qa');
    await expect(page.getByRole('group', { name: 'Atalhos de duração' })).toBeVisible();
    const problems = await page.locator('.booking-minutes').evaluate((block) => {
      const box = block.getBoundingClientRect();
      const coupon = [...document.querySelectorAll('#reservar .field')].find((el) => el.textContent?.includes('Cupom'))!.getBoundingClientRect();
      return [...block.querySelectorAll('.booking-chips > button')].filter((chip) => {
        const c = chip.getBoundingClientRect();
        const overCoupon = c.right > coupon.left + 1 && c.left < coupon.right - 1 && c.bottom > coupon.top + 1 && c.top < coupon.bottom - 1;
        return overCoupon || c.right > box.right + 1 || c.left < box.left - 1;
      }).map((chip) => chip.textContent);
    });
    expect(problems).toEqual([]);
  });
}

// Card 509 (volta): quantidade do tamanho da data, cupom fixo na direita e a sobra dividida dos dois lados.
for (const mode of ['minutos', 'pacotes'] as const) {
  for (const width of [820, 1440, 1920]) {
    test(`${width}px (${mode}): quantidade igual à data, cupom fixo na direita e sobra dividida`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const consoles = game.availability.consoles.map((c) => ({ ...c, now_status: STATES.free, ...(mode === 'pacotes' ? { packages: [{ id: 'p10', name: '10 min', minutes: 10, price_cents: 1000, fits: true }] } : {}) }));
      await installMockApi(page, makeUserSession(), async ({ route, path }) => {
        if (path !== '/api/catalog/games/jogo-qa') return false;
        await route.fulfill({ json: { ...game, ...(mode === 'pacotes' ? { rate_cents_per_minute: null } : {}), availability: { ...game.availability, server_time: at(0), consoles }, public_stream: null } }); return true;
      });
      await page.goto('/jogos/jogo-qa');
      const fields = page.getByRole('group', { name: 'Informar minutos' });
      const date = (await fields.locator('.date-input').boundingBox())!;
      const quantity = (await fields.getByRole(mode === 'pacotes' ? 'combobox' : 'spinbutton').boundingBox())!;
      const coupon = (await page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input').boundingBox())!;
      const line = (await page.locator('.booking-line').boundingBox())!;
      expect(Math.abs(quantity.width - date.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(quantity.y - date.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.y - date.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.width - 200)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.x + coupon.width - (line.x + line.width))).toBeLessThanOrEqual(1);
      // Espaço antes e depois do bloco da quantidade (com os atalhos) fica equilibrado.
      const block = (await fields.locator('.booking-minutes').boundingBox())!;
      const before = block.x - (date.x + date.width);
      const after = coupon.x - (block.x + block.width);
      expect(Math.abs(before - after)).toBeLessThanOrEqual(12);
      // O texto "Escolha uma duração" cabe inteiro na lista.
      if (mode === 'pacotes') expect(await fields.getByRole('combobox').evaluate((el: HTMLSelectElement) => {
        const style = getComputedStyle(el);
        const context = document.createElement('canvas').getContext('2d')!;
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        return context.measureText(el.options[el.selectedIndex].text).width <= el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      })).toBe(true);
      await shot(page, `${mode}-${width}`);
    });
  }
}

// Tela dividida (cartão estreito): o cupom não desce sozinho.
for (const mode of ['minutos', 'pacotes'] as const) {
  for (const width of [690, 1101, 1280, 1300]) {
    test(`${width}px (${mode}): data, quantidade e cupom na mesma linha, cupom na direita`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const consoles = game.availability.consoles.map((c) => ({ ...c, now_status: STATES.free, ...(mode === 'pacotes' ? { packages: [{ id: 'p10', name: '10 min', minutes: 10, price_cents: 1000, fits: true }] } : {}) }));
      await installMockApi(page, makeUserSession(), async ({ route, path }) => {
        if (path !== '/api/catalog/games/jogo-qa') return false;
        await route.fulfill({ json: { ...game, ...(mode === 'pacotes' ? { rate_cents_per_minute: null } : {}), availability: { ...game.availability, server_time: at(0), consoles }, public_stream: null } }); return true;
      });
      await page.goto('/jogos/jogo-qa');
      const fields = page.getByRole('group', { name: 'Informar minutos' });
      const date = (await fields.locator('.date-input').boundingBox())!;
      const quantity = (await fields.getByRole(mode === 'pacotes' ? 'combobox' : 'spinbutton').boundingBox())!;
      const coupon = (await page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input').boundingBox())!;
      const line = (await page.locator('.booking-line').boundingBox())!;
      expect(Math.abs(quantity.width - date.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(quantity.y - date.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.y - date.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(coupon.x + coupon.width - (line.x + line.width))).toBeLessThanOrEqual(1);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await shot(page, `estreito-${mode}-${width}`);
    });
  }
}

// Revisão do PR 709: com a coluna "Quem está jogando" (como em produção) o cartão é mais estreito e o cupom descia sozinho.
for (const width of [1420, 1440, 1450, 1920]) {
  test(`${width}px: início e fim com a coluna ao lado mantém o cupom na linha das datas`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const availability = { ...game.availability, server_time: at(0), consoles: game.availability.consoles.map((c) => ({ ...c, now_status: STATES.free })) };
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path !== '/api/catalog/games/jogo-qa') return false;
      await route.fulfill({ json: { ...game, availability, public_stream: null } }); return true;
    });
    await page.goto('/jogos/jogo-qa');
    await expect(page.locator('#reservar + *')).toBeVisible();
    await page.getByRole('radio', { name: /Digitar início e fim/ }).check();
    const scheduled = page.getByRole('group', { name: 'Digitar início e fim' });
    const coupon = (await page.locator('#reservar .field', { hasText: 'Cupom (opcional)' }).locator('input').boundingBox())!;
    const first = (await scheduled.locator('.date-input').first().boundingBox())!;
    const line = (await page.locator('.booking-line').boundingBox())!;
    expect(Math.abs(coupon.y - first.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(coupon.x + coupon.width - (line.x + line.width))).toBeLessThanOrEqual(1);
    const dateInput = scheduled.getByLabel('Data inicial', { exact: true });
    await dateInput.evaluate((el: HTMLInputElement) => { el.value = '28/08/2088'; });
    expect(await dateInput.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await shot(page, `inicio-fim-coluna-${width}`);
  });
}
