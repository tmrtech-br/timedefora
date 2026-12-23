import { expect, test, type Page } from '@playwright/test';

const LONG_ACTION = 'admin.console_launch_script_configuration_updated_with_extra_long_identifier_for_audit_test';
const LONG_TABLE = 'reservation_cancellation_requests_and_settlement_audit_entries_extended';
const LONG_ACTOR = 'superadmin_operacional_com_nome_muito_extenso_para_validar_reticencias';
const LONG_FIELDS = 'status, resolution_notes, cancellation_reason, reviewed_by_admin_id, reviewed_at, updated_at';
const LONG_REASON = 'Ajuste administrativo completo com justificativa extensa para verificar truncamento com reticencias e tooltip';

async function mockAdminAudit(page: Page) {
  // Rotas do cabeçalho e do menu sem mock iam ao proxy (500) e derrubavam a página.
  await page.route('**/api/**', (route) => route.fulfill({ json: {} }));
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: { state: 'off' } }));
  await page.route('**/api/me/session', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        authenticated: true,
        user: {
          id: '00000000-0000-0000-0000-000000000001',
          full_name: 'Admin Teste',
          username: 'admin_teste',
          email: 'admin@timedefora.local',
          status: 'active',
          avatar_url: null,
          email_verified: true,
          roles: ['admin'],
          mfa_enabled: true,
          mfa_verified: true,
          has_password: true,
          admin_mfa_required: false,
          unread_notifications: 0,
          marketing_opt_in: false,
          created_at: '2026-01-01T12:00:00Z',
        },
      }),
    });
  });

  await page.route('**/api/admin/owner-reviews', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: '[]',
    });
  });

  await page.route('**/api/admin/audit*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'audit-long-1',
          occurred_at: '2026-12-07T14:30:00Z',
          source: 'app',
          action: LONG_ACTION,
          table_name: LONG_TABLE,
          record_id: '12345678-90ab-cdef-1234-567890abcdef',
          actor_username: LONG_ACTOR,
          changed_fields: LONG_FIELDS.split(', '),
          reason: LONG_REASON,
          old_data: { status: 'pending' },
          new_data: { status: 'resolved' },
          details: {},
        },
        {
          id: 'audit-short-2',
          occurred_at: '2026-12-07T14:00:00Z',
          source: 'db_trigger',
          action: 'UPDATE',
          table_name: 'consoles',
          record_id: 'abcdef12-3456-7890-abcd-ef1234567890',
          actor_username: 'Sistema',
          changed_fields: ['status'],
          reason: null,
          old_data: { status: 'offline' },
          new_data: { status: 'online' },
          details: {},
        },
      ]),
    });
  });
}

test.describe('Admin Auditoria', () => {
  test('desktop mantém Evento, Registro, Ator e Alterações em uma linha com reticências e title em valores longos', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockAdminAudit(page);
    await page.goto('/admin/auditoria');

    const table = page.locator('.audit-events table');
    await expect(table).toBeVisible();

    const firstRow = table.locator('tbody tr').first();
    const eventoText = firstRow.locator('td').nth(1).locator('.audit-text');
    const registroText = firstRow.locator('td').nth(2).locator('.audit-text');
    const atorText = firstRow.locator('td').nth(3).locator('.audit-text');
    const alteracoesFields = firstRow.locator('td').nth(4).locator('.audit-text').first();
    const alteracoesReason = firstRow.locator('td').nth(4).locator('.audit-text').nth(1);

    await expect(eventoText).toHaveAttribute('title', LONG_ACTION);
    await expect(registroText).toHaveAttribute('title', LONG_TABLE);
    await expect(atorText).toHaveAttribute('title', LONG_ACTOR);
    await expect(alteracoesFields).toHaveAttribute('title', LONG_FIELDS);
    await expect(alteracoesReason).toHaveAttribute('title', LONG_REASON);

    const metrics = await page.evaluate(() => {
      const wrap = document.querySelector('.audit-events .table-wrap') as HTMLElement | null;
      const headers = Array.from(document.querySelectorAll('.audit-events th'));
      const cells = Array.from(document.querySelectorAll('.audit-events tbody tr:first-child td .audit-text'));
      return {
        wrapOverflowX: wrap ? getComputedStyle(wrap).overflowX : null,
        headerWidths: headers.map((th) => Math.round(th.getBoundingClientRect().width)),
        cellStats: cells.map((el) => {
          const style = getComputedStyle(el);
          return {
            whiteSpace: style.whiteSpace,
            textOverflow: style.textOverflow,
            overflowX: style.overflowX,
            scrollWidth: el.scrollWidth,
            clientWidth: el.clientWidth,
            height: Math.round(el.getBoundingClientRect().height),
          };
        }),
      };
    });

    expect(metrics.wrapOverflowX).toBe('auto');
    expect(metrics.headerWidths[1]).toBeGreaterThanOrEqual(200);
    expect(metrics.headerWidths[2]).toBeGreaterThanOrEqual(190);
    expect(metrics.headerWidths[3]).toBeGreaterThanOrEqual(160);
    expect(metrics.headerWidths[4]).toBeGreaterThanOrEqual(260);

    for (const cell of metrics.cellStats) {
      expect(cell.whiteSpace).toBe('nowrap');
      expect(cell.textOverflow).toBe('ellipsis');
      expect(cell.overflowX).toBe('hidden');
      expect(cell.scrollWidth).toBeGreaterThan(cell.clientWidth);
      expect(cell.height).toBeLessThanOrEqual(28);
    }
  });

  // Card 503 (A7): no tablet e no celular a tabela vira cartões, sem rolar para o lado.
  test('celular mostra cartões sem rolar para o lado', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await mockAdminAudit(page);
    await page.goto('/admin/auditoria');

    const table = page.locator('.audit-events table');
    await expect(table).toBeVisible();

    const layout = await page.evaluate(() => {
      const wrap = document.querySelector('.audit-events .table-wrap') as HTMLElement;
      return {
        docScrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        wrapScrollWidth: wrap.scrollWidth,
        wrapClientWidth: wrap.clientWidth,
        headerWidth: wrap.querySelector('thead')!.getBoundingClientRect().width,
      };
    });

    expect(layout.docScrollWidth).toBeLessThanOrEqual(layout.innerWidth);
    expect(layout.wrapScrollWidth).toBeLessThanOrEqual(layout.wrapClientWidth + 1);
    expect(layout.headerWidth).toBeLessThanOrEqual(1);
  });
});
