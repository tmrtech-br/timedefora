import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const OWNER = { id: '22222222-2222-2222-2222-222222222222', username: 'dono', full_name: 'Dono QA', email: 'dono@teste.local' };
const CONSOLE = {
  id: '11111111-1111-1111-1111-111111111111', code: 'PS5-DONO', name: 'PS5 do dono', platform_code: 'PS5', status: 'unconfigured',
  is_published: false, review_status: 'rejected', review_notes: 'Ajuste a foto.',
};

async function openOwnerView(page: Page, writes: string[]) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method !== 'GET') writes.push(`${method} ${path}`);
    if (path === '/api/admin/users') { await route.fulfill({ json: [OWNER] }); return true; }
    if (path === '/api/owner/consoles') { await route.fulfill({ json: [CONSOLE] }); return true; }
    if (path === '/api/owner/payout-destination') { await route.fulfill({ json: null }); return true; }
    return false;
  });
  await page.goto('/proprietario#cadastro');
  await page.getByLabel('Visualizar como proprietário').selectOption(OWNER.id);
}

test('visão da equipe: cadastro, dados bancários e suporte são somente leitura', async ({ page }) => {
  const writes: string[] = [];
  await openOwnerView(page, writes);
  const menu = page.getByRole('navigation', { name: 'Menu do proprietário' });
  const notice = page.getByText('Visualização: somente o proprietário altera.');

  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();
  await expect(notice).toBeVisible();
  await expect(page.getByRole('button', { name: 'Novo cadastro' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Ações de PS5 do dono' }).click();
  await expect(page.getByRole('menuitem', { name: 'Ver', exact: true })).toBeVisible();
  for (const name of ['Editar', 'Continuar cadastro', 'Excluir']) await expect(page.getByRole('menuitem', { name })).toHaveCount(0);
  await page.getByRole('menuitem', { name: 'Ver motivo' }).click();
  await expect(page.getByText('Ajuste a foto.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Corrigir cadastro' })).toHaveCount(0);
  await page.keyboard.press('Escape');

  await menu.getByRole('link', { name: 'Configurações de recebimento' }).click();
  await expect(notice).toBeVisible();
  await page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ }).click();
  await expect(page.getByRole('textbox', { name: 'Chave Pix', exact: true })).toBeDisabled();
  await expect(page.getByRole('textbox', { name: 'Senha atual' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Salvar chave Pix' })).toBeDisabled();

  await menu.getByRole('link', { name: 'Suporte' }).click();
  await expect(notice).toBeVisible();
  await expect(page.getByRole('button', { name: 'Falar com o suporte' })).toBeDisabled();
  await expect(page.getByRole('link', { name: 'Meus chamados' })).toHaveCount(0);

  await menu.getByRole('link', { name: 'Ajuda' }).click();
  await expect(page.getByRole('button', { name: 'Falar com o suporte' })).toBeDisabled();
  expect(writes).toEqual([]);
});

test('admin: console de proprietário não oferece exclusão; o da plataforma continua', async ({ page }) => {
  const base = { platform_code: 'PS5', status: 'unconfigured', is_published: false, current_assignments: [], publication_games: null, tests: [] };
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path !== '/api/admin/consoles') return false;
    await route.fulfill({ json: [
      { ...base, id: CONSOLE.id, code: 'PS5-DONO', name: 'PS5 do dono', owner_user_id: OWNER.id },
      { ...base, id: '33333333-3333-3333-3333-333333333333', code: 'PS5-CASA', name: 'PS5 da casa', owner_user_id: null },
    ] });
    return true;
  });
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: 'Ações de PS5 da casa' }).click();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Ações de PS5 do dono' }).click();
  await expect(page.getByRole('menuitem', { name: 'Ver', exact: true })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toHaveCount(0);
});

test('admin: órfão pode ser excluído; conta PSN e vínculo novo de proprietário ficam só para consulta', async ({ page }) => {
  const base = { platform_code: 'PS5', status: 'unconfigured', is_published: false, current_assignments: [], publication_games: null, tests: [] };
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path === '/api/admin/consoles') {
      await route.fulfill({ json: [
        { ...base, id: CONSOLE.id, code: 'PS5-DONO', name: 'PS5 do dono', owner_user_id: OWNER.id, owner_active: true },
        { ...base, id: '44444444-4444-4444-4444-444444444444', code: 'PS5-ORF', name: 'PS5 orfao', owner_user_id: OWNER.id, owner_active: false },
      ] });
      return true;
    }
    if (path === '/api/admin/calendar') { await route.fulfill({ json: { consoles: [], events: [] } }); return true; }
    if (path === '/api/admin/psn-accounts') {
      const account = { agent_id: null, agent_name: null, status: 'pending', online_id: null, last_check_at: null, last_error: '' };
      await route.fulfill({ json: [
        { ...account, id: 'a1', label: 'Conta do dono', owner_user_id: OWNER.id, owner_active: true },
        { ...account, id: 'a2', label: 'Conta da casa', owner_user_id: null, owner_active: false },
      ] });
      return true;
    }
    if (path === '/api/admin/psn-accounts/options') { await route.fulfill({ json: { chiaki_import_enabled: false } }); return true; }
    return false;
  });

  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: 'Ações de PS5 orfao' }).click();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toBeVisible();

  await page.goto('/admin/agenda');
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const select = page.getByRole('dialog').getByRole('combobox', { name: 'Console' });
  await expect(select.locator('option', { hasText: 'PS5 do dono' })).toBeDisabled();
  await expect(select.locator('option', { hasText: 'PS5 orfao' })).toBeEnabled();

  await page.goto('/admin/contas-psn');
  await expect(page.getByRole('row', { name: /Conta do dono/ })).toContainText('Somente o proprietário altera');
  // superadministrador: só desativar/reativar/recuperar (contenção de incidente)
  await expect(page.getByRole('row', { name: /Conta do dono/ }).getByRole('button')).toHaveText(['Desativar']);
  await expect(page.getByRole('row', { name: /Conta da casa/ }).getByRole('button', { name: 'Excluir' })).toBeVisible();
});

for (const [role, buttons] of [['superadmin', ['Reativar']], ['admin', []]] as const) {
  test(`conta desativada do proprietário: ${role}`, async ({ page }) => {
    await installMockApi(page, makeUserSession([role]), async ({ route, path }) => {
      if (path === '/api/admin/psn-accounts') {
        await route.fulfill({ json: [{ id: 'a1', label: 'Conta do dono', agent_id: null, agent_name: null, status: 'disabled', online_id: null,
          last_check_at: null, last_error: '', owner_user_id: OWNER.id, owner_active: true }] });
        return true;
      }
      if (path === '/api/admin/psn-accounts/options') { await route.fulfill({ json: { chiaki_import_enabled: false } }); return true; }
      return false;
    });
    await page.goto('/admin/contas-psn');
    const row = page.getByRole('row', { name: /Conta do dono/ });
    await expect(row).toContainText('Somente o proprietário altera');
    await expect(row.getByRole('button')).toHaveText([...buttons]);
  });
}
