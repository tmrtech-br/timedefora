import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const MAIN = ['Catálogo', 'Minhas filas', 'Sessões'];
const SETTINGS = ['Configurações', 'Teclado e mouse'];
const PROFILES: [string, string[], string[]][] = [
  ['jogador', ['client'], ['Perfil', 'Pagamentos', 'Alugue seu console']],
  ['proprietário', ['client', 'owner'], ['Perfil', 'Pagamentos', 'Portal do proprietário']],
  ['admin', ['admin'], ['Perfil', 'Pagamentos', 'Painel administrativo']],
  ['superadmin', ['superadmin'], ['Perfil', 'Pagamentos', 'Painel administrativo', 'Portal do proprietário']],
];

// Nomes dos links visíveis, na ordem da tela, separados pelos divisores.
async function groups(page: Page) {
  return page.locator('#player-sections').evaluate((nav) => {
    const out: string[][] = [[]];
    nav.querySelectorAll<HTMLElement>('a, .side-divider').forEach((el) => {
      if (el.closest('.mobile-only')) return;
      if (el.classList.contains('side-divider')) out.push([]);
      else out[out.length - 1].push(el.getAttribute('aria-label') ?? '');
    });
    return out;
  });
}

async function shot(page: Page, name: string) {
  const dir = process.env.CARD508_CAPTURAS;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png` });
}

async function open(page: Page, session: Record<string, unknown>, width: number) {
  await installMockApi(page, session);
  await page.setViewportSize({ width, height: width < 500 ? 844 : 900 });
  await page.goto('/como-funciona');
  if (width <= 900) await page.getByRole('button', { name: 'Abrir menu' }).click();
  await expect(page.locator('#player-sidebar')).toBeVisible();
}

for (const width of [390, 820, 1440]) {
  for (const [name, roles, account] of PROFILES) {
    test(`Card 508: ${name} em ${width}px vê os três grupos`, async ({ page }) => {
      await open(page, makeUserSession(roles), width);
      const menu = page.locator('#player-sidebar');
      await expect(menu.getByRole('link', { name: 'Sair' })).toBeAttached();
      expect(await groups(page)).toEqual([[...MAIN, 'Disponíveis'], account, [...SETTINGS, 'Sair']]);
      if (width <= 900) {
        await expect(menu.locator('.mobile-only a').first()).toHaveAttribute('aria-label', 'Início');
        const box = await menu.getByRole('link', { name: 'Perfil' }).boundingBox();
        expect(box!.height).toBeGreaterThanOrEqual(width < 500 ? 42 : 38);
      }
      await shot(page, `${name.normalize('NFD').replace(/\p{M}/gu, '')}-${width}`);
    });
  }
}

test('Card 508: visitante continua sem os itens de conta', async ({ page }) => {
  await installMockApi(page, { authenticated: false });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/como-funciona');
  await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Teclado e mouse' })).toBeVisible();
  expect(await groups(page)).toEqual([
    ['Catálogo', 'Minhas filas, requer login', 'Sessões, requer login'],
    ['Perfil, requer login'],
    ['Configurações, requer login', 'Teclado e mouse, requer login'],
  ]);
  await shot(page, 'visitante-1440');
});

test('Card 508: no computador o grupo de ajustes fica no rodapé da barra', async ({ page }) => {
  await open(page, makeUserSession(['client']), 1440);
  const nav = await page.locator('#player-sections').boundingBox();
  const exit = await page.locator('#player-sidebar').getByRole('link', { name: 'Sair' }).boundingBox();
  expect(nav!.y + nav!.height - (exit!.y + exit!.height)).toBeLessThanOrEqual(32);
});
