import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { ACCOUNT, CONSOLE, mock, open, tab } from './helpers/card504';
import { continueOwnerRegistration } from './helpers/ownerActions';
import { assertNotProduction } from './helpers/env';

function futureDay(offsetDays: number) {
  const base = new Date(Date.now() + offsetDays * 86_400_000);
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/Fortaleza',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(base);
  const y = parts.find((p) => p.type === 'year')!.value;
  const m = parts.find((p) => p.type === 'month')!.value;
  const d = parts.find((p) => p.type === 'day')!.value;
  return { br: `${d}/${m}/${y}`, iso: (hourUtc: string) => `${y}-${m}-${d}T${hourUtc}:00:00Z` };
}

// Card 586: portal do proprietário (/proprietario#cadastro). API 100% simulada.
test.beforeEach(() => assertNotProduction('card586-proprietario-cadastro'));

const SCREENSHOT_DIR = process.env.CARD586_SCREENSHOT_DIR || '';
const sameFrame = (button: Locator) => button.evaluate((el: HTMLButtonElement) => { el.click(); el.click(); });

async function checkHitTarget(locator: Locator, label: string, require44: boolean) {
  // Evita timeout do scrollIntoViewIfNeeded em botões com animação pulse (.csg-trigger.pulse).
  await locator.evaluate((el) => el.scrollIntoView({ block: 'center', inline: 'nearest' }));
  const box = await locator.boundingBox();
  expect(box, `${label}: boundingBox`).not.toBeNull();
  if (require44) {
    expect(box!.height, `${label}: altura >= 44px`).toBeGreaterThanOrEqual(43.5);
  }
  const hit = await locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const top = document.elementFromPoint(cx, cy);
    return Boolean(top && (top === el || el.contains(top)));
  });
  expect(hit, `${label}: elementFromPoint sem sobreposição`).toBe(true);
}

async function expectPurplePrimary(locator: Locator, label: string) {
  await expect(locator).toHaveClass(/\bbtn primary\b/);
  const style = await locator.evaluate((el) => {
    const cs = getComputedStyle(el);
    return { bgColor: cs.backgroundColor, bgImage: cs.backgroundImage, color: cs.color };
  });
  const isGradient = style.bgImage.includes('gradient');
  const rgb = style.bgColor.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  const isSolidPurple = Boolean(rgb && Number(rgb[3]) > 150 && Number(rgb[1]) > Number(rgb[2]));
  expect(isGradient || isSolidPurple, `${label}: fundo roxo primário (${JSON.stringify(style)})`).toBe(true);
  expect(style.color, `${label}: texto branco`).toBe('rgb(255, 255, 255)');
}

async function confirmGuide(page: Page, triggerLabel: string, confirmLabel: string) {
  const trigger = page.getByRole('button', { name: triggerLabel });
  await trigger.evaluate((el) => el.scrollIntoView({ block: 'center', inline: 'nearest' }));
  await trigger.dispatchEvent('click');
  const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('switch', { name: /Li e entendi/ }).check();
  // Cooldown de 5 s ao abrir o guia torna o timeout padrão de 5 s justo.
  const confirm = dialog.getByRole('button', { name: confirmLabel, exact: true });
  await expect(confirm).toBeEnabled({ timeout: 10_000 });
  await confirm.click();
  await expect(dialog).toBeHidden();
}

