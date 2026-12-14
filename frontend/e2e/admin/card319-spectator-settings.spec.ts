import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const ps5 = '11111111-1111-4111-8111-111111111111';
const ps4 = '22222222-2222-4222-8222-222222222222';

async function setup(page: import('@playwright/test').Page, roles = ['superadmin'], consoleBusy = false) {
  assertNotProduction('card319-spectator-settings');
  const values: Record<string, unknown> = { spectator_mode_enabled: true, spectator_requires_screen_guard: false,
    screen_guard_enabled: false, spectator_console_ids: [], spectator_max_per_console: 1 };
  const writes: { key: string; value: unknown; reason: string }[] = [];
  await installMockApi(page, makeUserSession(roles), ({ route, path, method }) => {
    if (path === '/api/admin/settings') { route.fulfill({ json: { values, defaults: {}, critical: Object.keys(values) } }); return true; }
    if (path.startsWith('/api/admin/settings/') && method === 'PUT') {
      const key = path.split('/').pop()!;
      const body = route.request().postDataJSON();
      writes.push({ key, ...body });
      if (consoleBusy && key === 'screen_guard_enabled') route.fulfill({ status: 409, json: { code: 'console_busy', detail: 'Console ocupado.' } });
      else { values[key] = body.value; route.fulfill({ json: { ok: true } }); }
      return true;
    }
    if (path === '/api/admin/platforms') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/consoles') { route.fulfill({ json: [
      { id: ps5, name: 'Sala PS5', code: 'PS5-QA', platform_code: 'PS5', status: 'online' },
      { id: ps4, name: 'Sala PS4', code: 'PS4-QA', platform_code: 'PS4', status: 'offline' },
    ] }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  if (!roles.includes('operator')) await page.getByRole('combobox', { name: 'Tipo', exact: true }).selectOption('spectator');
  return { writes, values };
}

async function confirm(page: import('@playwright/test').Page) {
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
}

