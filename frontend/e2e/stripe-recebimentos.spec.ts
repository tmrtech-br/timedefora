import path from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const CAPTURES_DIR = process.env.CARD597_CAPTURES_DIR || 'test-results';
const capturePath = (name: string) => path.join(CAPTURES_DIR, name);

const ownerSession = {
  authenticated: true,
  user: {
    id: 'dono',
    username: 'dono',
    roles: ['client', 'owner'],
    has_password: true,
    email_verified: true,
    mfa_enabled: false,
    mfa_verified: false,
    permission_overrides: {},
  },
};

const streamerSession = {
  authenticated: true,
  user: {
    id: 'streamer',
    username: 'streamer_teste',
    roles: ['client'],
    has_password: true,
    email_verified: true,
    mfa_enabled: false,
    mfa_verified: false,
    permission_overrides: {},
  },
};

type State = {
  enabled: boolean;
  status: 'pending' | 'restricted' | 'active';
  pix?: { kind: 'pix'; masked: string; updated_at: string } | null;
  links: number;
  synced: string[];
  codes?: number;
  sent?: string[];
  linkDelayMs?: number;
  syncDelayMs?: number;
  syncResults?: State['status'][];
  failCodeStatus?: number;
  failCodeBody?: Record<string, unknown>;
  failLinkStatus?: number;
  failLinkBody?: Record<string, unknown>;
  networkFailLink?: boolean;
  statement?: object;
  details?: object;
  detailsStatus?: number;
  detailsDelayMs?: number;
  statementStatus?: number;
  syncFails?: number;
  syncHang?: boolean;
  syncLimited?: boolean;
};

