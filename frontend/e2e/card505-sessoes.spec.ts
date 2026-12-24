import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

const room = () => ({
  id: 'sala', code: 'LP-7F3K2A', status: 'confirmed', mode: 'scheduled', minutes: 60, starts_at: at(90), ends_at: at(150),
  server_time: at(0), seconds_to_start: 5400, can_join: false, console_ready: false, total_cents: 2400, discount_cents: 300,
  game: { title: 'The Legend of Heroes: Trails through Daybreak II', slug: 'trails', cover_url: null }, console_name: 'PS5 da Casa',
  console_id: 'c1', allocation_policy: 'O console é reservado para você no horário. O tempo começa quando o jogo abre.',
  can_request_cancellation: true, refund_min_minutes: 120, public_queue: [], session: null, cancellation_request: null,
});

const session = (seconds: number) => ({
  id: 'jogo', status: 'active', game: 'Astro Bot', console: 'PS5 da Casa', remaining_seconds: seconds, server_time: at(0),
  contract_ends_at: new Date(Date.now() + seconds * 1000).toISOString(), input_device: 'gamepad', simulated: true, metrics: null, end_reason: null,
});

async function mock(page: Page, seconds = 540) {
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/reservations/sala/waiting-room') { await route.fulfill({ json: room() }); return true; }
    if (path === '/api/sessions/jogo') { await route.fulfill({ json: session(seconds) }); return true; }
    return false;
  });
}

async function openPlayer(page: Page, seconds?: number) {
  await mock(page, seconds);
  await page.goto('/jogar/jogo');
  const rotate = page.getByRole('button', { name: 'Continuar assim mesmo' });
  await expect(page.getByTestId('session-clock')).toBeVisible();
  if (await rotate.isVisible()) await rotate.click();
}

const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

for (const width of [390, 820, 1440]) {
  test(`${width}px: "Sua reserva" com ícone no título, por dado e linhas separando`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    await page.goto('/sessoes/sala');
    const card = page.locator('section', { has: page.getByRole('heading', { name: 'Sua reserva' }) });
    await expect(card.getByRole('heading', { name: 'Sua reserva' }).locator('svg')).toBeVisible();
    const rows = card.locator('dl > div');
    await expect(rows).toHaveCount(7);
    expect(await rows.evaluateAll((all) => all.every((row) => !!row.querySelector('dt svg') && getComputedStyle(row).borderTopWidth === '1px'))).toBe(true);
    expect(await noSideScroll(page)).toBe(true);
    await page.screenshot({ path: `test-results/card505-sala-${width}.png`, fullPage: true });
  });

  test(`${width}px: jogar sem "Faltam menos" e confirmação sem "Fechar"`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await openPlayer(page);
    await expect(page.getByText(/Faltam menos/)).toHaveCount(0);
    expect(await noSideScroll(page)).toBe(true);
    await page.screenshot({ path: `test-results/card505-jogar-${width}.png`, fullPage: true });
    const end = page.getByRole('button', { name: 'Encerrar sessão', exact: true });
    const dialog = page.getByRole('dialog', { name: 'Encerrar a sessão agora?' });

    await end.click();
    await expect(dialog.getByRole('button', { name: 'Fechar', exact: true })).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: 'Continuar jogando' })).toBeFocused();
    await page.screenshot({ path: `test-results/card505-confirmar-${width}.png` });
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(end).toBeFocused();

    await end.click();
    await dialog.getByText('Ainda restam').click();
    await expect(dialog).toBeVisible();
    await page.mouse.click(4, 4);
    await expect(dialog).toHaveCount(0);

    await end.click();
    await dialog.getByRole('button', { name: 'Continuar jogando' }).click();
    await expect(dialog).toHaveCount(0);
  });
}

test('último minuto continua avisando', async ({ page }) => {
  await openPlayer(page, 50);
  await expect(page.getByText('Falta menos de 1 minuto.')).toBeVisible();
});

