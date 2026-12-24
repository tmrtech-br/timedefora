import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.7: perfis, modelos e políticas giram o botão clicado enquanto o servidor não responde. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-usuarios'));

const profile = { id: 'pf1', name: 'Atendimento', description: '', role_code: null, overrides: {}, version: 1, users: 0 };
const template = { id: 't1', code: 'welcome', channel: 'email', subject: 'Oi', body_text: 'Texto', body_html: '', active: true, version: 1, updated_at: '2026-12-01T00:00:00Z' };
const policy = { id: 'po1', kind: 'terms', version: 'v2', title: 'Termos', body: 'Texto', is_current: false, published_at: null,
  requires_legal_review: false, has_acceptances: false, unresolved_markers: [] };

async function open(page: Page, url: string, write: string) {
  let release = () => {};
  const answered = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (route.request().method() !== 'GET' && path === write) {
      await answered;
      await route.fulfill({ json: {} });
      return true;
    }
    const data: Record<string, unknown> = {
      '/api/admin/permission-profiles': { profiles: [profile], catalog: [] }, '/api/admin/users': { items: [], total: 0 },
      '/api/admin/notification-templates': [template], '/api/admin/notification-deliveries': [], '/api/admin/policies': [policy],
    };
    if (!path.startsWith('/api/admin/')) return false;
    await route.fulfill({ json: data[path] ?? [] });
    return true;
  });
  await page.goto(url);
  return () => release();
}

async function spins(page: Page, label: string, release: () => void) {
  const busy = page.locator('button[aria-busy="true"]', { hasText: label });
  await expect(busy).toHaveCount(1);
  await expect(busy.locator('[data-spinner]')).toBeVisible();
  release();
  await expect(page.locator('button[aria-busy="true"]', { hasText: label })).toHaveCount(0);
}

test('Excluir perfil', async ({ page }) => {
  const release = await open(page, '/admin/usuarios', '/api/admin/permission-profiles/pf1');
  await page.getByRole('button', { name: 'Excluir', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Excluir o perfil Atendimento?' });
  await dialog.getByLabel(/Motivo da exclusão/).fill('Sem uso há meses');
  await dialog.getByRole('button', { name: 'Excluir' }).click();
  await spins(page, 'Excluindo…', release);
});

test('Salvar modelo de notificação', async ({ page }) => {
  const release = await open(page, '/admin/notificacoes', '/api/admin/notification-templates/t1');
  await page.getByRole('button', { name: /^Ações do modelo/ }).click();
  await page.getByRole('menuitem', { name: /Editar/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Salvar', exact: true }).click();
  await spins(page, 'Salvando…', release);
});

test('Salvar rascunho de política', async ({ page }) => {
  const release = await open(page, '/admin/configuracoes', '/api/admin/policies');
  await page.getByRole('button', { name: 'Salvar rascunho', exact: true }).click();
  await spins(page, 'Salvando…', release);
});

test('Publicar política', async ({ page }) => {
  const release = await open(page, '/admin/configuracoes', '/api/admin/policies/po1/publish');
  await page.getByRole('button', { name: 'Publicar', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Publicar', exact: true }).click();
  await spins(page, 'Publicando…', release);
});

test('Salvar alterações do rascunho', async ({ page }) => {
  const release = await open(page, '/admin/configuracoes', '/api/admin/policies/po1');
  await page.getByRole('button', { name: 'Editar rascunho', exact: true }).click();
  await page.getByRole('button', { name: 'Salvar alterações', exact: true }).click();
  await spins(page, 'Salvando…', release);
});