async function open(page: Page, state: State, targetPath = '/recebimentos', session = ownerSession) {
  await installMockApi(page, session, async ({ route, path: api }) => {
    const view = { enabled: state.enabled, status: state.enabled ? state.status : null };
    if (api === '/api/owner/program-terms') {
      await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
      return true;
    }
    if (api === '/api/owner/consoles' || api === '/api/owner/psn-accounts' || api === '/api/owner/payouts') {
      await route.fulfill({ json: [] });
      return true;
    }
    if (api === '/api/owner/payout-destination') {
      await route.fulfill({ json: state.pix === undefined ? { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' } : state.pix });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: view });
      return true;
    }
    if (api === '/api/me/stripe-statement') {
      await route.fulfill({ status: state.statementStatus ?? 200, json: state.statement ?? { batches: [], last_batch_slot: null, transfers: [], recoveries: [] } });
      return true;
    }
    if (api === '/api/me/stripe-account/details') {
      if (state.detailsDelayMs) await new Promise((r) => setTimeout(r, state.detailsDelayMs));
      await route.fulfill({ status: state.detailsStatus ?? 200, json: state.details ?? { has_account: false } });
      return true;
    }
    if (api === '/api/me/stripe-account/sync') {
      if (state.syncHang) {   // a resposta nunca chega
        state.synced.push('presa');
        return true;
      }
      if (state.syncLimited) {
        state.synced.push('limite');
        await route.fulfill({ status: 429, json: { code: 'rate_limited', detail: 'Muitas tentativas.', retry_after: 300 } });
        return true;
      }
      if (state.syncFails) {
        state.syncFails -= 1;
        state.synced.push('falha');
        await route.fulfill({ status: 502, json: { code: 'stripe_unreachable', detail: 'Não foi possível contatar o Stripe.' } });
        return true;
      }
      state.synced.push(route.request().url().split('?')[1] ?? '');
      if (state.syncDelayMs) await new Promise((r) => setTimeout(r, state.syncDelayMs));
      state.status = state.syncResults?.shift() ?? 'active';
      await route.fulfill({ json: { enabled: true, status: state.status } });
      return true;
    }
    if (api === '/api/me/stripe-account/code') {
      state.codes = (state.codes ?? 0) + 1;
      if (state.failCodeStatus) {
        const status = state.failCodeStatus;
        const body = state.failCodeBody ?? { code: 'rate_limited', detail: 'Muitas tentativas', retry_after: 120 };
        state.failCodeStatus = undefined;
        await route.fulfill({ status, json: body });
        return true;
      }
      await route.fulfill({ json: { message: 'ok' } });
      return true;
    }
    if (api === '/api/me/stripe-account/link') {
      if (state.networkFailLink) {
        state.networkFailLink = false;
        await route.abort('failed');
        return true;
      }
      if (state.linkDelayMs) {
        await new Promise((r) => setTimeout(r, state.linkDelayMs));
      }
      (state.sent ??= []).push(route.request().postDataJSON().code);
      if (state.failLinkStatus) {
        const status = state.failLinkStatus;
        const body = state.failLinkBody ?? { code: 'invalid_confirmation', detail: 'Código inválido' };
        state.failLinkStatus = undefined;
        await route.fulfill({ status, json: body });
        return true;
      }
      state.links += 1;
      await route.fulfill({ json: { url: '/recebimentos?stripe=aberto' } });
      return true;
    }
    return false;
  });
  await page.goto(targetPath);
}

const pixHeader = (page: Page) => page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ });
const stripeHeader = (page: Page) => page.getByRole('button', { name: /^Conta Stripe de teste/ });

const extrato = (page: Page) => page.getByRole('button', { name: /^Extrato Stripe de teste/ });
const batch = { slot: '2026-12-28T13:00:00Z', calculated: false, sent_cents: 300, offset_cents: 50, held_cents: 100, sales_count: 1,
  reasons: ['Conta no Stripe ainda não está ativa.'] };

test('extrato acessível: retido com motivo, dívida e venda, em 1280, 1024 e 390', async ({ page }) => {
  const state: State = { enabled: true, status: 'active', links: 0, synced: [], statement: {
    batches: [batch, { ...batch, slot: '2026-12-21T13:00:00Z', calculated: true, reasons: [] }],
    last_batch_slot: batch.slot,
    transfers: [
      { created_at: batch.slot, sold_at: '2026-12-15T18:00:00Z', slot: batch.slot, batch_open: false, amount_cents: 300, offset_cents: 50 },
      { created_at: batch.slot, sold_at: '2026-12-16T18:00:00Z', slot: batch.slot, batch_open: true, amount_cents: 100, offset_cents: 0 },
    ],
    truncated: { batches: true, transfers: false, recoveries: false },
    recoveries: [
      { created_at: batch.slot, status: 'debt', amount_cents: 200, open_cents: 150 },
      { created_at: batch.slot, status: 'debt', amount_cents: 70, open_cents: 0 },
    ],
  } };
  await open(page, state, '/recebimentos', streamerSession);
  const trigger = extrato(page);
  await trigger.focus();
  await page.keyboard.press('Enter');
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const panel = page.locator('#extrato-painel');
  await expect(panel).toContainText('Retido: R$ 1,00');
  await expect(panel).toContainText('Conta no Stripe ainda não está ativa.');
  await expect(panel).toContainText('valores calculados agora');
  await expect(panel).toContainText('Venda de');
  await expect(panel).toContainText('(repasse em andamento)');
  await expect(panel).toContainText('Mostrando os repasses: 2 registros mais recentes.');
  await expect(panel).toContainText('falta abater R$ 1,50');
  await expect(panel).toContainText('já quitada');
  await expect(panel).not.toContainText('No último repasse semanal');
  for (const [width, height] of [[1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`extrato-${width}.png`), fullPage: true });
  }
  await trigger.focus();
  await page.keyboard.press('Space');
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
});

test('extrato: sem repasse ainda e último repasse sem valores', async ({ page }) => {
  const state: State = { enabled: true, status: 'active', links: 0, synced: [] };
  await open(page, state, '/recebimentos', streamerSession);
  await extrato(page).click();
  const panel = page.locator('#extrato-painel');
  await expect(panel).toContainText('Ainda não houve repasse semanal.');
  await expect(panel).toContainText('Nenhuma transferência registrada.');
  await expect(panel).toContainText('Nenhuma devolução ou dívida.');

  state.statement = { batches: [], last_batch_slot: batch.slot, transfers: [], recoveries: [] };
  await extrato(page).click();
  await extrato(page).click();
  await expect(panel).toContainText('não houve valores seus');
});

