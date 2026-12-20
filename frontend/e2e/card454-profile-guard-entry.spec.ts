import { expect, test } from '@playwright/test';

test('sessão com proteção de perfil exige clique em Jogar aqui para aba sem token', async ({ page }) => {
  let joins = 0;
  let connectionId = 'conn-initial';
  let profileGeneration = 5;
  let consoleState: 'connected' | 'player_connecting' = 'connected';

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reservations/res454/join')) {
      joins++;
      connectionId = `conn-joined-${joins}`;
      return route.fulfill({
        json: { session_id: 'sess454', input_token: `token-${joins}`, connection_id: connectionId },
      });
    }
    const json = path.endsWith('/me/session')
      ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance')
        ? { state: 'off' }
        : path.endsWith('/features')
          ? { spectator_mode_enabled: false, keyboard_mouse_enabled: true }
          : path.endsWith('/sessions/sess454')
            ? {
                id: 'sess454',
                status: 'active',
                game: 'Jogo',
                console: 'PS5',
                platform_code: 'PS5',
                reservation_id: 'res454',
                input_device: 'gamepad',
                simulated: true,
                spectator_broadcast_allowed: false,
                remaining_seconds: 3600,
                connection_id: connectionId,
                profile_guard_enabled: true,
                profile_generation: profileGeneration,
                profile_state: null,
                console_connection: {
                  state: consoleState,
                  since: null,
                  deadline: null,
                  video_generation: 1,
                  uncredited_seconds: 0,
                  recovery_available: false,
                  had_video: true,
                },
                server_time: new Date(now).toISOString(),
                contract_ends_at: new Date(now + 3600000).toISOString(),
                metrics: null,
                end_reason: null,
              }
            : [];
    return route.fulfill({ json });
  });

  await page.goto('/jogar/sess454');
  const playHereButton = page.getByRole('button', { name: 'Jogar aqui' });
  await expect(playHereButton).toBeVisible();
  await expect(playHereButton).toBeEnabled();
  await expect(page.getByText('Transmissão para a fila')).toHaveCount(0);

  // Mesmo após a verificação inicial da aba e mudanças de estado, não pode entrar sozinha.
  await page.waitForTimeout(800);
  expect(joins).toBe(0);

  profileGeneration = 6;
  consoleState = 'player_connecting';
  await page.waitForTimeout(5500);
  expect(joins).toBe(0);

  consoleState = 'connected';
  const reloaded = page.waitForEvent('load');
  await playHereButton.click();
  await reloaded;

  await expect.poll(() => joins).toBe(1);
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('lp_input_sess454'))).toBe('token-1');
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('lp_conn_sess454'))).toBe('conn-joined-1');
  await expect(page.getByText('Stream simulado')).toBeVisible();
  await page.waitForTimeout(800);
  expect(joins).toBe(1);
});

test('aba sem token não derruba aba ativa até clicar em Jogar aqui, e ao clicar transfere o controle', async ({ context, page }) => {
  let joins = 0;
  let connectionId = 'conn-1';

  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reservations/res454b/join')) {
      joins++;
      connectionId = `conn-${joins + 1}`;
      return route.fulfill({
        json: { session_id: 'sess454b', input_token: `token-${joins + 1}`, connection_id: connectionId },
      });
    }
    const json = path.endsWith('/me/session')
      ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance')
        ? { state: 'off' }
        : path.endsWith('/features')
          ? { spectator_mode_enabled: false }
          : path.endsWith('/sessions/sess454b')
            ? {
                id: 'sess454b',
                status: 'active',
                game: 'Jogo',
                console: 'PS5',
                reservation_id: 'res454b',
                input_device: 'gamepad',
                simulated: true,
                spectator_broadcast_allowed: false,
                remaining_seconds: 3600,
                connection_id: connectionId,
                profile_guard_enabled: true,
                profile_generation: 3,
                profile_state: null,
                server_time: new Date(now).toISOString(),
                contract_ends_at: new Date(now + 3600000).toISOString(),
                metrics: null,
                end_reason: null,
              }
            : [];
    return route.fulfill({ json });
  });

  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_sess454b', 'token-1');
    sessionStorage.setItem('lp_conn_sess454b', 'conn-1');
  });
  await page.goto('/jogar/sess454b');
  await expect(page.getByText('Stream simulado')).toBeVisible();

  // Nova aba limpa (sem sessionStorage herdado) não assume sozinha nem derruba a aba ativa.
  const second = await context.newPage();
  await second.goto('/jogar/sess454b');
  const playHere = second.getByRole('button', { name: 'Jogar aqui' });
  await expect(playHere).toBeVisible();
  await second.waitForTimeout(800);
  expect(joins).toBe(0);
  await expect(page.getByText('Esta sessão foi aberta em', { exact: false })).toHaveCount(0);

  // Clique explícito assume nesta aba e derruba a aba anterior.
  const reloaded = second.waitForEvent('load');
  await playHere.click();
  await reloaded;
  await expect.poll(() => joins).toBe(1);
  await expect(page.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible();
  await expect.poll(() => second.evaluate(() => sessionStorage.getItem('lp_conn_sess454b'))).toBe('conn-2');
  await second.close();
});

