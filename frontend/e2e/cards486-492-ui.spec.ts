import { expect, test, type Locator, type Page } from '@playwright/test';
import path from 'node:path';
import { installMockApi, makeUserSession, DEFAULT_FEATURES, type ApiHandler } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Cards 486-492: ajustes visuais. CARDS_SHOTS=<pasta> grava prints (CARDS_PHASE=antes|depois).
const SHOTS = process.env.CARDS_SHOTS;
const PHASE = process.env.CARDS_PHASE || 'depois';
const VIEWPORTS = [{ name: 'desktop', width: 1440, height: 900 }, { name: 'tablet', width: 820, height: 1180 }, { name: 'celular', width: 390, height: 844 }];

const LONG = 'O participante declara que leu integralmente as condições aqui descritas, compreende as responsabilidades envolvidas na disponibilização do equipamento e concorda com os procedimentos de verificação, manutenção e encerramento previstos para cada sessão contratada por terceiros.';
const BODY = `${LONG}\n## 1. Objeto do programa\n${LONG}\n${LONG}\n## 2. Responsabilidades\n${LONG}`;

const consoles = [
  { id: 'c1', name: 'PS5 Sala 01', code: 'PS5-01', model: 'CFI-1214A', platform_code: 'PS5', status: 'online', is_published: true,
    connection: { method: 'remote_play_native', method_label: 'Remote Play nativo', psn_account_id: 'a1', connection_status: 'ok' },
    cloud_binding: { status: 'active', psapp_ready: true } },
  { id: 'c2', name: 'PS5 Sala 02', code: 'PS5-02', model: 'CFI-2014', platform_code: 'PS5', status: 'offline', is_published: false,
    connection: { method: 'remote_play_native', method_label: 'Remote Play nativo', psn_account_id: null, connection_status: 'pending' },
    cloud_binding: { status: 'psapp_required', psapp_ready: false } },
  { id: 'c3', name: 'PS4 Sala 03', code: 'PS4-03', model: 'CUH-2115', platform_code: 'PS4', status: 'maintenance', is_published: true,
    connection: { method: 'remote_play_native', method_label: 'Remote Play nativo', psn_account_id: 'a2', connection_status: 'ok' },
    cloud_binding: { status: 'unsupported' } },
];
const account = (id: string, label: string, status: string, extra: Record<string, unknown>) => ({
  id, label, status, agent_id: 'g1', agent_name: 'PC Sala', online_id: `psn_${id}`, last_check_at: '2026-12-20T15:00:00Z', last_error: '', ...extra });
const accounts = [
  account('a1', 'Conta principal', 'linked', { platforms: ['PS5'], app_link_status: 'active', ps5_queried: true }),
  account('a2', 'Conta reserva', 'expired', { platforms: ['PS4'] }),
  account('a3', 'Conta nova', 'pending', { platforms: ['PS5'], app_link_status: 'incomplete' }),
];
const summary = { daily: [], payments_by_status: [], revenue_by_provider: [], revenue_by_game: [], revenue_by_console: [],
  gross_cents: 0, refunds_cents: 0, net_cents: 0, chargebacks: 0, minutes_played: 0, sessions: 0, no_shows: 0 };

const handler: ApiHandler = async ({ route, path: p }) => {
  const json = async (body: unknown) => { await route.fulfill({ json: body }); return true; };
  if (p.startsWith('/api/policies/')) return json({ title: 'Termos de Uso', body: BODY, version: '2.0', published_at: '2026-12-01T12:00:00Z', requires_legal_review: false });
  if (p === '/api/owner/program-terms') return json({ id: 't1', version: '2.3', title: 'Termos do proprietário', body: BODY, published_at: '2026-12-01T12:00:00Z', sections: [], accepted_at: null, is_owner: false, is_staff: false });
  if (p === '/api/admin/settings') return json({ values: { spectator_mode_enabled: false, spectator_max_per_console: 1, spectator_console_ids: [] }, defaults: {}, critical: [] });
  if (p === '/api/admin/settings/payment-account/pendencies') return json({ pending_payments: 0, open_refunds: 0, items: [] });
  if (p === '/api/admin/settings/payment-account') return json({ account: { nickname: 'Loja Exemplo', email_masked: 'l•••@•••' }, provider: 'mercadopago', environment: 'test', token_configured: true, webhook_secret_configured: true, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false });
  if (p === '/api/admin/consoles') return json(consoles);
  if (p === '/api/admin/psn-accounts') return json(accounts);
  if (p === '/api/admin/psn-accounts/options') return json({ chiaki_import_enabled: false });
  if (p === '/api/admin/agents') return json([{ id: 'g1', name: 'PC Sala', is_simulated: false }]);
  if (p === '/api/admin/reports/summary') return json(summary);
  return false;
};

