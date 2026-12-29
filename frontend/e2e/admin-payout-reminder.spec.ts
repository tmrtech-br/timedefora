import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const session = (roles: string[], overrides: Record<string, boolean> = {}) => ({ authenticated: true, user: {
  id: 'admin', username: 'admin', roles, mfa_enabled: true, mfa_verified: true, permission_overrides: overrides,
} });
const summary = (level: 'due' | 'urgent' | null, minutes: number | null = level === 'urgent' ? 120 : level ? 360 : null) => ({
  level, minutes_left: minutes,
  owners: { count: level ? 2 : 0, cents: level ? 1234567 : 0 },
  streamers: { count: level ? 1 : 0, cents: level ? 100 : 0 },
});

async function open(page: Page, state: { level: 'due' | 'urgent' | null; calls: number; minutes?: number; alerts?: boolean }, path = '/admin/sessoes', user = session(['superadmin'])) {
  await installMockApi(page, user, async ({ route, path: api }) => {
    if (api === '/api/admin/owner-reviews/agent-pending') {
      await route.fulfill({ json: { consoles: [], released_agents: 0 } });
      return true;
    }
    if (api === '/api/admin/popup-alerts' && state.alerts) {
      await route.fulfill({ json: { now: '2026-12-28T20:00:00Z', sticky: false,
        items: [{ id: 'i1', kind: 'incident', title: 'Incidente de teste', text: 'Console sem resposta', link: '/admin/sessoes', at: '2026-12-28T20:00:00Z' }] } });
      return true;
    }
    if (api !== '/api/admin/payout-reminder') return false;
    state.calls += 1;
    await route.fulfill({ json: summary(state.level, state.minutes) });
    return true;
  });
  await page.goto(path);
}
const popup = (page: Page) => page.locator('dialog[aria-label^="Há repasse(s) a efetuar"], dialog[aria-label^="Repasse próximo do limite"], dialog[aria-label^="Repasse atrasado"]');
const hideToday = (page: Page) => popup(page).getByRole('checkbox', { name: 'Não mostrar mais hoje' });

test('abre como popup modal em qualquer tela do painel, com foco e links', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  for (const path of ['/admin', '/admin/agora', '/admin/sessoes']) {
    await open(page, state, path);
    await expect(popup(page)).toBeVisible();
    expect(await popup(page).evaluate((node) => node.matches(':modal'))).toBe(true);
    await expect(popup(page).getByRole('button', { name: 'Fechar' })).toBeFocused();
  }
  await expect(popup(page)).toContainText('3 repasses');
  await expect(popup(page).getByRole('link', { name: /Repasses a proprietários \(2 · R\$\s12\.345,67\)/ })).toHaveAttribute('href', '/admin/repasses');
  await expect(popup(page).getByRole('link', { name: /Streamers \(1 · R\$\s1,00\)/ })).toHaveAttribute('href', '/admin/streamers');
  // Tocar num link leva à tela e o popup não fica por cima dela.
  await popup(page).getByRole('link', { name: /Streamers/ }).click();
  await expect(page).toHaveURL(/\/admin\/streamers$/);
  await expect(popup(page)).toHaveCount(0);
});

