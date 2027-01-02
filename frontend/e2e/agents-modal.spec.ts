import { expect, test, type Locator, type Page } from '@playwright/test';

const consoles = ['PS5-01', 'PS5-02', 'PS5-03', 'PS5-04'];
const start = Date.parse('2026-11-29T03:00:00Z');
const iso = (day: number, hour = 0) => new Date(start + (day * 24 + hour) * 3600000).toISOString();
const intervals = Array.from({ length: 7 }, (_, day) =>
  Array.from({ length: 6 }, (_, slot) => ({ starts_at: iso(day, slot * 4), ends_at: iso(day, slot * 4 + 4), consoles }))).flat();
const records = intervals.map(span => ({ ...span, guaranteed: 4, used_consoles: consoles }));
const multiDay = { starts_at: iso(0, 10), ends_at: iso(3, 0), guaranteed: 4, used_consoles: consoles };

async function open(page: Page, empty = false, reportError = false) {
  let requests = 0;
  await page.clock.install({ time: new Date('2026-11-30T15:00:00Z') });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (path.endsWith('/me/session')) json = { authenticated: true, user: { roles: ['admin'], username: 'Teste', admin_mfa_required: false } };
    if (path === '/api/admin/agents') json = [{ id: 'test-agent', name: 'Agente de teste', host_name: 'host-teste',
      endpoint_url: `https://${'endpoint-longo-'.repeat(7)}example.test`, location: 'Sala de testes', status: 'online', max_simultaneous_consoles: 4,
      occupancy: { capacity: 4, peak: empty ? 0 : 4, observed_from: iso(0, 0), consoles: consoles.map(code => ({ id: code, code, name: code, unrestricted_hours: false })), intervals: empty ? [] : intervals } }];
    if (path.endsWith('/capacity-report')) {
      requests++;
      if (reportError) return route.fulfill({ status: 503, json: { detail: 'Relatório indisponível.' } });
      json = empty ? [] : [...records, multiDay];
    }
    await route.fulfill({ json });
  });
  await page.goto('/admin/agentes');
  await page.getByRole('button', { name: 'Ações de Agente de teste' }).click();
  await page.getByRole('menuitem', { name: 'Gerenciar agente' }).click();
  const dialog = page.getByRole('dialog', { name: 'Ações do agente' });
  await dialog.locator('summary').filter({ hasText: 'Vagas por horário · pico de ofertas:' }).click();
  return { dialog, requests: () => requests };
}

async function fits(dialog: Locator) {
  const dimensions = await dialog.evaluate(el => {
    const rect = el.getBoundingClientRect();
    const close = el.querySelector('button')!.getBoundingClientRect();
    const title = el.querySelector('h2')!.getBoundingClientRect();
    const body = el.querySelector('[class*="actionsBody"]')!;
    const bodyRect = body.getBoundingClientRect();
    return { top: rect.top, bottom: rect.bottom, height: innerHeight, closeTop: close.top, closeBottom: close.bottom,
      titleTop: title.top, titleBottom: title.bottom, bodyTop: bodyRect.top, width: el.clientWidth, scrollWidth: el.scrollWidth,
      bodyWidth: body.clientWidth, bodyScrollWidth: body.scrollWidth };
  });
  expect(dimensions.top).toBeGreaterThanOrEqual(0);
  expect(dimensions.bottom).toBeLessThanOrEqual(dimensions.height);
  expect(dimensions.closeTop).toBeGreaterThanOrEqual(dimensions.top);
  expect(dimensions.closeBottom).toBeLessThanOrEqual(dimensions.bodyTop);
  expect(dimensions.titleTop).toBeGreaterThanOrEqual(dimensions.top);
  expect(dimensions.titleBottom).toBeLessThanOrEqual(dimensions.bodyTop);
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.width);
  expect(dimensions.bodyScrollWidth).toBeLessThanOrEqual(dimensions.bodyWidth);
  return dimensions.width;
}

async function rightGap(row: Locator) {
  return row.evaluate(el => {
    const rowRight = el.getBoundingClientRect().right;
    const maxChildRight = Math.max(...Array.from(el.children)
      .filter(child => getComputedStyle(child).display !== 'none')
      .map(child => child.getBoundingClientRect().right));
    return rowRight - maxChildRight;
  });
}

