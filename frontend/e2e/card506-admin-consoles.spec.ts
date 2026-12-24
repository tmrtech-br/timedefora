import { expect, test, type Locator, type Page } from '@playwright/test';

// Card 506, pacote 5: ações de console do painel admin mostram o giro no botão. Tudo mockado.
const record = {
  id: 'c-1', code: 'PS5-0001', name: 'PS5 0001', platform_code: 'PS5', status: 'online', is_published: true, model: '', serial_number: null,
  location: 'Livres', description: '', review_status: 'draft', pending: {},
  connection: { method: 'simulated', method_label: 'Simulado', connection_status: 'online', agent_id: null, validated_at: '2026-01-01T00:00:00Z',
    video_validated_at: null, audio_validated_at: null, control_validated_at: null, heartbeat_validated_at: null, version: 1 },
  tests: [], last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null,
  hours: [{ weekday: 1, opens_at: '08:00:00', closes_at: '18:00:00' }], publication_games: { offered_count: 1, excluded_games: [] },
};

async function mock(page: Page) {
  const writes: string[] = [];
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^\/api/, '');
    const json = (body: unknown) => route.fulfill({ json: body });
    if (req.method() !== 'GET') {
      writes.push(`${req.method()} ${p}`);
      await new Promise((resolve) => setTimeout(resolve, 1500));
      return json({ ok: true });
    }
    if (p === '/maintenance') return json({ state: 'off' });
    if (p === '/me/session') return json({ authenticated: true, user: { id: 'u', email: 't@example.test', username: 'teste', full_name: 'Teste', email_verified: true,
      roles: ['superadmin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } });
    if (p === '/admin/consoles') return json([record]);
    if (p === '/admin/consoles/c-1') return json(record);
    return json([]);
  });
  return writes;
}

// A janela abre com animação de escala: esperar antes de medir a largura.
async function clickBusy(button: Locator, label: string) {
  await button.page().waitForTimeout(500);
  const before = Math.round((await button.boundingBox())!.width);
  await button.click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(Math.round((await button.boundingBox())!.width)).toBe(before);
}

async function openEditor(page: Page) {
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
}

test('despublicar e colocar em manutenção: só o botão clicado gira', async ({ page }) => {
  const writes = await mock(page);
  await openEditor(page);
  const menu = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  await menu.getByRole('button', { name: /Publicação/ }).click();
  await clickBusy(page.getByRole('button', { name: /^(Despublicar|Despublicando)/ }), 'Despublicando…');
  await expect.poll(() => writes).toEqual(['POST /admin/consoles/c-1/unpublish']);
  await menu.getByRole('button', { name: /Manutenção/ }).click();
  await page.getByLabel('Justificativa').fill('teste automatizado');
  const maintenance = page.getByRole('button', { name: /^(Manutenção$|Salvando)/ });
  await clickBusy(maintenance, 'Salvando…');
  await expect(page.getByRole('button', { name: 'Retornar à operação' }).locator('[data-spinner]')).toHaveCount(0);
  await expect.poll(() => writes.at(-1)).toBe('POST /admin/consoles/c-1/status');
});

test('excluir console: botão gira e envia uma vez', async ({ page }) => {
  const writes = await mock(page);
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: /Excluir/ }).click();
  const dialog = page.getByRole('dialog', { name: 'Excluir console' });
  await dialog.getByLabel(/Digite o código/).fill('PS5-0001');
  await dialog.getByLabel(/Motivo da exclusão/).fill('teste automatizado');
  await clickBusy(dialog.getByRole('button', { name: /^(Excluir console|Excluindo)/ }), 'Excluindo…');
  await expect(dialog).toHaveCount(0);
  expect(writes).toEqual(['DELETE /admin/consoles/c-1']);
});
