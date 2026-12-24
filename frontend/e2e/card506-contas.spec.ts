import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.7: ações de Contas PSN giram o botão clicado enquanto o servidor não responde. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-contas'));

const base = { agent_id: 'ag', agent_name: 'Agente', online_id: 'psn', status: 'linked', platforms: ['PS4'], last_check_at: null, last_error: '',
  agent_action: null as string | null, owner_user_id: null as string | null, owner_active: false, ps5_queried: false, app_link_status: 'incomplete' };
const ownerAccount = { ...base, id: 'o1', label: 'Do dono', owner_user_id: 'u1', owner_active: true };

async function open(page: Page, write: RegExp, accounts: object[] = [{ ...base, id: 'p1', label: 'Conta PS4' }]) {
  let release = () => {};
  const answered = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (route.request().method() !== 'GET' && write.test(path)) {
      await answered;
      await route.fulfill({ json: path.endsWith('ps4-lan') ? { devices: [] } : { id: 'novo', message: 'ok' } });
      return true;
    }
    const data: Record<string, unknown> = {
      '/api/features': { psapp_link_enabled: true }, '/api/admin/psn-accounts': accounts,
      '/api/admin/psn-accounts/options': { chiaki_import_enabled: true },
      '/api/admin/agents': [{ id: 'ag', name: 'Agente', is_simulated: false }],
    };
    if (!path.startsWith('/api/admin/') && path !== '/api/features') return false;
    await route.fulfill({ json: data[path] ?? [] });
    return true;
  });
  await page.goto('/admin/contas-psn');
  return () => release();
}

async function spins(page: Page, label: string, release: () => void) {
  const busy = page.locator('button[aria-busy="true"]', { hasText: label });
  await expect(busy).toHaveCount(1);
  await expect(busy.locator('[data-spinner]')).toBeVisible();
  release();
  await expect(busy).toHaveCount(0);
}

const manage = async (page: Page) => { await page.getByRole('button', { name: 'Ações', exact: true }).click(); };

for (const [name, write, label] of [
  ['Importar Chiaki', /import\/chiaki$/, 'Importando…'],
  ['Buscar PS4 na rede local', /ps4-lan$/, 'Buscando…'],
  ['Diagnosticar PS4 via PSN', /ps4-psn$/, 'Diagnosticando…'],
] as const) {
  test(name, async ({ page }) => {
    const release = await open(page, write);
    await manage(page);
    await page.getByRole('button', { name, exact: true }).click();
    await spins(page, label, release);
  });
}

test('Confirmar desvinculação', async ({ page }) => {
  const release = await open(page, /psn-accounts\/p1$/);
  await manage(page);
  await page.getByRole('button', { name: 'Desvincular', exact: true }).click();
  await page.getByRole('button', { name: 'Confirmar desvinculação' }).click();
  await spins(page, 'Desvinculando…', release);
});

test('Cadastrar conta', async ({ page }) => {
  const release = await open(page, /admin\/psn-accounts$/);
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const dialog = page.getByRole('dialog').last();
  const accept = dialog.getByRole('button', { name: /Entendi|Continuar|Li e/ });
  if (await accept.count()) await accept.click();
  await page.getByLabel('Rótulo interno').fill('Nova');
  await page.getByLabel('Agente Windows').selectOption('ag');
  await page.getByRole('button', { name: 'Cadastrar conta', exact: true }).click();
  await spins(page, 'Cadastrando…', release);
});

for (const [name, account, write, label] of [
  ['Recuperar operação', { ...ownerAccount, agent_action: 'disabled' }, /recover$/, 'Recuperando…'],
  ['Reativar', { ...ownerAccount, status: 'disabled' }, /psn-accounts\/o1$/, 'Reativando…'],
  ['Desativar', ownerAccount, /psn-accounts\/o1$/, 'Desativando…'],
  ['Retomar desvinculação', { ...base, id: 'o1', label: 'Da casa', agent_action: 'disabled' }, /psn-accounts\/o1$/, 'Retomando…'],
] as const) {
  test(name, async ({ page }) => {
    const release = await open(page, write, [account, { ...base, id: 'x2', label: 'Outra' }]);
    await page.getByRole('button', { name, exact: true }).click();
    if (name === 'Desativar') await page.getByRole('dialog', { name: 'Desativar conta do proprietário' }).getByRole('button', { name: 'Desativar', exact: true }).click();
    await spins(page, label, release);
  });
}

// Resposta curta: a lista recarrega durante o giro mínimo e o botão seguinte não pode herdar o rótulo de espera.
for (const [name, before, after, label] of [
  ['Desativar', ownerAccount, { ...ownerAccount, status: 'disabled' }, 'Desativando…'],
  ['Reativar', { ...ownerAccount, status: 'disabled' }, ownerAccount, 'Reativando…'],
  ['Recuperar operação', { ...ownerAccount, agent_action: 'disabled' }, { ...ownerAccount, status: 'disabled' }, 'Recuperando…'],
] as const) {
  test(`${name} com resposta de 450 ms: nunca mostra a ação contrária`, async ({ page }) => {
    let changed = false;
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
      if (route.request().method() !== 'GET' && path.startsWith('/api/admin/psn-accounts/o1')) {
        await new Promise((resolve) => setTimeout(resolve, 450));
        changed = true;
        await route.fulfill({ json: { message: 'ok' } });
        return true;
      }
      if (!path.startsWith('/api/admin/') && path !== '/api/features') return false;
      await route.fulfill({ json: path === '/api/admin/psn-accounts' ? [changed ? after : before] : path === '/api/features' ? {} : [] });
      return true;
    });
    await page.goto('/admin/contas-psn');
    const button = page.getByRole('button', { name, exact: true });
    await expect(button).toBeVisible();
    await page.evaluate(() => {
      const seen = new Set<string>();
      (window as unknown as { seen: Set<string> }).seen = seen;
      new MutationObserver(() => {
        // O giro só aparece após 300 ms: guardar o rótulo que acompanha o giro, como o usuário vê.
        document.querySelectorAll('button [data-spinner]').forEach((spinner) => seen.add((spinner.parentElement?.textContent ?? '').trim()));
      }).observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    });
    await button.click();
    if (name === 'Desativar') await page.getByRole('dialog', { name: 'Desativar conta do proprietário' }).getByRole('button', { name: 'Desativar', exact: true }).click();
    const next = name === 'Desativar' || name === 'Recuperar operação' ? 'Reativar' : 'Desativar';
    await expect(page.getByRole('button', { name: next, exact: true })).toBeEnabled();
    await page.waitForTimeout(1200);
    await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
    const seen = await page.evaluate(() => [...(window as unknown as { seen: Set<string> }).seen]);
    expect(seen.length).toBeGreaterThan(0);
    for (const text of seen) expect(text).toContain(label);
  });
}
