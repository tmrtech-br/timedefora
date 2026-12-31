import { expect, test, type Page, type Route } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: false,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: false,
  keyboard_mouse_enabled: false,
  controls_menu_enabled: false,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  share_button_enabled: false,
  disabled_platforms: [],
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });
}

function scriptList(id: string, name: string, platformCode: string) {
  return {
    console: { id, name, platform_code: platformCode },
    games: [
      {
        game_id: 'g-1',
        title: 'Jogo Teste',
        slug: 'jogo-teste',
        steps: [],
        images: {},
        updated_at: null,
        title_id: null,
        title_name: null,
        settle_seconds: null,
        evidence_png: null,
        detected_at: null,
      },
    ],
    agent_ready: true,
    buttons: ['cross', 'ps'],
    psn_online_id: 'conta_teste',
  };
}

async function mockApi(
  page: Page,
  user: Record<string, unknown>,
  handler: (path: string, method: string, route: Route) => Promise<boolean> | boolean,
) {
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method().toUpperCase();

    if (path === '/api/maintenance') return json(route, { state: 'off' });
    if (path === '/api/health') return json(route, { payment_provider: 'mercadopago', payments_simulated: true });
    if (path === '/api/features') return json(route, FEATURES);
    if (path === '/api/me/session') return json(route, { authenticated: true, user });

    if (await handler(path, method, route)) return;
    return json(route, {});
  });
}

