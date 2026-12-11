import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type SeedBug0056 = {
  owner: { email: string; password: string };
  player: { email: string; password: string };
  console_id: string;
  agent_id: string;
  reservation_id: string;
  session_id: string;
  input_token: string;
  video_generation: number;
};

type Bug0056Inspect = {
  status: string;
  end_reason: string | null;
  seconds_used: number;
  uncredited_seconds: number;
  console_down_since: string | null;
  console_video_generation: number;
  contract_ends_at: string;
  recovery_eligible: boolean;
  recovery_minutes: number;
};

/**
 * Separação explícita de escopo:
 * - [BUG-0056]: primeiro quadro (video-ready), ausência de mídia, cronômetro, reconexão, reinício do agente, IP/MAC/Wi-Fi/cabo.
 * - [CARD-256]: encerramento voluntário (user_ended), garantindo ausência de remarcação ou estorno técnico indevidos.
 * - [BANCADA FÍSICA]: captura real WebRTC H.264/Opus, medição de primeiro frame em hardware PS5/PS4 e oscilação física Wi-Fi/cabo.
 */
test.describe('[BUG-0056] Confirmação de mídia, primeiro quadro, reconexão, rede e reinício do agente @ps5 @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de mídia/sessão BUG-0056 rodam apenas fora de produção.');

  test('[BUG-0056][CT-01][REAL] Primeiro quadro (video-ready) libera entrada, credita espera uma única vez e rejeita token/geração inválidos', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'bug0056-first-frame');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['connecting'], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);

    const beforeState = await playerApi.get(`/sessions/${seed.session_id}`);
    expect(beforeState.status()).toBe(200);
    const beforeJson = (await beforeState.json()) as {
      contract_ends_at: string;
      console_connection: { state: string; had_video: boolean; video_generation: number };
    };
    expect(beforeJson.console_connection.state).toBe('player_connecting');
    expect(beforeJson.console_connection.had_video).toBe(false);

    // Antes do primeiro quadro, comando de entrada é bloqueado (403), mas webrtc-config é permitido (200)
    const blockedInput = await playerApi.post(
      `/sessions/${seed.session_id}/input`,
      { command: { type: 'button', name: 'cross', pressed: true } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(blockedInput.status()).toBe(403);
    expect((await playerApi.get(`/sessions/${seed.session_id}/webrtc-config`, { 'X-Input-Token': seed.input_token })).status()).toBe(200);

    // Sem token -> 403; geração obsoleta -> não credita e mantém console_down_since aberto
    expect((await playerApi.post(`/sessions/${seed.session_id}/video-ready`, { video_generation: 1 })).status()).toBe(403);
    const staleReady = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: 0 },
      { 'X-Input-Token': seed.input_token },
    );
    expect(staleReady.status()).toBe(200);
    expect((await staleReady.json()).credited).toBe(false);

    // Confirmação legítima do primeiro quadro credita uma única vez e muda para connected
    const okReady = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: seed.video_generation },
      { 'X-Input-Token': seed.input_token },
    );
    expect(okReady.status()).toBe(200);
    expect((await okReady.json()).credited).toBe(true);

    const afterState = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as {
      contract_ends_at: string;
      console_connection: { state: string; had_video: boolean };
    };
    expect(afterState.console_connection.state).toBe('connected');
    expect(afterState.console_connection.had_video).toBe(true);
    expect(Date.parse(afterState.contract_ends_at)).toBeGreaterThan(Date.parse(beforeJson.contract_ends_at));

    // Reenvio idempotente de video-ready não estende o prazo novamente
    const dupReady = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: seed.video_generation },
      { 'X-Input-Token': seed.input_token },
    );
    expect(dupReady.status()).toBe(200);
    expect((await dupReady.json()).credited).toBe(false);
    const afterDup = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as { contract_ends_at: string };
    expect(afterDup.contract_ends_at).toBe(afterState.contract_ends_at);
  });

  test('[BUG-0056][CT-02][REAL] Ausência de mídia até o prazo encerra sessão por falha sem descontar segundos do jogador', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'bug0056-no-media');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['connecting'], qa.databaseUrl);

    const after = runDbHelper<Bug0056Inspect>('bug0056-action', ['expire_no_media', seed.session_id, '130'], qa.databaseUrl);
    expect(after.status).toBe('ended');
    expect(after.end_reason).toBe('failure');
    expect(after.seconds_used).toBe(0);
    expect(after.recovery_eligible).toBe(true);
    expect(after.recovery_minutes).toBe(30);
  });

  test('[BUG-0056][CT-03][REAL] Queda congela cronômetro e reconexão com nova geração credita tempo parado', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'bug0056-reconnect');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['active'], qa.databaseUrl);
    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);

    const preDrop = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as { contract_ends_at: string };
    const { video_generation: newGen } = runDbHelper<{ video_generation: number }>(
      'bug0056-action',
      ['drop_and_reconnect', seed.session_id],
      qa.databaseUrl,
    );

    // Durante a queda, input é bloqueado (403) e o estado reflete reconexão
    const blockedInput = await playerApi.post(
      `/sessions/${seed.session_id}/input`,
      { command: { type: 'button', name: 'cross', pressed: true } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(blockedInput.status()).toBe(403);

    const downView = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as {
      remaining_seconds: number;
      console_connection: { state: string; video_generation: number };
    };
    expect(downView.console_connection.state).toBe('player_connecting');
    expect(downView.console_connection.video_generation).toBe(newGen);

    // Novo quadro confirmado com a geração atualizada credita a queda e retorna para connected
    const readyRes = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: newGen },
      { 'X-Input-Token': seed.input_token },
    );
    expect(readyRes.status()).toBe(200);
    expect((await readyRes.json()).credited).toBe(true);

    const postReconnect = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as {
      contract_ends_at: string;
      console_connection: { state: string };
    };
    expect(postReconnect.console_connection.state).toBe('connected');
    expect(Date.parse(postReconnect.contract_ends_at)).toBeGreaterThan(Date.parse(preDrop.contract_ends_at));
  });

  test('[BUG-0056][CT-04][REAL] Reinício do agente / geração antiga não reabre controle nem credita sessão protegida', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'bug0056-agent-restart');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['connecting'], qa.databaseUrl);
    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);

    // 1. Sem guarda de perfil: geração obsoleta (0 != 1) após reinício não credita video-ready
    const staleRes = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: 0 },
      { 'X-Input-Token': seed.input_token },
    );
    expect(staleRes.status()).toBe(200);
    expect((await staleRes.json()).credited).toBe(false);

    // 2. Com guarda de perfil ativado após reinício sem prova exclusiva válida: input e video-ready bloqueiam com 403
    runDbHelper('bug0056-action', ['set_agent_restart_guard', seed.session_id], qa.databaseUrl);
    const inputRes = await playerApi.post(
      `/sessions/${seed.session_id}/input`,
      { command: { type: 'button', name: 'cross', pressed: true } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(inputRes.status()).toBe(403);

    const blockedReady = await playerApi.post(
      `/sessions/${seed.session_id}/video-ready`,
      { video_generation: 0 },
      { 'X-Input-Token': seed.input_token },
    );
    expect(blockedReady.status()).toBe(403);
  });

  test('[BUG-0056][CT-05][REAL] Valida configuração IP/identificador (LAN cabo/Wi-Fi vs internet_psn) sem vazar host público', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'bug0056-ip-mac-route');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['active'], qa.databaseUrl);

    const ownerApi = qa.newClient();
    await ownerApi.login(seed.owner.email, seed.owner.password);
    const endpoint = `/owner/consoles/${seed.console_id}/connection-settings`;

    // 1. Rede local (cabo/Wi-Fi LAN) aceita IP local e identificador e descarta public_host/public_port
    const lanRes = await ownerApi.put(endpoint, {
      method: 'remote_play_native',
      network_route: 'lan',
      internal_host: '192.168.1.55',
      console_identifier: 'PS5-QA-AABBCCDDEEFF',
      public_host: '203.0.113.10',
      public_port: 9999,
      resolution: '1080p',
      fps: 60,
      bitrate_kbps: 6000,
    });
    expect(lanRes.status(), `LAN config falhou: ${await lanRes.text()}`).toBe(200);
    const lanBody = (await lanRes.json()) as { network_route: string; internal_host: string; console_identifier: string };
    expect(lanBody.network_route).toBe('lan');
    expect(lanBody.internal_host).toBe('192.168.1.55');
    expect(lanBody.console_identifier).toBe('PS5-QA-AABBCCDDEEFF');

    const getRes = await ownerApi.get(endpoint);
    expect(getRes.status()).toBe(200);
    const getBody = (await getRes.json()) as {
      pending: { network_route: string; internal_host: string; public_host?: string | null; public_port?: number | null };
    };
    expect(getBody.pending.network_route).toBe('lan');
    expect(getBody.pending.internal_host).toBe('192.168.1.55');
    expect(getBody.pending.public_host ?? null).toBeNull();
    expect(getBody.pending.public_port ?? null).toBeNull();

    // 2. Host inválido em LAN é rejeitado com 422 e campos extras (ex.: agent_id) são bloqueados
    const badIpRes = await ownerApi.put(endpoint, {
      method: 'remote_play_native',
      network_route: 'lan',
      internal_host: 'host invalido!',
      console_identifier: 'PS5-QA-AABBCCDDEEFF',
    });
    expect(badIpRes.status()).toBe(422);

    const extraFieldRes = await ownerApi.put(endpoint, {
      method: 'remote_play_native',
      agent_id: seed.agent_id,
      network_route: 'lan',
      internal_host: '192.168.1.55',
      console_identifier: 'PS5-QA-AABBCCDDEEFF',
    });
    expect(extraFieldRes.status()).toBe(422);

    // 3. Rota internet_psn sem vínculo PS5 PSN é recusada (422) e não sobrescreve a proposta LAN
    const psnRes = await ownerApi.put(endpoint, {
      method: 'remote_play_native',
      network_route: 'internet_psn',
      internal_host: '192.168.1.55',
      console_identifier: 'PS5-QA-AABBCCDDEEFF',
    });
    expect(psnRes.status()).toBe(422);
    expect((await psnRes.json()).code).toBe('ps5_selection_required');

    const getAfter = (await (await ownerApi.get(endpoint)).json()) as {
      pending: { network_route: string; internal_host: string };
    };
    expect(getAfter.pending.network_route).toBe('lan');
    expect(getAfter.pending.internal_host).toBe('192.168.1.55');
  });
});