test('aba duplicada com token em sessão protegida derruba aba anterior e reload da mesma aba não chama join', async ({ context, page }) => {
  let joins = 0;
  let connectionId = 'conn-1';

  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reservations/res454c/join')) {
      joins++;
      connectionId = `conn-${joins + 1}`;
      return route.fulfill({
        json: { session_id: 'sess454c', input_token: `token-${joins + 1}`, connection_id: connectionId },
      });
    }
    const json = path.endsWith('/me/session')
      ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance')
        ? { state: 'off' }
        : path.endsWith('/features')
          ? { spectator_mode_enabled: false }
          : path.endsWith('/sessions/sess454c')
            ? {
                id: 'sess454c',
                status: 'active',
                game: 'Jogo',
                console: 'PS5',
                reservation_id: 'res454c',
                input_device: 'gamepad',
                simulated: true,
                spectator_broadcast_allowed: false,
                remaining_seconds: 3600,
                connection_id: connectionId,
                profile_guard_enabled: true,
                profile_generation: 3,
                profile_state: null,
                server_time: new Date(now).toISOString(),
                contract_ends_at: new Date(now + 3600000).toISOString(),
                metrics: null,
                end_reason: null,
              }
            : [];
    return route.fulfill({ json });
  });

  await page.addInitScript(() => {
    if (!sessionStorage.getItem('lp_input_sess454c')) {
      sessionStorage.setItem('lp_input_sess454c', 'token-1');
      sessionStorage.setItem('lp_conn_sess454c', 'conn-1');
    }
  });
  await page.goto('/jogar/sess454c');
  await expect(page.getByText('Stream simulado')).toBeVisible();

  // Reconexão normal da mesma aba (reload) mantém a conexão sem chamar join.
  await page.reload();
  await expect(page.getByText('Stream simulado')).toBeVisible();
  await page.waitForTimeout(800);
  expect(joins).toBe(0);

  // Duplicar a aba ativa herda o token e transfere o controle (regra do card 455).
  const popupPromise = page.waitForEvent('popup');
  await page.evaluate(() => window.open('/jogar/sess454c', '_blank'));
  const duplicate = await popupPromise;
  await expect.poll(() => joins).toBe(1);
  await expect(page.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible();
  await expect.poll(() => duplicate.evaluate(() => sessionStorage.getItem('lp_conn_sess454c'))).toBe('conn-2');
  await duplicate.close();
});

test('aba sem token não entra sozinha após interrupção e reconfirmação do perfil', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T12:25:00Z') });
  let recovered = false;
  let joins = 0;

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/reservations/res454d/join')) {
      joins++;
      return route.fulfill({
        json: { session_id: 'sess454d', input_token: `token-${joins}`, connection_id: `conn-new-${joins}` },
      });
    }
    const json = path.endsWith('/me/session')
      ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance')
        ? { state: 'off' }
        : path.endsWith('/features')
          ? { spectator_mode_enabled: false }
          : path.endsWith('/sessions/sess454d')
            ? {
                id: 'sess454d',
                status: 'active',
                game: 'Jogo',
                console: 'PS5',
                reservation_id: 'res454d',
                input_device: 'gamepad',
                simulated: true,
                spectator_broadcast_allowed: false,
                remaining_seconds: 2100,
                connection_id: 'conn-other',
                profile_guard_enabled: true,
                profile_generation: recovered ? 9 : 7,
                profile_state: recovered ? null : 'interrompida',
                profile_unavailable_since: recovered ? null : '2026-12-02T12:25:00Z',
                console_connection: {
                  state: recovered ? 'connected' : 'reconnecting',
                  since: recovered ? null : '2026-12-02T12:25:00Z',
                  deadline: '2026-12-02T12:40:00Z',
                  video_generation: recovered ? 1 : 0,
                  uncredited_seconds: 0,
                  recovery_available: false,
                },
                server_time: recovered ? '2026-12-02T12:30:00Z' : '2026-12-02T12:25:00Z',
                contract_ends_at: '2026-12-02T13:00:00Z',
                metrics: null,
                end_reason: null,
              }
            : [];
    return route.fulfill({ json });
  });

  await page.goto('/jogar/sess454d');
  await expect(page.getByText('Aguardando nova confirmação do perfil cadastrado.', { exact: false })).toBeVisible();
  const playHere = page.getByRole('button', { name: 'Jogar aqui' });
  await expect(playHere).toBeDisabled();

  await page.clock.runFor(6_000);
  expect(joins).toBe(0);

  recovered = true;
  await page.clock.runFor(6_000);
  await expect(page.getByText('Aguardando nova confirmação do perfil cadastrado.', { exact: false })).toHaveCount(0);
  await expect(playHere).toBeEnabled();
  await page.clock.runFor(10_000);
  expect(joins).toBe(0);

  const reloaded = page.waitForEvent('load');
  await playHere.click();
  await reloaded;
  await expect.poll(() => joins).toBe(1);
});
