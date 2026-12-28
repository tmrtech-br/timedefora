import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

for (const role of ['operator', 'admin']) {
  test(`card 575: ${role} abre contexto sem sair da lista`, async ({ page }) => {
    assertNotProduction('card575');
    const ticket = { id: 'ticket-1', subject: 'Ajuda com reserva', status: 'open', category: 'other', username: 'cliente', priority: 'normal', updated_at: '2026-12-02T12:00:00Z' };
    await installMockApi(page, makeUserSession([role]), ({ route, path }) => {
      if (path === '/api/admin/support/tickets') {
        route.fulfill({ json: { items: [ticket], total: 1 } }); return true;
      }
      if (path === '/api/admin/support/tickets/ticket-1') {
        route.fulfill({ json: { ...ticket, client: { full_name: 'Cliente', username: 'cliente', email: 'cl***@teste.local', status: 'active', created_at: '2026-12-01T12:00:00Z' }, messages: [], attachments: [], reservations: [{ code: 'ABC123', status: 'confirmed', starts_at: '2026-12-02T12:00:00Z', ends_at: '2026-12-02T13:00:00Z' }], sessions: [], ...(role === 'admin' ? { payments: [{ status: 'approved', amount_cents: 2500, currency: 'BRL', created_at: '2026-12-02T12:00:00Z' }] } : {}) } }); return true;
      }
      return false;
    });
    await page.goto('/admin/suporte');
    await page.getByRole('button', { name: 'Ajuda com reserva' }).click();
    const dialog = page.getByRole('dialog', { name: 'Ajuda com reserva' });
    await expect(dialog.getByText('ABC123', { exact: false })).toBeVisible();
    await expect(dialog.getByText('Nenhuma sessão recente.')).toBeVisible();
    await expect(dialog.getByLabel('Pagamentos recentes')).toHaveCount(role === 'admin' ? 1 : 0);
    await expect(page).toHaveURL(/\/admin\/suporte$/);
    await dialog.getByRole('button', { name: 'Fechar' }).click();
    await expect(dialog).toHaveCount(0);
  });
}
