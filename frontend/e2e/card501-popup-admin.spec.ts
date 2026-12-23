import { expect, test, type Page } from '@playwright/test';

// Card 501: popup empilhado para admin e superadmin. API toda simulada (sem backend).
const user = (role: string) => ({ id: `u-${role}`, username: role, roles: [role], mfa_enabled: true, mfa_verified: true });
const alert = (kind: string, n: number, title: string, text: string, link: string) =>
  ({ id: `${kind}:${n}`, kind, title, text, link, at: `2026-12-22T10:0${n}:00-03:00` });
const THREE = [
  alert('incident', 1, 'Novo incidente', 'Agente desconectado em PS5 nº 01', '/admin/sessoes?incidente=i1#incidentes'),
  alert('console', 2, 'Console para aprovar', 'PS4 do proprietário', '/admin/aprovacoes?console=c1'),
  alert('game', 3, 'Jogo para aprovar', 'EA FC em PS4 do proprietário', '/admin/aprovacoes?jogo=g1'),
];

const REVIEW = {
  id: 'c1', code: 'PS4-1', name: 'PS4 do proprietário', model: 'Slim', location: 'SP', description: '', is_published: false,
  platform_code: 'PS4', status: 'submitted', notes: '', submitted_at: '2026-12-22T10:00:00-03:00', approved_at: null, pending: {},
  owner_name: 'Dono Teste', owner_username: 'dono', owner_email: 'dono@example.com', psn_status: 'linked', psn_label: 'PSN',
  psn_online_id: 'dono_psn', agent_id: 'agent', agent_name: 'Agente', current_method: 'remote_play', current_route: 'internet_psn',
  current_resolution: '1080p', current_fps: 60, current_bitrate: 8000, validated_at: null, hours: [], windows: [],
  min_minutes: 10, max_minutes: 60, rate_unit: 'hour', rate_cents: 1000, paused: false, cloud_binding: null,
};
const CHANGE = { game_id: 'g1', revision_id: 'r1', title: 'EA FC', console_name: 'PS4 do proprietário',
  submitted_at: '2026-12-22T10:00:00-03:00', before: { description: 'a' }, after: { description: 'b' } };

const INCIDENT = { id: 'i1', kind: 'agent_offline', console_name: 'PS5 nº 01', description: 'Agente sem sinal',
  started_at: '2026-12-22T10:00:00-03:00', resolved_at: null };

/** A 1ª consulta (sem cursor) volta vazia; a 2ª em diante devolve os avisos, repetidos como na folga de 2 min. */
async function mock(page: Page, role: string, sticky: boolean, items = THREE) {
  const calls: string[] = [];
  let announced = false;   // o incidente só existe na API depois que o aviso é entregue
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: user(role) } });
    if (url.pathname === '/api/admin/popup-alerts') {
      calls.push(url.search);
      const first = !url.searchParams.get('since');
      announced ||= !first;
      return route.fulfill({ json: { now: '2026-12-22T13:00:00+00:00', sticky, items: first ? [] : items } });
    }
    if (url.pathname === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (url.pathname === '/api/admin/owner-reviews') return route.fulfill({ json: [REVIEW] });
    if (url.pathname === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: [CHANGE] });
    if (url.pathname === '/api/admin/incidents') return route.fulfill({ json: announced ? [INCIDENT] : [] });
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
  await expect(closeButtons).toHaveCount(3);
  await expect(region(page).getByText('EA FC em PS4 do proprietário')).toBeVisible();
  await page.clock.runFor(POLL);
  await expect(closeButtons).toHaveCount(3);   // repetidos pelo servidor não duplicam
  await page.screenshot({ path: 'test-results/card501-popup-empilhado.png' });

  await region(page).getByRole('button', { name: 'Fechar aviso: Novo incidente' }).click();
  await expect(closeButtons).toHaveCount(2);
  await page.reload();
  await expect(closeButtons).toHaveCount(2);   // o que não foi fechado continua; o fechado não volta
  await region(page).getByRole('button', { name: 'Fechar todos' }).click();
  await page.clock.runFor(POLL);
  await expect(closeButtons).toHaveCount(0);
});

test('desligado (padrão): cada aviso some sozinho em 5 segundos', async ({ page }) => {
  const calls = await mock(page, 'admin', false);
  await open(page, calls);
  await expect(region(page).getByText('Console para aprovar')).toBeVisible();
  await page.clock.runFor(5_000);
  await expect(region(page).getByRole('button')).toHaveCount(0);
});