test.describe('[CARD-256] Encerramento voluntário sem remarcação ou estorno técnico indevidos @ps5 @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de encerramento voluntário rodam apenas fora de produção.');

  test('[CARD-256][CT-01][UI-MOCK] Encerramento voluntário envia POST /sessions/:id/end e não exibe remarcação/estorno técnico', async ({
    page,
  }) => {
    assertNotProduction('card256-voluntary-end-ui');
    const endedCalls: string[] = [];

    await page.addInitScript(() => {
      sessionStorage.setItem('lp_input_sess-vol', 'tok-vol');
    });

    let sessionStatus = 'active';
    await installMockApi(page, makeUserSession(['client']), ({ route, path, method }) => {
      if (path === '/api/me/bindings') {
        route.fulfill({ json: { bindings: { keys: {}, mouse_look: false, mouse_sensitivity: 1, show_stream_stats: false } } });
        return true;
      }
      if (path === '/api/sessions/sess-vol' && method === 'GET') {
        route.fulfill({
          json: {
            id: 'sess-vol',
            reservation_id: 'res-vol',
            status: sessionStatus,
            game: 'Gran Turismo 7',
            slug: 'gt7',
            console: 'PS5-01',
            contract_ends_at: '2099-01-01T00:00:00Z',
            server_time: '2026-12-09T12:00:00Z',
            remaining_seconds: 1800,
            input_device: 'gamepad',
            simulated: true,
            metrics: null,
            end_reason: sessionStatus === 'ended' ? 'user_ended' : null,
            console_connection: {
              state: sessionStatus === 'ended' ? 'connected' : 'connecting',
              since: sessionStatus === 'ended' ? null : '2026-12-09T12:00:00Z',
              deadline: sessionStatus === 'ended' ? null : '2026-12-09T12:02:00Z',
              video_generation: 1,
              uncredited_seconds: 0,
              recovery_available: false,
              had_video: false,
            },
          },
        });
        return true;
      }
      if (path === '/api/sessions/sess-vol/end' && method === 'POST') {
        endedCalls.push(path);
        sessionStatus = 'ended';
        route.fulfill({ json: { ok: true } });
        return true;
      }
      return false;
    });

    await page.goto('/jogar/sess-vol', { waitUntil: 'domcontentloaded' });
    await expect(page.getByText('Gran Turismo 7')).toBeVisible({ timeout: 15_000 });

    await page.getByRole('button', { name: /Encerrar/i }).first().click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: /Encerrar/i }).first().click();

    await expect.poll(() => endedCalls.length).toBe(1);
    await expect(page.getByText(/Você encerrou a sessão/i)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole('link', { name: /Remarcar ou receber estorno/i })).toHaveCount(0);
  });

  test('[CARD-256][CT-02][REAL] Encerramento voluntário de sessão ativa nunca libera remarcação nem estorno técnico (409)', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'card256-active-voluntary-end');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['active'], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);

    const endRes = await playerApi.post(`/sessions/${seed.session_id}/end`, {});
    expect(endRes.status()).toBe(200);

    const state = (await (await playerApi.get(`/sessions/${seed.session_id}`)).json()) as {
      status: string;
      end_reason: string;
      console_connection: { recovery_available: boolean };
    };
    expect(state.status).toBe('ended');
    expect(state.end_reason).toBe('user_ended');
    expect(state.console_connection.recovery_available).toBe(false);

    const recRes = await playerApi.get(`/reservations/${seed.reservation_id}/recovery`);
    expect(recRes.status()).toBe(409);
    expect((await recRes.json()).code).toBe('not_recoverable');
  });

  test('[CARD-256][CT-03][REAL] Encerramento voluntário após vídeo confirmado ou em espera nunca concede estorno integral dos minutos restantes', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'card256-prevideo-voluntary-end');
    const seed = runDbHelper<SeedBug0056>('seed-bug0056', ['connecting'], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);

    const endRes = await playerApi.post(`/sessions/${seed.session_id}/end`, {});
    expect(endRes.status()).toBe(200);

    const inspect = runDbHelper<Bug0056Inspect>('bug0056-action', ['inspect', seed.session_id], qa.databaseUrl);
    expect(inspect.status).toBe('ended');
    expect(inspect.end_reason).toBe('user_ended');
    // O tempo restante (~29 min) após encerramento voluntário nunca gera recuperação; no máximo a espera técnica não creditada (~10s -> 1 min)
    expect(inspect.recovery_minutes).toBeLessThanOrEqual(1);
    expect(inspect.recovery_minutes).toBeLessThan(30);
  });
});