test.describe('MEL-0056: opção "menu" adaptada à plataforma em LaunchScripts', () => {
  test('admin: não exibe campo "Como o console está agora?" e envia start="auto"', async ({ page }) => {
    const consoles = [
      { id: 'c-ps5', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null },
      { id: 'c-ps4', code: 'PS4-01', name: 'PS4 Quarto', platform_code: 'PS4', owner_user_id: null },
      { id: 'c-xbox', code: 'XBX-01', name: 'Xbox Sala', platform_code: 'XBOX_SERIES', owner_user_id: null },
    ];
    const scriptsById: Record<string, ReturnType<typeof scriptList>> = {
      'c-ps5': scriptList('c-ps5', 'PS5 Sala', 'PS5'),
      'c-ps4': scriptList('c-ps4', 'PS4 Quarto', 'PS4'),
      'c-xbox': scriptList('c-xbox', 'Xbox Sala', 'XBOX_SERIES'),
    };
    const detectPayloads: unknown[] = [];

    await mockApi(
      page,
      {
        id: 'admin-1',
        full_name: 'Admin Teste',
        username: 'adminteste',
        email: 'admin@example.com',
        status: 'active',
        avatar_url: null,
        email_verified: true,
        roles: ['admin'],
        mfa_enabled: true,
        mfa_verified: true,
        has_password: true,
        admin_mfa_required: false,
        permission_overrides: {},
        unread_notifications: 0,
        marketing_opt_in: false,
        created_at: '2026-01-01T00:00:00Z',
      },
      async (path, method, route) => {
        if (path === '/api/admin/owner-reviews') {
          await json(route, []);
          return true;
        }
        if (path === '/api/admin/consoles') {
          await json(route, consoles);
          return true;
        }
        const scriptsMatch = path.match(/^\/api\/admin\/consoles\/([^/]+)\/launch-scripts$/);
        if (scriptsMatch && method === 'GET') {
          await json(route, scriptsById[scriptsMatch[1]]);
          return true;
        }
        if (path === '/api/admin/consoles/c-ps5/launch-scripts/g-1/detect' && method === 'POST') {
          detectPayloads.push(route.request().postDataJSON());
          await json(route, { ok: true, message: 'Concluído', state: 'done', data: {} });
          return true;
        }
        return false;
      },
    );

    await page.goto('/admin/roteiros');

    const consoleSelect = page.getByLabel('Console', { exact: true });
    const startSelect = page.getByLabel('Como o console está agora?');

    await consoleSelect.selectOption('c-ps5');
    await expect(startSelect).toHaveCount(0);

    await page.getByRole('button', { name: 'Reconhecer jogo' }).click();
    await expect.poll(() => detectPayloads).toEqual([{ start: 'auto' }]);
    await page.getByRole('dialog').getByRole('button', { name: 'Fechar' }).click();

    await consoleSelect.selectOption('c-ps4');
    await expect(startSelect).toHaveCount(0);

    await consoleSelect.selectOption('c-xbox');
    await expect(startSelect).toHaveCount(0);
  });

  test('proprietário: não exibe campo "Como o console está agora?" e envia start="auto"', async ({ page }) => {
    const ownerConsoles = [
      {
        id: 'o-ps5',
        code: 'OWN-PS5',
        name: 'Meu PS5',
        platform_code: 'PS5',
        status: 'offline',
        is_published: false,
        review_status: 'approved',
        approved_at: '2026-01-01T00:00:00Z',
        review_notes: '',
        model: 'CFI-1214A',
        serial_number: null,
        location: null,
        description: null,
        psn_account_id: 'psn-1',
        owner_requested_psn_account_id: null,
        pending: null,
      },
      {
        id: 'o-ps4',
        code: 'OWN-PS4',
        name: 'Meu PS4',
        platform_code: 'PS4',
        status: 'offline',
        is_published: false,
        review_status: 'approved',
        approved_at: '2026-01-01T00:00:00Z',
        review_notes: '',
        model: 'CUH-2215A',
        serial_number: null,
        location: null,
        description: null,
        psn_account_id: 'psn-1',
        owner_requested_psn_account_id: null,
        pending: null,
      },
    ];
    const scriptsById: Record<string, ReturnType<typeof scriptList>> = {
      'o-ps5': scriptList('o-ps5', 'Meu PS5', 'PS5'),
      'o-ps4': scriptList('o-ps4', 'Meu PS4', 'PS4'),
    };
    const reviewPayload = {
      status: 'approved',
      notes: '',
      submitted_at: '2026-01-01T00:00:00Z',
      reviewed_at: '2026-01-01T00:00:00Z',
      approved_at: '2026-01-01T00:00:00Z',
      is_published: false,
      agent_linked: true,
      tests_validated: true,
      pending: {},
      missing: [],
      pending_windows: [],
      setup: { connection: true, psn: true, games: true, price: true, availability: true },
      network: {
        download_mbps: 100,
        upload_mbps: 50,
        latency_ms: 15,
        tested_at: '2026-01-01T00:00:00Z',
        min_download_mbps: 50,
        min_upload_mbps: 15,
        passed: true,
      },
      detections: { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 },
    };
    const diagnosticsPayload = {
      run: null,
      validation: {
        validated_at: '2026-01-01T00:00:00Z',
        video_validated_at: '2026-01-01T00:00:00Z',
        audio_validated_at: '2026-01-01T00:00:00Z',
        control_validated_at: '2026-01-01T00:00:00Z',
        heartbeat_validated_at: '2026-01-01T00:00:00Z',
        connection_status: 'online',
        method: 'remote_play',
        network_route: 'internet_psn',
      },
    };
    const detectPayloads: unknown[] = [];

    await mockApi(
      page,
      {
        id: 'owner-1',
        full_name: 'Proprietário Teste',
        username: 'ownerteste',
        email: 'owner@example.com',
        status: 'active',
        avatar_url: null,
        email_verified: true,
        roles: ['client', 'owner'],
        mfa_enabled: false,
        mfa_verified: false,
        has_password: true,
        unread_notifications: 0,
        marketing_opt_in: false,
        created_at: '2026-01-01T00:00:00Z',
      },
      async (path, method, route) => {
        if (path === '/api/owner/program-terms') {
          await json(route, {
            id: 'term-1',
            version: '1.0',
            title: 'Termos do Programa',
            body: '',
            published_at: '2026-01-01T00:00:00Z',
            sections: [],
            accepted_at: '2026-01-01T00:00:00Z',
            is_owner: true,
            is_staff: false,
          });
          return true;
        }
        if (path === '/api/owner/report') {
          await json(route, { date_from: '', date_to: '', consoles: [], rows: [] });
          return true;
        }
        if (path === '/api/owner/consoles') {
          await json(route, ownerConsoles);
          return true;
        }
        if (path === '/api/owner/psn-accounts') {
          await json(route, [{ id: 'psn-1', label: 'Conta Principal', status: 'linked' }]);
          return true;
        }
        if (/^\/api\/owner\/consoles\/[^/]+\/review$/.test(path)) {
          await json(route, reviewPayload);
          return true;
        }
        if (/^\/api\/owner\/consoles\/[^/]+\/connection-settings$/.test(path)) {
          await json(route, { current: { method: 'remote_play', network_route: 'internet_psn' }, pending: null });
          return true;
        }
        if (/^\/api\/owner\/consoles\/[^/]+\/diagnostics$/.test(path)) {
          await json(route, diagnosticsPayload);
          return true;
        }
        const scriptsMatch = path.match(/^\/api\/owner\/consoles\/([^/]+)\/launch-scripts$/);
        if (scriptsMatch && method === 'GET') {
          await json(route, scriptsById[scriptsMatch[1]]);
          return true;
        }
        if (path === '/api/owner/consoles/o-ps5/launch-scripts/g-1/detect' && method === 'POST') {
          detectPayloads.push(route.request().postDataJSON());
          await json(route, { ok: true, message: 'Concluído', state: 'done', data: {} });
          return true;
        }
        return false;
      },
    );

    await payoutReady(page);
    await page.goto('/proprietario#cadastro');

    const startSelect = page.getByLabel('Como o console está agora?');

    await page.locator('tr', { hasText: 'Meu PS5' }).getByRole('button', { name: /^Ações de / }).click();
    await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
    // Card 525: do teste de internet ao de conexão e daí ao Detectar jogo.
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(startSelect).toHaveCount(0);

    // Card 586: confirmação "Entendi" é em memória e precisa ser feita na etapa Detectar jogo.
    const guideBtn = page.getByRole('button', { name: 'Como deixar o console' });
    await expect(guideBtn).toBeVisible();
    await guideBtn.dispatchEvent('click');
    const guideDialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    await expect(guideDialog).toBeVisible();
    await guideDialog.getByRole('switch', { name: /Li e entendi/ }).check();
    await guideDialog.getByRole('button', { name: 'Entendi, reconhecer jogos' }).click();
    await expect(guideDialog).toBeHidden();

    await page.getByRole('button', { name: 'Reconhecer jogo' }).click();
    await expect.poll(() => detectPayloads).toEqual([{ start: 'auto' }]);
    await page.getByRole('dialog').getByRole('button', { name: 'Fechar' }).click();

    await page.getByRole('button', { name: 'Cadastros' }).click();
    await page.locator('tr', { hasText: 'Meu PS4' }).getByRole('button', { name: /^Ações de / }).click();
    await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
    // Card 525: do teste de internet ao de conexão e daí ao Detectar jogo.
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(startSelect).toHaveCount(0);
  });
});

