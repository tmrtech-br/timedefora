import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 569: tela "Agora" (só leitura). Toda a API é simulada.
test.beforeEach(() => assertNotProduction('card569-tela-agora'));

const NOW = '2026-12-28T17:00:00Z';
const base = { platform: 'PS5', status: 'online', agent_name: 'PC Sala A', last_signal_at: NOW, next_reservation_at: null, note: null, session: null, preparation: null, failure: null };
const failure = { code: 'limpeza_pendente', what: 'O console não pôde ser preparado.', stage: 'Antes de abrir o jogo', reason: 'O agente não confirmou a limpeza.',
  steps: ['Veja se o agente está online.', 'Ligue o computador.'], at: '2026-12-28T16:30:00Z', open: true, attempts: 3,
  receipts: [{ attempt: 3, status: 'aguardando', at: '2026-12-28T16:20:00Z' }], tried: ['3 tentativa(s) automática(s) de preparo.'],
  reservation_code: 'TDF-DEMO1', game: 'Ilha dos Autômatos' };
const consoles = [
  { ...base, id: 'c1', code: 'DEMO-01', name: 'Console Azul', state: 'sessao',
    session: { client: 'ma••••a', game: 'Corrida das Dunas', reservation_code: 'TDF-DEMO0', ends_at: '2026-12-28T17:30:00Z' } },
  { ...base, id: 'c2', code: 'DEMO-02', name: 'Console Laranja', state: 'manutencao', status: 'maintenance', failure },
  { ...base, id: 'c3', code: 'DEMO-03', name: 'Console Verde', state: 'limpeza', failure,
    note: 'Aguardando a confirmação de limpeza da operação anterior; novos preparos ficam parados.' },
  { ...base, id: 'c4', code: 'DEMO-04', name: 'Console Cinza', state: 'desativado', status: 'disabled' },
];

async function open(page: Page) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (path !== '/api/admin/console-now') return false;
    await route.fulfill({ json: { now: NOW, sessions_visible: true, consoles } });
    return true;
  });
  await page.goto('/admin/agora');
  await expect(page.getByRole('heading', { name: 'Agora', exact: true })).toBeVisible();
}

const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
const card = (page: Page, name: string) => page.getByRole('article', { name });

for (const width of [1440, 390] as const) {
  test(`tela Agora em ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const azul = card(page, 'Console Azul');
    const laranja = card(page, 'Console Laranja');
    if (width < 900) {
      await expect(laranja.getByText('Como resolver')).toHaveCount(0);
      await laranja.getByRole('button').click();
      await azul.getByRole('button').click();
    }
    await expect(card(page, 'Console Verde')).toContainText('Aguardando limpeza');
    await expect(card(page, 'Console Cinza')).toContainText('Desativado');
    await expect(azul).toContainText('ma••••a');
    await expect(azul).toContainText(/restam (30:00|29:5\d)/);
    for (const text of ['Como resolver', 'Ligue o computador.', 'TDF-DEMO1', 'ainda não confirmada pelo agente', 'O que o sistema já tentou', 'em aberto']) {
      await expect(laranja).toContainText(text);
    }
    expect(await noSideScroll(page)).toBeLessThanOrEqual(0);
    // Pacote 1: só consulta.
    await expect(page.getByRole('button', { name: /Encerrar|Manutenção \/|Liberar|Ver log/ })).toHaveCount(0);
    if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/card-569-${width}.png`, fullPage: true });
    await page.getByRole('button', { name: 'Em sessão (1)' }).click();
    await expect(laranja).toHaveCount(0);
    await expect(azul).toBeVisible();
  });
}
