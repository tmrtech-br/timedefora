import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { payoutReady } from './helpers/payout';

const CAPTURES = process.env.CARD608_CAPTURES_DIR || '';

async function shot(page: Page, name: string) {
  if (!CAPTURES) return;
  fs.mkdirSync(CAPTURES, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURES, name), animations: 'disabled' });
}

async function setup(page: Page) {
  const deletes: string[] = [];
  let consoles = [{ id: 'c1', code: 'PS5-TDF-0001', name: 'PS5 da sala', platform_code: 'PS5', agent_id: 'ag', is_published: false,
    status: 'disabled', psn_account_id: 'a1', review_status: 'draft' }];
  let accounts = [{ id: 'a1', label: 'Teste', online_id: 'DonoPS5', status: 'linked', agent_id: 'ag' }];
  await installMockApi(page, makeUserSession(['client', 'owner'], { mfa_enabled: true, mfa_verified: true, has_password: true }),
    async ({ route, path: api, method }) => {
      let json: unknown;
      if (method === 'DELETE') {
        deletes.push(api);
        if (api.startsWith('/api/owner/consoles/')) consoles = []; else accounts = [];
        json = { ok: true };
      } else if (api === '/api/owner/program-terms') json = { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null };
      else if (api === '/api/owner/consoles') json = consoles;
      else if (api === '/api/owner/psn-accounts') json = accounts;
      else if (api === '/api/me/deletion-eligibility') json = { eligible: false, has_password: true, mfa_required: true, protocol: null,
        retention_notice: 'Registros legais são preservados.', owned_consoles: ['PS5 da sala'], impediments: [
          { code: 'preparations', message: 'Há preparação ou limpeza do console pendente.' },
          { code: 'psn', message: 'Conclua o desligamento assistido das contas PSN e do cofre no agente.' },
          { code: 'console_integrations', message: 'Conclua o desligamento assistido das conexões dos seus consoles.' }] };
      else if (api === '/api/me/linked-accounts') json = [];
      else if (api === '/api/me/stats') json = { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] };
      else return false;
      await route.fulfill({ json });
      return true;
    });
  return deletes;
}

for (const [size, width, height] of [['390', 390, 844], ['1440', 1440, 900]] as const) {
  test(`Card 608 (${size}): uma confirmação exclui o console e depois a conta PSN`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const deletes = await setup(page);
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await page.getByRole('button', { name: 'Excluir o console PS5 da sala' }).click();
    const dialog = page.getByRole('dialog', { name: 'Excluir o console PS5 da sala?' });
    await expect(dialog.getByRole('switch')).toBeChecked();
    await dialog.getByLabel(/^Motivo da exclusão/).fill('vendi o console');
    await shot(page, `1-excluir-console-${size}.png`);
    await dialog.getByRole('button', { name: 'Excluir', exact: true }).click();
    await expect(page.getByText('Console e conta PSN excluídos.')).toBeVisible();
    expect(deletes).toEqual(['/api/owner/consoles/c1', '/api/owner/psn-accounts/a1']);
  });

  test(`Card 608 (${size}): conta que sobra tem atalho; pendências do perfil têm botão`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await setup(page);
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await page.getByRole('button', { name: 'Excluir o console PS5 da sala' }).click();
    const dialog = page.getByRole('dialog', { name: 'Excluir o console PS5 da sala?' });
    await dialog.getByRole('switch').uncheck();
    await dialog.getByLabel(/^Motivo da exclusão/).fill('vendi o console');
    await dialog.getByRole('button', { name: 'Excluir', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Excluir conta PSN', exact: true })).toBeVisible();
    await shot(page, `2-conta-sem-console-${size}.png`);

    await page.goto('/perfil');
    await page.getByRole('button', { name: 'Excluir minha conta', exact: true }).click();
    const account = page.getByRole('dialog', { name: 'Excluir minha conta' });
    await expect(account.getByRole('link', { name: 'Ir para meus consoles' }).first()).toBeVisible();
    await expect(account.getByText(/manutenção com reembolso/)).toHaveCount(0);
    await account.getByText('A conclusão está bloqueada.').scrollIntoViewIfNeeded();
    await shot(page, `3-pendencias-${size}.png`);
  });
}

test('Card 608: conta sem uso aparece no menu do console', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  await page.route('**/api/owner/psn-accounts', (route) => route.fulfill({ json: [
    { id: 'a1', label: 'Teste', online_id: 'DonoPS5', status: 'linked', agent_id: 'ag' },
    { id: 'a2', label: 'Antiga', online_id: null, status: 'pending', agent_id: 'ag' },
    { id: 'b1', label: 'Conta B', online_id: null, status: 'linked', agent_id: 'ag', multiplayer_guest: true }] }));
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await page.getByRole('button', { name: 'Ações de PS5 da sala' }).click();
  await expect(page.getByRole('menuitem', { name: 'Excluir conta PSN Antiga' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Excluir conta PSN Teste' })).toHaveCount(0);
  await expect(page.getByRole('menuitem', { name: 'Excluir conta PSN Conta B' })).toHaveCount(0);
  await shot(page, '4-menu-390.png');
});