test('extrato: equipe sem Financeiro recebe texto neutro, sem botão de tentar de novo', async ({ page }) => {
  const state: State = { enabled: true, status: 'active', links: 0, synced: [], statementStatus: 403, statement: { code: 'forbidden' } };
  await open(page, state, '/recebimentos', streamerSession);
  await extrato(page).click();
  const panel = page.locator('#extrato-painel');
  await expect(panel).toContainText('Disponível só para o Financeiro.');
  await expect(panel.getByRole('button', { name: 'Tentar novamente' })).toHaveCount(0);
});

const details = { has_account: true, status: 'active', name: 'Pessoa de Teste', email: 'pe***@exemplo.com',
  created_at: '2026-12-20T12:00:00Z', bank: { name: 'Banco de Teste', last4: '6789' }, next_payout_at: '2027-01-04T13:00:00Z',
  stripe_failed: false, activated_at: '2026-12-22T12:00:00Z' };

test('dados do cadastro: mascarados, com dado indisponível e falha do Stripe', async ({ page }) => {
  const state: State = { enabled: true, status: 'active', links: 0, synced: [], details, detailsDelayMs: 800 };
  await open(page, state, '/recebimentos', streamerSession);
  await stripeHeader(page).click();
  await expect(page.getByText('Carregando dados do cadastro...')).toBeVisible();
  const list = page.getByLabel('Dados do cadastro no Stripe');
  await expect(list).toContainText('Pessoa de Teste');
  await expect(list).toContainText('pe***@exemplo.com');
  await expect(list).toContainText('Banco de Teste, final ****6789');
  await expect(list).toContainText('Próximo repasse previsto');
  await expect(list).toContainText('Conta ativa desde');
  for (const [width, height] of [[1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`dados-cadastro-${width}.png`), fullPage: true });
  }

  state.details = { ...details, name: null, email: null, created_at: null, bank: null, stripe_failed: true };
  await stripeHeader(page).click();
  await stripeHeader(page).click();
  await expect(page.locator('#stripe-painel')).toContainText('O Stripe não respondeu agora');
  await expect(list).not.toContainText('Banco');
  await expect(list).toContainText('Situação');
});

test('dados do cadastro: equipe sem Financeiro não vê nada', async ({ page }) => {
  const state: State = { enabled: true, status: 'active', links: 0, synced: [], detailsStatus: 403, details: { code: 'forbidden' } };
  await open(page, state, '/recebimentos', streamerSession);
  await stripeHeader(page).click();
  await expect(page.locator('#stripe-painel')).toContainText('Cadastro concluído');
  await expect(page.getByText('Dados do cadastro no Stripe')).toHaveCount(0);
});

/** A ação fica a no máximo um espaço do último bloco e encosta no fim do cartão (só o respiro interno). */
async function expectActionFollowsContent(card: Locator, action: Locator, lastBlockText: string) {
  const [outer, button, block] = [
    (await card.boundingBox())!,
    (await action.boundingBox())!,
    (await card.getByText(lastBlockText).locator('xpath=ancestor-or-self::div[1]').boundingBox())!,
  ];
  expect(button.y - (block.y + block.height)).toBeLessThan(16);
  expect(outer.y + outer.height - (button.y + button.height)).toBeLessThan(32);
}

