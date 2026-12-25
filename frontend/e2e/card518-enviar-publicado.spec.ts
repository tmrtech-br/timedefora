// Card 518 — console publicado com jogo reconhecido e não enviado: a aba orienta e faz o envio. API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { CONSOLE, mock, open, tab } from './helpers/card504';

const SHOTS = process.env.SHOTS_DIR;
const published = { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: true, tests_validated: true };
const unsent = { missing: 0, submitted: 0, unsent: 2, approved: 1, total: 3 };
const action = 'Tirar do ar e enviar para aprovação';

async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(800);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true });
  }
}

async function setup(page: Page, review: Record<string, unknown>, { pix = true, submitError = '' } = {}) {
  const calls: string[] = [];
  await mock(page, { draftStep: 8, review: { ...published, detections: unsent, ...review } });
  await page.route('**/api/owner/payout-destination', (route) => route.fulfill({ json: pix ? { kind: 'pix' } : {} }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts/submit`, (route) => {
    calls.push('submit');
    return submitError ? route.fulfill({ status: 409, json: { code: 'connection_not_tested', detail: submitError } })
      : route.fulfill({ json: { ok: true, submitted: 2 } });
  });
  await page.route(`**/api/owner/consoles/${CONSOLE}/unpublish`, (route) => { calls.push('unpublish'); return route.fulfill({ json: { ok: true } }); });
  await open(page);
  await tab(page, 'Detectar jogo').click();
  return calls;
}

test('publicado com jogo não enviado: avisa, confirma, envia e tira do ar', async ({ page }) => {
  const calls = await setup(page, {});
  await expect(page.getByText('Você reconheceu jogos novos. Para a equipe aprovar, o console precisa sair do ar até a aprovação.')).toBeVisible();
  await shot(page, 'card518-aviso');
  await page.getByRole('button', { name: action }).click();
  const dialog = page.getByRole('dialog', { name: `${action}?` });
  await expect(dialog).toContainText('sai do catálogo');
  await expect(dialog).toContainText('reservas já pagas continuam valendo');
  await shot(page, 'card518-confirmar');
  await dialog.getByRole('button', { name: 'Voltar' }).click();
  expect(calls).toEqual([]);
  await page.getByRole('button', { name: action }).click();
  await page.getByRole('dialog').getByRole('button', { name: action }).click();
  await expect(page.getByText('Reconhecimento enviado e console fora do ar.', { exact: false })).toBeVisible();
  expect(calls).toEqual(['submit', 'unpublish']);
});

test('envio recusado: mostra o motivo e o console continua publicado', async ({ page }) => {
  const calls = await setup(page, {}, { submitError: 'Conclua o teste de conexão antes de enviar.' });
  await page.getByRole('button', { name: action }).click();
  await page.getByRole('dialog').getByRole('button', { name: action }).click();
  await expect(page.getByText('Conclua o teste de conexão antes de enviar.')).toBeVisible();
  expect(calls).toEqual(['submit']);
});

test('sem chave Pix o botão fica desabilitado e a tela leva ao cadastro', async ({ page }) => {
  await setup(page, {}, { pix: false });
  await expect(page.getByRole('button', { name: action })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Cadastrar Pix' })).toBeVisible();
});

test('sem jogo reconhecido pendente não há aviso', async ({ page }) => {
  await setup(page, { detections: { missing: 1, submitted: 0, unsent: 0, approved: 1, total: 2 } });
  await expect(page.getByRole('button', { name: 'Tirar do ar', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: action })).toHaveCount(0);
});

test('o selo "Não enviado à equipe" explica o que fazer', async ({ page }) => {
  await mock(page, { draftStep: 8, review: { ...published, detections: unsent } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts`, (route) => route.fulfill({ json: {
    console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' }, agent_ready: true, buttons: [], psn_online_id: null,
    games: [{ game_id: 'g1', title: 'Grand Theft Auto VI', title_id: 'PPSA01547', title_name: 'GTA VI', detected_at: '2026-12-23T20:00:00Z',
      detection_submitted_at: null, detection_approved_at: null, detection_notes: null, steps: [], status: 'published' }] } }));
  await open(page);
  await tab(page, 'Detectar jogo').click();
  await expect(page.getByText('use o botão de envio no quadro Publicação', { exact: false })).toBeVisible();
});

test('com sessão ou reserva ativa os dois botões de tirar do ar ficam desabilitados e explicados', async ({ page }) => {
  const calls = await setup(page, { in_use: true });
  await expect(page.getByText('Há sessão ou reserva ativa neste console. Espere terminar para tirar do ar.')).toBeVisible();
  await expect(page.getByRole('button', { name: action })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Tirar do ar', exact: true })).toBeDisabled();
  expect(calls).toEqual([]);
  await shot(page, 'card518-em-uso');
});