test('Item 1: botões "Novo cadastro" em /proprietario#cadastro usam estilo primário roxo', async ({ page }) => {
  await mock(page, { draftStep: 1, setup: { connection: true, psn: true, games: true } });
  await page.goto('/proprietario#cadastro');

  // 1) Lista principal de cadastros
  const listNew = page.getByRole('button', { name: 'Novo cadastro' });
  await expect(listNew).toBeVisible();
  await expectPurplePrimary(listNew, 'Lista Meus cadastros');

  // 2) Etapa 2 — Configurações de uso (Contas PSN)
  await page.getByRole('button', { name: /Ações de Console Teste/ }).click();
  await page.getByRole('menuitem', { name: 'Continuar cadastro' }).click();
  const psnNew = page.locator('#psn').getByRole('button', { name: 'Novo cadastro' });
  await expect(psnNew).toBeVisible();
  await expectPurplePrimary(psnNew, 'Contas PSN');

  // 3) Etapa 4 — Jogos vinculados
  await tab(page, 'Jogos vinculados').click();
  const gamesNew = page.locator('#jogos').getByRole('button', { name: 'Novo cadastro' });
  await expect(gamesNew).toBeVisible();
  await expectPurplePrimary(gamesNew, 'Jogos vinculados');
});

test('Item 2A: verificação de senha (PsAppLinkWizard e PixDialog) exibe loading Card 506 e bloqueia clique duplo', async ({ page }) => {
  const NOTICE = { version: 'v1', hash: 'a'.repeat(64), text: 'Aviso de vínculo PlayStation App.' };
  let startCalls = 0;
  let pixPuts = 0;

  await mock(page, {
    app: 'incomplete',
    draftStep: 1,
    pix: false,
    review: {
      status: 'approved',
      approved_at: '2026-12-01T00:00:00Z',
      is_published: false,
      tests_validated: true,
      pending_windows: [],
      network: { passed: true },
      detections: { total: 1, missing: 0, unsent: 1, submitted: 0, approved: 0 },
      setup: { connection: true, psn: true, games: true, price: true, availability: true },
    },
  });
  await page.route(`**/api/owner/psn-accounts/${ACCOUNT}/app-link/notice`, (r) => r.fulfill({ json: NOTICE }));
  await page.route(`**/api/owner/psn-accounts/${ACCOUNT}/app-link/start`, async (r) => {
    startCalls += 1;
    await new Promise((resolve) => setTimeout(resolve, 1400));
    await r.fulfill({ json: { authorization: 'T'.repeat(40), expires_at: new Date(Date.now() + 120_000).toISOString() } });
  });
  await page.route(`**/api/owner/psn-accounts/${ACCOUNT}/app-link/state*`, (r) => r.fulfill({ json: { revision: 1, notice: NOTICE } }));
  await page.route(`**/api/owner/psn-accounts/${ACCOUNT}/app-link/identify`, (r) =>
    r.fulfill({ json: { account_id: '1', online_id: 'DonoPS5', revision: 1, identity_proof: 'p'.repeat(64), notice: NOTICE } }));
  await page.route('**/api/owner/payout-destination', async (r) => {
    if (r.request().method() === 'PUT') {
      pixPuts += 1;
      await new Promise((resolve) => setTimeout(resolve, 1200));
      return r.fulfill({ json: { kind: 'pix', masked: '***99', updated_at: '2026-12-28T00:00:00Z' } });
    }
    return r.fulfill({ json: null });
  });

  await page.goto('/proprietario#cadastro');
  // Sem Pix configurado, o aviso do recebimento abre ao entrar em Cadastro; fechar mantém na lista.
  const payoutModal = page.getByRole('dialog', { name: 'Configure o recebimento primeiro' });
  await expect(payoutModal).toBeVisible();
  await payoutModal.getByRole('button', { name: 'Fechar', exact: true }).click();
  await expect(payoutModal).toBeHidden();
  await continueOwnerRegistration(page);
  // Abre o assistente PSN -> etapa PlayStation App -> Vincular PlayStation App -> passo senha
  await page.getByRole('button', { name: /Ações da conta Conta Teste/ }).click();
  await page.getByRole('menuitem', { name: /Ver vínculo|Continuar vínculo|Vincular conta/ }).click();
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  const wiz = page.getByRole('dialog', { name: /Vincular PlayStation App ·/ });
  await wiz.getByRole('button', { name: 'Começar agora' }).click();
  await wiz.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await wiz.getByRole('button', { name: 'Continuar' }).click();
  await wiz.getByLabel('Código de acesso (NPSSO)').fill('npsso-teste-586');
  await wiz.getByRole('button', { name: 'Continuar' }).click();
  await wiz.getByLabel('Sua senha').fill('SenhaTeste123!');

  const confirmPw = wiz.getByRole('button', { name: /Confirmar e consultar a conta|Verificando/ });
  await sameFrame(confirmPw);
  await page.waitForTimeout(550);
  await expect(confirmPw).toHaveAttribute('aria-busy', 'true');
  await expect(confirmPw).toBeDisabled();
  await expect(page.getByRole('dialog', { name: 'PlayStation App', exact: true })).toBeVisible();
  if (SCREENSHOT_DIR && fs.existsSync(SCREENSHOT_DIR)) {
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'card-586-loading-senha.png') });
  }
  await expect(page.getByText('DonoPS5')).toBeVisible({ timeout: 10_000 });
  expect(startCalls).toBe(1);

  // Fecha o assistente e testa PayoutForm (verificação de senha ao salvar Pix) na aba Detectar jogo
  await wiz.getByRole('button', { name: 'Fechar', exact: true }).click();
  await page.getByRole('dialog', { name: /Vínculo da conta/ }).getByRole('button', { name: 'Fechar', exact: true }).click();
  await tab(page, 'Detectar jogo').click();
  await page.getByRole('button', { name: 'Cadastrar Pix' }).click();
  const pixDialog = page.getByRole('dialog', { name: 'Cadastrar chave Pix' });
  await pixDialog.getByRole('textbox', { name: 'Chave Pix' }).fill('12345678909');
  await pixDialog.getByLabel('Senha atual').fill('SenhaTeste123!');
  const savePix = pixDialog.getByRole('button', { name: /Salvar chave Pix|Salvando/ });
  await sameFrame(savePix);
  await page.waitForTimeout(500);
  await expect(savePix).toHaveAttribute('aria-busy', 'true');
  await expect(savePix).toBeDisabled();
  await expect(savePix.locator('[data-spinner]')).toBeVisible();
  await expect(pixDialog).toBeHidden({ timeout: 10_000 });
  expect(pixPuts).toBe(1);
});

