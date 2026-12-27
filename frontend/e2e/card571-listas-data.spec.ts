// Card 571 — filtro por data em Usuários e Suporte, "Mostrando X de N" e exportação parcial da auditoria.
// API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const user = { id: 'u1', full_name: 'Pessoa Um', username: 'pessoa_1', email: 'p1@teste.local', status: 'active', roles: ['client'], created_at: '2026-11-01T00:00:00Z' };
const ticket = { id: 't1', subject: 'Sem imagem', username: 'pessoa_1', category: 'other', priority: 'normal', status: 'open', updated_at: '2026-12-01T12:00:00Z' };

async function open(page: Page, url: string, data: Record<string, unknown>, seen: string[]) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, url: requested }) => {
    seen.push(`${path}${requested.search}`);
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    const body = data[key];
    await route.fulfill({ json: typeof body === 'function' ? body(requested) : body });
    return true;
  });
  await page.goto(url);
}

const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]]) {
  test(`usuários filtram por data de cadastro em ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const seen: string[] = [];
    await open(page, '/admin/usuarios', { '/admin/users': { items: [user], total: 1 }, '/admin/permission-profiles': { profiles: [], catalog: [] } }, seen);
    await expect(page.getByRole('navigation', { name: 'Páginas da lista' })).toContainText('Mostrando 1–1 de 1');
    expect(seen.filter((s) => s.includes('admin/users?')).every((s) => !s.includes('date_'))).toBe(true);
    await page.getByRole('textbox', { name: 'Cadastro a partir de' }).fill('05/11/2026');
    await page.getByRole('textbox', { name: 'Cadastro até' }).fill('06/11/2026');
    await page.getByRole('button', { name: 'Filtrar' }).click();
    await expect.poll(() => seen.some((s) => s.includes('date_from=2026-11-05') && s.includes('date_to=2026-11-06'))).toBe(true);
    await page.getByRole('button', { name: 'Limpar filtros' }).click();
    await expect(page.getByRole('textbox', { name: 'Cadastro até' })).toHaveValue('');
    expect(await noSideScroll(page)).toBeLessThanOrEqual(1);
  });

  test(`suporte filtra por data de atualização em ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const seen: string[] = [];
    await open(page, '/admin/suporte', { '/admin/support/tickets': { items: [ticket], total: 25 } }, seen);
    const pager = page.getByRole('navigation', { name: 'Páginas da lista' });
    await expect(pager).toContainText('de 25');
    await pager.getByRole('button', { name: 'Próxima' }).click();
    await expect.poll(() => seen.some((s) => s.includes('offset=20'))).toBe(true);
    await page.getByRole('textbox', { name: 'Atualizado a partir de' }).fill('01/12/2026');
    // filtro novo volta para a primeira página
    await expect.poll(() => seen.some((s) => s.includes('date_from=2026-12-01') && s.includes('offset=0'))).toBe(true);
    if (width === 390) expect((await pager.getByRole('button', { name: 'Próxima' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
    expect(await noSideScroll(page)).toBeLessThanOrEqual(1);
  });
}

test('exportação da auditoria avisa quando o arquivo não traz tudo', async ({ page }) => {
  const row = (i: number) => ({ id: i, occurred_at: '2026-12-01T12:00:00Z', actor_username: 'qa', action: 'user.update', table_name: 'users', record_id: String(i), changed_fields: [] });
  await open(page, '/admin/auditoria', { '/admin/audit': (u: URL) => u.searchParams.get('paged')
    ? { items: [row(1)], total: 2400 } : Array.from({ length: 1000 }, (_, i) => row(i)) }, []);
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: /Excel/ }).click();
  await download;
  await expect(page.getByText(/só os 1\.000 mais recentes de 2\.400 registros/)).toBeVisible();
});
