// Card 503 — A10 (chamado aberto dentro do painel, com dados do cliente) e A11 (confirmação ao fechar).
// API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const ticket = { id: 't1', subject: 'Não consigo entrar', username: 'maria', category: 'other', priority: 'normal', status: 'open', updated_at: '2026-12-01T12:00:00Z', created_at: '2026-12-01T12:00:00Z' };
const detail = { ...ticket, client: { full_name: 'Maria', username: 'maria', email: 'ma***@teste.local', status: 'active', created_at: '2026-11-01T12:00:00Z' }, messages: [{ id: 'm1', body: 'Ajuda', is_staff: false, author: 'maria', created_at: '2026-12-01T12:00:00Z' }], attachments: [] };

async function open(page: Page, url: string) {
  const patches: string[] = [];
  await installMockApi(page, makeUserSession(['operator']), async ({ route, path, method }) => {
    if (path.endsWith('/admin/support/tickets/t1')) {
      if (method === 'PATCH') patches.push(route.request().postData() ?? '');
      await route.fulfill({ json: detail });
    } else if (path.endsWith('/admin/support/tickets')) await route.fulfill({ json: [ticket] });
    else return false;
    return true;
  });
  await page.goto(url);
  return patches;
}

test('A10: chamado abre dentro do painel com os dados do cliente', async ({ page }) => {
  await open(page, '/admin/suporte');
  await page.getByRole('button', { name: ticket.subject }).click();
  await expect(page).toHaveURL(/\/admin\/suporte$/);
  const dialog = page.getByRole('dialog', { name: ticket.subject });
  const client = dialog.getByRole('region', { name: 'Dados do cliente' });
  await expect(client).toContainText('ma***@teste.local');
  await expect(dialog.getByLabel('Responder')).toBeVisible();
  await dialog.getByRole('button', { name: 'Fechar' }).click();
  await expect(dialog).toHaveCount(0);
  await page.goto('/admin/suporte/t1');
  await expect(page.getByRole('region', { name: 'Dados do cliente' })).toContainText('ma***@teste.local');
  await expect(page.getByLabel('Responder')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Voltar aos chamados' })).toHaveAttribute('href', '/admin/suporte');
  await expect(page.getByText('Histórico para auditoria')).toHaveCount(0);
});

for (const [where, url] of [['na lista', '/admin/suporte'], ['no chamado', '/admin/suporte/t1']]) {
  test(`A11: fechar o chamado ${where} pede confirmação`, async ({ page }) => {
    const patches = await open(page, url);
    const select = page.getByLabel(`Status do chamado ${ticket.subject}`);
    await select.selectOption('closed');
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('não consegue mais responder');
    await dialog.getByRole('button', { name: 'Voltar' }).click();
    await expect(select).toHaveValue('open');
    expect(patches).toHaveLength(0);
    await select.selectOption('closed');
    await dialog.getByRole('button', { name: 'Fechar chamado' }).click();
    await expect.poll(() => patches.length).toBe(1);
    expect(patches[0]).toContain('closed');
  });
}
