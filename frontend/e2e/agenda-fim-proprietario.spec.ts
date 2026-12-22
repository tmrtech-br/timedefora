import { expect, test, type Page } from '@playwright/test';

// Console de proprietário: o fim da janela é dele; a equipe vê, mas não altera. API toda simulada.
async function open(page: Page) {
  const row = (id: string, game: string, owner: boolean) => ({ id, game_title: game, console_name: `Console ${game}`,
    starts_at: '2027-01-02T11:00:00Z', ends_at: '2027-01-02T13:00:00Z', recurrence_group_id: null, notes: '', owner_console: owner });
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname.replace('/api', '');
    let json: unknown = [];
    if (path === '/me/session') json = { authenticated: true, user: { roles: ['admin'], username: 'Teste', admin_mfa_required: false } };
    if (path === '/maintenance') json = { state: 'off' };
    if (path === '/admin/calendar') json = { consoles: [], events: [] };
    if (path === '/admin/assignments') json = [row('a1', 'Alheio', true), row('a2', 'Nosso', false)];
    return route.fulfill({ json });
  });
  await page.goto('/admin/agenda');
}

test('proprietário: fim somente leitura; plataforma: fim editável', async ({ page }) => {
  await open(page);
  await expect(page.getByText('definido pelo proprietário', { exact: true })).toHaveCount(1);
  await page.getByRole('button', { name: 'Ações do vínculo de Alheio' }).click();
  await expect(page.getByRole('menuitem', { name: 'Alterar fim (definido pelo proprietário)' })).toBeDisabled();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Ações do vínculo de Nosso' }).click();
  await page.getByRole('menuitem', { name: 'Alterar fim', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Alterar fim do vínculo' })).toBeVisible();
});