test('Item 2B: jogos vinculados exibe loading ao carregar, gira e bloqueia clique duplo em Adicionar período e Salvar e continuar', async ({ page }) => {
  let windowPosts = 0;
  let reviewGets = 0;
  let initialGamesReleased = false;
  let releaseInitialGames = () => {};
  const initialGamesGate = new Promise<void>((resolve) => {
    releaseInitialGames = () => {
      initialGamesReleased = true;
      resolve();
    };
  });
  const start = futureDay(2);
  const end = futureDay(4);
  let hasAssignment = false;

  await mock(page, { draftStep: 3, setup: { connection: true, psn: true, games: true } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/games`, async (route) => {
    if (route.request().method() === 'POST') {
      windowPosts += 1;
      hasAssignment = true;
      await new Promise((resolve) => setTimeout(resolve, 1200));
      return route.fulfill({ json: { id: 'w1' } });
    }
    // Segura TODAS as chamadas iniciais de GET /games (inclusive 2ª chamada em StrictMode/dev) até liberar o gate.
    if (!initialGamesReleased) {
      await initialGamesGate;
    }
    return route.fulfill({
      json: {
        games: [],
        assignments: hasAssignment ? [{ id: 'w1', title: 'Astro Bot', starts_at: start.iso('13'), ends_at: end.iso('13'), status: 'active', game_status: 'published' }] : [],
        drafts: [],
        owned_games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }],
        inventory: {
          result: 'success',
          psn_account_id: ACCOUNT,
          captured_at: new Date().toISOString(),
          expires_at: new Date(Date.now() + 300_000).toISOString(),
          games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }],
          pending: [],
        },
      },
    });
  });
  let slowReview = false;
  await page.route(`**/api/owner/consoles/${CONSOLE}/review`, async (route) => {
    if (slowReview) {
      reviewGets += 1;
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    await route.fulfill({
      json: {
        status: 'draft', missing: [], pending: {}, pending_windows: [],
        setup: { connection: true, psn: true, games: true, price: false, availability: false },
        step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: true, can_continue: true },
      },
    });
  });

  await open(page);
  // Loading inicial enquanto GET /games não responde
  await expect(page.locator('#jogos').getByRole('status')).toContainText('Carregando');
  releaseInitialGames();
  await expect(page.getByRole('heading', { name: 'Jogos', exact: true })).toBeVisible();

  // Adicionar período do jogo: clique duplo no mesmo frame -> 1 POST + spinner
  await page.getByRole('combobox', { name: /^Jogo/ }).selectOption('g1');
  await page.getByRole('group', { name: 'Disponível de' }).locator('input[placeholder]').fill(start.br);
  await page.getByLabel('Hora · Disponível de').fill('10:00');
  await page.getByRole('group', { name: 'Até' }).locator('input[placeholder]').fill(end.br);
  await page.getByLabel('Hora · Até').fill('10:00');
  const addWindow = page.getByRole('button', { name: /Adicionar período do jogo|Adicionando/ });
  await expect(addWindow).toBeEnabled();
  await sameFrame(addWindow);
  await page.waitForTimeout(550);
  await expect(addWindow).toHaveAttribute('aria-busy', 'true');
  await expect(addWindow).toBeDisabled();
  await expect(addWindow.locator('[data-spinner]')).toBeVisible();
  if (SCREENSHOT_DIR && fs.existsSync(SCREENSHOT_DIR)) {
    await addWindow.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'card-586-loading-jogos.png') });
  }
  await expect(page.getByText('Período adicionado.')).toBeVisible({ timeout: 10_000 });
  expect(windowPosts).toBe(1);

  // Salvar e continuar: BusyButton + clique duplo no mesmo frame -> 1 GET /review na validação
  slowReview = true;
  const saveContinue = page.locator('#jogos').getByRole('button', { name: /Salvar e continuar|Conferindo/ });
  await expect(saveContinue).toBeEnabled();
  await sameFrame(saveContinue);
  await page.waitForTimeout(550);
  await expect(saveContinue).toHaveAttribute('aria-busy', 'true');
  await expect(saveContinue).toBeDisabled();
  await expect(saveContinue.locator('[data-spinner]')).toBeVisible();
  expect(reviewGets).toBe(1);
  await expect(page.getByRole('heading', { name: /5\. Preço/ })).toBeVisible({ timeout: 10_000 });
});

test('Itens 3 e 4: Detectar jogo exige Entendi próprio e reinicia ao alterar jogo detectado ou adicionar novo jogo', async ({ page }) => {
  type GameItem = {
    game_id: string; title: string; slug: string; steps: string[]; images: Record<string, unknown>;
    updated_at: string | null; title_id: string | null; title_name: string | null;
    settle_seconds: number | null; evidence_png: string | null; detected_at: string | null;
  };
  const gamesList: GameItem[] = [
    { game_id: 'g1', title: 'Astro Bot', slug: 'astro-bot', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null },
    { game_id: 'g2', title: 'Gran Turismo 7', slug: 'gt7', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null },
  ];
  const start = futureDay(2);
  const end = futureDay(4);
  const assignments = [
    { id: 'a1', title: 'Astro Bot', starts_at: start.iso('13'), ends_at: end.iso('13'), status: 'active', game_status: 'published' },
  ];

  await mock(page, {
    draftStep: 8,
    review: {
      status: 'approved',
      approved_at: '2026-12-01T00:00:00Z',
      is_published: false,
      tests_validated: true,
      pending_windows: [],
      network: { passed: true },
      detections: { total: 2, missing: 2, unsent: 0, submitted: 0, approved: 0 },
      setup: { connection: true, psn: true, games: true, price: true, availability: true },
    },
  });
  await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, (r) =>
    r.fulfill({ json: { run: null, validation: { validated_at: '2026-12-02T00:00:00Z' } } }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts`, (r) =>
    r.fulfill({ json: { console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' }, games: gamesList, agent_ready: true, buttons: [], psn_online_id: 'dono_ps5' } }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts/*/detect`, (r) =>
    r.fulfill({ json: { ok: true, message: 'Jogo encontrado', state: 'done', data: { title_id: 'PPSA01234', title_name: 'Astro Bot', path: 'menu' } } }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts/*/title`, async (r) => {
    const gameId = r.request().url().split('/').slice(-2, -1)[0];
    const body = r.request().postDataJSON() as { title_id: string; title_name?: string; from_detection?: boolean };
    const target = gamesList.find((g) => g.game_id === gameId);
    if (target) {
      target.title_id = body.title_id;
      target.title_name = body.title_name || target.title;
      target.detected_at = body.from_detection ? new Date().toISOString() : target.detected_at;
      target.updated_at = new Date().toISOString();
    }
    await r.fulfill({ json: { ok: true } });
  });
  await page.route(`**/api/owner/consoles/${CONSOLE}/games`, async (r) => {
    if (r.request().method() === 'POST') {
      assignments.push({ id: 'a3', title: 'Spider-Man 2', starts_at: start.iso('14'), ends_at: end.iso('14'), status: 'active', game_status: 'published' });
      gamesList.push({ game_id: 'g3', title: 'Spider-Man 2', slug: 'sm2', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null });
      return r.fulfill({ json: { id: 'a3' } });
    }
    return r.fulfill({
      json: {
        games: [],
        assignments,
        drafts: [],
        owned_games: [
          { id: 'g1', title: 'Astro Bot', status: 'published' },
          { id: 'g3', title: 'Spider-Man 2', status: 'published' },
        ],
        inventory: {
          result: 'success', psn_account_id: ACCOUNT, captured_at: new Date().toISOString(),
          expires_at: new Date(Date.now() + 300_000).toISOString(),
          games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }, { id: 'g3', title: 'Spider-Man 2', status: 'published' }],
          pending: [],
        },
      },
    });
  });

  await open(page);
  // 1) Confirma "Entendi, testar a conexão" na etapa 9
  await tab(page, 'Teste de conexão com o console').click();
  await expect(page.getByRole('heading', { name: /9\. Teste de conexão com o console/ })).toBeVisible();
  await confirmGuide(page, 'Como deixar seu console para o teste', 'Entendi, testar a conexão');
  await expect(page.getByRole('button', { name: /Testar de novo|Aplicar configuração e testar/ })).toBeEnabled();

  // 2) Vai para etapa 10 (Detectar jogo) -> DEVE começar bloqueado (Item 3, texto existente)
  await tab(page, 'Detectar jogo').click();
  await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
  const astroCard = page.locator('.launch-opening').filter({ hasText: 'Astro Bot' });
  const gtCard = page.locator('.launch-opening').filter({ hasText: 'Gran Turismo 7' });
  await expect(astroCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();
  await expect(gtCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

  // 3) Confirma "Entendi, reconhecer jogos" -> libera
  await confirmGuide(page, 'Como deixar o console', 'Entendi, reconhecer jogos');
  await expect(page.getByText('Confirmado: você sabe como deixar o console. Pode reconhecer os jogos.')).toBeVisible();
  await expect(astroCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeEnabled();
  await expect(gtCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeEnabled();

  // 4) Reconhece e salva Astro Bot -> liberação REINICIA (não persiste para GT7 nem para Astro Bot!)
  await astroCard.getByRole('button', { name: 'Reconhecer jogo' }).click();
  const progress = page.getByRole('dialog', { name: 'Reconhecer jogo' });
  await progress.getByRole('button', { name: 'Sim, salvar' }).click();
  await expect(progress.getByText('Jogo reconhecido', { exact: true })).toBeVisible();
  // O botão Fechar da janela aberta continua habilitado mesmo após o fieldset reiniciar para bloqueado
  const closeProgress = progress.getByRole('button', { name: 'Fechar', exact: true });
  await expect(closeProgress).toBeEnabled();
  await closeProgress.click();
  await expect(progress).toBeHidden();

  await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
  await expect(astroCard.getByRole('button', { name: 'Reconhecer de novo' })).toBeDisabled();
  await expect(gtCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

  // 5) Reconfirma "Entendi" e altera código manualmente -> liberação REINICIA novamente
  await confirmGuide(page, 'Como deixar o console', 'Entendi, reconhecer jogos');
  await astroCard.getByRole('switch', { name: /Informar o código do jogo manualmente/ }).check();
  await astroCard.getByLabel(/Código do jogo/).fill('PPSA99999');
  await astroCard.getByRole('button', { name: 'Salvar código' }).click();
  await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
  await expect(gtCard.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

  // 6) Reconfirma "Entendi", vai para Jogos vinculados, adiciona novo jogo (Spider-Man 2) e volta -> liberação REINICIA!
  await confirmGuide(page, 'Como deixar o console', 'Entendi, reconhecer jogos');
  await expect(page.getByText('Confirmado: você sabe como deixar o console. Pode reconhecer os jogos.')).toBeVisible();
  await expect(page.locator('fieldset.launch-games')).not.toHaveAttribute('disabled', '');
  await tab(page, 'Jogos vinculados').click();
  await page.getByRole('combobox', { name: /^Jogo/ }).selectOption('g3');
  await page.getByRole('group', { name: 'Disponível de' }).locator('input[placeholder]').fill(start.br);
  await page.getByLabel('Hora · Disponível de').fill('11:00');
  await page.getByRole('group', { name: 'Até' }).locator('input[placeholder]').fill(end.br);
  await page.getByLabel('Hora · Até').fill('11:00');
  await page.getByRole('button', { name: 'Adicionar período do jogo' }).click();
  await expect(page.getByText('Período adicionado.')).toBeVisible();
  await tab(page, 'Detectar jogo').click();
  await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
  await expect(page.locator('fieldset.launch-games')).toHaveAttribute('disabled', '');
  await expect(page.locator('.launch-opening').filter({ hasText: 'Spider-Man 2' }).getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

  // 7) Confirma "Entendi" e recarrega a página (page.reload): confirmação NÃO persiste em localStorage
  await confirmGuide(page, 'Como deixar o console', 'Entendi, reconhecer jogos');
  await expect(page.locator('fieldset.launch-games')).not.toHaveAttribute('disabled', '');
  await page.reload();
  await page.getByRole('button', { name: /Ações de Console Teste/ }).click();
  await page.getByRole('menuitem', { name: 'Continuar cadastro' }).click();
  await tab(page, 'Detectar jogo').click();
  await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
  await expect(page.locator('fieldset.launch-games')).toHaveAttribute('disabled', '');
  await expect(page.locator('.launch-opening').filter({ hasText: 'Spider-Man 2' }).getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();
});

const VIEWPORTS: { name: string; width: number; height: number; mobile: boolean }[] = [
  { name: '360', width: 360, height: 800, mobile: true },
  { name: '390', width: 390, height: 844, mobile: true },
  { name: '414', width: 414, height: 896, mobile: true },
  { name: '844x390', width: 844, height: 390, mobile: true },
  { name: '820', width: 820, height: 1180, mobile: false },
  { name: '1440', width: 1440, height: 900, mobile: false },
];

for (const vp of VIEWPORTS) {
  test(`Layout, elementFromPoint e alvos em ${vp.name} (${vp.width}x${vp.height})`, async ({ page }) => {
    const start = futureDay(2);
    const end = futureDay(4);
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await mock(page, {
      draftStep: 1,
      review: {
        status: 'approved',
        approved_at: '2026-12-01T00:00:00Z',
        is_published: false,
        tests_validated: true,
        pending_windows: [],
        network: { passed: true },
        detections: { total: 1, missing: 1, unsent: 0, submitted: 0, approved: 0 },
        setup: { connection: true, psn: true, games: true, price: true, availability: true },
      },
    });
    await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, (r) =>
      r.fulfill({ json: { run: null, validation: { validated_at: '2026-12-02T00:00:00Z' } } }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/launch-scripts`, (r) =>
      r.fulfill({
        json: {
          console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' },
          games: [{ game_id: 'g1', title: 'Astro Bot', slug: 'astro-bot', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null }],
          agent_ready: true, buttons: [], psn_online_id: 'dono_ps5',
        },
      }));
    await page.route(`**/api/owner/consoles/${CONSOLE}/games`, (r) =>
      r.fulfill({
        json: {
          games: [],
          assignments: [{ id: 'a1', title: 'Astro Bot', starts_at: start.iso('13'), ends_at: end.iso('13'), status: 'active', game_status: 'published' }],
          drafts: [], owned_games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }],
          inventory: {
            result: 'success', psn_account_id: ACCOUNT, captured_at: new Date().toISOString(),
            expires_at: new Date(Date.now() + 300_000).toISOString(),
            games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }], pending: [],
          },
        },
      }));

    await open(page);
    const nav = vp.width < 900
      ? page.getByRole('navigation', { name: 'Progresso do cadastro' })
      : page.getByRole('navigation', { name: 'Etapas do cadastro' });

    // Etapa 2: Configurações de uso -> "Novo cadastro" roxo + elementFromPoint + alvo >= 44px no mobile/paisagem
    const psnNew = page.locator('#psn').getByRole('button', { name: 'Novo cadastro' });
    await expect(psnNew).toBeVisible();
    await expect(psnNew).toHaveClass(/\bbtn primary\b/);
    await checkHitTarget(psnNew, `Novo cadastro PSN (${vp.name})`, vp.mobile);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    // Captura em Configurações de uso (mostra botão Novo cadastro roxo)
    if (SCREENSHOT_DIR && fs.existsSync(SCREENSHOT_DIR)) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, `card-586-${vp.name}.png`), fullPage: true });
    }

    // Etapa 4: Jogos vinculados -> Novo cadastro, Atualizar lista, Salvar e continuar
    await nav.getByRole('button', { name: 'Jogos vinculados' }).click();
    await expect(page.getByRole('heading', { name: 'Jogos', exact: true })).toBeVisible();
    await checkHitTarget(page.locator('#jogos').getByRole('button', { name: 'Novo cadastro' }), `Novo cadastro Jogos (${vp.name})`, vp.mobile);
    await checkHitTarget(page.locator('#jogos').getByRole('button', { name: 'Atualizar lista' }), `Atualizar lista (${vp.name})`, vp.mobile);
    await checkHitTarget(page.locator('#jogos').getByRole('button', { name: 'Salvar e continuar' }), `Salvar e continuar (${vp.name})`, vp.mobile);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    // Etapa 10: Detectar jogo -> bloqueado inicialmente, botão "Como deixar o console" clicável e >= 44px no mobile/paisagem
    await nav.getByRole('button', { name: 'Detectar jogo' }).click();
    await expect(page.getByText('Reconhecimento bloqueado até você confirmar como o console deve ficar.')).toBeVisible();
    if (SCREENSHOT_DIR && fs.existsSync(SCREENSHOT_DIR) && (vp.name === '390' || vp.name === '1440')) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, `card-586-detectar-bloqueado-${vp.name}.png`), fullPage: true });
    }
    await checkHitTarget(page.getByRole('button', { name: 'Como deixar o console' }), `Como deixar o console (${vp.name})`, vp.mobile);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}
