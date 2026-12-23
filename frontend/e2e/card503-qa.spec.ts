// Card 503 — ajustes do QA do dono: Visão geral, barra de filtros única e usuários de 5 em 5. API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const WIDTHS = [390, 820, 1440];
test.use({ contextOptions: { reducedMotion: 'reduce' } }); // a animação de entrada dos cartões desloca a medição
const overview = (u: URL) => ({ period: u.searchParams.get('month'), view: u.searchParams.get('view'), kpis: { payments_pending: 2, incidents_open: 1, consoles_total: 3, consoles_available: 2 },
  utilization_month: [], top_games_month: [], alerts: [{ id: 'a1', kind: 'agent_offline', description: 'Agente sem resposta', started_at: '2026-12-20T12:00:00Z' }] });
const budget = { enabled: true, limit_bytes: 1e12, used_bytes: 2e11, reserved_bytes: 0, reported_bytes: 0, measurement: 'off', measured_bytes: null, measured_at: null, hours_left: 90, resets_at: '2027-01-01T00:00:00Z' };
const users = Array.from({ length: 12 }, (_, i) => ({ id: `u${i}`, full_name: `Pessoa ${i}`, username: `pessoa_${i}`, email: `p${i}@teste.local`, status: 'active', roles: ['client'], created_at: '2026-11-01T00:00:00Z' }));

async function open(page: Page, url: string, seen: string[] = []) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, url: u }) => {
    seen.push(`${path}${u.search}`);
    let json: unknown;
    if (path.endsWith('/admin/overview')) json = overview(u);
    else if (path.endsWith('/admin/turn-budget')) json = budget;
    else if (path.endsWith('/admin/users')) {
      const found = users.filter((r) => r.username.includes(u.searchParams.get('q') ?? ''));
      const offset = Number(u.searchParams.get('offset')), size = Number(u.searchParams.get('page_size'));
      json = { items: found.slice(offset, offset + size), total: found.length };
    } else if (path.endsWith('/admin/permission-profiles')) json = { profiles: [], catalog: [] };
    else if (path.endsWith('/admin/feedback')) json = { summary: { total: 0, average: null, with_comment: 0, by_rating: {} }, items: [] };
    else return false;
    await route.fulfill({ json });
    return true;
  });
  await page.goto(url);
}

for (const width of WIDTHS) {
  test(`Visão geral em ${width}px: vídeo ao lado de "Precisa de atenção" e alertas na largura toda`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page, '/admin');
    const card = (name: string) => page.locator('section.viz-card', { has: page.getByRole('heading', { name, exact: true }) });
    await expect(card('Vídeo pelo servidor de apoio neste mês')).toBeVisible();
    const attention = (await card('Precisa de atenção').boundingBox())!;
    const video = (await card('Vídeo pelo servidor de apoio neste mês').boundingBox())!;
    const alerts = (await card('Alertas e incidentes abertos').boundingBox())!;
    const grid = (await page.locator('div.viz-grid').boundingBox())!;
    expect(Math.abs(alerts.width - grid.width)).toBeLessThanOrEqual(1);
    if (width > 760) {
      expect(Math.abs(attention.y - video.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(attention.height - video.height)).toBeLessThanOrEqual(1);
    } else expect(video.y).toBeGreaterThan(attention.y + attention.height);
    await page.screenshot({ path: `test-results/card503-qa/visao-${width}.png`, fullPage: true });
  });

  for (const [name, url] of [['consoles', '/admin/consoles'], ['reservas', '/admin/reservas'], ['suporte', '/admin/suporte'], ['sessoes', '/admin/sessoes'], ['avaliacoes', '/admin/avaliacoes']]) {
    test(`Filtros de ${name} alinhados em ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await open(page, url);
      const bar = page.locator('.admin-filters').first();
      await expect(bar).toBeVisible();
      const boxes = await bar.evaluate((el) => Array.from(el.querySelectorAll('select, input:not([type="checkbox"]):not(.date-input input), .date-input, :scope > .btn, :scope > .switch-field'))
        .map((c) => { const r = c.getBoundingClientRect(); return { top: Math.round(r.top), height: Math.round(r.height), left: r.left, right: r.right }; }));
      const outer = (await bar.boundingBox())!;
      const expected = width <= 760 ? 44 : 42;
      for (const box of boxes) {
        expect(box.height).toBe(expected);
        expect(box.right).toBeLessThanOrEqual(outer.x + outer.width + 1);
      }
      // mesma linha = mesmo topo (nenhum controle "quase" alinhado)
      for (const a of boxes) for (const b of boxes) if (Math.abs(a.top - b.top) < expected) expect(a.top).toBe(b.top);
      await page.screenshot({ path: `test-results/card503-qa/${name}-${width}.png`, fullPage: true });
    });
  }

  test(`Usuários em ${width}px: 5 por página, contagem, navegação e busca`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const seen: string[] = [];
    await open(page, '/admin/usuarios', seen);
    const pager = page.getByRole('navigation', { name: 'Páginas da lista' }).first();
    const grid = page.locator('.users-grid tbody tr');
    await expect(pager).toContainText('1–5 de 12');
    await expect(grid).toHaveCount(5);
    await pager.getByRole('button', { name: 'Próxima' }).click();
    await expect(pager).toContainText('6–10 de 12');
    await pager.getByRole('button', { name: 'Próxima' }).click();
    await expect(pager).toContainText('11–12 de 12');
    await expect(pager.getByRole('button', { name: 'Próxima' })).toBeDisabled();
    await pager.getByRole('button', { name: 'Anterior' }).click();
    await expect(pager).toContainText('6–10 de 12');
    expect(seen.some((s) => s.includes('page_size=5&offset=5'))).toBe(true);
    await page.getByLabel('Buscar usuário').fill('pessoa_1');
    await page.getByRole('button', { name: 'Filtrar', exact: true }).click();
    await expect(pager).toContainText('1–3 de 3');
    await page.screenshot({ path: `test-results/card503-qa/usuarios-${width}.png`, fullPage: true });
  });
}
