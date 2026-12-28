import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { CONSOLE, mock, open } from './helpers/card504';

/** Card 519 parte 2: "Reconhecer jogo" e "Testar abertura" na moldura em etapas. API sempre simulada. */
type Result = { ok: boolean; message: string; state: string; data: Record<string, unknown> };
const running = (step: string): Result => ({ ok: false, message: step, state: 'connecting', data: { step } });
const found = { title_id: 'PPSA21564', title_name: 'ASTRO BOT' };
const GAME = { game_id: 'g1', title: 'Astro Bot', slug: 'astro', steps: ['cross'], images: {}, updated_at: null, title_id: null, title_name: null,
  settle_seconds: null, evidence_png: null, detected_at: null };
const flows = ['proprietário', 'admin'] as const;
type Flow = (typeof flows)[number];

async function setup(page: Page, flow: Flow, options: { status?: string; overrides?: Record<string, boolean> } = {}) {
  const state = { result: running('Lendo o estado do console') };
  const writes: string[] = [];
  const base = flow === 'admin' ? '/api/admin/consoles/c1' : `/api/owner/consoles/${CONSOLE}`;
  const list = { console: { id: 'c1', name: 'PS5 Sala', platform_code: 'PS5' }, games: [{ ...GAME, game_status: options.status ?? 'draft' }], agent_ready: true, buttons: ['cross'], psn_online_id: 'conta' };
  if (flow === 'admin') {
    await installMockApi(page, makeUserSession(['superadmin'], { permission_overrides: options.overrides ?? {} }), async ({ route: request, path }) => {
      if (path === '/api/admin/consoles') { await request.fulfill({ json: [{ id: 'c1', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null }] }); return true; }
      if (path === '/api/admin/owner-reviews') { await request.fulfill({ json: [] }); return true; }
      return false;
    });
  } else {
    await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: true, tests_validated: true,
      detections: { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 } } });
  }
  await page.route(`**${base}/launch-scripts`, (r) => r.fulfill({ json: list }));
  await page.route(`**${base}/launch-scripts/g1/{detect,test,title}`, (r) => {
    const request = r.request();
    writes.push(`${request.method()} ${new URL(request.url()).pathname.split('/').pop()}`);
    return r.fulfill({ json: request.method() === 'PUT' ? { ok: true } : state.result });
  });
  await page.route(`**${base}/launch-test`, (r) => r.fulfill({ json: state.result }));
  if (flow === 'admin') {
    await page.goto('/admin/roteiros');
    await page.getByLabel('Console', { exact: true }).selectOption('c1');
  } else {
    await open(page);   // o rascunho local já abre na etapa "Detectar jogo"
    const guideBtn = page.getByRole('button', { name: 'Como deixar o console' });
    await expect(guideBtn).toBeVisible();
    await guideBtn.dispatchEvent('click');
    const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('switch', { name: /Li e entendi/ }).check();
    await dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' }).click();
    await expect(dialog).toBeHidden();
  }
  return { state, writes };
}

const dialogOf = (page: Page, name: 'Reconhecer jogo' | 'Testar abertura') => page.getByRole('dialog', { name: new RegExp(`^${name}`) });

/** Ações inteiras na tela, logo abaixo do conteúdo (a janela tem a altura do conteúdo) e sem rolagem lateral. */
async function frame(page: Page, name: 'Reconhecer jogo' | 'Testar abertura', button: string) {
  const dialog = dialogOf(page, name);
  await expect(dialog.getByRole('button', { name: button })).toBeInViewport({ ratio: 1 });
  const layout = await dialog.evaluate((node) => {
    const footer = node.querySelector('footer')!;
    return { gap: footer.getBoundingClientRect().top - footer.previousElementSibling!.getBoundingClientRect().bottom,
      tail: node.getBoundingClientRect().bottom - footer.getBoundingClientRect().bottom,
      sideways: [...node.querySelectorAll<HTMLElement>('*')].filter((el) => ['auto', 'scroll'].includes(getComputedStyle(el).overflowX) && el.scrollWidth > el.clientWidth + 1).map((el) => `${el.tagName}.${el.className} ${el.scrollWidth}>${el.clientWidth}`) };
  });
  // A ilustração não pode cobrir o texto (em coluna única ela fica acima).
  if ((page.viewportSize()?.width ?? 0) <= 700) {
    const radar = await dialog.locator('footer').evaluate((footer) => {
      const [main, hero] = [...footer.previousElementSibling!.children];
      return { hero: hero.getBoundingClientRect().bottom, main: main.getBoundingClientRect().top };
    });
    expect(radar.hero).toBeLessThanOrEqual(radar.main);
  }
  expect(layout.gap).toBeLessThanOrEqual(2);
  expect(layout.tail).toBeLessThanOrEqual(2);
  expect(layout.sideways).toEqual([]);
}