test('sessão encerrada por falha: remarcar e estorno uma única vez, sem link repetido', async ({ page }) => {
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/sessions/jogo') { await route.fulfill({ json: { ...session(0), status: 'ended', end_reason: 'failure', reservation_id: 'sala' } }); return true; }
    if (path === '/api/reservations/sala/recovery') {
      await route.fulfill({ json: { minutes: 30, refund_cents: 1500, same_game: null, other_games: [],
        suggestions: [{ game_id: 'g', title: 'Astro Bot', starts_at: at(60), console: 'PS5', console_id: 'c' }] } });
      return true;
    }
    return false;
  });
  await page.goto('/jogar/jogo');
  await expect(page.getByRole('button', { name: /^Remarcar/ })).toHaveCount(1);
  await expect(page.getByRole('button', { name: /^Receber estorno/ })).toHaveCount(1);
  await expect(page.getByRole('link', { name: /Remarcar ou receber estorno/ })).toHaveCount(0);
  await expect(page.getByText(/Tivemos um problema técnico/)).toHaveCount(0);
});

test.describe('celular (toque)', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test('botões da tela de jogo e da confirmação com 44px', async ({ page }) => {
    await openPlayer(page);
    const tall = async (name: string) => expect((await page.getByRole('button', { name, exact: true }).last().boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    await tall('Reconectar pela sala de espera');
    await page.getByRole('button', { name: 'Encerrar sessão', exact: true }).click();
    await tall('Continuar jogando');
  });

  test('nomes dos botões do controle com 12px', async ({ page }) => {
    // Card 510: este teste é de outra parte da sala; o aviso "use um controle" fica dispensado.
    await page.addInitScript(() => localStorage.setItem('lp_controller_notice_v1', 'hidden'));
    await mock(page);
    await page.goto('/sessoes/sala');
    await page.getByRole('heading', { name: 'Prepare-se' }).click();
    await expect(page.locator('.gamepad-vis .lbl').first()).toHaveCSS('font-size', '12px');
    await page.screenshot({ path: 'test-results/card505-sala-controle-390.png', fullPage: true });
  });
});

test.describe('sugestões da auditoria no celular', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test('sala: reserva antes da transmissão, botões do controle recolhidos, um só formato de data', async ({ page }) => {
    // Card 510: este teste é de outra parte da sala; o aviso "use um controle" fica dispensado.
    await page.addInitScript(() => localStorage.setItem('lp_controller_notice_v1', 'hidden'));
    await mock(page);
    await page.goto('/sessoes/sala');
    const reserva = (await page.getByRole('heading', { name: 'Sua reserva' }).boundingBox())!;
    const live = (await page.getByRole('heading', { name: /ao vivo/i }).boundingBox())!;
    expect(reserva.y).toBeLessThan(live.y);
    await expect(page.locator('.waiting-card-countdown')).not.toContainText(/\d\d\/\d\d\/\d{4}/);
    await page.getByRole('heading', { name: 'Prepare-se' }).click();
    await expect(page.locator('.gamepad-vis')).toBeHidden();
    await page.getByText('Ver os botões do controle').click();
    await expect(page.locator('.gamepad-vis')).toBeVisible();
  });

  test('jogar: aviso não cobre o relógio, "Encerrar" separado e relógio na tela cheia', async ({ page }) => {
    await openPlayer(page);
    const clock = (await page.getByTestId('session-clock').boundingBox())!;
    const notice = (await page.locator('.toaster .alert').first().boundingBox())!;
    expect(notice.y).toBeGreaterThanOrEqual(clock.y + clock.height);
    const end = (await page.getByRole('button', { name: 'Encerrar sessão', exact: true }).boundingBox())!;
    const leave = (await page.getByRole('button', { name: 'Sair (posso voltar)' }).boundingBox())!;
    expect(end.x - (leave.x + leave.width) > 16 || end.y >= leave.y + leave.height).toBe(true);
    await page.locator('.play-mobile-guide').getByRole('button', { name: 'Tela cheia' }).click();
    const full = page.getByTestId('session-clock-full');
    await expect(full).toBeVisible();
    await expect(full).toContainText(/\d\d:\d\d/);
    await expect(full).toBeInViewport();
    const guide = (await page.locator('.play-rotate-guide').boundingBox())!;
    expect((await full.boundingBox())!.y).toBeGreaterThanOrEqual(guide.y + guide.height);
    await page.screenshot({ path: 'test-results/card505-tela-cheia.png' });
  });
});

