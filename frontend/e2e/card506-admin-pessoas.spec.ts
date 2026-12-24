import { expect, test, type Locator, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 4: pessoas, agentes e agenda mostram o giro no botão. Tudo mockado.
// A janela abre com animação de escala: esperar antes de medir a largura.
const width = async (button: Locator) => { await button.page().waitForTimeout(500); return Math.round((await button.boundingBox())!.width); };
async function clickBusy(button: Locator, label: string) {
  const before = await width(button);
  await button.click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(Math.round((await button.boundingBox())!.width)).toBe(before);
}
async function slow(route: Route, posts: string[], json: unknown = { id: 'x' }) {
  posts.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await route.fulfill({ json });
}

test.beforeEach(() => assertNotProduction('card506-admin-pessoas'));

test('criar perfil de permissão: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (path === '/api/admin/permission-profiles' && method === 'POST') { void slow(route, posts); return true; }
    if (path === '/api/admin/permission-profiles') { void route.fulfill({ json: { profiles: [], catalog: [] } }); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/usuarios');
  await page.getByRole('button', { name: 'Novo perfil' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Nome').fill('Atendimento');
  await clickBusy(dialog.getByRole('button', { name: /^(Criar perfil|Salvando)/ }), 'Salvando…');
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(['POST /api/admin/permission-profiles']);
});

test('cadastrar agente simulado: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (path === '/api/admin/agents' && method === 'POST') { void slow(route, posts, { id: 'ag', agent_token: 'a', api_to_agent_token: 'b' }); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/agentes');
  await page.getByRole('button', { name: 'Novo cadastro' }).first().click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Nome', { exact: false }).first().fill('Agente teste');
  await dialog.getByLabel('Host', { exact: false }).first().fill('pc-teste');
  await dialog.getByRole('switch', { name: /SIMULADO/ }).click();
  await clickBusy(dialog.locator('button.btn.primary').last(), 'Salvando…');
  await expect.poll(() => posts).toEqual(['POST /api/admin/agents']);
});

test('cancelar vínculo na agenda: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  const hour = 3600e3;
  const assignment = { id: 'v1', console_id: 'c1', console_name: 'PS5 Sala', game_id: 'g1', game_title: 'Astro Bot', status: 'active',
    starts_at: new Date(Date.now() + 24 * hour).toISOString(), ends_at: new Date(Date.now() + 26 * hour).toISOString(), owner_console: false, recurrence_group_id: null };
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (path === '/api/admin/assignments/v1/cancel' && method === 'POST') { void slow(route, posts); return true; }
    if (path === '/api/admin/assignments') { void route.fulfill({ json: [assignment] }); return true; }
    if (path === '/api/admin/calendar') { void route.fulfill({ json: { consoles: [], events: [] } }); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/agenda');
  await page.getByRole('button', { name: /Ações do vínculo de Astro Bot/ }).click();
  await page.getByRole('menuitem', { name: 'Cancelar' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel(/Justificativa/).fill('teste automatizado');
  await clickBusy(dialog.getByRole('button', { name: /^(Confirmar cancelamento|Cancelando)/ }), 'Cancelando…');
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(['POST /api/admin/assignments/v1/cancel']);
});