async function open(page: Page, url: string, roles = ['admin', 'superadmin']) {
  assertNotProduction('cards486-492');
  await installMockApi(page, makeUserSession(roles), handler, { ...DEFAULT_FEATURES, psapp_link_enabled: true });
  await page.goto(url);
}

async function shot(target: Page | Locator, card: string, viewport: string) {
  if (SHOTS) await target.screenshot({ path: path.join(SHOTS, `${card}-${PHASE}-${viewport}.png`), animations: 'disabled' });
}

const noSideScroll = async (page: Page) => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
/** No computador a grade cabe no card: a coluna Ações não pode ficar escondida na rolagem. */
const fits = (table: Locator) => table.evaluate((el) => el.parentElement!.scrollWidth - el.parentElement!.clientWidth);
const align = (locator: Locator) => locator.evaluate((el) => getComputedStyle(el).textAlign);
/** Todo filho fica dentro da caixa do card (com 8px de respiro nas laterais). */
async function inside(card: Locator, child: Locator) {
  const outer = (await card.boundingBox())!;
  const box = (await child.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(outer.x + 8);
  expect(box.x + box.width).toBeLessThanOrEqual(outer.x + outer.width - 8);
}

for (const vp of VIEWPORTS) {
  test.describe(vp.name, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    for (const [slug, url] of [['termos', '/termos'], ['cancelamento', '/politica-cancelamento'], ['privacidade', '/privacidade']]) {
      test(`486 ${slug} alinhado à esquerda`, async ({ page }) => {
        await open(page, url, ['client']);
        const paragraph = page.locator('.legal-section p').first();
        await expect(paragraph).toBeVisible();
        await shot(page, `486-${slug}`, vp.name);
        expect(await align(paragraph)).toBe('start');
        expect(await align(page.locator('.legal-intro p').first())).toBe('start');
        await noSideScroll(page);
      });
    }

    test('486 aceite do proprietário alinhado à esquerda', async ({ page }) => {
      await open(page, '/proprietario', ['client']);
      const paragraph = page.locator('.enroll-text p').first();
      await expect(paragraph).toBeVisible();
      await shot(page, '486-proprietario', vp.name);
      expect(await align(paragraph)).toBe('start');
      expect(await align(page.locator('.enroll-intro p').first())).toBe('start');
      await noSideScroll(page);
    });

    test('487 código 2FA usa o campo padrão', async ({ page }) => {
      await open(page, '/admin/parametros');
      await page.getByRole('button', { name: /Conta de pagamentos e recebimentos/ }).click();
      await page.getByLabel(/^Access Token/i).fill('TOKEN-FICTICIO');
      await page.getByRole('button', { name: /etapa 2 de 2/i }).click();
      const box = page.getByLabel('Etapa 2: Confirmação em duas etapas e motivo');
      await expect(box).toBeVisible();
      await shot(box, '487-mfa', vp.name);
      await expect(box.getByRole('textbox', { name: /Dígito \d de 6/ })).toHaveCount(6);
      await noSideScroll(page);
    });

    test('488 botões do Modo Espectador dentro do card', async ({ page }) => {
      await open(page, '/admin/parametros');
      await page.getByRole('combobox', { name: 'Tipo', exact: true }).selectOption('spectator');
      const limit = page.locator('.param', { hasText: 'Limite de espectadores por console' }).last();
      const consoleCard = page.locator('.param', { hasText: 'Consoles PS5 liberados' }).last();
      await expect(limit).toBeVisible();
      await shot(page.locator('.params').last(), '488-espectador', vp.name);
      await inside(limit, page.getByRole('button', { name: 'Salvar limite' }));
      await inside(consoleCard, page.getByRole('button', { name: 'Gerenciar consoles' }));
      await noSideScroll(page);
    });

    test('489 coluna PlayStation App em Consoles', async ({ page }) => {
      await open(page, '/admin/consoles');
      const table = page.locator('table.table').first();
      await expect(table.getByText('PS5 Sala 01')).toBeVisible();
      await shot(page, '489-consoles', vp.name);
      const row = table.locator('tbody tr', { hasText: 'PS5 Sala 02' });
      const psapp = (name: string) => table.locator('tbody tr', { hasText: name }).locator('td[data-label="PlayStation App"]');
      await expect(psapp('PS5 Sala 01')).toHaveText('Vinculada');
      await expect(psapp('PS5 Sala 02')).toHaveText('Sem vínculo');
      await expect(psapp('PS4 Sala 03')).toHaveText('—');
      await expect(row.locator('td[data-label="Conta PSN"]')).toHaveText('Sem vínculo');
      // Botão curto na tela, nome completo para leitor de tela e dica; uma linha só.
      const games = row.getByRole('button', { name: 'Visualizar jogos cadastrados em PS5 Sala 02' });
      await expect(games).toHaveText('Jogos cad.');
      await expect(games).toHaveAttribute('title', 'Visualizar jogos cadastrados');
      expect(await games.evaluate((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        return new Set([...range.getClientRects()].map((r) => Math.round(r.y))).size;
      })).toBe(1);
      // O detalhe do vínculo cloud fica só na dica; o status não quebra linha.
      for (const [name, detail] of [['PS5 Sala 01', 'Cloud vinculado'], ['PS5 Sala 02', 'Falta PlayStation App']]) {
        const pill = psapp(name).locator('.pill');
        await expect(pill).toHaveAttribute('title', detail);
        expect(await pill.evaluate((el) => getComputedStyle(el).whiteSpace)).toBe('nowrap');
        expect((await pill.boundingBox())!.height).toBeLessThanOrEqual(30);
      }
      // Só vale no layout de tabela: no tablet a lista vira cartões (card 503, A6), um campo por linha.
      if (vp.name === 'desktop') {
        // A coluna não faz a linha crescer: PS5 com status tem a mesma altura com ou sem a célula.
        for (const name of ['PS5 Sala 01', 'PS5 Sala 02']) {
          const line = table.locator('tbody tr', { hasText: name });
          const before = (await line.boundingBox())!.height;
          await psapp(name).evaluate((el) => { el.dataset.html = el.innerHTML; el.textContent = '—'; });
          const without = (await line.boundingBox())!.height;
          await psapp(name).evaluate((el) => { el.innerHTML = el.dataset.html!; });
          expect(before).toBeCloseTo(without, 0);
        }
        // Título "Jogos" e botão centralizados na mesma coluna.
        const header = table.locator('thead th', { hasText: 'Jogos' });
        // Mede o texto de fato: a tabela usa text-align-last, que anula um text-align simples.
        const offset = await header.evaluate((el) => {
          const range = document.createRange();
          range.selectNodeContents(el);
          const text = range.getBoundingClientRect();
          const box = el.getBoundingClientRect();
          return Math.abs(text.x + text.width / 2 - (box.x + box.width / 2));
        });
        expect(offset).toBeLessThanOrEqual(2);
        const cell = (await row.locator('td[data-label="Jogos"]').boundingBox())!;
        const button = (await row.locator('.console-games').boundingBox())!;
        expect(Math.abs(button.x + button.width / 2 - (cell.x + cell.width / 2))).toBeLessThanOrEqual(2);
      }
      if (vp.width >= 1280) expect(await fits(table)).toBeLessThanOrEqual(0);
      await noSideScroll(page);
    });

    test('490 estados da grid de contas PSN alinhados', async ({ page }) => {
      await open(page, '/admin/contas-psn');
      const table = page.locator('table.table').first();
      await expect(table.getByText('Conta principal')).toBeVisible();
      await shot(page, '490-contas-psn', vp.name);
      // Todos os estados com a mesma largura; no computador, alinhados à esquerda da coluna.
      const widths: number[] = [];
      for (const name of ['PlayStation App', 'Consulta PS5', 'Estado']) {
        for (const row of [0, 2]) {
          const cell = table.locator('tbody tr').nth(row).locator(`td[data-label="${name}"]`);
          const pill = (await cell.locator('.pill').boundingBox())!;
          widths.push(Math.round(pill.width));
          if (vp.width > 700) expect(pill.x - (await cell.boundingBox())!.x).toBeLessThanOrEqual(11);
        }
      }
      expect(new Set(widths).size).toBe(1);
      if (vp.width >= 1280) expect(await fits(table)).toBeLessThanOrEqual(0);
      await noSideScroll(page);
    });

    test('491 origem dos relatórios no padrão do sistema', async ({ page }) => {
      await open(page, '/admin/financeiro');
      const select = page.getByRole('combobox', { name: 'Origem dos relatórios' });
      await expect(select).toBeVisible();
      await shot(page, '491-financeiro', vp.name);
      expect(await select.evaluate((el) => !!el.closest('.viz-filterbar .field'))).toBe(true);
      expect((await select.boundingBox())!.height).toBeGreaterThanOrEqual(38);
      await noSideScroll(page);
    });

    test('492 filtros de repasses aproximados', async ({ page }) => {
      await open(page, '/admin/repasses');
      const form = page.locator('form', { has: page.getByPlaceholder('Proprietário, jogo ou reserva') });
      await expect(form).toBeVisible();
      await shot(form, '492-repasses', vp.name);
      expect(await form.evaluate((el) => getComputedStyle(el).columnGap)).toBe('8px');
      // No computador os filtros ocupam só duas linhas, com os botões ao lado das datas.
      if (vp.width >= 1280) expect((await form.boundingBox())!.height).toBeLessThan(160);
      await noSideScroll(page);
    });
  });
}