/** Falha na busca pelo nome, com outro jogo aberto para a pessoa apontar ("É este"). */
async function saveSeen(page: Page) {
  await page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click();
  const dialog = dialogOf(page, 'Reconhecer jogo');
  await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
  return dialog;
}
const notFound: Result = { ok: false, message: 'Jogo não encontrado no menu.', state: 'error',
  data: { step: 'procurando pelo nome', seen: [{ title_id: 'PPSA00001_00', title_name: 'Astro Bot Deluxe' }] } };

for (const flow of flows) {
  test(`${flow}: "É este" depois de falha mostra só o reconhecimento salvo`, async ({ page }) => {
    const { state, writes } = await setup(page, flow);
    const dialog = await saveSeen(page);
    state.result = notFound;
    await expect(dialog.getByText('Não concluído', { exact: true })).toBeVisible();
    await dialog.getByRole('button', { name: 'É este' }).click();
    await expect(dialog.getByText('Jogo reconhecido', { exact: true })).toBeVisible();
    await expect(dialog.getByText(/Jogo salvo: Astro Bot Deluxe/)).toBeVisible();
    await expect(dialog.getByText('Jogo não encontrado no menu.')).not.toBeVisible();   // só fica no registro recolhido
    await expect(dialog.getByRole('alert')).toHaveCount(0);
    await expect(dialog.getByText('Falhou', { exact: true })).toHaveCount(0);
    await expect(dialog.getByText(/Aguarde \d+ s/)).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: 'Reconhecer de novo' })).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: 'Fechar', exact: true })).toHaveClass(/primary/);
    await expect(page.locator('.launch-opening .alert.error')).toHaveCount(0);   // o cartão atrás também
    expect(writes).toEqual(['POST detect', 'PUT title']);
  });
}

for (const [name, options, expected] of [
  ['jogo já publicado', { status: 'published' }, null],
  ['equipe sem permissão de publicar', { overrides: { 'menu:jogos': false } }, 'Peça a um administrador para publicar o jogo.'],
] as const) {
  test(`admin, ${name}: depois de salvar não manda aprovar`, async ({ page }) => {
    const { state } = await setup(page, 'admin', options);
    const dialog = await saveSeen(page);
    state.result = { ok: true, message: 'Pronto.', state: 'done', data: { ...found, path: 'menu' } };
    await dialog.getByRole('button', { name: 'Sim, salvar' }).click();
    await expect(dialog.getByText('Jogo reconhecido', { exact: true })).toBeVisible();
    await expect(dialog.getByText(/Falta aprovar/)).toHaveCount(0);
    if (expected) await expect(dialog.getByText(expected)).toBeVisible();
    else await expect(dialog.getByText(/publicar/)).toHaveCount(0);
  });
}

