import { expect, test, type Page } from '@playwright/test';

// Card 501: popup empilhado para admin e superadmin. API toda simulada (sem backend).
const user = (role: string) => ({ id: `u-${role}`, username: role, roles: [role], mfa_enabled: true, mfa_verified: true });
const alert = (kind: string, n: number, title: string, text: string, link: string) =>
  ({ id: `${kind}:${n}`, kind, title, text, link, at: `2026-12-22T10:0${n}:00-03:00` });
const FOUR = [
  alert('incident', 1, 'Novo incidente', 'Agente desconectado em PS5 nº 01', '/admin/sessoes'),
  alert('reservation', 2, 'Novo pedido de aluguel', 'GTA VI em PS5 nº 01', '/admin/reservas'),
  alert('console', 3, 'Console para aprovar', 'PS4 do proprietário', '/admin/aprovacoes'),
  alert('game', 4, 'Jogo para aprovar', 'EA FC em PS4 do proprietário', '/admin/aprovacoes'),
];

/** A 1ª consulta (sem cursor) volta vazia; a 2ª em diante devolve os avisos, repetidos como na folga de 2 min. */
async function mock(page: Page, role: string, sticky: boolean, items = FOUR) {
  const calls: string[] = [];
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: user(role) } });
    if (url.pathname === '/api/admin/popup-alerts') {
      calls.push(url.search);
      const first = !url.searchParams.get('since');
      return route.fulfill({ json: { now: '2026-12-22T13:00:00+00:00', sticky, items: first ? [] : items } });
    }
    return route.fulfill({ json: [] });
  });
  return calls;
}

const region = (page: Page) => page.getByRole('region', { name: 'Avisos do administrador' });
const POLL = 30_000;

async function open(page: Page, calls: string[]) {
  await page.clock.install();
  await page.goto('/admin/jogos');
  await expect.poll(() => calls.length).toBeGreaterThan(0);
  await page.clock.runFor(POLL);
}

test('ligado: avisos empilham, ficam até fechar e não se repetem após recarregar', async ({ page }) => {
  const calls = await mock(page, 'superadmin', true);
  await open(page, calls);
  const closeButtons = region(page).getByRole('button', { name: /^Fechar aviso/ });
  await expect(closeButtons).toHaveCount(4);
  await expect(region(page).getByText('EA FC em PS4 do proprietário')).toBeVisible();
  await page.clock.runFor(POLL);
  await expect(closeButtons).toHaveCount(4);   // repetidos pelo servidor não duplicam
  await page.screenshot({ path: 'test-results/card501-popup-empilhado.png' });

  await region(page).getByRole('button', { name: 'Fechar aviso: Novo incidente' }).click();
  await expect(closeButtons).toHaveCount(3);
  await page.reload();
  await expect(closeButtons).toHaveCount(3);   // o que não foi fechado continua; o fechado não volta
  await region(page).getByRole('button', { name: 'Fechar todos' }).click();
  await page.clock.runFor(POLL);
  await expect(closeButtons).toHaveCount(0);
});

test('desligado (padrão): cada aviso some sozinho em 5 segundos', async ({ page }) => {
  const calls = await mock(page, 'admin', false);
  await open(page, calls);
  await expect(region(page).getByText('Novo pedido de aluguel')).toBeVisible();
  await page.clock.runFor(5_000);
  await expect(region(page).getByRole('button')).toHaveCount(0);
});

test('limite empilhado e link do aviso', async ({ page }) => {
  const many = Array.from({ length: 7 }, (_, n) => alert('reservation', n, 'Novo pedido de aluguel', `Pedido ${n}`, '/admin/reservas'));
  const calls = await mock(page, 'superadmin', true, many);
  await open(page, calls);
  await expect(region(page).getByRole('button', { name: /^Fechar aviso/ })).toHaveCount(4);
  await expect(region(page).getByText('Mais 3 avisos')).toBeVisible();
  await region(page).getByRole('link', { name: 'Abrir' }).first().click();
  await expect(page).toHaveURL(/\/admin\/reservas$/);
  await expect(region(page).getByText('Mais 2 avisos')).toBeVisible();   // segue em outra tela do painel
});

test('operador não consulta nem vê popup', async ({ page }) => {
  const calls = await mock(page, 'operator', true);
  await page.clock.install();
  await page.goto('/admin/jogos');
  await expect(page.getByRole('navigation', { name: 'Seções do painel' })).toBeVisible();
  await page.clock.runFor(POLL * 2);
  await expect(region(page)).toHaveCount(0);
  expect(calls).toEqual([]);
});