test.describe('celular deitado', () => {
  test.use({ viewport: { width: 844, height: 390 }, hasTouch: true, isMobile: true });

  test('tela cheia mostra o relógio sem cobrir os botões do controle na tela', async ({ page }) => {
    await openPlayer(page);
    await page.getByRole('button', { name: 'Tela cheia', exact: true }).first().click();
    const clock = (await page.getByTestId('session-clock-full').boundingBox())!;
    for (const button of await page.locator('.play-area .tg-btn:visible').all()) {
      const box = (await button.boundingBox())!;
      expect(box.x + box.width <= clock.x || box.x >= clock.x + clock.width || box.y >= clock.y + clock.height).toBe(true);
    }
    await page.screenshot({ path: 'test-results/card505-tela-cheia-deitado.png' });
  });
});

test('card 506: encerrar sessão bloqueia a tela até a resposta e envia uma vez só', async ({ page }) => {
  await openPlayer(page);
  let sent = 0;
  await page.route('**/api/sessions/jogo/end', async (route) => {
    sent += 1;
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await route.fulfill({ status: 500, json: { detail: 'falha simulada' } });
  });
  await page.getByRole('button', { name: 'Encerrar sessão', exact: true }).first().click();
  const confirm = page.getByRole('dialog', { name: 'Encerrar a sessão agora?' });
  await confirm.getByRole('button', { name: 'Encerrar sessão' }).click();
  const busy = page.getByRole('dialog', { name: 'Encerrando sessão' });
  await expect(busy).toBeVisible();
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
  await expect(busy).toBeVisible();
  await expect(busy).toBeHidden({ timeout: 15_000 });
  await expect(confirm).toBeVisible();
  expect(sent).toBe(1);
});

test('card 506: encerrar sem resposta libera a tela com o aviso à frente e sem segundo envio', async ({ page }) => {
  // Tempo real: adiantar o relógio estoura o limite da consulta da sessão e a tela troca pela de erro.
  test.setTimeout(90_000);
  await openPlayer(page);
  let sent = 0;
  await page.route('**/api/sessions/jogo/end', () => { sent += 1; });
  await page.getByRole('button', { name: 'Encerrar sessão', exact: true }).first().click();
  const confirm = page.getByRole('dialog', { name: 'Encerrar a sessão agora?' });
  await confirm.getByRole('button', { name: 'Encerrar sessão' }).click();
  await page.evaluate(() => document.querySelector('.play-area')!.requestFullscreen());
  const link = page.getByRole('link', { name: 'Ver minhas sessões' });
  await expect(link).toBeVisible({ timeout: 45_000 });
  await expect(confirm).toBeHidden();
  // Em tela cheia só aparece o que está dentro do elemento em tela cheia.
  expect(await link.evaluate((el) => !!document.fullscreenElement?.contains(el))).toBe(true);
  await link.click({ trial: true });   // falha se algo estiver na frente
  await page.evaluate(() => document.exitFullscreen());
  await link.click({ trial: true });
  await expect(page.getByRole('button', { name: 'Encerrar sessão', exact: true }).first()).toBeDisabled();
  expect(sent).toBe(1);
});

test('card 506: no sucesso o bloqueio fica o mínimo de 500 ms mesmo com a sessão já encerrada', async ({ page }) => {
  await openPlayer(page);
  let ended = false;
  await page.route('**/api/sessions/jogo', (route) => ended
    ? route.fulfill({ json: { ...session(0), status: 'ended' } }) : route.fallback());
  await page.route('**/api/sessions/jogo/end', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 400));
    ended = true;
    await route.fulfill({ json: {} });
  });
  await page.evaluate(() => {
    const seen = window as unknown as { shownAt?: number; lasted?: number };
    new MutationObserver(() => {
      const open = document.querySelector('dialog[aria-label="Encerrando sessão"]');
      if (open && seen.shownAt === undefined) seen.shownAt = performance.now();
      if (!open && seen.shownAt !== undefined && seen.lasted === undefined) seen.lasted = performance.now() - seen.shownAt;
    }).observe(document.body, { childList: true, subtree: true });
  });
  await page.getByRole('button', { name: 'Encerrar sessão', exact: true }).first().click();
  await page.getByRole('dialog', { name: 'Encerrar a sessão agora?' }).getByRole('button', { name: 'Encerrar sessão' }).click();
  await expect(page.getByRole('heading', { name: 'Sessão encerrada' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => (window as unknown as { lasted?: number }).lasted ?? 0)).toBeGreaterThanOrEqual(450);
});
