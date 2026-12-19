import { expect, test, type Page } from '@playwright/test';

const consoleId = '00000000-0000-0000-0000-000000000001';
const assignmentId = '00000000-0000-0000-0000-000000000002';
const gameTitle = 'Jogo de teste';
const consoleName = 'Console da sala';

async function open(page: Page, { denied = false, role = 'admin' } = {}) {
  let deleted = false;
  const requests: string[] = [];
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace('/api', '');
    let json: unknown = [];
    if (path === '/me/session') json = { authenticated: true, user: {
      roles: [role], username: 'Teste', admin_mfa_required: false,
    } };
    if (path === '/maintenance') json = { state: 'off' };
    const console = { id: consoleId, name: consoleName, code: 'PS5-TEST', platform_code: 'PS5',
      model: 'PS5', status: 'online', is_published: true, location: '', description: '',
      connection: { method: 'unconfigured', version: 1 }, tests: [], hours: [], current_assignment: null };
    if (path === '/admin/consoles') json = [console];
    if (path === `/admin/consoles/${consoleId}`) json = console;
    if (path === '/admin/games') json = [{ id: 'game', title: gameTitle, platform_codes: ['PS5'] }];
    if (path === '/admin/assignments') json = deleted ? [] : [{ id: assignmentId, game_title: gameTitle,
      starts_at: '2027-01-02T11:00:00Z', ends_at: '2027-01-02T13:00:00Z' }];
    if (request.method() === 'DELETE') {
      requests.push(path);
      expect(path).toBe(`/admin/assignments/${assignmentId}`);
      expect(request.postDataJSON().reason).toBeTruthy();
      if (denied) return route.fulfill({ status: 409, json: {
        code: 'assignment_has_reservations', detail: 'Não é possível excluir o vínculo: há reserva futura deste jogo neste console.',
      } });
      deleted = true;
      json = { ok: true };
    }
    await route.fulfill({ json });
  });
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  const editor = page.getByRole('dialog', { name: `Editar ${consoleName}`, exact: true });
  await editor.getByRole('button', { name: /Vínculo de jogos/ }).click();
  return { editor, requests };
}

for (const viewport of [{ width: 1366, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('confirma jogo e console, volta sem excluir e exclui somente vínculo', async ({ page }) => {
      const { editor, requests } = await open(page);
      const remove = editor.getByRole('button', { name: `Ações do vínculo de ${gameTitle} no console ${consoleName}` });
      await remove.click();
      await page.getByRole('menuitem', { name: 'Excluir vínculo' }).click();
      const confirmation = page.getByRole('dialog', { name: 'Excluir vínculo de jogo', exact: true });
      await expect(confirmation).toContainText(gameTitle);
      await expect(confirmation).toContainText(consoleName);
      await expect(confirmation).toContainText('PS5-TEST');
      await confirmation.getByRole('button', { name: 'Voltar', exact: true }).click();
      expect(requests).toHaveLength(0);
      await remove.click();
      await page.getByRole('menuitem', { name: 'Excluir vínculo' }).click();
      const rect = await confirmation.evaluate(el => ({ width: el.clientWidth, scrollWidth: el.scrollWidth }));
      expect(rect.scrollWidth).toBeLessThanOrEqual(rect.width);
      await page.screenshot({ path: test.info().outputPath('confirmation.png'), fullPage: true });
      await confirmation.getByRole('button', { name: 'Excluir vínculo', exact: true }).click();
      await expect(editor.getByText('Nenhum vínculo na agenda.', { exact: true })).toBeVisible();
      expect(requests).toEqual([`/admin/assignments/${assignmentId}`]);
      await expect(editor.getByRole('heading', { name: /Vínculo de jogos/ })).toBeVisible();
    });

    test('mostra motivo da recusa e mantém vínculo', async ({ page }) => {
      const { editor } = await open(page, { denied: true });
      await editor.getByRole('button', { name: `Ações do vínculo de ${gameTitle} no console ${consoleName}` }).click();
      await page.getByRole('menuitem', { name: 'Excluir vínculo' }).click();
      await page.getByRole('dialog', { name: 'Excluir vínculo de jogo', exact: true })
        .getByRole('button', { name: 'Excluir vínculo', exact: true }).click();
      await expect(editor.getByText(/Não é possível excluir o vínculo: há reserva futura/)).toBeVisible();
      const gameCell = editor.locator('td[data-label="Jogo"]');
      await expect(gameCell).toHaveText(`${gameTitle} · Aguardando detecção`);
      await expect(gameCell).toBeVisible();
    });

    test('operador não recebe ação de exclusão', async ({ page }) => {
      const { editor } = await open(page, { role: 'operator' });
      const gameCell = editor.locator('td[data-label="Jogo"]');
      await expect(gameCell).toHaveText(`${gameTitle} · Aguardando detecção`);
      await expect(gameCell).toBeVisible();
      await expect(editor.getByRole('button', { name: /Ações do vínculo de/ })).toHaveCount(0);
    });
  });
}