test('Portal do proprietário > Configurações de recebimento: coluna única em acordeão, um cartão por vez', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [] };
  await open(page, state, '/proprietario#recebimento');
  await page.setViewportSize({ width: 1440, height: 900 });

  await expect(page.getByRole('heading', { name: 'Configurações de recebimento' })).toBeVisible();
  await expect(page.getByText(/Passo 1 concluído \(Pix ••••09\)/)).toBeVisible();
  const pixCard = page.getByRole('region', { name: 'Pix para receber aluguel (proprietário)' });
  const stripeCard = page.getByRole('region', { name: 'Conta Stripe de teste' });
  await expect(page.getByText(/Seus repasses ficam no fim do Resumo/)).toHaveCount(0);
  await expect(page.getByText(/Para publicar, mantenha uma chave Pix válida/)).toHaveCount(0);
  await expect(page.getByRole('region', { name: /^Meus repasses/ })).toHaveCount(0);
  const box = async (l: typeof pixCard) => (await l.boundingBox())!;

  // Abre retraído, com o status legível no cabeçalho.
  await expect(pixHeader(page)).toContainText('Cadastrada');
  await expect(stripeHeader(page)).toContainText('Pendente');
  for (const header of [pixHeader(page), stripeHeader(page)]) {
    await expect(header).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator(`#${await header.getAttribute('aria-controls')}`)).toBeHidden();
  }
  for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    const [top, bottom] = [await box(pixCard), await box(stripeCard)];
    expect(bottom.y).toBeGreaterThan(top.y + top.height - 1);
    expect(Math.abs(top.width - bottom.width)).toBeLessThan(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`proprietario-fechado-${width}.png`), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // Teclado: Enter e Espaço abrem e fecham, com foco visível.
  await pixHeader(page).focus();
  await page.keyboard.press('Enter');
  await expect(pixHeader(page)).toHaveAttribute('aria-expanded', 'true');
  expect(await pixHeader(page).evaluate((el) => getComputedStyle(el).outlineStyle)).toBe('solid');
  await page.keyboard.press('Space');
  await expect(pixHeader(page)).toHaveAttribute('aria-expanded', 'false');
  await page.keyboard.press('Space');

  await expect(pixCard).toContainText('Segurança da chave Pix');
  await expect(pixCard).toContainText('nunca substitui o Pix');
  const toggle = page.getByRole('button', { name: 'Alterar chave Pix' });
  await expectActionFollowsContent(pixCard, toggle, 'nunca substitui o Pix');

  // Abrir um fecha o outro.
  await stripeHeader(page).click();
  await expect(pixHeader(page)).toHaveAttribute('aria-expanded', 'false');
  await expect(toggle).toBeHidden();
  await expectActionFollowsContent(stripeCard, page.getByRole('button', { name: 'Completar cadastro no Stripe' }), 'Requisitos do cadastro no Stripe');
  await expect(stripeCard).toContainText('a chave Pix continua obrigatória');
  await expect(stripeCard).toContainText('nenhuma transferência de dinheiro real');
  for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`proprietario-stripe-${width}.png`), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // O que foi digitado continua lá depois de alternar os cartões.
  await pixHeader(page).click();
  await toggle.click();
  const key = page.getByRole('textbox', { name: /^Chave Pix/ });
  await key.fill('123.456.789-09');
  // Com o formulário, "Cancelar" fica junto de "Salvar chave Pix".
  const save = await box(page.getByRole('button', { name: 'Salvar chave Pix' }));
  const close = await box(page.getByRole('button', { name: 'Cancelar' }));
  expect(Math.abs(close.y - save.y)).toBeLessThan(24);
  for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`proprietario-pix-${width}.png`), fullPage: true });
  }
  await stripeHeader(page).click();
  await expect(key).toBeHidden();
  await pixHeader(page).click();
  await expect(key).toHaveValue('123.456.789-09');
});

