import { expect, test, type Page } from '@playwright/test';
import path from 'node:path';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Cards 409–413 (telas de admin). Tudo mockado: a API aponta para porta morta.
const shot = (name: string) => path.resolve(__dirname, `../docs/card409-413/${process.env.SHOT_PREFIX || ''}${name}.png`);
const VIEWPORTS = [{ name: '1400', width: 1400, height: 900 }, { name: '390', width: 390, height: 844 }, { name: '360', width: 360, height: 780 }];

const games = [
  { title: 'Astro Bot', ends_at: '2027-01-10T12:00:00Z' },
  { title: 'Tom Clancy’s Rainbow Six Siege Deluxe Edition', ends_at: '2027-02-01T12:00:00Z' },
];
const consoles = [
  { id: 'c-1', code: 'PS5-TDF-0001', name: 'PS5 Sala 1', platform_code: 'PS5', status: 'online', is_published: true, model: 'CFI-1214A', connection: { method_label: 'Remote Play', agent_name: 'PC da sala', psn_account_id: 'a' }, current_assignments: games, owner_name: null },
  { id: 'c-2', code: 'PS5-TDF-0002', name: 'PS5 do proprietário', platform_code: 'PS5', status: 'offline', is_published: false, model: '', connection: { method_label: 'Remote Play', agent_name: null }, current_assignments: [], owner_name: 'maria_dona' },
];
const account = { id: 'psn', label: 'Conta principal', platforms: ['PS4', 'PS5'], agent_id: 'ag', agent_name: 'PC do host da sala principal', online_id: 'TimeDeFora_Loja01', status: 'linked', sony_tested: true };
const game = (id: string, title: string, console_names: string[], console_removed = false) => ({ id, title, slug: id, status: 'published', platform_codes: ['PS5'], genres: [], console_names, owner_names: [], console_removed, commercial_license_status: 'not_required', is_demo: false, is_coming_soon: false });

async function mock(page: Page) {
  assertNotProduction('card409-413');
  const values: Record<string, unknown> = { spectator_mode_enabled: true, spectator_requires_screen_guard: false, screen_guard_enabled: false, spectator_console_ids: [], spectator_max_per_console: 1 };
  const writes: { key: string; value: unknown }[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path: p, method }) => {
    const json = (body: unknown) => { void route.fulfill({ json: body }); return true; };
    if (p === '/api/admin/consoles') return json(consoles);
    if (p === '/api/admin/games') return json([game('g-1', 'Astro Bot', ['PS5 Sala 1', 'PS5 do proprietário']), game('g-2', 'Jogo sem console', []), game('g-3', 'Jogo do console excluído', [], true)]);
    if (p === '/api/admin/settings') return json({ values, defaults: {}, critical: Object.keys(values) });
    if (p.startsWith('/api/admin/settings/') && method === 'PUT') {
      const key = p.split('/').pop()!; const body = route.request().postDataJSON();
      writes.push({ key, value: body.value }); values[key] = body.value; return json({ ok: true });
    }
    if (p === '/api/admin/agents') return json([{ id: 'ag', name: 'PC do host', is_simulated: false, host_name: 'pc', status: 'online' }]);
    if (p === '/api/admin/psn-accounts') return json([account]);
    if (p === '/api/admin/psn-accounts/options') return json({ chiaki_import_enabled: false });
    if (p.startsWith('/api/admin/psn-accounts/')) return json({});
    return false;
  });
  return { writes };
}
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
const box = async (locator: import('@playwright/test').Locator) => (await locator.boundingBox())!;