test('cabe e tem alvos de 44 px em 390, 844x390, 820 e 1440', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  await open(page, state);
  for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
    for (const target of await popup(page).locator('a, button, label').all()) {
      const box = (await target.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(43.5);
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      expect(box.y + box.height).toBeLessThanOrEqual(height);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card585-${width}x${height}.png` });
  }
});

// Sair do painel e voltar pelos links do site (sem recarregar a página).
async function leaveAndReturn(page: Page) {
  await page.getByRole('link', { name: 'Perfil', exact: true }).first().click();
  await expect(page).toHaveURL(/\/perfil$/);
  await page.getByRole('link', { name: 'Painel administrativo' }).first().click();
  await expect(page).toHaveURL(/\/admin$/);
}

for (const [level, name] of [['due', 'verde'], ['urgent', 'vermelho']] as const) {
  test(`${name}: fechado fica fechado no painel e reaparece ao sair e voltar ou recarregar`, async ({ page }) => {
    await open(page, { level, calls: 0 }, '/admin');
    await popup(page).getByRole('button', { name: 'Fechar' }).click();
    await expect(popup(page)).toHaveCount(0);
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).overflow)).not.toBe('hidden');
    await page.getByRole('navigation', { name: 'Seções do painel' }).getByRole('link', { name: 'Agora' }).click();
    await expect(page).toHaveURL(/\/admin\/agora$/);
    await expect(popup(page)).toHaveCount(0);
    await leaveAndReturn(page);
    await expect(popup(page)).toBeVisible();
    await popup(page).getByRole('button', { name: 'Fechar' }).click();
    await page.reload();
    await expect(popup(page)).toBeVisible();
  });
}

test('vermelho: sem checkbox; fechado não volta ao navegar no painel, mas volta a cada entrada', async ({ page }) => {
  const state = { level: 'urgent' as const, calls: 0 };
  await open(page, state, '/admin');
  await expect(popup(page)).toBeVisible();
  await expect(hideToday(page)).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(popup(page)).toHaveCount(0);
  await page.getByRole('navigation', { name: 'Seções do painel' }).getByRole('link', { name: 'Agora' }).click();
  await expect(page).toHaveURL(/\/admin\/agora$/);
  await expect(popup(page)).toHaveCount(0);
  await page.reload();
  await expect(popup(page)).toContainText('Repasse próximo do limite');
});

test('título diz quanto falta, em horas ou minutos, e quando atrasou', async ({ page }) => {
  for (const [level, minutes, text] of [
    ['due', 18 * 60 + 9, 'Há repasse(s) a efetuar - faltam 18 h'],
    ['due', 60, 'Há repasse(s) a efetuar - falta 1 h'],
    ['urgent', 45, 'Repasse próximo do limite - faltam 45 min'],
    ['urgent', -5 * 60, 'Repasse atrasado há 5 h'],
  ] as const) {
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    await open(page, { level, minutes, calls: 0 }, '/admin');
    await expect(popup(page).getByRole('heading', { name: text, exact: true })).toBeVisible();
  }
});

test('"Não mostrar mais hoje" (verde): some no dia; o vermelho aparece; amanhã volta; outro usuário não herda', async ({ page }) => {
  const state = { level: 'due' as 'due' | 'urgent', calls: 0 };
  const user = session(['superadmin']);
  const reloadQuiet = async () => {
    const before = state.calls;
    await page.reload();
    await expect.poll(() => state.calls).toBeGreaterThan(before);
    await expect(popup(page)).toHaveCount(0);
  };
  await page.clock.setFixedTime(new Date('2026-12-28T23:00:00-03:00'));
  await open(page, state, '/admin', user);
  await popup(page).getByText('Não mostrar mais hoje').click();
  await expect(hideToday(page)).toBeChecked();
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  await expect(popup(page)).toHaveCount(0);
  await expect(page.getByText('Aviso verde de repasse silenciado até amanhã. O vermelho continua aparecendo.')).toBeVisible();
  await reloadQuiet();
  await leaveAndReturn(page);
  await expect(popup(page)).toHaveCount(0);

  state.level = 'urgent';   // no mesmo dia: o vermelho não é silenciado
  await page.reload();
  await expect(popup(page)).toContainText('Repasse próximo do limite');
  await expect(hideToday(page)).toHaveCount(0);

  state.level = 'due';
  await reloadQuiet();

  user.user.id = 'outro';
  await page.reload();
  await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
  await expect(hideToday(page)).not.toBeChecked();

  user.user.id = 'admin';
  await reloadQuiet();
  await page.clock.setFixedTime(new Date('2026-12-29T00:05:00-03:00'));
  await page.reload();
  await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
});

test('vermelho fechado, depois verde e recarrega: o verde aparece', async ({ page }) => {
  const state = { level: 'urgent' as 'due' | 'urgent', calls: 0 };
  await open(page, state, '/admin');
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  state.level = 'due';
  await page.reload();
  await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
});

test('a hora não se separa do número em nenhum dos 4 tamanhos', async ({ page }) => {
  await open(page, { level: 'urgent', minutes: 8 * 60 + 9, calls: 0 }, '/admin');
  const deadline = popup(page).locator('[data-deadline]');
  for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await expect(deadline).toHaveText('- faltam 8\u00a0h', { useInnerText: true });
    // Uma caixa só: o trecho do prazo inteiro fica na mesma linha.
    expect(await deadline.evaluate((node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
    })).toBe(1);
    await page.screenshot({ path: `test-results/card585-vermelho-${width}x${height}.png` });
  }
});

test('aviso de incidente coberto pelo popup não some: conta os 5 s só depois de fechar', async ({ page }) => {
  await open(page, { level: 'urgent', alerts: true, calls: 0 }, '/admin');
  await expect(popup(page)).toBeVisible();
  const alert = page.getByRole('region', { name: 'Avisos do administrador' }).getByText('Incidente de teste');
  await expect(alert).toBeAttached();
  await page.waitForTimeout(6500);   // mais que o cronômetro do aviso
  await expect(alert).toBeAttached();
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  await page.waitForTimeout(2000);
  await expect(alert).toBeVisible();
  await expect(alert).toHaveCount(0, { timeout: 8000 });
});

test('o Fechar do verde de um usuário não esconde o popup de outro', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  const user = session(['superadmin']);
  await open(page, state, '/admin', user);
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  user.user.id = 'outro';
  await page.reload();
  await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
});

test('vermelho fechado que sumiu e voltou sem recarregar aparece de novo; leitor de tela recebe o valor', async ({ page }) => {
  await page.clock.install();
  const state = { level: 'urgent' as 'urgent' | null, calls: 0 };
  await open(page, state, '/admin');
  await expect(popup(page)).toHaveAccessibleDescription(/3 repasses, R\$\s12\.346,67 no total/);
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  for (const level of [null, 'urgent'] as const) {
    state.level = level;
    const before = state.calls;
    await page.clock.runFor(61_000);
    await expect.poll(() => state.calls).toBeGreaterThan(before);
  }
  await expect(popup(page)).toBeVisible();
});

for (const [name, user] of [
  ['admin sem Financeiro', session(['admin'], { 'menu:financeiro': false })],
  ['operador', session(['operator'])],
] as const) {
  test(`${name} não vê o popup nem consulta o valor`, async ({ page }) => {
    const state = { level: 'urgent' as const, calls: 0 };
    await open(page, state, '/admin/sessoes', user);
    await expect(page.locator('.admin-grid')).toBeVisible();
    await page.waitForTimeout(1000);
    await expect(popup(page)).toHaveCount(0);
    expect(state.calls).toBe(0);
  });
}

test('sem repasse pagável não há popup', async ({ page }) => {
  const state = { level: null, calls: 0 };
  await open(page, state);
  await expect.poll(() => state.calls).toBeGreaterThan(0);
  await expect(popup(page)).toHaveCount(0);
});