async function setupOwnerGuideMocks(page: Page) {
  const ownerConsoles = [
    {
      id: 'o-ps5',
      code: 'OWN-PS5',
      name: 'Meu PS5',
      platform_code: 'PS5',
      status: 'offline',
      is_published: false,
      review_status: 'approved',
      approved_at: '2026-01-01T00:00:00Z',
      review_notes: '',
      model: 'CFI-1214A',
      serial_number: null,
      location: null,
      description: null,
      psn_account_id: 'psn-1',
      owner_requested_psn_account_id: null,
      pending: null,
    },
    {
      id: 'o-ps4',
      code: 'OWN-PS4',
      name: 'Meu PS4',
      platform_code: 'PS4',
      status: 'offline',
      is_published: false,
      review_status: 'approved',
      approved_at: '2026-01-01T00:00:00Z',
      review_notes: '',
      model: 'CUH-2215A',
      serial_number: null,
      location: null,
      description: null,
      psn_account_id: 'psn-1',
      owner_requested_psn_account_id: null,
      pending: null,
    },
  ];
  const scriptsById: Record<string, ReturnType<typeof scriptList>> = {
    'o-ps5': scriptList('o-ps5', 'Meu PS5', 'PS5'),
    'o-ps4': scriptList('o-ps4', 'Meu PS4', 'PS4'),
  };
  const reviewPayload = {
    status: 'approved',
    notes: '',
    submitted_at: '2026-01-01T00:00:00Z',
    reviewed_at: '2026-01-01T00:00:00Z',
    approved_at: '2026-01-01T00:00:00Z',
    is_published: false,
    agent_linked: true,
    tests_validated: true,
    pending: {},
    missing: [],
    pending_windows: [],
    setup: { connection: true, psn: true, games: true, price: true, availability: true },
    network: {
      download_mbps: 100,
      upload_mbps: 50,
      latency_ms: 15,
      tested_at: '2026-01-01T00:00:00Z',
      min_download_mbps: 50,
      min_upload_mbps: 15,
      passed: true,
    },
    detections: { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 },
  };
  const diagnosticsPayload = {
    run: null,
    validation: {
      validated_at: '2026-01-01T00:00:00Z',
      video_validated_at: '2026-01-01T00:00:00Z',
      audio_validated_at: '2026-01-01T00:00:00Z',
      control_validated_at: '2026-01-01T00:00:00Z',
      heartbeat_validated_at: '2026-01-01T00:00:00Z',
      connection_status: 'online',
      method: 'remote_play',
      network_route: 'internet_psn',
    },
  };

  await mockApi(
    page,
    {
      id: 'owner-1',
      full_name: 'Proprietário Teste',
      username: 'ownerteste',
      email: 'owner@example.com',
      status: 'active',
      avatar_url: null,
      email_verified: true,
      roles: ['client', 'owner'],
      mfa_enabled: false,
      mfa_verified: false,
      has_password: true,
      unread_notifications: 0,
      marketing_opt_in: false,
      created_at: '2026-01-01T00:00:00Z',
    },
    async (path, method, route) => {
      if (path === '/api/owner/program-terms') {
        await json(route, {
          id: 'term-1',
          version: '1.0',
          title: 'Termos do Programa',
          body: '',
          published_at: '2026-01-01T00:00:00Z',
          sections: [],
          accepted_at: '2026-01-01T00:00:00Z',
          is_owner: true,
          is_staff: false,
        });
        return true;
      }
      if (path === '/api/owner/report') {
        await json(route, { date_from: '', date_to: '', consoles: [], rows: [] });
        return true;
      }
      if (path === '/api/owner/consoles') {
        await json(route, ownerConsoles);
        return true;
      }
      if (path === '/api/owner/psn-accounts') {
        await json(route, [{ id: 'psn-1', label: 'Conta Principal', status: 'linked' }]);
        return true;
      }
      if (/^\/api\/owner\/consoles\/[^/]+\/review$/.test(path)) {
        await json(route, reviewPayload);
        return true;
      }
      if (/^\/api\/owner\/consoles\/[^/]+\/connection-settings$/.test(path)) {
        await json(route, { current: { method: 'remote_play', network_route: 'internet_psn' }, pending: null });
        return true;
      }
      if (/^\/api\/owner\/consoles\/[^/]+\/diagnostics$/.test(path)) {
        await json(route, diagnosticsPayload);
        return true;
      }
      const scriptsMatch = path.match(/^\/api\/owner\/consoles\/([^/]+)\/launch-scripts$/);
      if (scriptsMatch && method === 'GET') {
        await json(route, scriptsById[scriptsMatch[1]]);
        return true;
      }
      return false;
    },
  );
}

