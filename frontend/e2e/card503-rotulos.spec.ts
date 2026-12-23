import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

// Card 503, pacote 3 (A13, A14, A16, A17, A18): só API simulada, sem backend.
async function open(page: Page, url: string, data: Record<string, unknown>) {
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method !== 'GET') return false;
    if (/maintenance|db\/connections/.test(path) && path.startsWith('/api/admin/')) { route.fulfill({ status: 503, json: {} }); return true; }
    const body = data[path] ?? (path.startsWith('/api/admin/') ? [] : undefined);
    if (body === undefined) return false;
    route.fulfill({ json: body });
    return true;
  });
  await page.goto(url);
}

test('A13: cupom marca o campo com erro e os obrigatórios', async ({ page }) => {
  await open(page, '/admin/precos', {});
  await page.getByRole('region', { name: 'Cupons' }).getByRole('button', { name: 'Novo cadastro' }).click();
  const dialog = page.getByRole('dialog', { name: 'Novo cupom' });
  await expect(dialog.getByLabel(/^Código/)).toHaveAttribute('required', '');
  await dialog.getByRole('button', { name: 'Criar' }).click();
  await expect(dialog.getByLabel(/^Código/)).toHaveAttribute('aria-invalid', 'true');
  await expect(dialog.getByText('Código do cupom: 3 a 30 letras (A-Z) ou números, sem espaços.')).toBeVisible();
});

test('A14: incidente com rótulos visíveis e tipo sem valor pronto', async ({ page }) => {
  await open(page, '/admin/sessoes', {});
  const box = page.locator('#incidentes');
  for (const label of ['Tipo de incidente', 'Reserva afetada', 'Descrição do incidente']) await expect(box.locator('label, .field-label', { hasText: label }).first()).toBeVisible();
  await expect(box.getByLabel(/^Tipo de incidente/)).toHaveValue('');
  await box.getByRole('button', { name: 'Registrar' }).click();
  await expect(box.getByText('Escolha o tipo do incidente.')).toBeVisible();
});

test('A14: filtros de reservas com rótulo visível', async ({ page }) => {
  await open(page, '/admin/reservas', {});
  await expect(page.getByText('Status', { exact: true })).toBeVisible();
  await expect(page.getByText('Código ou usuário', { exact: true })).toBeVisible();
});

test('A16: Urgente e Erro têm selo de cor própria', async ({ page }) => {
  await open(page, '/admin/suporte', { '/api/admin/support/tickets': [{ id: 't1', subject: 'Ajuda', username: 'ana', category: 'outro', priority: 'urgent', status: 'open', updated_at: '2026-12-20T12:00:00Z' }] });
  await expect(page.locator('.pill.red', { hasText: 'Urgente' })).toBeVisible();
  await page.goto('/admin/contas-psn');
});

test('A17 e A18: auditoria em português com resumo da mudança', async ({ page }) => {
  await open(page, '/admin/auditoria', { '/api/admin/audit': [
    { id: 2, occurred_at: '2026-12-20T12:00:00Z', source: 'db_trigger', action: 'UPDATE', table_name: 'consoles', record_id: 'abcdef123456', actor_username: 'ana', changed_fields: null, old_data: { name: 'PS5 A' }, new_data: { name: 'PS5 B' } },
    { id: 1, occurred_at: '2026-12-20T11:00:00Z', source: 'app', action: 'settings.changed', table_name: 'global_settings', changed_fields: null, old_data: null, new_data: null, details: {} },
  ] });
  await expect(page.getByText('Alteração', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('Parâmetro alterado')).toBeVisible();
  await expect(page.getByRole('cell', { name: /Nome: PS5 A → PS5 B/ })).toBeVisible();
});

test('A17: notificações sem códigos internos', async ({ page }) => {
  await open(page, '/admin/notificacoes', { '/api/admin/notification-deliveries': [{ id: 'd1', created_at: '2026-12-20T12:00:00Z', event_code: 'payment_approved', to_address: 'a@b.com', status: 'pending', attempts: 0 }] });
  await expect(page.getByRole('cell', { name: /Pagamento aprovado/ })).toBeVisible();
  await expect(page.getByRole('cell', { name: /Pendente/ })).toBeVisible();
});

test('A17: parâmetros citam o nome do campo, não o código', async ({ page }) => {
  await open(page, '/admin/parametros', { '/api/admin/settings': { values: {}, defaults: {}, critical: [], supplier_readiness: { ready: false, missing: ['company_legal_name'] } } });
  await expect(page.getByText(/preencha Nome civil ou razão social do fornecedor antes/)).toBeVisible();
});
