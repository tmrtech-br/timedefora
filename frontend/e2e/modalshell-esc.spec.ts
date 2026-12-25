import { expect, test, type Page } from '@playwright/test';

/** ModalShell: o navegador fecha o <dialog> no Esc repetido mesmo com o `cancel` recusado. API simulada. */
const user = { id: '12345678-1234-1234-1234-123456789099', username: 'jogador', full_name: 'Pessoa Teste',
  email: 'pessoa@example.invalid', status: 'active', email_verified: true, has_password: true,
  roles: ['client'], mfa_enabled: false, unread_notifications: 0, created_at: '2026-12-01T00:00:00Z' };

async function setup(page: Page) {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = {};
    let status = 200;
    if (path === '/api/me/session') json = { authenticated: true, user };
    else if (path === '/api/me/deletion-eligibility') json = { eligible: true, impediments: [], has_password: true,
      mfa_required: false, protocol: null, retention_notice: 'Aviso de retenção.' };
    else if (path === '/api/me/deletion') { await held; status = 409; json = { detail: 'Pedido recusado.' }; }
    else if (path === '/api/me/linked-accounts') json = [];
    else if (path === '/api/me/stats') json = { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] };
    else if (path === '/api/maintenance') json = { state: 'off', enabled: false };
    await route.fulfill({ status, json });
  });
  await page.goto('/perfil');
  const opener = page.getByRole('button', { name: 'Excluir minha conta', exact: true });
  await opener.click();
  return { release: () => release(), opener, dialog: page.getByRole('dialog', { name: 'Excluir minha conta' }) };
}

test('Esc repetido não fecha a janela no meio do envio; depois ela fecha e reabre normal', async ({ page }) => {
  const { release, opener, dialog } = await setup(page);
  await dialog.getByLabel(/^Senha atual/).fill('SenhaForte123');
  await dialog.getByRole('switch').check();
  await dialog.getByRole('button', { name: 'Confirmar exclusão e sair' }).click();
  await expect(dialog.getByRole('button', { name: 'Voltar ao perfil' })).toBeDisabled();
  for (let i = 0; i < 4; i += 1) await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('switch')).toBeChecked();   // o conteúdo não foi remontado
  release();
  await expect(dialog.getByRole('button', { name: 'Voltar ao perfil' })).toBeEnabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await opener.click();
  await expect(dialog).toBeVisible();
});

test('janela sem Esc continua aberta mesmo com Esc repetido', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { ...user, roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, permission_overrides: {} } });
    if (path === '/api/admin/packages') return reply([{ id: 'p1', name: 'Hora', minutes: 60, price_cents: 1000, active: true }]);
    return reply([]);
  });
  await page.goto('/admin/precos');
  await page.getByRole('button', { name: 'Ações do pacote Hora' }).click();
  await page.getByRole('menuitem', { name: 'Excluir' }).click();   // confirmação sem `allowEscape`
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel(/^Motivo da exclusão/).fill('Motivo de teste');
  for (let i = 0; i < 4; i += 1) await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel(/^Motivo da exclusão/)).toHaveValue('Motivo de teste');
  await dialog.getByRole('button', { name: /Cancelar|Voltar|Fechar/ }).first().click();
  await expect(dialog).toHaveCount(0);
});
