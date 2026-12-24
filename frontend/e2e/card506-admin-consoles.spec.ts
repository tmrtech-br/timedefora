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

test('vincular jogo: gira durante o envio e, após erro, excluir outro vínculo não mexe no botão', async ({ page }) => {
  await mock(page);
  const link = { id: 'a-1', game_id: 'g-1', game_title: 'Astro Bot', starts_at: '2030-01-01T12:00:00Z', ends_at: '2030-01-02T12:00:00Z', detection_approved: true };
  const writes: string[] = [];
  await page.route('**/api/admin/games', (route) => route.fulfill({ json: [{ id: 'g-1', title: 'Astro Bot', status: 'published', platform_codes: ['PS5'] }] }));
  await page.route('**/api/admin/assignments**', async (route) => {
    const method = route.request().method();
    if (method === 'GET') return route.fulfill({ json: [link] });
    writes.push(method);
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return method === 'POST' ? route.fulfill({ status: 409, json: { code: 'overlap', message: 'Janela já ocupada.' } }) : route.fulfill({ json: { ok: true } });
  });
  await openEditor(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: /Vínculo de jogos/ }).click();
  await page.getByRole('combobox', { name: /^Jogo/ }).selectOption('g-1');
  for (const [label, date, time] of [['inicial', '01/02/2030', '10:00'], ['final', '01/02/2030', '12:00']]) {
    await page.getByRole('textbox', { name: new RegExp(`^Data ${label}`) }).fill(date);
    await page.getByRole('textbox', { name: new RegExp(`^Data ${label}`) }).press('Tab');
    await page.getByLabel(new RegExp(`^Hora ${label}`)).fill(time);
  }
  const button = page.getByRole('button', { name: /^(Vincular jogo|Vinculando)/ });
  await clickBusy(button, 'Vinculando…');
  await expect(page.locator('form').getByRole('alert')).toBeVisible();
  await expect(button).not.toHaveAttribute('aria-busy', 'true');

  await page.getByRole('button', { name: /Ações do vínculo de Astro Bot/ }).click();
  await page.getByRole('menuitem', { name: 'Excluir vínculo' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Excluir vínculo' }).click();
  await expect.poll(() => writes).toEqual(['POST', 'DELETE']);
  // Durante a exclusão (resposta lenta) o botão de vincular não muda.
  await page.waitForTimeout(600);
  await expect(button).not.toHaveAttribute('aria-busy', 'true');
  await expect(button.locator('[data-spinner]')).toHaveCount(0);
  await expect(button).toHaveText('Vincular jogo');
});

// Sem isto dava para fechar a janela no meio do envio e abrir outro console já com "Excluindo…".
const locked = [
  { item: 'Excluir', title: 'Excluir console', reason: /Motivo da exclusão/, submit: /^(Excluir console|Excluindo)/, write: 'DELETE /admin/consoles/c-1', code: true },
  { item: 'Liberar console', title: 'Liberar console', reason: /Motivo da liberação/, submit: /^(Confirmar liberação|Liberando)/, write: 'POST /admin/consoles/c-1/release', code: false },
];
for (const width of [390, 820, 1440]) {
  for (const action of locked) {
    test(`${action.title} em ${width}px: a janela não fecha durante o envio`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const writes = await mock(page);
      await page.goto('/admin/consoles');
      await page.getByRole('button', { name: /^Ações de/ }).first().click();
      await page.getByRole('menuitem', { name: action.item }).click();
      const dialog = page.getByRole('dialog', { name: action.title });
      if (action.code) await dialog.getByLabel(/Digite o código/).fill('PS5-0001');
      await dialog.getByLabel(action.reason).fill('teste automatizado');
      await dialog.getByRole('button', { name: action.submit }).click();
      await expect(dialog.getByRole('button', { name: 'Cancelar' })).toBeDisabled();
      await dialog.getByRole('button', { name: 'Fechar' }).click();
      await expect(dialog).toBeVisible();
      await expect(dialog).toHaveCount(0);   // fecha sozinha quando o servidor responde
      expect(writes).toEqual([action.write]);
    });
  }
}
