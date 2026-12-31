import { expect, test, type Page } from '@playwright/test';
import path from 'node:path';
import { payoutReady } from './helpers/payout';

// MEL-0130: nova tela de editar/cadastrar console (admin e proprietário). Tudo mockado: sem backend, sem produção.
const OUT = path.resolve(__dirname, '../../output');
const shot = (name: string) => path.join(OUT, `mel0130-${name}.png`);

const consoleRecord = {
  id: 'c-1', code: 'PS5-0001', name: 'PS5 0001', platform_code: 'PS5', status: 'online', is_published: true, model: '', serial_number: null,
  location: 'Livres', description: '', review_status: 'draft', pending: {},
  connection: { method: 'simulated', method_label: 'Simulado', connection_status: 'online', agent_id: null, validated_at: '2026-01-01T00:00:00Z',
    video_validated_at: null, audio_validated_at: null, control_validated_at: null, heartbeat_validated_at: null, version: 1 },
  tests: [], last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null, hours: [{ weekday: 1, opens_at: '08:00:00', closes_at: '18:00:00' }],
  publication_games: { offered_count: 1, excluded_games: [] },
};

async function mock(page: Page, role: 'admin' | 'owner') {
  const patches: Record<string, unknown>[] = [];
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^\/api/, '');
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (p === '/maintenance') return json({ state: 'off' });
    if (p === '/me/session') return json({ authenticated: true, user: { id: 'u', email: 't@example.test', username: 'teste', full_name: 'Teste', email_verified: true,
      roles: role === 'admin' ? ['superadmin'] : ['owner'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } });
    if (p === '/owner/program-terms') return json({ id: 't', version: '1', title: 'Termos', body: 'Termos', accepted_at: '2026-11-01T00:00:00Z', is_owner: true, is_staff: false });
    if (p === '/admin/consoles' || p === '/owner/consoles') return json([consoleRecord]);
    if (p === '/admin/consoles/c-1' && req.method() === 'PATCH') { patches.push(req.postDataJSON()); return json({ ...consoleRecord, ...req.postDataJSON() }); }
    if (p === '/admin/consoles/c-1') return json(consoleRecord);
    if (p === '/owner/consoles/c-1/review') return json({ status: 'draft', missing: [], setup: { connection: true, psn: true, games: false, price: false, availability: false } });
    return json([]);
  });
  return patches;
}

async function openAdminEditor(page: Page) {
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await expect(page.getByRole('heading', { name: /Dados do console/ })).toBeVisible();
}

const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test('admin: cabeçalho, menu em três grupos, quadros e rodapé de alterações', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const patches = await mock(page, 'admin');
  await openAdminEditor(page);

  const hero = page.getByRole('region', { name: 'Resumo do console' });
  await expect(hero.getByRole('heading', { name: 'PS5 0001' })).toBeVisible();
  await expect(hero.getByText('PS5-0001 · PlayStation 5')).toBeVisible();
  await expect(hero.getByText('Online')).toBeVisible();
  await expect(hero.getByText('Publicado')).toBeVisible();

  const menu = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  for (const group of ['Configuração', 'Operação', 'Gerenciamento']) await expect(menu.getByText(group, { exact: true })).toBeVisible();
  await expect(menu.getByRole('button', { name: 'Dados do console' })).toHaveAttribute('aria-current', 'step');
  await expect(menu.getByRole('button', { name: 'Método de conexão e transmissão' })).toContainText('Conexão e transmissão');
  await expect(menu.getByRole('button', { name: /Publicação/ }).getByLabel('Etapa concluída')).toBeVisible();

  await expect(page.getByText('Identificação', { exact: true })).toBeVisible();
  await expect(page.getByText('Informações operacionais', { exact: true })).toBeVisible();
  await expect(page.getByText('8/60')).toBeVisible();
  await expect(page.getByText('0/500')).toBeVisible();

  const save = page.getByRole('button', { name: 'Salvar alterações' });
  await expect(page.getByText('Nenhuma alteração pendente')).toBeVisible();
  await expect(save).toBeDisabled();
  await page.waitForTimeout(600);
  await page.screenshot({ path: shot('admin-desktop') });

  await page.getByLabel('Modelo').fill('CFI-1214A');
  await expect(page.getByText('Há alterações não salvas')).toBeVisible();
  await page.getByRole('button', { name: 'Cancelar' }).click();
  await expect(page.getByLabel('Modelo')).toHaveValue('');
  await expect(page.getByText('Nenhuma alteração pendente')).toBeVisible();

  await page.getByLabel('Modelo').fill('CFI-1214A');
  await save.click();
  await expect.poll(() => patches.length).toBe(1);
  expect(patches[0]).toMatchObject({ name: 'PS5 0001', model: 'CFI-1214A', platform_code: 'PS5', location: 'Livres' });
  await expect(page.getByText('Nenhuma alteração pendente')).toBeVisible();
});