test('limite empilhado e link do aviso', async ({ page }) => {
  const many = Array.from({ length: 7 }, (_, n) => alert('game', n, 'Jogo para aprovar', `Jogo ${n}`, '/admin/aprovacoes?jogo=outro'));
  const calls = await mock(page, 'superadmin', true, many);
  await open(page, calls);
  await expect(region(page).getByRole('button', { name: /^Fechar aviso/ })).toHaveCount(4);
  await expect(region(page).getByText('Mais 3 avisos')).toBeVisible();
  await region(page).getByRole('link', { name: 'Analisar jogo' }).first().click();
  await expect(page).toHaveURL(/\/admin\/aprovacoes/);
  await expect(region(page).getByText('Mais 2 avisos')).toBeVisible();   // segue em outra tela do painel
});

const DESTINATIONS = [
  { button: 'Ver incidente', href: '/admin/sessoes?incidente=i1#incidentes', url: /\/admin\/sessoes/,
    check: async (page: Page) => {
      // A lista é buscada de novo mesmo para quem já estava na tela, e a linha do aviso fica destacada.
      const row = page.locator('#incidentes mark', { hasText: 'Agente sem sinal' });
      await expect(row).toBeInViewport();
    } },
  { button: 'Analisar console', href: '/admin/aprovacoes?console=c1', url: /\/admin\/aprovacoes/,
    check: (page: Page) => expect(page.getByRole('dialog', { name: 'Análise do cadastro' })).toBeVisible() },
  { button: 'Analisar jogo', href: '/admin/aprovacoes?jogo=g1', url: /\/admin\/aprovacoes/,
    check: (page: Page) => expect(page.getByRole('dialog', { name: 'Alteração de EA FC' })).toBeVisible() },
];

for (const destination of DESTINATIONS) {
  for (const start of ['/admin/jogos', destination.href.split(/[?#]/)[0]]) {
    test(`botão "${destination.button}" a partir de ${start} leva à tela do aviso e fecha o popup`, async ({ page }) => {
      const calls = await mock(page, 'admin', true);
      await page.clock.install();
      await page.goto(start);
      await expect.poll(() => calls.length).toBeGreaterThan(0);
      await page.clock.runFor(POLL);
      const button = region(page).getByRole('link', { name: destination.button });
      await expect(button).toHaveAttribute('href', destination.href);
      await button.click();
      await expect(page).toHaveURL(destination.url);
      await expect(button).toHaveCount(0);
      await destination.check(page);
    });
  }
}

const many = (total: number) => Array.from({ length: total }, (_, n) =>
  alert('game', n, 'Jogo para aprovar', `Jogo ${n} em PS4 do proprietário`, '/admin/aprovacoes?jogo=outro'));

for (const { width, height, visible, rest } of [
  { width: 360, height: 640, visible: 2, rest: 'Mais 5 avisos' },
  { width: 1280, height: 720, visible: 4, rest: 'Mais 3 avisos' },
]) {
  test(`${width}x${height}: pilha limitada e Fechar todos sempre visível`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const calls = await mock(page, 'superadmin', true, many(7));
    await open(page, calls);
    await expect(region(page).getByRole('button', { name: /^Fechar aviso/ })).toHaveCount(visible);
    await expect(region(page).getByText(rest)).toBeVisible();
    const closeAll = region(page).getByRole('button', { name: 'Fechar todos' });
    await expect(closeAll).toBeInViewport({ ratio: 1 });
    await page.screenshot({ path: `test-results/card501-popup-${width}.png` });
    if (width < 640) {
      const stack = (await region(page).boundingBox())!;
      expect(stack.height).toBeLessThanOrEqual(height * 0.6);
      for (const target of [closeAll, region(page).getByRole('button', { name: /^Fechar aviso/ }).first(),
        region(page).getByRole('link', { name: 'Analisar jogo' }).first()]) {
        const box = (await target.boundingBox())!;
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.width).toBeGreaterThanOrEqual(44);
      }
      // O menu lateral aberto fica por cima dos avisos.
      expect(Number(await region(page).evaluate((el) => getComputedStyle(el).zIndex))).toBeLessThan(50);
    }
    await closeAll.click();
    await expect(region(page).getByRole('button')).toHaveCount(0);
  });
}

test('tela baixa: a lista rola por dentro e o rodapé continua visível', async ({ page }) => {
  await page.setViewportSize({ width: 1000, height: 360 });
  const calls = await mock(page, 'superadmin', true, many(7));
  await open(page, calls);
  await expect(region(page).getByRole('button', { name: 'Fechar todos' })).toBeInViewport({ ratio: 1 });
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
