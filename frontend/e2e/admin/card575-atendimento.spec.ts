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

for (const width of [1440, 390]) {
  for (const financeiro of [true, false]) {
    test(`card 575 layout: ${width}px ${financeiro ? 'com' : 'sem'} Financeiro`, async ({ page }) => {
      assertNotProduction('card575');
      await page.setViewportSize({ width, height: 900 });
      const ticket = { id: 'ticket-1', subject: 'Ajuda com reserva', status: 'open', category: 'other', username: 'cliente', priority: 'normal', updated_at: '2026-12-02T12:00:00Z' };
      const at = { starts_at: '2026-12-02T12:00:00Z', ends_at: '2026-12-02T13:00:00Z' };
      await installMockApi(page, makeUserSession([financeiro ? 'admin' : 'operator']), ({ route, path }) => {
        if (path !== '/api/admin/support/tickets/ticket-1') return false;
        route.fulfill({ json: {
          ...ticket, messages: [], attachments: [],
          client: { full_name: 'Cliente', username: 'cliente', email: 'cl***@teste.local', status: 'active', created_at: '2026-12-01T12:00:00Z' },
          reservations: [{ code: 'ABC123', status: 'confirmed', game_title: 'Jogo Teste', console_name: 'PS5 Sala 1', ...at, ...(financeiro ? { total_cents: 5000 } : {}) }],
          sessions: [{ status: 'ended', game_title: 'Jogo Teste', console_name: 'PS5 Sala 1', contract_starts_at: at.starts_at, contract_ends_at: at.ends_at, ended_at: null }],
        } });
        return true;
      });
      await page.goto('/admin/suporte/ticket-1');
      const client = page.getByRole('region', { name: 'Dados do cliente' });
      await expect(client.locator('dl > div')).toHaveCount(4);
      await expect(client.locator('dl > div svg')).toHaveCount(4);
      const status = page.getByLabel('Status do chamado Ajuda com reserva');
      expect((await status.boundingBox())!.y).toBeLessThan((await client.boundingBox())!.y);
      const reservations = page.getByRole('region', { name: 'Reservas recentes' });
      await expect(reservations.getByRole('columnheader')).toHaveText(['Código', 'Jogo', 'Console', 'Data/hora', 'Status', 'Valor']);
      await expect(reservations.getByRole('cell').last()).toHaveText(financeiro ? /R\$\s50,00/ : '•••');
      const sessions = page.getByRole('region', { name: 'Sessões recentes' });
      await expect(sessions.getByRole('columnheader')).toHaveText(['Jogo', 'Console', 'Início', 'Fim', 'Status']);
      await expect(sessions.getByRole('cell').first()).toHaveText('Jogo Teste');
      if (!financeiro) await expect(page.locator('body')).not.toContainText('R$');
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      if (width === 390) {
        const scroll = page.getByRole('region', { name: 'Tabela de reservas recentes' });
        expect(await scroll.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
      }
    });
  }
}