for (const viewport of [{ width: 1400, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });
    test('sete dias cheios, abas por teclado, relatório sob demanda e ações', async ({ page }, info) => {
      const { dialog, requests } = await open(page);
      expect(requests()).toBe(0);
      const weekly = dialog.getByRole('tab', { name: 'Vagas por horário', exact: true });
      const recent = dialog.getByRole('tab', { name: 'Uso recente', exact: true });
      await expect(weekly).toHaveAttribute('aria-selected', 'true');
      const weekPanel = dialog.getByRole('tabpanel', { name: 'Vagas por horário', exact: true });
      await expect(weekPanel.getByText(/fuso de Fortaleza/)).toHaveCount(1);
      await expect(weekPanel.getByRole('listitem').filter({ hasText: /lotado \(4\/4 consoles ofertados:/ })).toHaveCount(42);
      await weekPanel.getByRole('button', { name: 'Próxima semana' }).click();
      await expect(weekPanel.getByRole('listitem').filter({ hasText: 'sem console ofertado (4 vagas ociosas)' })).toHaveCount(7);
      await weekPanel.getByRole('button', { name: 'Semana anterior' }).click();
      await weekPanel.getByRole('listitem').filter({ hasText: /lotado \(4\/4 consoles ofertados:/ }).last().scrollIntoViewIfNeeded();
      const dialogWidth = await fits(dialog);
      if (viewport.width === 1400) expect(dialogWidth).toBeLessThanOrEqual(760);
      await weekly.focus();
      await page.keyboard.press('ArrowRight');
      await expect(recent).toBeFocused();
      await expect(recent).toHaveAttribute('aria-selected', 'true');
      const report = dialog.getByRole('tabpanel', { name: 'Uso recente', exact: true });
      await expect(weekPanel).toBeHidden();
      await expect(report.getByText(/fuso de Fortaleza/)).toHaveCount(1);
      await expect(report.getByRole('listitem')).toHaveCount(43);
      expect(requests()).toBe(1);
      await expect(report.getByText('29/11 10:00–02/12 00:00', { exact: true })).toBeVisible();
      // Cada registro ocupa uma única linha, também no celular; os nomes podem ser expandidos.
      const row = report.getByRole('listitem').first();
      expect(await rightGap(row)).toBeLessThanOrEqual(2);
      const lines = await report.getByRole('listitem').evaluateAll(items => items.map(el => ({
        height: el.getBoundingClientRect().height, lineHeight: parseFloat(getComputedStyle(el).lineHeight),
      })));
      for (const line of lines) expect(line.height).toBeLessThanOrEqual(line.lineHeight + 9);
      if (viewport.width === 390) {
        await row.locator('summary').click();
        await expect(row.locator('details > span')).toHaveText(consoles.join(', '));
        await expect(row.locator('details > span')).toBeVisible();
        await row.locator('summary').click();
      }
      await report.getByRole('listitem').last().scrollIntoViewIfNeeded();
      await fits(dialog);
      await page.screenshot({ path: info.outputPath('uso-recente.png') });
      await recent.focus();
      await page.keyboard.press('Home');
      await expect(weekly).toBeFocused();
      await page.keyboard.press('End');
      await expect(recent).toBeFocused();
      await page.keyboard.press('ArrowLeft');
      await expect(weekly).toHaveAttribute('aria-selected', 'true');
      await expect(report).toBeHidden();
      await expect(dialog.getByText('Agente de teste', { exact: true })).toBeVisible();
      await dialog.getByLabel('Ação', { exact: true }).selectOption('edit');
      await expect(dialog.getByLabel('Nome', { exact: true })).toHaveValue('Agente de teste');
      await expect(dialog.getByRole('button', { name: 'Executar', exact: true })).toBeEnabled();
      await fits(dialog);
      await dialog.getByRole('button', { name: 'Fechar', exact: true }).click();
      await expect(dialog).toHaveCount(0);
    });

    test('ocupação e relatório vazios', async ({ page }) => {
      const { dialog, requests } = await open(page, true);
      await expect(dialog.getByRole('listitem').filter({ hasText: 'sem console ofertado (4 vagas ociosas)' })).toHaveCount(7);
      expect(requests()).toBe(0);
      await dialog.getByRole('tab', { name: 'Uso recente', exact: true }).click();
      await expect(dialog.getByText('Nenhum registro encontrado.')).toBeVisible();
      await fits(dialog);
    });

    test('erro no relatório mantém abas e fechamento disponíveis', async ({ page }) => {
      const { dialog } = await open(page, false, true);
      await dialog.getByRole('tab', { name: 'Uso recente', exact: true }).click();
      await expect(dialog.getByText('Relatório indisponível.')).toBeVisible();
      await dialog.getByRole('tab', { name: 'Vagas por horário', exact: true }).click();
      await expect(dialog.getByRole('listitem').filter({ hasText: /lotado \(4\/4 consoles ofertados:/ })).toHaveCount(42);
      await fits(dialog);
    });

    test('editar agente usa duas colunas no desktop sem rolagem horizontal', async ({ page }) => {
      const { dialog } = await open(page);
      await dialog.getByLabel('Ação', { exact: true }).selectOption('edit');
      const nameInput = dialog.getByLabel('Nome', { exact: true });
      const submit = dialog.getByRole('button', { name: 'Executar', exact: true });
      await expect(nameInput).toHaveValue('Agente de teste');
      await expect(submit).toBeEnabled();
      const layout = await dialog.evaluate(el => {
        const body = el.querySelector('[class*="actionsBody"]')!;
        const fields = body.querySelector('[class*="editFields"]')!;
        const [name, capacity, , endpoint] = Array.from(fields.querySelectorAll('input')).map(input => input.getBoundingClientRect());
        return {
          bodyWidth: body.clientWidth,
          bodyScrollWidth: body.scrollWidth,
          nameTop: name.top,
          capacityTop: capacity.top,
          nameLeft: name.left,
          capacityLeft: capacity.left,
          endpointWidth: endpoint.width,
          nameWidth: name.width,
        };
      });
      expect(layout.bodyScrollWidth).toBeLessThanOrEqual(layout.bodyWidth);
      if (viewport.width === 1400) {
        expect(Math.abs(layout.nameTop - layout.capacityTop)).toBeLessThanOrEqual(4);
        expect(layout.capacityLeft).toBeGreaterThan(layout.nameLeft);
        expect(layout.endpointWidth).toBeGreaterThan(layout.nameWidth * 1.5);
      } else {
        expect(layout.capacityTop).toBeGreaterThan(layout.nameTop);
      }
      await fits(dialog);
      await expect(dialog.getByRole('button', { name: 'Fechar', exact: true })).toBeVisible();
    });
  });
}

