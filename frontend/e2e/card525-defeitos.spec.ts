import { expect, test, type Page } from '@playwright/test';
import { CONSOLE, mock, open, tab } from './helpers/card504';

const HINT = 'Informe ao menos um período de jogo para continuar';
const BLOCK = /Publicação bloqueada: falta o vínculo Cloud do PS5/;
const next = (page: Page) => page.getByRole('button', { name: 'Salvar e continuar' });

/** Card 525, defeitos do dono: trava de período em "Jogos vinculados" e falso bloqueio Cloud na publicação. */
test.describe('card 525: defeitos do cadastro', () => {
  test('sem período o "Salvar e continuar" fica desabilitado; excluir o último volta a travar', async ({ page }) => {
    let periods = 0;
    await mock(page, { setup: { games: false }, draftStep: 3 });
    await page.route(`**/api/owner/consoles/${CONSOLE}/review`, (route) => route.fulfill({ json: {
      status: 'draft', missing: [], pending: {}, pending_windows: [],
      setup: { connection: true, psn: true, games: periods > 0, price: false, availability: false },
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: true, can_continue: true } } }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/games`, (route) => route.fulfill({ json: {
      games: [], drafts: [{ id: 'g1', title: 'Meu jogo', status: 'draft' }],
      assignments: periods ? [{ id: 'a1', title: 'Meu jogo', status: 'pending_review', starts_at: '2027-01-01T12:00:00Z', ends_at: '2027-02-01T12:00:00Z' }] : [] } }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/games/a1`, (route) => { periods = 0; return route.fulfill({ json: { ok: true } }); });
    await open(page);
    await tab(page, 'Jogos vinculados').click();
    await expect(next(page)).toBeDisabled();
    await expect(page.getByText(HINT)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Voltar' })).toBeEnabled();

    periods = 1;
    await page.goto('about:blank');
    await open(page);
    await tab(page, 'Jogos vinculados').click();
    await expect(next(page)).toBeEnabled();
    await expect(page.getByText(HINT)).toHaveCount(0);

    await page.getByRole('button', { name: 'Ações do período de Meu jogo' }).click();
    await page.getByRole('menuitem', { name: 'Excluir' }).click();
    await page.getByRole('dialog').getByRole('textbox').fill('Período lançado por engano');
    await page.getByRole('dialog').getByRole('button', { name: 'Excluir' }).click();
    // Bem antes dos 8s da atualização periódica: a exclusão recalcula na hora.
    await expect(next(page)).toBeDisabled({ timeout: 4000 });
    await expect(page.getByText(HINT)).toBeVisible();
  });

  async function publication(page: Page, synced: 'proposed' | 'missing') {
    let calls = 0;
    await mock(page, { setup: { connection: true, psn: true, games: true, price: true, availability: true }, review: { status: 'approved' }, draftStep: 6 });
    let status = 'missing';
    await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{ id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste',
      platform_code: 'PS5', status: 'available', is_published: false, review_status: 'approved', approved_at: '2026-12-01T00:00:00Z',
      pending: {}, agent_id: 'ag', agent_state: 'assigned', cloud_binding: { status, psapp_ready: true } }] }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/review`, (route) => route.fulfill({ json: {
      status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, missing: [], pending: {}, pending_windows: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true }, tests_validated: true,
      network: { passed: true, tested_at: '2026-12-01T00:00:00Z' }, detections: { total: 1, approved: 1, missing: 0, submitted: 0, unsent: 0 },
      publication_games: { offered_count: 1, excluded_games: [] },
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: true, can_continue: true } } }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-sync`, (route) => {
      calls += 1; status = synced;
      return route.fulfill({ json: { status: synced, psapp_ready: true } });
    });
    await open(page);
    await tab(page, 'Detectar jogo').click();
    return () => calls;
  }

  test('entrar na publicação completa o vínculo Cloud e não mostra bloqueio falso', async ({ page }) => {
    const calls = await publication(page, 'proposed');
    await expect(page.getByText('Vínculo Cloud enviado; aguarde a aprovação da equipe.')).toBeVisible();
    await expect(page.getByText(BLOCK)).toHaveCount(0);
    expect(calls()).toBeGreaterThan(0);
  });

  test('vínculo que não existe continua bloqueando, e "Atualizar status" tenta de novo', async ({ page }) => {
    const calls = await publication(page, 'missing');
    await expect(page.getByText(BLOCK)).toBeVisible();
    await expect(page.getByRole('button', { name: /Publicar para aluguel/ })).toBeDisabled();
    const before = calls();
    await page.getByRole('button', { name: 'Atualizar status' }).click();
    await expect.poll(calls).toBeGreaterThan(before);
    await expect(page.getByText(BLOCK)).toBeVisible();
  });
});