const sizes = [['390', 390, 844], ['820', 820, 1180], ['1440', 1440, 900], ['deitado', 844, 390]] as const;
for (const flow of flows) {
  for (const [label, width, height] of sizes) {
    for (const [kind, name, meter] of [['detect', 'Reconhecer jogo', 'Progresso do reconhecimento'], ['test', 'Testar abertura', 'Progresso do teste']] as const) {
      test(`${flow} ${label}: ${name} em etapas`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await setup(page, flow);
        await page.getByRole('button', { name, exact: true }).click();
        const dialog = dialogOf(page, name);
        await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
        await expect(dialog.getByRole('progressbar', { name: meter })).toBeVisible();
        await expect(dialog.getByText('Não mexa no console nem no controle até terminar.')).toBeVisible();
        await expect(dialog.getByRole('listitem').filter({ hasText: 'Ler o estado do console' }).first()).toHaveAttribute('aria-current', 'step');
        await expect(dialog.getByText('Vendo qual tela está aberta.')).toBeVisible();
        await expect(dialog.getByRole('listitem').filter({ hasText: 'Tirar o print para a equipe' })).toHaveCount(kind === 'detect' ? 1 : 0);
        await expect(dialog.locator('img')).toHaveCount(0);   // ilustração própria, sem logotipo
        for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
        await expect(dialog).toBeVisible();
        await frame(page, name, 'Fechar (continua no console)');
        await page.screenshot({ path: `test-results/card519-${kind}-${flow}-${label}.png` });
      });
    }
  }

  test(`${flow}: resultado fica na janela; salvar envia uma vez e Esc só fecha depois`, async ({ page }) => {
    const { state, writes } = await setup(page, flow);
    await page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click();
    const dialog = dialogOf(page, 'Reconhecer jogo');
    state.result = { ok: true, message: 'Pronto.', state: 'done', data: { ...found, path: 'menu' } };
    await expect(dialog.getByText(/^Concluído em /)).toBeVisible();
    await expect(dialog.getByText('É este o jogo “Astro Bot”?')).toBeVisible();
    await expect(dialog.getByText('Não mexa no console nem no controle até terminar.')).toHaveCount(0);
    await frame(page, 'Reconhecer jogo', 'Sim, salvar');
    await dialog.getByRole('button', { name: 'Sim, salvar' }).dblclick();
    await expect(dialog.getByText('Jogo reconhecido', { exact: true })).toBeVisible();
    await expect(dialog.getByText(flow === 'admin' ? 'Falta publicar o jogo no catálogo.' : 'Falta enviar para a equipe aprovar, no quadro Publicação.')).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Sim, salvar' })).toHaveCount(0);
    expect(writes).toEqual(['POST detect', 'PUT title']);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
  });

  test(`${flow}: falha mostra o motivo e tentar de novo respeita a espera de 30 s`, async ({ page }) => {
    await page.clock.install();
    const { state, writes } = await setup(page, flow);
    await page.getByRole('button', { name: 'Testar abertura', exact: true }).click();
    const dialog = dialogOf(page, 'Testar abertura');
    await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
    state.result = { ok: false, message: 'O jogo não abriu.', state: 'error', data: { step: 'aguardando o console abrir' } };
    await page.clock.runFor(3000);
    await expect(dialog.getByText('Não concluído', { exact: true })).toBeVisible();
    await expect(dialog.getByText('Não foi possível concluir. Confira o console.')).toBeVisible();
    await expect(dialog.getByRole('alert')).toContainText('O jogo não abriu.');
    const again = dialog.getByRole('button', { name: 'Testar de novo' });
    await expect(again).toBeDisabled();
    await expect(dialog.getByText(/Aguarde \d+ s para o próximo reconhecimento/)).toBeVisible();
    await page.clock.runFor(31_000);
    state.result = running('Lendo o estado do console');
    await again.dblclick();
    await expect(dialog).toBeVisible();   // o segundo clique não cai no "Fechar"
    await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
    expect(writes).toEqual(['POST test', 'POST test']);
  });
}

test('tempo concluído não continua contando ao reabrir o resumo', async ({ page }) => {
  await page.clock.install();
  const { state } = await setup(page, 'admin');
  await page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click();
  await page.clock.runFor(5000);
  state.result = { ok: true, message: 'Pronto.', state: 'done', data: found };
  await page.clock.runFor(3000);
  const dialog = dialogOf(page, 'Reconhecer jogo');
  const total = await dialog.getByText(/^Concluído em /).textContent();
  await dialog.getByRole('button', { name: 'Fechar', exact: true }).click();
  await page.clock.runFor(60_000);
  await page.getByRole('button', { name: 'Ver resumo' }).click();
  await expect(dialog.getByText(/^Concluído em /)).toHaveText(total!);
});

for (const [stage, step, quiet] of [['conexão', 'Conectando ao console', 170_000], ['outra etapa', 'Lendo o estado do console', 80_000]] as const) {
  test(`aviso de demora: ${stage}`, async ({ page }) => {
    await page.clock.install();
    const { state } = await setup(page, 'proprietário');
    state.result = running(step);
    await page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click();
    const dialog = dialogOf(page, 'Reconhecer jogo');
    const slow = dialog.getByText('Está demorando mais que o normal. O processo continua mesmo se você fechar esta janela.');
    await expect(dialog.getByText('Em andamento', { exact: true })).toBeVisible();
    await page.clock.runFor(quiet);
    await expect(slow).toHaveCount(0);
    await page.clock.runFor(14_000);
    await expect(slow).toBeVisible();
  });
}
