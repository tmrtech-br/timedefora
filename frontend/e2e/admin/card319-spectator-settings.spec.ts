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

// Card 413: a escolha dos consoles passou para a janela com as listas "Não liberados" e "Liberados".
const manage = (page: import('@playwright/test').Page) => page.getByRole('button', { name: 'Gerenciar consoles' }).click();
const picker = (page: import('@playwright/test').Page) => page.getByRole('dialog', { name: 'Consoles PS5 liberados' });
const list = (page: import('@playwright/test').Page, name: 'Liberados' | 'Não liberados') => picker(page).getByRole('region', { name, exact: true });
const closePicker = (page: import('@playwright/test').Page) => picker(page).getByRole('button', { name: 'Fechar', exact: true }).first().click();
async function move(page: import('@playwright/test').Page, name: string, to: 'liberar' | 'remover') {
  await picker(page).getByRole('checkbox', { name }).check();
  await picker(page).getByRole('button', { name: to === 'liberar' ? 'Liberar selecionados' : 'Remover selecionados' }).click();
}
const saveConsoles = (page: import('@playwright/test').Page) => picker(page).getByRole('button', { name: 'Salvar', exact: true }).click();

async function confirm(page: import('@playwright/test').Page) {
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
}

test('superadmin configura PS5, limite e proteção com auditoria e estado salvo', async ({ page }) => {
  const { writes } = await setup(page);
  await manage(page);
  await expect(picker(page).getByRole('checkbox', { name: 'Sala PS4' })).toHaveCount(0);
  await expect(picker(page).getByText('Status: Online')).toBeVisible();
  await expect(picker(page).getByText('Identificador: PS5-QA')).toBeVisible();
  await expect(picker(page).getByText('Pendente: liberar este console.')).toBeVisible();
  await move(page, 'Sala PS5', 'liberar');
  await expect(picker(page).getByText('Pendente: liberar este console.')).toBeVisible();
  await saveConsoles(page);
  await page.getByRole('dialog').getByRole('textbox').fill('Teste isolado do card 319');
  await confirm(page);
  await manage(page);
  await expect(picker(page).getByText('Elegível pela configuração.')).toBeVisible();
  await closePicker(page);
  expect(writes[0]).toEqual({ key: 'spectator_console_ids', value: [ps5], reason: 'Teste isolado do card 319' });
  const limit = page.getByRole('spinbutton', { name: 'Limite de espectadores por console' });
  for (const invalid of ['0', '51', '1.5', '']) {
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
  await manage(page);
  await expect(picker(page).getByText('Pendente: ligar a proteção de tela.')).toBeVisible();
  await closePicker(page);
  await page.getByRole('switch', { name: 'Proteção de tela', exact: true }).click();
  await expect(page.getByRole('dialog')).toContainText('Global');
  await confirm(page);
  await manage(page);
  await expect(picker(page).getByText('Elegível pela configuração.')).toBeVisible();
  await closePicker(page);
  await page.getByRole('switch', { name: 'Ativar Modo Espectador' }).click();
  await confirm(page);
  await manage(page);
  await expect(picker(page).getByText('Pendente: ativar o modo.')).toBeVisible();
  await closePicker(page);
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
    await manage(page);
    await expect(picker(page).getByRole('checkbox', { name: 'Sala PS5' })).toBeDisabled();
    for (const action of ['Liberar selecionados', 'Remover selecionados', 'Adicionar todos', 'Remover todos', 'Salvar']) {
      await expect(picker(page).getByRole('button', { name: action, exact: true })).toBeDisabled();
    }
    await closePicker(page);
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
  await manage(page);
  const checkbox = picker(page).getByRole('checkbox', { name: 'Sala PS5' });
  await checkbox.focus();
  await page.keyboard.press('Space');
  await expect(checkbox).toBeChecked();
  await picker(page).getByRole('button', { name: 'Liberar selecionados' }).press('Enter');
  await saveConsoles(page);
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  expect(writes).toHaveLength(0);
  await manage(page);
  // Cancelar a confirmação preserva o rascunho para nova tentativa.
  await expect(list(page, 'Liberados').getByRole('checkbox', { name: 'Sala PS5' })).toBeVisible();
  await saveConsoles(page);
  await confirm(page);
  await manage(page);
  await expect(picker(page).getByText('Elegível pela configuração.')).toBeVisible();
  await move(page, 'Sala PS5', 'remover');
  await expect(list(page, 'Liberados').getByRole('checkbox')).toHaveCount(0);
  await saveConsoles(page);
  await confirm(page);
  expect(writes[1].value).toEqual([]);
  await manage(page);
  await expect(picker(page).getByText('Pendente: liberar este console.')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card319-spectator-mobile.png', fullPage: true });
});

test('salvar outro parâmetro preserva os rascunhos de consoles e limite', async ({ page }) => {
  await setup(page);
  const limit = page.getByRole('spinbutton', { name: 'Limite de espectadores por console' });
  await limit.fill('7');
  await page.getByRole('switch', { name: 'Ativar Modo Espectador' }).click();
  await confirm(page);
  await expect(limit).toHaveValue('7');
  await manage(page);
  await expect(picker(page).getByText('Pendente: ativar o modo; liberar este console.')).toBeVisible();
  await closePicker(page);
  await page.getByRole('button', { name: 'Salvar limite' }).click();
  await confirm(page);
  await expect(page.getByText('De 1 a 50 espectadores. Atual: 7.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Salvar limite' })).toBeDisabled();
  await limit.fill('8');
  await manage(page);
  await move(page, 'Sala PS5', 'liberar');
  await saveConsoles(page);
  await confirm(page);
  await expect(limit).toHaveValue('8');
  await expect(page.getByText('Liberados agora: Sala PS5.')).toBeVisible();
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

test('substitui PS4 salvo por PS5 marcado, recarrega estado e remove aviso', async ({ page }) => {
  assertNotProduction('card330-replace-ps4');
  const values: Record<string, unknown> = {
    spectator_mode_enabled: true,
    spectator_requires_screen_guard: false,
    screen_guard_enabled: false,
    spectator_console_ids: [ps4],
    spectator_max_per_console: 1,
  };
  const writes: { key: string; value: unknown; reason: string }[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (path === '/api/admin/settings') { route.fulfill({ json: { values: { ...values }, defaults: {}, critical: Object.keys(values) } }); return true; }
    if (path.startsWith('/api/admin/settings/') && method === 'PUT') {
      const key = path.split('/').pop()!;
      const body = route.request().postDataJSON();
      writes.push({ key, ...body });
      values[key] = body.value;
      route.fulfill({ json: { ok: true } });
      return true;
    }
    if (path === '/api/admin/platforms') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/consoles') {
      route.fulfill({
        json: [
          { id: ps5, name: 'PS5-TDF-0001', code: 'PS5-TDF-0001', platform_code: 'PS5', status: 'online' },
          { id: ps4, name: 'PS4-TDF-0001', code: 'PS4-TDF-0001', platform_code: 'PS4', status: 'online' },
        ],
      });
      return true;
    }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('combobox', { name: 'Tipo', exact: true }).selectOption('spectator');
  await expect(page.getByText('A lista salva contém consoles fora desta seleção de PS5.')).toBeVisible();
  await manage(page);
  await expect(picker(page).getByText('Pendente: liberar este console.')).toBeVisible();
  await move(page, 'PS5-TDF-0001', 'liberar');
  await saveConsoles(page);
  await confirm(page);
  expect(writes).toEqual([{ key: 'spectator_console_ids', value: [ps5], reason: '' }]);
  await expect(page.getByText('A lista salva contém consoles fora desta seleção de PS5.')).toHaveCount(0);
  await manage(page);
  await expect(picker(page).getByText('Pendente: liberar este console.')).toHaveCount(0);
  await expect(picker(page).getByText('Elegível pela configuração.')).toBeVisible();
  await expect(list(page, 'Liberados').getByRole('checkbox', { name: 'PS5-TDF-0001' })).toBeVisible();
});

test('exibe erro inline se backend recusar ou recarga falhar ao salvar consoles', async ({ page }) => {
  assertNotProduction('card330-save-error');
  let mode: 'reject' | 'reload_fail' | 'ok' = 'reject';
  const values: Record<string, unknown> = {
    spectator_mode_enabled: true,
    spectator_requires_screen_guard: false,
    screen_guard_enabled: false,
    spectator_console_ids: [ps4],
    spectator_max_per_console: 1,
  };
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (path === '/api/admin/settings') {
      if (mode === 'reload_fail' && (values.spectator_console_ids as string[]).includes(ps5)) {
        route.fulfill({ status: 500, json: { detail: 'Falha temporária ao recarregar parâmetros.' } });
        return true;
      }
      route.fulfill({ json: { values: { ...values }, defaults: {}, critical: Object.keys(values) } });
      return true;
    }
    if (path === '/api/admin/settings/spectator_console_ids' && method === 'PUT') {
      const body = route.request().postDataJSON();
      if (mode === 'reject') {
        route.fulfill({ status: 422, json: { code: 'validation_error', detail: 'Modo Espectador aceita somente consoles PS5 existentes.' } });
        return true;
      }
      values.spectator_console_ids = body.value;
      route.fulfill({ json: { ok: true } });
      return true;
    }
    if (path === '/api/admin/platforms') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/consoles') {
      route.fulfill({ json: [{ id: ps5, name: 'PS5-TDF-0001', code: 'PS5-TDF-0001', platform_code: 'PS5', status: 'online' }] });
      return true;
    }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('combobox', { name: 'Tipo', exact: true }).selectOption('spectator');
  await manage(page);
  await move(page, 'PS5-TDF-0001', 'liberar');
  await saveConsoles(page);
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('Modo Espectador aceita somente consoles PS5 existentes.');
  await page.getByRole('dialog').getByRole('button', { name: 'Cancelar', exact: true }).click();
  await expect(page.getByText('Liberados agora: nenhum.')).toBeVisible();

  // PUT grava (200), mas GET /admin/settings falha: não fecha o modal com estado velho e orienta atualizar a página.
  mode = 'reload_fail';
  await manage(page);
  await expect(list(page, 'Liberados').getByRole('checkbox', { name: 'PS5-TDF-0001' })).toBeVisible();
  await saveConsoles(page);
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('Alteração salva no servidor, mas não foi possível recarregar os parâmetros atualizados');
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('Atualize a página para ver os valores salvos.');
  await expect(page.getByText('Parâmetro salvo.')).toHaveCount(0);

  // Quando a recarga volta a funcionar, o estado salvo aparece sem aviso legado e com PS5 elegível.
  mode = 'ok';
  await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByText('A lista salva contém consoles fora desta seleção de PS5.')).toHaveCount(0);
  await manage(page);
  await expect(picker(page).getByText('Pendente: liberar este console.')).toHaveCount(0);
  await expect(picker(page).getByText('Elegível pela configuração.')).toBeVisible();
});

test('limite de espectadores aceita 1 a 50 com aviso de desempenho acima de 10', async ({ page }) => {
  const { writes } = await setup(page);
  const limit = page.getByRole('spinbutton', { name: 'Limite de espectadores por console' });
  await expect(limit).toHaveAttribute('max', '50');
  await expect(page.getByText('De 1 a 50 espectadores. Atual: 1.')).toBeVisible();

  await limit.fill('10');
  await expect(page.getByText(/Acima de 10 espectadores por console pode degradar/i)).toHaveCount(0);

  await limit.fill('11');
  await expect(page.getByText(/Acima de 10 espectadores por console pode degradar o desempenho/i)).toBeVisible();
  await page.getByRole('button', { name: 'Salvar limite' }).click();
  await expect(page.getByRole('dialog')).toContainText('Acima de 10 espectadores por console pode degradar o desempenho');
  await confirm(page);
  await expect(page.getByText('De 1 a 50 espectadores. Atual: 11.')).toBeVisible();
  await expect(page.getByText(/Acima de 10 espectadores por console pode degradar o desempenho/i)).toBeVisible();

  await limit.fill('50');
  await page.getByRole('button', { name: 'Salvar limite' }).click();
  await expect(page.getByRole('dialog')).toContainText('11 → 50');
  await confirm(page);
  await expect(page.getByText('De 1 a 50 espectadores. Atual: 50.')).toBeVisible();

  await limit.fill('51');
  await expect(limit).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByRole('button', { name: 'Salvar limite' })).toBeDisabled();
  expect(writes.map((w) => w.value)).toEqual([11, 50]);
});
