import { expect, test, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.6: "Filtrar" de Usuários e Auditoria gira enquanto consulta o servidor. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-filtrar'));

const rows = Array.from({ length: 8 }, (_, i) => ({ id: `u${i}`, username: `pessoa${i}`, full_name: 'Pessoa', email: 'p@example.test', roles: ['player'], status: 'active', booking_blocked_at: null, last_login_at: null,
  occurred_at: '2026-12-01T12:00:00Z', source: 'app', action: 'update', table_name: 'users', record_id: `${i}`, changed_fields: [] }));

for (const screen of [
  { name: 'usuários', url: '/admin/usuarios', api: '/api/admin/users', fill: 'Buscar usuário', value: 'ana' },
  { name: 'auditoria', url: '/admin/auditoria', api: '/api/admin/audit', fill: 'ID do registro', value: '42' },
]) {
  test(`${screen.name}: Filtrar gira e não desloca "Limpar filtros"`, async ({ page }) => {
    const queries: string[] = [];
    let delay = 0;
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, url }) => {
      if (path === '/api/admin/permission-profiles') { await route.fulfill({ json: { profiles: [], catalog: [] } }); return true; }
      if (path !== screen.api) return false;
      queries.push(url.search);
      await answer(route, delay);
      return true;
    });
    async function answer(route: Route, wait: number) {
      await new Promise((resolve) => setTimeout(resolve, wait));
      await route.fulfill({ json: { items: rows.slice(0, 5), total: 80 } });
    }
    page.on('console', (m) => m.type() === 'error' && console.log('CONSOLE', m.text()));
    await page.goto(screen.url);
    const filter = page.getByRole('button', { name: /^(Filtrar|Filtrando)/ });
    const clear = page.getByRole('button', { name: 'Limpar filtros' });
    await expect.poll(() => queries.length).toBeGreaterThan(0);
    await page.waitForTimeout(500);
    const before = (await clear.boundingBox())!;
    delay = 1500;
    await page.getByLabel(screen.fill).fill(screen.value);
    await filter.click();
    await expect(filter).toHaveAttribute('aria-busy', 'true');
    await expect(filter.locator('[data-spinner]')).toBeVisible();
    expect((await clear.boundingBox())!.x).toBeCloseTo(before.x, 0);
    await expect(filter).toBeEnabled();
    // Mesmo filtro de novo não consulta nem deixa o botão preso.
    const count = queries.length;
    await filter.click();
    await page.waitForTimeout(600);
    expect(queries.length).toBe(count);
    await expect(filter).not.toHaveAttribute('aria-busy', 'true');
    // Trocar de página consulta, mas quem gira não é o "Filtrar".
    await page.getByRole('button', { name: /Próxima/ }).first().click();
    await page.waitForTimeout(600);
    expect(queries.length).toBe(count + 1);
    await expect(filter).not.toHaveAttribute('aria-busy', 'true');
  });
}
