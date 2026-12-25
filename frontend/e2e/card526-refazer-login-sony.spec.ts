import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';
import { continueOwnerRegistration } from './helpers/ownerActions';

// Card 526: "Refazer login Sony" em conta já vinculada e testada precisa mostrar o link da Sony. Tudo mockado.
test.beforeEach(() => assertNotProduction('card526-refazer-login-sony'));

const account = { id: 'a1', label: 'Conta testada', status: 'linked', agent_id: 'agent', agent_name: 'Windows', platforms: ['PS5'],
  last_check_at: null, online_id: 'dono_psn', sony_tested: true, app_link_status: 'active', app_link_cleanup_pending: false, ps5_queried: true };
const LOGIN_URL = 'https://example.test/login';

/** Respostas do fluxo Sony; devolve a lista de chamadas feitas. */
async function sonyApi(page: Page, scope: 'admin' | 'owner', roles: string[], data: Record<string, unknown>, finishError?: { code: string; message: string }) {
  const writes: string[] = [];
  const base = `/api/${scope}/psn-accounts/a1`;
  await installMockApi(page, makeUserSession(roles), async ({ route, path, method }) => {
    if (method === 'POST' && path.startsWith(base)) {
      const action = path.slice(base.length);
      writes.push(action);
      if (action === '/login/finish' && finishError) { await route.fulfill({ status: 409, json: { code: finishError.code, detail: finishError.message } }); return true; }
      await route.fulfill({ json: action === '/login/start' ? { login_url: LOGIN_URL } : { ok: true } });
      return true;
    }
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  return writes;
}

async function openAdmin(page: Page, finishError?: { code: string; message: string }) {
  const writes = await sonyApi(page, 'admin', ['superadmin'], {
    '/api/admin/psn-accounts': [account],
    '/api/admin/psn-accounts/options': { chiaki_import_enabled: false },
    '/api/admin/agents': [{ id: 'agent', name: 'Windows', is_simulated: false }],
  }, finishError);
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  return { writes, wizard: page.getByRole('dialog', { name: `Ações da conta ${account.label}` }) };
}

async function openOwner(page: Page) {
  const consoleRow = { id: 'c1', code: 'PS5-NOVO', name: 'PS5 novo', platform_code: 'PS5', status: 'unconfigured', review_status: 'draft',
    is_published: false, model: '', serial_number: null, owner_notes: '', pending: {}, psn_account_id: null,
    owner_requested_psn_account_id: null, agent_state: 'assigned', approved_at: null };
  const writes = await sonyApi(page, 'owner', ['owner', 'client'], {
    '/api/features': { ps5_psn_enabled: true, psapp_link_enabled: true },
    '/api/owner/program-terms': { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' },
    '/api/owner/consoles': [consoleRow], '/api/owner/payouts': [], '/api/owner/payout-destination': {},
    '/api/owner/psn-accounts': [account],
    '/api/owner/consoles/c1/review': { status: 'draft', setup: { connection: false, psn: false, games: false, price: false, availability: false },
      pending: {}, pending_windows: [], missing: [], agent_state: 'assigned',
      step2: { account_selected: false, sony_linked: false, sony_tested: false, psapp_linked: false, ps5_queried: false, can_continue: false } },
  });
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('button', { name: `Ações da conta ${account.label}` }).click();
  await page.getByRole('menuitem', { name: 'Ver vínculo' }).click();
  return { writes, wizard: page.getByRole('dialog', { name: `Vínculo da conta ${account.label}` }) };
}

/** A conta completa abre em "Consultar PS5"; refazer o login fica na etapa 1. */
async function redoLogin(wizard: Locator) {
  await wizard.getByRole('button', { name: /Etapa 1: Conta Sony/ }).click();
  await wizard.getByRole('button', { name: 'Refazer login Sony' }).click();
}

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
  for (const [scope, open] of [['admin', openAdmin], ['proprietário', openOwner]] as const) {
    test(`${scope} ${width}px: refazer login mostra o link da Sony e valida o retorno`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      const { writes, wizard } = await open(page);
      await redoLogin(wizard);

      const link = wizard.getByRole('link', { name: 'Abrir login Sony' });
      await expect(link).toHaveAttribute('href', LOGIN_URL);
      await link.scrollIntoViewIfNeeded();
      await expect(link).toBeInViewport();
      await page.screenshot({ path: `test-results/card526-${scope}-${width}.png` });

      await wizard.locator('textarea').fill('https://example.test/redirect?code=ficticio');
      await wizard.getByRole('button', { name: 'Validar e testar login' }).click();
      await expect(wizard.getByRole('button', { name: 'Refazer login Sony' })).toBeVisible();
      await expect(link).toHaveCount(0);
      expect(writes).toEqual(['/login/start', '/login/finish', '/test']);
    });
  }
}

test('login expirado ao validar oferece gerar um novo', async ({ page }) => {
  const { wizard } = await openAdmin(page, { code: 'login_expired', message: 'Prazo vencido.' });
  await redoLogin(wizard);
  await wizard.locator('textarea').fill('https://example.test/redirect?code=velho');
  await wizard.getByRole('button', { name: 'Validar e testar login' }).click();
  await wizard.getByRole('button', { name: 'Gerar novo login Sony' }).click();
  await expect(wizard.getByRole('link', { name: 'Abrir login Sony' })).toBeVisible();
});