test('/recebimentos: campo 8 dígitos MFA, toasts padrão, erro/limite/rede e botão não reabilita nem duplica link', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [] };
  await open(page, state, '/recebimentos');

  await stripeHeader(page).click();
  const startBtn = page.getByRole('button', { name: 'Completar cadastro no Stripe' });

  for (const [width, height] of [[1440, 900], [1024, 768], [820, 1180], [844, 390], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await expect(startBtn).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (width <= 844) expect((await startBtn.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    await page.screenshot({ path: capturePath(`recebimentos-${width}x${height}.png`), fullPage: true });
  }

  await page.setViewportSize({ width: 1440, height: 900 });
  await startBtn.click();

  // Toast de código enviado + 8 quadrados separados estilo MFA com foco no dígito 1.
  await expect(page.locator('.toaster .toast')).toContainText('Código enviado para o seu e-mail');
  const boxes = page.locator('[role="group"] input[inputmode="numeric"]');
  await expect(boxes).toHaveCount(8);
  await expect(boxes.nth(0)).toHaveAttribute('autocomplete', 'one-time-code');
  await expect(boxes.nth(0)).toBeFocused();
  expect(state.links).toBe(0);

  // Botão reenviar entra em contagem regressiva.
  const resendBtn = page.getByRole('button', { name: /Reenviar em/ });
  await expect(resendBtn).toBeDisabled();

  // Colar 8 dígitos com traço preenche todos os quadrados.
  await boxes.nth(0).evaluate((el) => {
    const dt = new DataTransfer();
    dt.setData('text/plain', '1234-5678');
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
  });
  for (let i = 0; i < 8; i++) {
    await expect(boxes.nth(i)).toHaveValue('12345678'[i]);
  }

  // Backspace apaga e volta.
  await boxes.nth(7).focus();
  await page.keyboard.press('Backspace');
  await expect(boxes.nth(7)).toHaveValue('');
  await page.keyboard.type('8');
  await expect(boxes.nth(7)).toHaveValue('8');

  // Capturas da tela de código nos 4 tamanhos.
  for (const [width, height] of [[1440, 900], [1024, 768], [820, 1180], [844, 390], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`recebimentos-codigo-${width}x${height}.png`), fullPage: true });
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  const openBtn = page.getByRole('button', { name: 'Abrir o cadastro no Stripe' });
  const dialog = page.getByRole('dialog', { name: 'Abrir o cadastro no Stripe' });
  const confirmOpen = async () => { await openBtn.click(); await dialog.getByRole('button', { name: 'Continuar' }).click(); };

  // Antes de navegar, confirmação; Cancelar (ou Esc) não envia nada.
  await openBtn.click();
  await expect(dialog).toContainText('Você será redirecionado para o Stripe para concluir o cadastro. Ao terminar, você volta automaticamente para esta tela.');
  await expect(dialog.getByRole('button', { name: 'Cancelar' })).toBeFocused();
  await page.screenshot({ path: capturePath('recebimentos-confirmacao-1440.png') });
  await dialog.getByRole('button', { name: 'Cancelar' }).click();
  await expect(dialog).toHaveCount(0);
  await openBtn.click();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(state.sent).toBeUndefined();

  // 1) Código inválido (403) -> toast padrão + reabilita botão.
  state.failLinkStatus = 403;
  state.failLinkBody = { code: 'invalid_confirmation', detail: 'Código inválido ou vencido.' };
  await confirmOpen();
  await expect(page.locator('.toaster .toast.error')).toContainText('Código inválido ou vencido');
  await expect(openBtn).toBeEnabled();

  // 2) Erro de rede -> toast padrão + reabilita botão.
  state.networkFailLink = true;
  await confirmOpen();
  await expect(page.locator('.toaster .toast.error')).toContainText('Sem conexão com o servidor');
  await expect(openBtn).toBeEnabled();

  // 3) Limite de tentativas (429 com retry_after) -> toast padrão + contagem regressiva respeita servidor.
  state.failLinkStatus = 429;
  state.failLinkBody = { code: 'rate_limited', detail: 'Muitas tentativas.', retry_after: 120 };
  await confirmOpen();
  await expect(page.locator('.toaster .toast.warn')).toContainText('Limite de tentativas atingido');
  await expect(page.getByRole('button', { name: /Reenviar em 2 min/ })).toBeDisabled();

  // 4) Sucesso com atraso + tentativa de duplo clique:
  //    botão fica desabilitado com "Abrindo o Stripe..." até a navegação começar e gera apenas 1 link.
  state.linkDelayMs = 400;
  await confirmOpen();
  const openingBtn = page.getByRole('button', { name: 'Abrindo o Stripe...' });
  await expect(openingBtn).toBeVisible();
  await expect(openingBtn).toBeDisabled();
  // Tenta disparar clique enquanto já está abrindo.
  await openingBtn.click({ force: true });
  await expect(page).toHaveURL(/stripe=aberto$/);
  expect(state.links).toBe(1);
});

