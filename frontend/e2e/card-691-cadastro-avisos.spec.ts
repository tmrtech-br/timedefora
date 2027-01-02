import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

const CAPTURES_DIR = process.env.CARD691_CAPTURES_DIR || '';
const NOW = '2027-01-02T03:00:00Z';
const CONSOLE_ID = 'console-691';

async function mockOwner(page: Page, { payoutReady = false, draftStep = 1, approved = false } = {}) {
  const consoleRow = {
    id: CONSOLE_ID,
    code: 'PS5-691',
    name: 'PS5 da Sala',
    platform_code: 'PS5',
    agent_id: 'agent-1',
    agent_state: 'assigned',
    review_status: approved ? 'approved' : 'draft',
    is_published: false,
    approved_at: approved ? NOW : null,
    status: 'offline',
    owner_requested_psn_account_id: null,
  };

  await page.addInitScript(({ step }) => {
    window.localStorage.setItem(
      'lp-owner-registration:owner-691',
      JSON.stringify({
        'console-691': { version: 2, accountFirst: true, split: true, step, furthest: 6, fields: {} },
      }),
    );
  }, { step: draftStep });

  await page.route('**/api/**', (route) => {
    const req = route.request();
    const pathname = new URL(req.url()).pathname;
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });

    if (pathname === '/api/maintenance') return reply({ state: 'off' });
    if (pathname === '/api/features') return reply({ psapp_link_enabled: true, ps5_psn_enabled: true });
    if (pathname === '/api/me/session') {
      return reply({
        authenticated: true,
        user: {
          id: 'owner-691',
          username: 'dono_qa',
          full_name: 'Proprietário QA',
          email: 'dono@timedefora.local',
          roles: ['client', 'owner'],
          email_verified: true,
          is_streamer: false,
          unread_notifications: 0,
        },
      });
    }
    if (pathname === '/api/owner/program-terms') {
      return reply({ id: 't1', version: '2.5', title: 'Termos', body: '', accepted_at: NOW, is_owner: true, is_staff: false });
    }
    if (pathname === '/api/owner/payout-destination') {
      return reply(payoutReady ? { kind: 'pix', pix_key: '12345678900' } : null);
    }
    if (pathname === '/api/me/stripe-account') {
      return reply(payoutReady ? { enabled: true, status: 'active' } : { enabled: true, status: 'pending' });
    }
    if (pathname === '/api/owner/consoles') return reply([consoleRow]);
    if (pathname === '/api/owner/psn-accounts') {
      if (req.method() === 'POST') return reply({ id: 'psn-691', label: 'Conta Secundaria', status: 'pending', sony_tested: false }, 201);
      return reply([]);
    }
    if (pathname === `/api/owner/consoles/${CONSOLE_ID}/review`) {
      return reply({
        status: approved ? 'approved' : 'draft',
        notes: '',
        submitted_at: null,
        reviewed_at: approved ? NOW : null,
        approved_at: approved ? NOW : null,
        is_published: false,
        agent_linked: true,
        tests_validated: false,
        pending: {},
        missing: [],
        pending_windows: [],
        network: { passed: true, download_mbps: 200, upload_mbps: 80, latency_ms: 15, min_download_mbps: 50, min_upload_mbps: 15, tested_at: NOW },
        setup: { connection: true, psn: approved, games: true, price: true, availability: true },
        step2: { account_selected: approved, sony_linked: approved, sony_tested: approved, psapp_linked: approved, ps5_queried: approved, profile_filled: approved, can_continue: approved },
        detections: { total: 1, approved: 0, missing: 1, submitted: 0, unsent: 0 },
        publication_games: { offered_count: 0, excluded_games: [] },
      });
    }
    if (pathname === `/api/owner/consoles/${CONSOLE_ID}/connection-settings`) {
      return reply({ current: { method: 'remote_play_native', network_route: 'internet_psn' }, pending: null });
    }
    if (pathname === `/api/owner/consoles/${CONSOLE_ID}/profile`) {
      return reply({ requirement_enabled: false, version: 1, profile: null });
    }
    if (pathname === `/api/owner/consoles/${CONSOLE_ID}/diagnostics`) {
      return reply({
        run: {
          id: 'run-691',
          status: 'completed',
          error: null,
          finished_at: NOW,
          results: [
            { test_type: 'discover', result: 'not_available', message: 'A localização do console pela PSN faz parte do teste de conexão.' },
            { test_type: 'pair', result: 'not_available', message: 'Pareamento manual exige um código e uma rota compatível.' },
            { test_type: 'psn_auth', result: 'passed', message: 'Conta PSN autenticada.' },
            { test_type: 'connection', result: 'passed', message: 'Conexão estabelecida.' },
            { test_type: 'video_audio', result: 'passed', message: 'Imagem e áudio validados.' },
            { test_type: 'controls', result: 'passed', message: 'Controles validados.' },
            { test_type: 'heartbeat', result: 'passed', message: 'Agente ativo.' },
            { test_type: 'latency', result: 'not_available', message: 'Sem medição de latência disponível.' },
          ],
        },
        validation: {
          validated_at: NOW,
          video_validated_at: NOW,
          audio_validated_at: NOW,
          control_validated_at: NOW,
          heartbeat_validated_at: NOW,
          connection_status: 'online',
          method: 'remote_play_native',
          network_route: 'internet_psn',
        },
      });
    }
    return reply([]);
  });
}