for (const [name, width, height] of [['tablet', 820, 1100], ['mobile', 390, 844], ['mobile-320', 320, 700]] as const) {
  test(`admin ${name}: menu vira abas e não há rolagem lateral`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await mock(page, 'admin');
    await openAdminEditor(page);
    await expect(page.getByRole('navigation', { name: 'Progresso do cadastro' }).getByRole('button', { name: 'Dados do console' })).toBeVisible();
    await expect(page.getByRole('navigation', { name: 'Etapas do cadastro' })).toBeHidden();
    expect(await noOverflow(page)).toBe(true);
    await page.waitForTimeout(600);
  await page.screenshot({ path: shot(`admin-${name}`) });
    await page.getByRole('navigation', { name: 'Progresso do cadastro' }).getByRole('button', { name: /Publicação/ }).click();
    expect(await noOverflow(page)).toBe(true);
  });
}

test('proprietário: mesma apresentação, sem ação exclusiva do admin', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, 'owner');
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await page.getByRole('button', { name: /^Ações de / }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  const hero = page.getByRole('region', { name: 'Resumo do console' });
  await expect(hero.getByRole('heading', { name: 'PS5 0001' })).toBeVisible();
  const menu = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  await expect(menu.getByText('Configuração', { exact: true })).toBeVisible();
  await expect(menu.getByRole('button', { name: /Excluir console/ })).toHaveCount(0);
  await expect(page.getByText('Identificação', { exact: true })).toBeVisible();
  await page.waitForTimeout(600);
  await page.screenshot({ path: shot('owner-desktop') });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(600);
  await page.screenshot({ path: shot('owner-mobile') });
});

for (const [name, width, height] of [['tablet', 820, 1100], ['celular', 390, 844]] as const) {
  test(`proprietário ${name}: navegação por abas troca de etapa sem rolagem lateral`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await mock(page, 'owner');
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await page.getByRole('button', { name: /^Ações de / }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
    await expect(page.getByRole('navigation', { name: 'Etapas do cadastro' })).toBeHidden();
    const tabs = page.getByRole('navigation', { name: 'Progresso do cadastro' });
    await expect(tabs.getByRole('button', { name: 'Dados do console' })).toHaveAttribute('aria-current', 'step');
    await expect(tabs.getByRole('button', { name: 'Revisão' })).toBeDisabled();
    await tabs.getByRole('button', { name: 'Conexão e transmissão' }).click();
    await expect(tabs.getByRole('button', { name: 'Conexão e transmissão' })).toHaveAttribute('aria-current', 'step');
    await expect(page.getByRole('heading', { name: /2\. Conexão e transmissão/ })).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
  });
}

test('textos de orientação de plataforma e rodapé acessível', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, 'owner');
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await page.getByRole('button', { name: /Novo cadastro/i }).click();
  await expect(page.getByText('No momento aceitamos apenas PlayStation 5 (PS5).')).toBeVisible();
  await expect(page.locator('#owner-console-form').getByLabel('Plataforma')).not.toHaveAttribute('aria-required', 'true');
  const admin = await page.context().newPage();
  await mock(admin, 'admin');
  await admin.setViewportSize({ width: 1440, height: 900 });
  await admin.goto('/admin/consoles');
  await admin.getByRole('button', { name: 'Novo cadastro' }).click();
  await expect(admin.getByRole('button', { name: 'Ajuda sobre o campo' }).first()).toBeVisible();
  const save = admin.getByRole('button', { name: 'Salvar e continuar' });
  await expect(save).toHaveAttribute('aria-disabled', 'true');
  await save.focus();
  await expect(save).toBeFocused();
});

test('admin desktop: rodapé fica visível na base do modal sem rolar a página', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, 'admin');
  await openAdminEditor(page);
  const box = await page.getByRole('button', { name: 'Salvar alterações' }).boundingBox();
  expect(box && box.y + box.height <= 900).toBe(true);
  const menu = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  await menu.getByRole('button', { name: /Excluir console/ }).scrollIntoViewIfNeeded().catch(() => {});
});

test('proprietário 320px: sem conteúdo cortado nas bordas', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await mock(page, 'owner');
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await page.getByRole('button', { name: /^Ações de / }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(600);
  await page.screenshot({ path: shot('owner-mobile-320') });
});
