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
    if (api === '/api/me/stripe-account/sync') {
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

const pixHeader = (page: Page) => page.getByRole('button', { name: /^Chave Pix atual/ });
const stripeHeader = (page: Page) => page.getByRole('button', { name: /^Conta Stripe de teste/ });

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

test('Portal do proprietário > Configurações bancárias: coluna única em acordeão, um cartão por vez', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [] };
  await open(page, state, '/proprietario#recebimento');
  await page.setViewportSize({ width: 1440, height: 900 });

  await expect(page.getByRole('heading', { name: 'Configurações bancárias' })).toBeVisible();
  await expect(page.getByText(/Passo 1 concluído \(Pix ••••09\)/)).toBeVisible();
  const pixCard = page.getByRole('region', { name: 'Chave Pix atual' });
  const stripeCard = page.getByRole('region', { name: 'Conta Stripe de teste' });
  await expect(page.getByText(/Seus repasses ficam no fim do Resumo, na grade Meus repasses do aluguel/)).toBeVisible();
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
  // Com o formulário, "Fechar edição" fica logo abaixo dele.
  const save = await box(page.getByRole('button', { name: 'Salvar chave Pix' }));
  const close = await box(page.getByRole('button', { name: 'Fechar edição' }));
  expect(close.y - (save.y + save.height)).toBeLessThan(24);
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
  await expect(page.getByText('Cadastro enviado. Atualizando a situação...')).toBeVisible();
  await expect(stripeHeader(page)).toHaveAttribute('aria-expanded', 'true');
  await expect(pixHeader(page)).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText(/Tudo pronto: chave Pix ativa/)).toBeVisible();
  await expect(page.locator('.toaster .toast.ok')).toContainText('Cadastro concluído no Stripe de teste');
  await expect(page.getByText('Cadastro enviado. Atualizando a situação...')).toHaveCount(0);
  expect(state.synced).toEqual(['returned=true']);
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
  await expect(page.getByText(/Passo 2 restrito/)).toBeVisible();
  await page.clock.fastForward(6000);
  await expect(page.getByText(/Tudo pronto: chave Pix ativa/)).toBeVisible();
  expect(state.synced).toEqual(['returned=true', '']);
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