test.describe('MEL-0057: guia "Como o console deve ficar" adaptado para PS5', () => {
  test('PS5 exibe guia com “Biblioteca de jogos”, abas Jogos/Mídia e sem “Novidades”; PS4 permanece idêntico', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await setupOwnerGuideMocks(page);
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');

    await page.locator('tr', { hasText: 'Meu PS5' }).getByRole('button', { name: /^Ações de / }).click();
    await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
    // Card 525: do teste de internet ao de conexão e daí ao Detectar jogo.
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
    await page.getByRole('button', { name: 'Avançar' }).click();
    await page.getByRole('button', { name: 'Como deixar o console' }).click();

    const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    await expect(dialog).toBeVisible();
    await expect(dialog).not.toContainText(/novidades/i);
    await expect(dialog.locator('.csg-steps')).toContainText('Central de Controle');
    await expect(dialog.locator('.csg-steps')).toContainText('Desligar o PS5');

    const ps5Tab = dialog.getByRole('tab', { name: 'Menu “Biblioteca de jogos”' });
    await expect(ps5Tab).toBeVisible();
    await ps5Tab.click();

    const ps5Scene = dialog.locator('figure.csg-ps5');
    await expect(ps5Scene).toBeVisible();
    await expect(ps5Scene).toHaveAttribute('aria-label', /PS5.*Biblioteca de jogos/);
    await expect(ps5Scene.locator('.csg-ps5-tab.active')).toHaveText('Jogos');
    await expect(ps5Scene.locator('.csg-ps5-nav')).toContainText('Mídia');
    await expect(ps5Scene.locator('.csg-ps5-row')).toContainText('Biblioteca de jogos');
    await expect(ps5Scene.locator('figcaption')).toHaveText(
      'A aba Jogos com Biblioteca de jogos (o último item à direita) selecionada.',
    );

    const ps5Steps = dialog.locator('.csg-steps');
    await expect(ps5Steps).toContainText('Selecione “Biblioteca de jogos”');
    await expect(ps5Steps).toContainText('Não aperte o botão PS estando na tela inicial, pois ele abre a Central de Controle.');
    await expect(dialog).not.toContainText(/novidades/i);

    const ps5Switch = dialog.getByRole('switch', {
      name: 'Li e entendi como o console deve ficar (em repouso ou no menu “Biblioteca de jogos”)',
    });
    const confirmBtn = dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' });
    await expect(confirmBtn).toBeDisabled();
    await ps5Switch.check();
    await expect(confirmBtn).toBeEnabled();
    await confirmBtn.click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole('button', { name: 'Reconhecer jogo' })).toBeEnabled();

    await page.getByRole('button', { name: 'Cadastros' }).click();
    await page.locator('tr', { hasText: 'Meu PS4' }).getByRole('button', { name: /^Ações de / }).click();
    await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
    // Card 525: do teste de internet ao de conexão e daí ao Detectar jogo.
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
    await page.getByRole('button', { name: 'Avançar' }).click();
    await page.getByRole('button', { name: 'Como deixar o console' }).click();

    await expect(dialog).toBeVisible();
    await expect(dialog.locator('.csg-steps')).toContainText('Ative como seu PS4 principal');

    const ps4Tab = dialog.getByRole('tab', { name: 'Menu “Novidades”' });
    await expect(ps4Tab).toBeVisible();
    await ps4Tab.click();

    const ps4Scene = dialog.locator('figure.csg-menu:not(.csg-ps5)');
    await expect(ps4Scene).toBeVisible();
    await expect(ps4Scene.locator('.csg-news')).toContainText('Novidades');
    await expect(ps4Scene.locator('figcaption')).toHaveText(
      'O quadro Novidades (o primeiro à esquerda) selecionado e o perfil Online.',
    );
    await expect(dialog.locator('.csg-steps')).toContainText('Selecione “Novidades”');
    await expect(dialog).not.toContainText(/boas-vindas/i);
    await expect(
      dialog.getByRole('switch', {
        name: 'Li e entendi como o console deve ficar (em repouso ou no menu “Novidades”)',
      }),
    ).toBeVisible();
    await dialog.getByRole('button', { name: 'Fechar' }).click();
  });

  test('mobile: guia PS5 funciona em 375x812 sem overflow horizontal', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 375, height: 812 });
    await setupOwnerGuideMocks(page);
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');

    await page.locator('tr', { hasText: 'Meu PS5' }).getByRole('button', { name: /^Ações de / }).click();
    await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
    // Card 525: do teste de internet ao de conexão e daí ao Detectar jogo.
    await page.getByRole('button', { name: 'Avançar' }).click();
    await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
    await page.getByRole('button', { name: 'Avançar' }).click();
    await page.getByRole('button', { name: 'Como deixar o console' }).click();

    const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('tab', { name: 'Menu “Biblioteca de jogos”' }).click();

    const ps5Scene = dialog.locator('figure.csg-ps5');
    await expect(ps5Scene).toBeVisible();
    await expect(ps5Scene.locator('.csg-ps5-tab.active')).toHaveText('Jogos');
    await expect(ps5Scene.locator('.csg-ps5-nav')).toContainText('Mídia');
    await expect(ps5Scene.locator('.csg-ps5-row')).toContainText('Biblioteca de jogos');
    await expect(dialog).not.toContainText(/novidades/i);

    const overflow = await dialog.evaluate((el) => {
      const scene = el.querySelector<HTMLElement>('figure.csg-ps5');
      return {
        dialog: el.scrollWidth - el.clientWidth,
        scene: scene ? scene.scrollWidth - scene.clientWidth : 0,
      };
    });
    expect(overflow.dialog).toBeLessThanOrEqual(1);
    expect(overflow.scene).toBeLessThanOrEqual(1);

    await dialog
      .getByRole('switch', {
        name: 'Li e entendi como o console deve ficar (em repouso ou no menu “Biblioteca de jogos”)',
      })
      .check();
    await dialog.getByRole('button', { name: 'Entendi, reconhecer jogos' }).click();
    await expect(dialog).toBeHidden();
  });
});
