import { expect, test, type Locator, type Page } from '@playwright/test';
import { ACCOUNT, CONSOLE, mock, open } from './helpers/card504';
import { assertNotProduction } from './helpers/env';

// Card 525, pacote P4: aba "10. Detectar jogo". Tudo mockado.
test.beforeEach(() => assertNotProduction('card525-p4-detectar'));

const GAME = { game_id: 'g1', title: "Tom Clancy's Rainbow Six Siege Deluxe Edition", slug: 'r6', steps: [], images: {}, updated_at: null,
  title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null };
const detections = (unsent: number) => ({ total: 1, missing: unsent ? 0 : 1, unsent, submitted: 0, approved: 0 });

async function detect(page: Page, unsent = 0) {
  const posted = await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false,
    tests_validated: true, pending_windows: [], network: { passed: true }, detections: detections(unsent),
    publication_games: { offered_count: 0, excluded_games: [], blocker: 'Falta um jogo aprovado.' } } });
  await page.route('**/api/features', (route) => route.fulfill({ json: { ps5_psn_enabled: true, psapp_link_enabled: true, disabled_platforms: [] } }));
  await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{ id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste', platform_code: 'PS5',
    status: 'unconfigured', is_published: false, review_status: 'approved', approved_at: '2026-12-01T00:00:00Z', pending: {}, agent_id: 'ag',
    agent_state: 'assigned', psn_account_id: ACCOUNT, cloud_binding: { status: 'active', display_name: 'PS5' } }] }));
  await page.route('**/api/owner/consoles/*/diagnostics', (route) => route.fulfill({ json: { run: null, validation: { validated_at: '2026-12-02T00:00:00Z' } } }));
  await page.route('**/api/owner/consoles/*/launch-scripts', (route) => route.fulfill({ json: { console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' },
    games: [GAME], agent_ready: true, buttons: [], psn_online_id: 'jogador_teste' } }));
  await open(page);
  await expect(page.locator('.launch-opening')).toBeVisible();
  const guideBtn = page.getByRole('button', { name: 'Como deixar o console' });
  await guideBtn.dispatchEvent('click');
  const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('switch', { name: /Li e entendi/ }).check();
  await dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' }).click();
  await expect(dialog).toBeHidden();
  return posted;
}
const send = (page: Page) => page.getByRole('button', { name: /Enviar reconhecimento para aprovação|Enviando/ });
const box = async (locator: Locator) => (await locator.boundingBox())!;

test('ordem: subtítulo, faixa, Reconhecer todos, jogo, Publicação e rodapé', async ({ page }) => {
  await detect(page);
  const ordered = [
    page.getByRole('heading', { name: '10. Detectar jogo' }),
    page.getByText('Reconheça cada jogo vinculado: o sistema abre o jogo no seu console, confirma o código e tira um print. Envie para aprovação.', { exact: true }),
    page.locator('.launch-guide'),
    page.getByRole('button', { name: 'Reconhecer todos' }),
    page.locator('.launch-opening'),
    page.locator('#validacao'),
  ];
  let y = -1;
  for (const item of ordered) {
    const next = (await box(item)).y;
    expect(next).toBeGreaterThan(y);
    y = next;
  }
  const all = page.getByRole('button', { name: 'Reconhecer todos' });
  await expect(all).toBeDisabled();
  await expect(all.locator('svg.lucide-lock')).toBeVisible();
  await expect(page.getByText('Desativado temporariamente.')).toBeVisible();
  await expect(page.locator('.launch-intro')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Salvar rascunho' })).toBeVisible();
});

test('cartão do jogo: dois passos, texto de apoio e barra com botão, chave e Ajuda', async ({ page }) => {
  await detect(page);
  const card = page.locator('.launch-opening');
  const steps = card.locator('.launch-howto > li');
  await expect(steps).toHaveCount(2);
  await expect(steps.nth(0)).toContainText('1. Abra este jogo uma vez no console');
  await expect(steps.nth(0)).toContainText('ele passa a ser o primeiro do menu');
  await expect(steps.nth(1)).toContainText('2. Deixe o perfil jogador_teste como Online');
  await expect(steps.nth(1)).toContainText('Perfil > Definir status online');
  await expect(card.getByText('O sistema abre os últimos jogos do menu, um por um, até achar o jogo e tira print para conferência.')).toBeVisible();
  const [a, b] = [await box(steps.nth(0)), await box(steps.nth(1))];
  expect(Math.abs(a.y - b.y)).toBeLessThan(4);
  const recognize = await box(card.getByRole('button', { name: 'Reconhecer jogo' }));
  const help = await box(card.getByRole('button', { name: 'Como descobrir o código do jogo' }));
  expect(help.x).toBeGreaterThan(recognize.x + recognize.width);
  expect(Math.abs(help.y + help.height / 2 - (recognize.y + recognize.height / 2))).toBeLessThan(8);
});

test('Publicação: itens na ordem, em 3 colunas, botões travados com cadeado', async ({ page }) => {
  await detect(page);
  const items = page.locator('#validacao .publish-checklist > li');
  await expect(items.locator('b')).toHaveText(['Vínculo Cloud do PS5 ativo', 'Períodos dos jogos aprovados', 'Chave Pix cadastrada',
    'Internet aprovada', 'Testes do console aprovados', 'Ao menos um jogo com reconhecimento aprovado']);
  await expect(items.nth(5)).toContainText('(simulados dispensados) Veja abaixo o que falta.');
  const boxes = await Promise.all([0, 1, 2, 3].map((n) => box(items.nth(n))));
  expect(Math.abs(boxes[0].y - boxes[2].y)).toBeLessThan(2);
  expect(boxes[3].y).toBeGreaterThan(boxes[0].y);
  expect(Math.abs(boxes[3].x - boxes[0].x)).toBeLessThan(2);
  for (const button of [send(page), page.getByRole('button', { name: 'Publicar para aluguel' })]) {
    await expect(button).toBeDisabled();
    await expect(button.locator('svg.lucide-lock')).toBeVisible();
  }
  const [one, two] = [await box(send(page)), await box(page.getByRole('button', { name: 'Publicar para aluguel' }))];
  expect(Math.abs(one.y - two.y)).toBeLessThan(2);
  expect(two.x).toBeGreaterThan(one.x);
});

test('com um jogo reconhecido o envio habilita; dois cliques enviam um pedido só', async ({ page }) => {
  const posted = await detect(page, 1);
  await expect(send(page)).toBeEnabled();
  await expect(send(page).locator('svg.lucide-lock')).toHaveCount(0);
  await send(page).evaluate((el: HTMLButtonElement) => { el.click(); el.click(); });
  await page.waitForTimeout(800);
  expect(posted.filter((item) => item.path.endsWith('/launch-scripts/submit'))).toHaveLength(1);
});

for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
  test(`aba 10 em ${width}x${height}: sem rolagem lateral`, async ({ page }) => {
    await detect(page);
    await page.setViewportSize({ width, height });
    await expect(page.locator('.launch-opening')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const steps = page.locator('.launch-howto > li');
    if (width === 390) {
      expect((await box(steps.nth(1))).y).toBeGreaterThan((await box(steps.nth(0))).y + 20);
      for (const button of [send(page), page.getByRole('button', { name: 'Reconhecer jogo' }), page.getByRole('button', { name: 'Reconhecer todos' })])
        expect((await box(button)).height).toBeGreaterThanOrEqual(44);
    }
  });
}