for (const vp of VIEWPORTS) {
  test.describe(vp.name, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test('409: coluna Jogos abre o resumo dos jogos do console', async ({ page }) => {
      await mock(page);
      await page.goto('/admin/consoles');
      await page.getByRole('button', { name: 'Visualizar jogos cadastrados em PS5 Sala 1' }).click();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toContainText('2 jogos vinculados agora');
      await expect(dialog).toContainText('Astro Bot');
      await expect(dialog).toContainText('Rainbow Six');
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`409-jogos-${vp.name}`) });
    });

    test('410: campos do novo agente alinhados', async ({ page }) => {
      await mock(page);
      await page.goto('/admin/agentes');
      await page.getByRole('button', { name: 'Novo cadastro' }).first().click();
      const dialog = page.getByRole('dialog');
      await expect(dialog.getByLabel('Nome', { exact: false }).first()).toBeVisible();
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`410-agente-${vp.name}`) });
      const controls = dialog.locator('.grid3 .field > input');
      const boxes = await controls.evaluateAll((nodes) => nodes.map((n) => { const r = n.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width) }; }));
      expect(boxes).toHaveLength(5);
      expect(new Set(boxes.map((b) => b.w)).size).toBe(1);
      if (vp.width > 700) {
        // Três colunas: as caixas de cada linha começam na mesma altura, com rótulos de tamanhos diferentes.
        expect(new Set(boxes.slice(0, 3).map((b) => b.y)).size).toBe(1);
        expect(boxes[3].y).toBe(boxes[4].y);
      } else expect(new Set(boxes.map((b) => b.x)).size).toBe(1);
    });

    test('411: console e status da conta PSN alinhados', async ({ page }) => {
      await mock(page);
      await page.goto('/admin/contas-psn');
      await page.getByRole('button', { name: /^Ações/ }).first().click();
      const dialog = page.getByRole('dialog');
      const select = dialog.getByLabel('Console', { exact: true });
      await select.selectOption('PS5');
      const tags = [dialog.getByTestId('psn-meta-platform'), dialog.getByTestId('psn-meta-agent'), dialog.getByTestId('psn-meta-psn-id')];
      for (const tag of tags) await expect(tag).toBeVisible();
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`411-conta-${vp.name}`) });
      const [field, ...rest] = [await box(select), ...await Promise.all(tags.map(box))];
      if (vp.width > 700) {
        for (const r of rest) { expect(Math.abs(r.y - field.y)).toBeLessThanOrEqual(1); expect(Math.abs(r.height - field.height)).toBeLessThanOrEqual(1); }
      } else {
        for (const r of rest) { expect(Math.abs(r.x - field.x)).toBeLessThanOrEqual(1); expect(Math.abs(r.width - field.width)).toBeLessThanOrEqual(1); }
      }
    });

    test('412: coluna Console e jogo de console excluído fora da lista', async ({ page }) => {
      await mock(page);
      await page.goto('/admin/jogos');
      await expect(page.getByText('PS5 Sala 1, PS5 do proprietário')).toBeVisible();
      await expect(page.getByText('Jogo sem console')).toBeVisible();
      await expect(page.getByText('Jogo do console excluído')).toHaveCount(0);
      await expect(page.getByText('2 jogos cadastrados')).toBeVisible();
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`412-jogos-${vp.name}`), fullPage: true });
    });

    test('413: transferir consoles entre as duas listas e salvar', async ({ page }) => {
      const { writes } = await mock(page);
      await page.goto('/admin/parametros');
      await page.getByRole('combobox', { name: 'Tipo', exact: true }).selectOption('spectator');
      await page.getByRole('button', { name: 'Gerenciar consoles' }).click();
      const dialog = page.getByRole('dialog');
      const free = dialog.getByRole('region', { name: 'Não liberados' });
      const released = dialog.getByRole('region', { name: 'Liberados', exact: true });
      await expect(free).toContainText('Identificador: PS5-TDF-0001');
      await expect(free).toContainText('Agente: PC da sala');
      await expect(free).toContainText('Proprietário: maria_dona');
      await dialog.getByRole('button', { name: 'Adicionar todos' }).click();
      await expect(released.getByRole('checkbox')).toHaveCount(2);
      await dialog.getByRole('button', { name: 'Remover todos' }).click();
      await expect(free.getByRole('checkbox')).toHaveCount(2);
      await dialog.getByRole('checkbox', { name: 'PS5 do proprietário' }).check();
      // Listas empilhadas no celular: setas apontam para baixo/cima (">" e "<" girados 90°).
      for (const name of ['Liberar selecionados', 'Remover selecionados']) {
        const turn = await dialog.getByRole('button', { name }).locator('span').evaluate((el) => getComputedStyle(el).transform);
        expect(turn).toBe(vp.width <= 640 ? 'matrix(0, 1, -1, 0, 0, 0)' : 'none');
      }
      await dialog.getByRole('button', { name: 'Liberar selecionados' }).click();
      await dialog.getByRole('checkbox', { name: 'PS5 Sala 1' }).check();
      await dialog.getByRole('button', { name: 'Liberar selecionados' }).click();
      await dialog.getByRole('checkbox', { name: 'PS5 Sala 1' }).check();
      await dialog.getByRole('button', { name: 'Remover selecionados' }).click();
      await expect(released.getByRole('checkbox')).toHaveCount(1);
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`413-listas-${vp.name}`) });
      expect(writes).toEqual([]);
      await dialog.getByRole('button', { name: 'Salvar', exact: true }).click();
      await page.getByRole('dialog').getByRole('button', { name: 'Confirmar', exact: true }).click();
      await expect(page.getByText('Liberados agora: PS5 do proprietário.')).toBeVisible();
      expect(writes).toEqual([{ key: 'spectator_console_ids', value: ['c-2'] }]);
    });
  });
}