test('volta do Stripe relê a conta uma vez; link vencido exibe toast padrão (sem texto solto)', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncDelayMs: 1500 };
  await open(page, state, '/recebimentos?retorno=1');
  await expect(page.getByText('Confirmando seu cadastro no Stripe...')).toBeVisible();
  await expect(stripeHeader(page)).toContainText('Confirmando');
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toHaveCount(0);
  await expect(stripeHeader(page)).toHaveAttribute('aria-expanded', 'true');
  await expect(pixHeader(page)).toHaveAttribute('aria-expanded', 'false');
  await expect(stripeHeader(page)).toContainText('Ativa');
  await expect(page.getByText(/Tudo pronto: chave Pix ativa/)).toHaveCount(0);
  await expect(page.locator('.toaster .toast.ok')).toContainText('Cadastro concluído no Stripe de teste');
  await expect(page.getByText('Confirmando seu cadastro no Stripe...')).toHaveCount(0);
  expect(state.synced).toEqual(['returned=true']);
  await expect(page).toHaveURL(/\/recebimentos$/);   // recarregar não repete a confirmação
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toHaveCount(0);

  state.status = 'pending';
  await page.goto('/recebimentos?renovar=1');
  await expect(page.locator('.toaster .toast.warn')).toContainText('O link anterior venceu');
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toBeVisible();
  expect(state.links).toBe(0);
});

test('volta do Stripe ainda em conferência: relê sozinho até ativar', async ({ page }) => {
  await page.clock.install();
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncResults: ['restricted', 'active'] };
  await open(page, state, '/recebimentos?retorno=1');
  await expect.poll(() => state.synced.length).toBe(1);
  await expect(stripeHeader(page)).toContainText('Confirmando');
  await expect(page.getByText(/Passo 2 restrito/)).toHaveCount(0);
  await page.clock.runFor(4000);
  await expect(stripeHeader(page)).toContainText('Ativa');
  await expect(page.getByText(/Tudo pronto: chave Pix ativa/)).toHaveCount(0);
  expect(state.synced).toEqual(['returned=true', '']);
});

/** Avança o relógio aos poucos: o próximo timer só existe depois que a resposta anterior chega. */
async function runUntilCalls(page: Page, state: State, calls: number) {
  await expect.poll(async () => {
    await page.clock.runFor(500);
    return state.synced.length;
  }, { timeout: 30_000, intervals: [100] }).toBe(calls);
}

test('volta do Stripe que demora: para de consultar, avisa e permite atualizar à mão', async ({ page }) => {
  await page.clock.install();
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncResults: Array(8).fill('restricted') };
  await open(page, state, '/recebimentos?retorno=1');
  await runUntilCalls(page, state, 8);
  await expect(page.getByText(/Cadastro ainda em análise no Stripe\. Pode levar alguns minutos/)).toBeVisible();
  await expect(stripeHeader(page)).toContainText('Restrita');
  await expect(stripeHeader(page)).toHaveAttribute('aria-expanded', 'true');
  await page.clock.runFor(120_000);
  expect(state.synced).toHaveLength(8);
  await page.screenshot({ path: capturePath('retorno-em-analise.png'), fullPage: true });
  await page.getByRole('button', { name: 'Atualizar situação' }).click();
  await expect(stripeHeader(page)).toContainText('Ativa');
  await expect(page.getByRole('button', { name: 'Atualizar situação' })).toHaveCount(0);
});

test('volta do Stripe com o Stripe fora: termina com aviso, sem loop', async ({ page }) => {
  await page.clock.install();
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncFails: 8 };
  await open(page, state, '/recebimentos?retorno=1');
  await runUntilCalls(page, state, 8);
  await expect(page.getByText(/Não foi possível confirmar agora/)).toBeVisible();
  await page.clock.runFor(120_000);
  expect(state.synced).toHaveLength(8);
  await expect(page.getByRole('button', { name: 'Atualizar situação' })).toBeVisible();
});

