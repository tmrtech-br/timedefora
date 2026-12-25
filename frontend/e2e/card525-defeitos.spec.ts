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

  /** Respostas como o servidor as dá: sem `confirm`, console aprovado não é alterado; com `confirm`, vira `changes_pending`. */
  async function server(page: Page, start: 'approved' | 'draft', match: boolean) {
    const state = { status: start as string, cloud: 'missing', confirms: [] as boolean[] };
    await mock(page, { setup: { connection: true, psn: true, games: true, price: true, availability: true }, draftStep: 6 });
    const approvedAt = start === 'approved' ? '2026-12-01T00:00:00Z' : null;
    await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{ id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste',
      platform_code: 'PS5', status: 'available', is_published: false, review_status: state.status, approved_at: approvedAt,
      pending: {}, agent_id: 'ag', agent_state: 'assigned', cloud_binding: { status: state.cloud, psapp_ready: true } }] }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/review`, (route) => route.fulfill({ json: {
      status: state.status, approved_at: approvedAt, is_published: false, missing: [], pending: {}, pending_windows: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true }, tests_validated: start === 'approved',
      network: { passed: start === 'approved', tested_at: approvedAt }, detections: { total: 1, approved: 1, missing: 0, submitted: 0, unsent: 0 },
      publication_games: { offered_count: 1, excluded_games: [] },
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: true, can_continue: true } } }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-sync`, (route) => {
      const confirm = (route.request().postDataJSON() as { confirm?: boolean } | null)?.confirm === true;
      state.confirms.push(confirm);
      if (match && (confirm || start !== 'approved')) {
        state.cloud = 'proposed';
        if (start === 'approved') state.status = 'changes_pending';
      }
      return route.fulfill({ json: { status: state.cloud, psapp_ready: true } });
    });
    await page.route(`**/api/owner/consoles/${CONSOLE}/submit`, (route) => {
      state.status = 'submitted';
      return route.fulfill({ json: { status: 'submitted' } });
    });
    await open(page);
    return state;
  }

  test('console aprovado sem vínculo Cloud não é alterado ao abrir "Detectar jogo"', async ({ page }) => {
    const state = await server(page, 'approved', true);
    await tab(page, 'Detectar jogo').click();
    await expect(page.getByText(BLOCK)).toBeVisible();
    await expect(page.getByText(/cria uma alteração que você precisa enviar para análise/)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Publicar para aluguel' })).toBeDisabled();
    await page.getByRole('button', { name: 'Atualizar status' }).click();
    await expect.poll(() => state.confirms.length).toBeGreaterThan(1);
    expect(state.confirms).not.toContain(true);
    expect(state.status).toBe('approved');
    await expect(tab(page, 'Detectar jogo')).toBeVisible();
  });

  test('confirmar o vínculo leva ao envio para análise', async ({ page }) => {
    const state = await server(page, 'approved', true);
    await tab(page, 'Detectar jogo').click();
    await page.getByRole('button', { name: 'Usar o PS5 salvo na conexão' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Confirmar vínculo e ir para o envio' }).click();
    await page.getByRole('button', { name: 'Enviar para análise' }).click();
    await expect.poll(() => state.status).toBe('submitted');
    await expect(page.getByText('O cadastro foi enviado.', { exact: false })).toBeVisible();
  });

  test('sem PS5 correspondente a confirmação não altera nada e o bloqueio continua', async ({ page }) => {
    const state = await server(page, 'approved', false);
    await tab(page, 'Detectar jogo').click();
    await page.getByRole('button', { name: 'Usar o PS5 salvo na conexão' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Confirmar vínculo e ir para o envio' }).click();
    await expect(page.getByText(/Não encontramos no PlayStation App/)).toBeVisible();
    await expect(page.getByText(BLOCK)).toBeVisible();
    expect(state.status).toBe('approved');
  });

  test('antes da primeira aprovação o vínculo é completado sozinho no envio', async ({ page }) => {
    const state = await server(page, 'draft', true);
    await tab(page, 'Revisão').click();
    await expect.poll(() => state.cloud).toBe('proposed');
    expect(state.confirms).not.toContain(true);
    await expect(page.getByRole('button', { name: 'Enviar para análise' })).toBeEnabled();
  });
});
