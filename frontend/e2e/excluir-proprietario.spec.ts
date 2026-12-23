import { expect, test } from '@playwright/test';

const users = [{ id: 'u-dono', username: 'dono', full_name: 'Pessoa Dona', email: 'dono@example.invalid', status: 'active',
  roles: ['owner'], owned_consoles: ['PS5 nº 01', 'PS5 nº 02'] }];

test('superadmin vê consoles que serão excluídos e a lista do que bloqueia', async ({ page }) => {
  let deletes = 0;
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api/, '');
    if (path === '/me/session') return route.fulfill({ json: { authenticated: true, user: { id: 'u-self', username: 'chefe',
      roles: ['superadmin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } } });
    if (path === '/maintenance') return route.fulfill({ json: { state: 'off', enabled: false } });
    if (path === '/admin/users' && req.method() === 'GET') return route.fulfill({ json: users });
    if (path === '/admin/users/u-dono' && req.method() === 'DELETE') {
      deletes += 1;
      return route.fulfill({ status: 409, json: { code: 'user_in_use', detail: 'Resolva as pendências antes do desligamento administrativo.',
        impediments: [{ code: 'reservations', message: 'Há reservas em andamento ou aguardando resolução.',
          items: [{ console: 'PS5 nº 02', code: 'RABC123', starts_at: '2026-12-23T18:00:00+00:00', status: 'confirmed' }] }] } });
    }
    return route.fulfill({ json: path === '/admin/permission-profiles' ? { profiles: [], catalog: [] } : [] });
  });
  await page.goto('/admin/usuarios');
  await page.getByRole('button', { name: 'Ações de dono' }).click();
  await page.getByRole('menuitem', { name: 'Excluir' }).click();
  const confirm = page.getByRole('dialog', { name: 'Excluir dono?' });
  await expect(confirm).toContainText('Serão retirados do ar e excluídos: 2 consoles (PS5 nº 01, PS5 nº 02).');
  await confirm.getByLabel(/^Motivo da exclusão/).fill('Encerramento a pedido');
  await confirm.getByRole('button', { name: 'Excluir' }).click();
  const blocked = page.getByRole('dialog', { name: 'Não foi possível excluir dono' });
  await expect(blocked).toContainText('PS5 nº 02 · RABC123');
  await expect(blocked).toContainText('23/12/2026');
  await expect(blocked).toContainText('Confirmada');
  expect(deletes).toBe(1);
});

test('Perfil lista console, código, data e situação do que bloqueia', async ({ page }) => {
  const impediments = [{ code: 'sessions', message: 'Há sessão ou limpeza de sessão pendente.',
    items: [{ console: 'PS5 nº 01', code: 'RSESS01', starts_at: '2026-12-23T18:00:00+00:00', status: 'active' }] }];
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
    let json: unknown = [];
    if (path === '/me/session') json = { authenticated: true, user: { id: 'u-dono', username: 'dono', full_name: 'Pessoa Dona',
      email: 'dono@example.invalid', status: 'active', email_verified: true, has_password: true, roles: ['owner'], mfa_enabled: false,
      unread_notifications: 0, created_at: '2026-12-01T00:00:00Z' } };
    else if (path === '/me/deletion-eligibility') json = { eligible: false, impediments, has_password: true, mfa_required: false,
      protocol: null, retention_notice: 'Registros são preservados.', owned_consoles: ['PS5 nº 01'] };
    else if (path === '/me/stats') json = { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] };
    else if (path === '/maintenance') json = { state: 'off', enabled: false };
    await route.fulfill({ json });
  });
  await page.goto('/perfil');
  await page.getByRole('button', { name: 'Excluir minha conta', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
  await expect(dialog).toContainText('PS5 nº 01 · RSESS01');
  await expect(dialog).toContainText('Em andamento');
  await expect(dialog).toContainText('Seu console será retirado do ar e excluído');

});

for (const [names, text] of [
  [['PS5 nº 01', 'PS5 nº 02'], 'Seus 2 consoles serão retirados do ar e excluídos (PS5 nº 01, PS5 nº 02).'],
  [['PS5 nº 01'], 'Seu console será retirado do ar e excluído (PS5 nº 01).'],
  [[], null],
] as const) {
  test(`Perfil sem pendência avisa antes de confirmar: ${names.length} console(s)`, async ({ page }) => {
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
      let json: unknown = [];
      if (path === '/me/session') json = { authenticated: true, user: { id: 'u-dono', username: 'dono', full_name: 'Pessoa Dona',
        email: 'dono@example.invalid', status: 'active', email_verified: true, has_password: true, roles: ['owner'], mfa_enabled: false,
        unread_notifications: 0, created_at: '2026-12-01T00:00:00Z' } };
      else if (path === '/me/deletion-eligibility') json = { eligible: true, impediments: [], has_password: true, mfa_required: false,
        protocol: null, retention_notice: 'Registros são preservados.', owned_consoles: names };
      else if (path === '/me/stats') json = { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] };
      else if (path === '/maintenance') json = { state: 'off', enabled: false };
      await route.fulfill({ json });
    });
    await page.goto('/perfil');
    await page.getByRole('button', { name: 'Excluir minha conta', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
    await expect(dialog.getByRole('button', { name: 'Confirmar exclusão e sair' })).toBeVisible();
    if (text) await expect(dialog).toContainText(text);
    else await expect(dialog).not.toContainText('retirado');
  });
}
