// Card 511 — console novo começa sem vínculo; conta PSN desativada não aparece como concluída. API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { CONSOLE, mock as mockCard504, open, tab } from './helpers/card504';
import { continueOwnerRegistration } from './helpers/ownerActions';
import { payoutReady } from './helpers/payout';

const consoleRow = { id: 'c1', code: 'PS5-NOVO', name: 'PS5 novo', platform_code: 'PS5', status: 'unconfigured', review_status: 'draft',
  is_published: false, model: '', serial_number: null, owner_notes: '', pending: {}, psn_account_id: null,
  owner_requested_psn_account_id: null, agent_state: 'assigned', approved_at: null };
const account = { agent_id: null, last_check_at: null, online_id: 'dono_psn', sony_tested: true, app_link_status: 'active',
  app_link_cleanup_pending: false, ps5_queried: true };
const accounts = [{ ...account, id: 'a1', label: 'Conta em uso', status: 'linked' },
  { ...account, id: 'a2', label: 'Conta bloqueada', status: 'disabled', sony_tested: false, ps5_queried: false }];
const SHOTS = process.env.SHOTS_DIR;

async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(800);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true });
  }
}

test('proprietário: console novo não herda o concluído e conta desativada aparece como tal', async ({ page }) => {
  const writes: string[] = [];
  await installMockApi(page, makeUserSession(['owner', 'client']), async ({ route, path, method }) => {
    if (method !== 'GET') writes.push(`${method} ${path}`);
    const data: Record<string, unknown> = {
      '/api/features': { ps5_psn_enabled: true, psapp_link_enabled: true },
      '/api/owner/program-terms': { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' },
      '/api/owner/consoles': [consoleRow], '/api/owner/payouts': [], '/api/owner/payout-destination': {},
      '/api/owner/psn-accounts': accounts,
      '/api/owner/consoles/c1/review': { status: 'draft', setup: { connection: false, psn: false, games: false, price: false, availability: false },
        pending: {}, pending_windows: [], missing: [], agent_state: 'assigned',
        step2: { account_selected: false, sony_linked: false, sony_tested: false, psapp_linked: false, ps5_queried: false, can_continue: false } },
    };
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);

  const used = page.getByRole('row', { name: /Conta em uso/ });
  await expect(used).toContainText('Não usada aqui');
  await expect(used).not.toContainText('Concluída');
  const blocked = page.getByRole('row', { name: /Conta bloqueada/ });
  // Card 504 x 511: o estado aparece uma vez, na coluna Status; as colunas de vínculo ficam sem valor.
  await expect(blocked.getByText('Desativada', { exact: true })).toHaveCount(1);
  await expect(page.getByRole('columnheader', { name: 'Status', exact: true })).toBeVisible();
  await expect(used.getByText('Ativa', { exact: true })).toHaveCount(1);
  await expect(blocked).not.toContainText('Vinculado');
  await expect(blocked).not.toContainText('Concluída');
  for (const size of [{ width: 390, height: 844 }, { width: 844, height: 390 }, { width: 820, height: 1180 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(size);
    await expect(blocked.getByText('Desativada', { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  const select = page.getByRole('combobox', { name: /Conta PSN que o console vai usar/ });
  await expect(select.locator('option', { hasText: 'Conta bloqueada (desativada)' })).toBeDisabled();
  await shot(page, 'card511-proprietario');

  await page.getByRole('button', { name: 'Ações da conta Conta em uso' }).click();
  await page.getByRole('menuitem', { name: 'Usar neste console' }).click();
  await expect.poll(() => writes).toContain('PUT /api/owner/consoles/c1/connection');
});

test('admin: conta desativada não aparece como vinculada; superadmin mantém Reativar', async ({ page }) => {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path === '/api/features') { await route.fulfill({ json: { psapp_link_enabled: true } }); return true; }
    if (path === '/api/admin/psn-accounts') {
      await route.fulfill({ json: [{ ...accounts[1], agent_name: null, platforms: ['PS5'], last_error: '', owner_user_id: 'u1', owner_active: true }] });
      return true;
    }
    if (path === '/api/admin/psn-accounts/options') { await route.fulfill({ json: { chiaki_import_enabled: false } }); return true; }
    return false;
  });
  await page.goto('/admin/contas-psn');
  const row = page.getByRole('row', { name: /Conta bloqueada/ });
  await expect(row).toContainText('Desativada');
  await expect(row).not.toContainText('Vinculad');
  await expect(row).not.toContainText('Concluída');
  await expect(row.getByRole('button', { name: 'Reativar' })).toBeVisible();
  await shot(page, 'card511-admin');
});

test('publicar com o console ocupado avisa em linguagem simples e deixa tentar de novo', async ({ page }) => {
  const message = 'O console ainda está finalizando o que fazia antes. Aguarde 3 segundos e tente novamente.';
  await mockCard504(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false,
    tests_validated: true, pending_windows: [],
    network: { download_mbps: 100, upload_mbps: 50, latency_ms: 10, tested_at: '2026-12-20T00:00:00Z', min_download_mbps: 50, min_upload_mbps: 15, passed: true },
    detections: { missing: 0, submitted: 0, unsent: 0, approved: 1, total: 1 }, publication_games: { offered_count: 1, excluded_games: [] } } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, (route) => route.fulfill({ json: { run: null,
    validation: { validated_at: '2026-12-20T00:00:00Z', connection_status: 'online', method: 'simulated' } } }));
  let attempts = 0;
  await page.route(`**/api/owner/consoles/${CONSOLE}/publish`, (route) => (++attempts === 1
    ? route.fulfill({ status: 409, json: { code: 'operation_busy', detail: message, retry_after: 3 } })
    : route.fulfill({ json: { is_published: true } })));
  await open(page);
  await tab(page, 'Detectar jogo').click();
  await page.getByRole('button', { name: 'Publicar para aluguel' }).click();
  await expect(page.getByText(message)).toBeVisible();
  const retry = page.getByRole('button', { name: /Tentar novamente/ });
  await expect(retry).toBeDisabled();
  await shot(page, 'card511-ocupado');
  await expect(retry).toBeEnabled({ timeout: 8000 });
  await retry.click();
  await expect(page.getByText(message)).toHaveCount(0);
  expect(attempts).toBe(2);
});

test('proprietário reativa a própria conta desativada depois de confirmar', async ({ page }) => {
  const posts: string[] = [];
  await mockCard504(page, { draftStep: 1 });
  await page.route('**/api/owner/psn-accounts', (route) => route.fulfill({ json: [{ ...account, id: 'a2', label: 'Conta bloqueada', status: 'disabled', sony_tested: false }] }));
  await page.route('**/api/owner/psn-accounts/a2/reactivate', (route) => { posts.push(route.request().method()); return route.fulfill({ json: { status: 'pending' } }); });
  await open(page);
  await page.getByRole('button', { name: 'Ações da conta Conta bloqueada' }).click();
  await page.getByRole('menuitem', { name: 'Reativar' }).click();
  const dialog = page.getByRole('dialog', { name: 'Reativar a conta Conta bloqueada?' });
  await expect(dialog).toContainText('login Sony de novo');
  expect(posts).toEqual([]);
  await shot(page, 'card511-reativar');
  await dialog.getByRole('button', { name: 'Reativar' }).click();
  await expect(page.getByText('Conta reativada.', { exact: false })).toBeVisible();
  expect(posts).toEqual(['POST']);
});

test('proprietário: conta desativada pela equipe não oferece Reativar e explica', async ({ page }) => {
  await mockCard504(page, { draftStep: 1 });
  await page.route('**/api/owner/psn-accounts', (route) => route.fulfill({ json: [{ ...account, id: 'a2', label: 'Conta bloqueada', status: 'disabled',
    sony_tested: false, disabled_by_team: true }] }));
  await open(page);
  await expect(page.getByRole('row', { name: /Conta bloqueada/ })).toContainText('Esta conta foi desativada pela equipe. Fale com a equipe para reativar.');
  await page.getByRole('button', { name: 'Ações da conta Conta bloqueada' }).click();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Reativar' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Reativar conta' })).toHaveCount(0);
});