async function openContinue(page: Page) {
  await page.getByRole('button', { name: /Ações de PS5 da Sala/ }).click();
  await page.getByRole('menuitem', { name: 'Continuar cadastro' }).click();
}

async function capture(page: Page, name: string, fullPage = false) {
  if (!CAPTURES_DIR) return;
  fs.mkdirSync(CAPTURES_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURES_DIR, name), fullPage, animations: 'disabled' });
}

test('card 691: aviso recebimento lado a lado (1440) e empilhado (390) + vídeo do cooldown real de 5s', async ({ browser }) => {
  assertNotProduction('card-691-cadastro-avisos');

  // Vídeo curto real do cooldown de 5s em 1280x720 + prints DEPOIS em 1440 e 390
  const videoDir = CAPTURES_DIR ? path.join(CAPTURES_DIR, '_video_tmp') : undefined;
  if (videoDir) fs.mkdirSync(videoDir, { recursive: true });

  const videoCtx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: 'pt-BR',
    timezoneId: 'America/Fortaleza',
    ...(videoDir ? { recordVideo: { dir: videoDir, size: { width: 1280, height: 800 } } } : {}),
  });
  const page = await videoCtx.newPage();
  await mockOwner(page, { payoutReady: false });
  await page.goto('/proprietario#cadastro', { waitUntil: 'networkidle' });

  const dialog = page.getByRole('dialog', { name: 'Configure o recebimento primeiro' });
  await expect(dialog).toBeVisible();

  const acceptBtn = dialog.getByRole('button', { name: /^Entendi/ });
  await expect(acceptBtn).toBeDisabled();
  await expect(acceptBtn).toHaveText(/^Entendi \([1-5] s\)$/);

  // Captura DEPOIS 1440 com contagem ativa e layout lado a lado
  await capture(page, '01-recebimento-depois-1440.png');

  // Confere geometria lado a lado em 1440 px: dois cards principais + status e item dentro de "O que falta"
  const desktopLayout = await dialog.evaluate((el) => {
    const sections = Array.from(el.querySelectorAll('section'));
    const [sec1, sec2] = sections.map((s) => s.getBoundingClientRect());
    const items = Array.from(el.querySelectorAll('ul li')).map((li) => {
      const pill = li.querySelector('.pill')!.getBoundingClientRect();
      const detail = li.querySelector('div')!.getBoundingClientRect();
      return {
        sideBySide: detail.left >= pill.right - 1 && Math.abs(detail.top - pill.top) <= 8,
        stacked: detail.top >= pill.bottom - 1,
      };
    });
    return {
      overflow: el.scrollWidth > el.clientWidth + 1,
      colsSideBySide: sec2.left >= sec1.right - 1 && Math.abs(sec2.top - sec1.top) <= 8,
      items,
    };
  });
  expect(desktopLayout.overflow).toBe(false);
  expect(desktopLayout.colsSideBySide).toBe(true);
  expect(desktopLayout.items.length).toBe(2);
  for (const item of desktopLayout.items) {
    expect(item.sideBySide).toBe(true);
  }

  // Aguarda a contagem real de 5s terminar (também fica gravada no vídeo)
  await expect(acceptBtn).toBeEnabled({ timeout: 8000 });
  await expect(acceptBtn).toHaveText('Entendi');
  await page.waitForTimeout(800);

  const video = page.video();
  await videoCtx.close();
  if (CAPTURES_DIR && video) {
    const rawPath = await video.path();
    const targetPath = path.join(CAPTURES_DIR, 'cooldown-5s-card-691.webm');
    fs.copyFileSync(rawPath, targetPath);
    fs.rmSync(videoDir!, { recursive: true, force: true });
  }

  // Mobile 390 px: empilha cards principais e empilha status + item
  const mobileCtx = await browser.newContext({
    viewport: { width: 390, height: 844 },
    locale: 'pt-BR',
    timezoneId: 'America/Fortaleza',
  });
  const mobilePage = await mobileCtx.newPage();
  await mockOwner(mobilePage, { payoutReady: false });
  await mobilePage.goto('/proprietario#cadastro', { waitUntil: 'networkidle' });
  const mobileDialog = mobilePage.getByRole('dialog', { name: 'Configure o recebimento primeiro' });
  await expect(mobileDialog).toBeVisible();
  const mobileAccept = mobileDialog.getByRole('button', { name: /^Entendi/ });
  await expect(mobileAccept).toBeDisabled();
  await capture(mobilePage, '01-recebimento-depois-390.png');

  const mobileLayout = await mobileDialog.evaluate((el) => {
    const [sec1, sec2] = Array.from(el.querySelectorAll('section')).map((s) => s.getBoundingClientRect());
    const items = Array.from(el.querySelectorAll('ul li')).map((li) => {
      const pill = li.querySelector('.pill')!.getBoundingClientRect();
      const detail = li.querySelector('div')!.getBoundingClientRect();
      return { stacked: detail.top >= pill.bottom - 1 };
    });
    return {
      overflow: el.scrollWidth > el.clientWidth + 1,
      colsStacked: sec2.top >= sec1.bottom - 1,
      items,
    };
  });
  expect(mobileLayout.overflow).toBe(false);
  expect(mobileLayout.colsStacked).toBe(true);
  for (const item of mobileLayout.items) {
    expect(item.stacked).toBe(true);
  }
  await mobileCtx.close();
});