test('superadmin configura PS5, limite e proteção com auditoria e estado salvo', async ({ page }) => {
  const { writes } = await setup(page);
  await expect(page.getByRole('checkbox', { name: 'Sala PS4' })).toHaveCount(0);
  await expect(page.getByText('Online · PS5-QA')).toBeVisible();
  await expect(page.getByText('Pendente: liberar este console.')).toBeVisible();
  await page.getByRole('checkbox', { name: 'Sala PS5' }).check();
  await expect(page.getByText('Pendente: liberar este console.')).toBeVisible();
  await page.getByRole('button', { name: 'Salvar consoles', exact: true }).click();
  await page.getByRole('dialog').getByRole('textbox').fill('Teste isolado do card 319');
  await confirm(page);
  await expect(page.getByText('Elegível pela configuração.')).toBeVisible();
  expect(writes[0]).toEqual({ key: 'spectator_console_ids', value: [ps5], reason: 'Teste isolado do card 319' });
  const limit = page.getByRole('spinbutton', { name: 'Limite de espectadores por console' });
  for (const invalid of ['0', '11', '1.5', '']) {
    await limit.fill(invalid);
    await expect(page.getByRole('button', { name: 'Salvar limite' })).toBeDisabled();
  }
  for (const valid of ['10', '1']) {
    await limit.fill(valid);
    await page.getByRole('button', { name: 'Salvar limite' }).click();
    await confirm(page);
  }
  await page.getByRole('switch', { name: 'Exigir proteção de tela para espectadores', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('telas sensíveis');
  await confirm(page);
  await expect(page.getByText('Pendente: ligar a proteção de tela.')).toBeVisible();
  await page.getByRole('switch', { name: 'Proteção de tela', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Global');
  await confirm(page);
  await expect(page.getByText('Elegível pela configuração.')).toBeVisible();
  await page.getByRole('switch', { name: 'Ativar Modo Espectador' }).click();
  await confirm(page);
  await expect(page.getByText('Pendente: ativar o modo.')).toBeVisible();
  expect(writes.map((w) => w.key)).toEqual(['spectator_console_ids', 'spectator_max_per_console', 'spectator_max_per_console', 'spectator_requires_screen_guard', 'screen_guard_enabled', 'spectator_mode_enabled']);
  await page.screenshot({ path: 'test-results/card319-spectator-settings.png', fullPage: true });
});

for (const role of ['admin', 'operator']) {
  test(`${role} consulta sem alterar parâmetros de espectador`, async ({ page }) => {
    const { writes } = await setup(page, [role]);
    if (role === 'operator') {
      await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
      expect(writes).toHaveLength(0);
      return;
    }
    for (const toggle of await page.getByRole('switch').all()) await expect(toggle).toBeDisabled();
    await expect(page.getByRole('checkbox', { name: 'Sala PS5' })).toBeDisabled();
    await expect(page.getByRole('spinbutton', { name: 'Limite de espectadores por console' })).toBeDisabled();
    expect(writes).toHaveLength(0);
  });
}

test('console_busy explica impedimento sem alterar estado salvo', async ({ page }) => {
  await setup(page, ['superadmin'], true);
  await page.getByRole('switch', { name: 'Proteção de tela', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByText('Há sessões ou preparos em andamento; tente quando terminarem.')).toBeVisible();
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  await expect(page.getByRole('switch', { name: 'Proteção de tela', exact: true })).not.toBeChecked();
});

test('seleção por teclado, cancelamento e lista vazia no celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { writes } = await setup(page);
  const checkbox = page.getByRole('checkbox', { name: 'Sala PS5' });
  await checkbox.focus();
  await page.keyboard.press('Space');
  await expect(checkbox).toBeChecked();
  await page.getByRole('button', { name: 'Salvar consoles', exact: true }).click();
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  expect(writes).toHaveLength(0);
  await page.getByRole('button', { name: 'Salvar consoles', exact: true }).click();
  await confirm(page);
  await expect(page.getByText('Elegível pela configuração.')).toBeVisible();
  await checkbox.uncheck();
  await page.getByRole('button', { name: 'Salvar consoles', exact: true }).click();
  await confirm(page);
  expect(writes[1].value).toEqual([]);
  await expect(page.getByText('Pendente: liberar este console.')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card319-spectator-mobile.png', fullPage: true });
});

test('salvar outro parâmetro preserva os rascunhos de consoles e limite', async ({ page }) => {
  await setup(page);
  const checkbox = page.getByRole('checkbox', { name: 'Sala PS5' });
  const limit = page.getByRole('spinbutton', { name: 'Limite de espectadores por console' });
  await checkbox.check();
  await limit.fill('7');
  await page.getByRole('switch', { name: 'Ativar Modo Espectador' }).click();
  await confirm(page);
  await expect(checkbox).toBeChecked();
  await expect(limit).toHaveValue('7');
  await expect(page.getByText('Pendente: ativar o modo; liberar este console.')).toBeVisible();
  await page.getByRole('button', { name: 'Salvar limite' }).click();
  await confirm(page);
  await expect(checkbox).toBeChecked();
  await expect(page.getByText('De 1 a 10 espectadores. Atual: 7.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Salvar limite' })).toBeDisabled();
  await limit.fill('8');
  await page.getByRole('button', { name: 'Salvar consoles', exact: true }).click();
  await confirm(page);
  await expect(limit).toHaveValue('8');
  await expect(page.getByRole('button', { name: 'Salvar consoles', exact: true })).toBeDisabled();
});

test('risco destacado e confirmação antes de dispensar proteção', async ({ page }) => {
  const { writes } = await setup(page);
  await expect(page.getByRole('status').filter({ hasText: 'quem está na fila pode ver telas sensíveis' })).toBeVisible();
  const toggle = page.getByRole('switch', { name: 'Exigir proteção de tela para espectadores', exact: true });
  await toggle.click();
  await confirm(page);
  await expect(page.getByRole('status').filter({ hasText: 'quem está na fila pode ver telas sensíveis' })).toHaveCount(0);
  await toggle.click();
  await expect(page.getByRole('dialog')).toContainText('telas sensíveis');
  expect(writes).toHaveLength(1);
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  await expect(toggle).toBeChecked();
  await toggle.click();
  await confirm(page);
  await expect(toggle).not.toBeChecked();
  await expect(page.getByRole('status').filter({ hasText: 'quem está na fila pode ver telas sensíveis' })).toBeVisible();
  await page.getByPlaceholder('Nome ou descrição').fill('telas sensíveis');
  await expect(toggle).toBeVisible();
});