test('volta do Stripe sem resposta nenhuma: termina no prazo, em 1280, 1024 e 390', async ({ page }) => {
  await page.clock.install();
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncHang: true };
  await open(page, state, '/recebimentos?retorno=1');
  const announcer = page.getByRole('status').filter({ hasText: 'Confirmando seu cadastro no Stripe...' });
  await expect(announcer).toBeVisible();
  await expect.poll(() => state.synced.length).toBe(1);
  for (const [width, height] of [[1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`confirmando-${width}.png`), fullPage: true });
  }
  await expect.poll(async () => {
    await page.clock.runFor(1000);
    return page.getByText(/Não foi possível confirmar agora/).count();
  }, { timeout: 40_000, intervals: [50] }).toBe(1);
  await expect(stripeHeader(page)).toContainText('Pendente');
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Atualizar situação' })).toBeVisible();
  await expect(page).toHaveURL(/\/recebimentos$/);
  const calls = state.synced.length;
  await page.clock.runFor(120_000);
  expect(state.synced).toHaveLength(calls);
  for (const [width, height] of [[1280, 800], [1024, 768], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: capturePath(`retorno-sem-resposta-${width}.png`), fullPage: true });
  }
});

test('volta do Stripe no limite de consultas: pede para aguardar e recarregar não insiste', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [], syncLimited: true };
  await open(page, state, '/recebimentos?retorno=1');
  await expect(page.getByText(/Aguarde alguns minutos antes de atualizar/)).toBeVisible();
  await expect(page).toHaveURL(/\/recebimentos$/);
  await page.reload();
  await expect(stripeHeader(page)).toContainText('Pendente');
  expect(state.synced).toEqual(['limite']);
});

test('streamer fora da lista de teste não oferece cadastro nem quebra Pix', async ({ page }) => {
  await open(page, { enabled: false, status: 'pending', links: 0, synced: [] }, '/recebimentos', streamerSession);
  await expect(page.getByText('Não há cadastro de recebimento pendente')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toHaveCount(0);
  // Regras do Stripe só para quem está na lista de teste.
  await expect(page.getByText('Repasse pelo Stripe (modo teste)')).toHaveCount(0);
});

test('owner + superadmin em /recebimentos não consulta destino Pix e mantém passo Stripe acessível', async ({ page }) => {
  let pixCalls = 0;
  const ownerSuperSession = {
    authenticated: true,
    user: {
      id: 'dono-super',
      username: 'chefe_dono',
      roles: ['client', 'owner', 'superadmin'],
      has_password: true,
      email_verified: true,
      mfa_enabled: true,
      mfa_verified: true,
      permission_overrides: {},
    },
  };
  await installMockApi(page, ownerSuperSession, async ({ route, path: api }) => {
    if (api === '/api/owner/payout-destination') {
      pixCalls += 1;
      await route.fulfill({ status: 422, json: { code: 'owner_required', detail: 'Informe o proprietário.' } });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: true, status: 'pending' } });
      return true;
    }
    return false;
  });
  await page.goto('/recebimentos');
  await stripeHeader(page).click();
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toBeVisible();
  expect(pixCalls).toBe(0);
});

test('owner com 403 no destino Pix exibe BlockError no passo 1 sem esconder passo Stripe', async ({ page }) => {
  await installMockApi(page, ownerSession, async ({ route, path: api }) => {
    if (api === '/api/owner/payout-destination') {
      await route.fulfill({ status: 403, json: { code: 'owner_terms_required', detail: 'Aceite os termos vigentes.' } });
      return true;
    }
    if (api === '/api/me/stripe-account') {
      await route.fulfill({ json: { enabled: true, status: 'pending' } });
      return true;
    }
    return false;
  });
  await page.goto('/recebimentos');
  await expect(pixHeader(page)).toContainText('Indisponível');
  await pixHeader(page).click();
  await expect(page.getByText(/Não foi possível carregar a chave Pix/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
  await stripeHeader(page).click();
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toBeVisible();
});