test('card 691: cooldown de 5s no aviso PSN (2a), no cadastro PSN (2b), no card Como o console deve ficar (2c) e passo 9 sem cards não se aplica (3)', async ({ browser }) => {
  assertNotProduction('card-691-cadastro-avisos');
  test.setTimeout(90_000);

  for (const [label, vp] of [['1440', { width: 1440, height: 900 }], ['390', { width: 390, height: 844 }]] as const) {
    // 2a e 2b: Aviso "Antes de cadastrar a conta PSN" e modal "Nova conta PSN"
    {
      const ctx = await browser.newContext({ viewport: vp, locale: 'pt-BR', timezoneId: 'America/Fortaleza' });
      const page = await ctx.newPage();
      await mockOwner(page, { payoutReady: true, draftStep: 1, approved: false });
      await page.goto('/proprietario#cadastro', { waitUntil: 'networkidle' });
      await openContinue(page);

      await page.locator('#psn').getByRole('button', { name: 'Novo cadastro' }).click();
      const psnNotice = page.getByRole('dialog', { name: 'Antes de cadastrar a conta PSN' });
      await expect(psnNotice).toBeVisible();
      const noticeBtn = psnNotice.getByRole('button', { name: /^Entendi/ });
      await expect(noticeBtn).toBeDisabled();
      await expect(noticeBtn).toHaveText(/^Entendi \([1-5] s\)$/);
      if (label === '390') await noticeBtn.scrollIntoViewIfNeeded();
      await capture(page, `02-psn-aviso-depois-${label}.png`);

      await expect(noticeBtn).toBeEnabled({ timeout: 8000 });
      await expect(noticeBtn).toHaveText('Entendi');
      await noticeBtn.click();

      const psnForm = page.getByRole('dialog', { name: 'Nova conta PSN' });
      await expect(psnForm).toBeVisible();
      const submitPsn = psnForm.getByRole('button', { name: /^Cadastrar conta PSN/ });
      await expect(submitPsn).toBeDisabled();
      await expect(submitPsn).toHaveText(/^Cadastrar conta PSN \([1-5] s\)$/);
      await psnForm.getByLabel('Nome para identificar a conta').fill('Conta Secundaria');
      await expect(submitPsn).toBeDisabled();
      await capture(page, `03-psn-cadastro-depois-${label}.png`);

      await expect(submitPsn).toBeEnabled({ timeout: 8000 });
      await expect(submitPsn).toHaveText('Cadastrar conta PSN');
      await ctx.close();
    }

    // 3 e 2c: Passo 9 sem "Encontrar o console", "Pareamento" e "Latência" + cooldown no "Como o console deve ficar"
    {
      const ctx = await browser.newContext({ viewport: vp, locale: 'pt-BR', timezoneId: 'America/Fortaleza' });
      const page = await ctx.newPage();
      await mockOwner(page, { payoutReady: true, draftStep: 8, approved: true });
      await page.goto('/proprietario#cadastro', { waitUntil: 'networkidle' });
      await openContinue(page);

      const grid = page.locator('#validacao .owner-test-grid');
      await expect(grid).toBeVisible();
      await expect(grid.locator('li')).toHaveCount(5);
      for (const removed of ['Encontrar o console', 'Pareamento', 'Latência', 'Não se aplica']) {
        await expect(grid.getByText(removed)).toHaveCount(0);
      }
      for (const kept of ['Conta PSN', 'Conexão', 'Imagem e áudio', 'Controles', 'Agente']) {
        await expect(grid.getByText(kept, { exact: true })).toBeVisible();
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
      await page.locator('#validacao').scrollIntoViewIfNeeded();
      await capture(page, `05-passo9-testes-depois-${label}.png`, true);

      const trigger = page.locator('#validacao').getByRole('button', { name: 'Como deixar seu console para o teste' });
      await trigger.dispatchEvent('click');
      const guide = page.getByRole('dialog', { name: 'Como o console deve ficar' });
      await expect(guide).toBeVisible();
      const toggle = guide.getByRole('switch', { name: /Li e entendi/ });
      const confirmGuide = guide.getByRole('button', { name: /^Entendi, testar a conexão/ });
      await toggle.check();
      await expect(confirmGuide).toBeDisabled();
      await expect(confirmGuide).toHaveText(/^Entendi, testar a conexão \([1-5] s\)$/);
      await confirmGuide.scrollIntoViewIfNeeded();
      await capture(page, `04-como-console-depois-${label}.png`);

      await expect(confirmGuide).toBeEnabled({ timeout: 8000 });
      await expect(confirmGuide).toHaveText('Entendi, testar a conexão');
      await confirmGuide.click();
      await expect(guide).toBeHidden();
      await ctx.close();
    }
  }
});
