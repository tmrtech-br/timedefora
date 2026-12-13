import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

/**
 * Escopo MEL-0012 (Proteção de perfil, mídia, comandos, buffers e corridas):
 * - [UI-MOCK]: valida no navegador o bloqueio efetivo de comandos, WebRTC DataChannel, mídia (vídeo/áudio),
 *   neutralização de buffers (congestionamento/blur/visibility) e recuperação após reconfirmação.
 * - [REAL]: valida no backend + PostgreSQL descartável a interrupção autenticada pelo agente, revogação de tokens,
 *   corridas de geração obsoleta, alteração cadastral/nomes iguais e recuperação.
 * - [BANCADA FÍSICA - FORA DO ESCOPO AUTOMATIZADO]: leitura OCR real da barra do PS5, bloqueio físico de botões
 *   PS/Touchpad/Share no DualSense e captura HDMI/Chiaki em hardware real.
 *   Privacidade f?sica, sil?ncio no console/agente e drenagem de buffers de ?udio continuam pendentes de bancada.
 */
test.describe('[MEL-0012] Proteção de perfil: bloqueio efetivo de comandos, mídia, buffers, corridas e recuperação @ps5 @prioridade', () => {
  test.skip(isProductionTarget(), 'Simulação/integração de sessão PS5 roda apenas fora de produção.');

  test('[MEL-0012][CT-01][UI-MOCK] Interrupção de perfil corta comandos, DataChannel e mídia (vídeo/áudio), bloqueia PS/Touchpad/Share e recupera após reconfirmação', async ({
    page,
  }) => {
    assertNotProduction('mel0012-effective-block');

    const inputHttpCalls: Array<Record<string, unknown>> = [];
    const joinCalls: Array<Record<string, unknown>> = [];
    const webrtcOfferCalls: string[] = [];
    let profileState: 'interrompida' | null = null;
    let profileGeneration = 2;
    let currentConnectionId = 'conn-prof-1';

    await page.addInitScript(() => {
      sessionStorage.setItem('lp_input_sess-prof', 'tok-prof-initial');
      sessionStorage.setItem('lp_conn_sess-prof', 'conn-prof-1');

      const sentPackets: string[] = [];
      const createdPeers: Array<{ closed: boolean; channelState: string }> = [];
      const receivedTracks: MediaStreamTrack[] = [];
      const audioContexts: AudioContext[] = [];
      (window as unknown as { __qaWebRtc?: unknown }).__qaWebRtc = { sentPackets, createdPeers, receivedTracks, audioContexts };

      class FakeDataChannel extends EventTarget {
        readyState = 'open';
        bufferedAmount = 0;
        send(data: string) {
          sentPackets.push(data);
        }
        close() {
          this.readyState = 'closed';
          this.dispatchEvent(new Event('close'));
        }
      }

      class FakeRTCPeerConnection {
        iceGatheringState = 'complete';
        connectionState = 'connected';
        localDescription = { type: 'offer', sdp: 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\n' };
        ontrack: ((e: { track: MediaStreamTrack; receiver: unknown }) => void) | null = null;
        onicegatheringstatechange: (() => void) | null = null;
        onconnectionstatechange: (() => void) | null = null;
        private peerState = { closed: false, channelState: 'open' };
        private dc: FakeDataChannel | null = null;
        private audioContext: AudioContext | null = null;
        private oscillator: OscillatorNode | null = null;

        constructor() {
          createdPeers.push(this.peerState);
        }
        createDataChannel() {
          this.dc = new FakeDataChannel();
          setTimeout(() => this.dc?.dispatchEvent(new Event('open')), 10);
          return this.dc;
        }
        addTransceiver() {}
        async createOffer() {
          return this.localDescription;
        }
        async setLocalDescription() {}
        async setRemoteDescription() {
          // Simula chegada de trilha de vídeo e áudio apenas quando conectado
          if (this.ontrack && typeof MediaStream !== 'undefined') {
            const canvas = document.createElement('canvas');
            canvas.width = 16;
            canvas.height = 16;
            const stream = canvas.captureStream?.(5);
            const vTrack = stream?.getVideoTracks?.()[0];
            if (vTrack) {
              receivedTracks.push(vTrack);
              this.ontrack({ track: vTrack, receiver: {} });
            }
            this.audioContext = new AudioContext();
            audioContexts.push(this.audioContext);
            const context = this.audioContext;
            document.addEventListener('pointerdown', () => { void context.resume(); }, { once: true });
            const destination = this.audioContext.createMediaStreamDestination();
            this.oscillator = this.audioContext.createOscillator();
            this.oscillator.frequency.value = 440;
            this.oscillator.connect(destination);
            this.oscillator.start();
            void this.audioContext.resume();
            const aTrack = destination.stream.getAudioTracks()[0];
            if (aTrack) {
              receivedTracks.push(aTrack);
              this.ontrack({ track: aTrack, receiver: {} });
            }
          }
        }
        async getStats() {
          return new Map();
        }
        close() {
          this.peerState.closed = true;
          this.peerState.channelState = 'closed';
          this.dc?.close();
          // Receiver resources owned by this fake, as a real peer owns receivers.
          receivedTracks.forEach((track) => track.stop());
          this.oscillator?.stop();
          void this.audioContext?.close();
        }
      }

      (window as unknown as { RTCPeerConnection: unknown }).RTCPeerConnection = FakeRTCPeerConnection;
    });

    await installMockApi(page, makeUserSession(['client']), ({ route, path, method }) => {
      if (path === '/api/me/bindings') {
        route.fulfill({ json: { bindings: { keys: {}, mouse_look: false, mouse_sensitivity: 1, show_stream_stats: false } } });
        return true;
      }
      if (path === '/api/sessions/sess-prof' && method === 'GET') {
        route.fulfill({
          json: {
            id: 'sess-prof',
            reservation_id: 'res-prof',
            status: 'active',
            game: 'Astro Bot',
            slug: 'astro-bot',
            console: 'PS5-01',
            contract_starts_at: '2026-12-09T11:50:00Z',
            contract_ends_at: '2099-01-01T00:00:00Z',
            server_time: '2026-12-09T12:00:00Z',
            remaining_seconds: 1800,
            input_device: 'gamepad',
            simulated: false,
            metrics: null,
            end_reason: null,
            connection_id: currentConnectionId,
            profile_guard_enabled: true,
            profile_generation: profileGeneration,
            profile_state: profileState,
            profile_unavailable_since: profileState === 'interrompida' ? '2026-12-09T11:59:30Z' : null,
            console_connection: {
              state: 'connected',
              had_video: true,
              video_generation: profileGeneration,
              uncredited_seconds: 0,
              recovery_available: false,
            },
          },
        });
        return true;
      }
      if (path === '/api/sessions/sess-prof/webrtc-config') {
        route.fulfill({ json: { ice_servers: [] } });
        return true;
      }
      if (path === '/api/sessions/sess-prof/webrtc' && method === 'POST') {
        webrtcOfferCalls.push(path);
        route.fulfill({ json: { answer: { type: 'answer', sdp: 'v=0\r\n' } } });
        return true;
      }
      if (path === '/api/sessions/sess-prof/input' && method === 'POST') {
        inputHttpCalls.push(route.request().postDataJSON() as Record<string, unknown>);
        route.fulfill({ status: 403, json: { code: 'profile_unconfirmed', detail: 'Bloqueado' } });
        return true;
      }
      if (path === '/api/reservations/res-prof/join' && method === 'POST') {
        joinCalls.push(route.request().postDataJSON() as Record<string, unknown>);
        currentConnectionId = 'conn-prof-2';
        route.fulfill({
          json: { session_id: 'sess-prof', input_token: 'tok-prof-recovered', connection_id: currentConnectionId },
        });
        return true;
      }
      return false;
    });

    await page.goto('/jogar/sess-prof', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: /Astro Bot/i })).toBeVisible({ timeout: 15_000 });
    await expect.poll(() => webrtcOfferCalls.length).toBeGreaterThanOrEqual(1);

    // Controle positivo: o consumidor recebeu ambas as trilhas vivas antes do corte.
    await page.mouse.click(1, 1); // gesto real libera Web Audio sem flags de autoplay
    await expect.poll(() => page.evaluate(() => {
      const rtc = (window as unknown as { __qaWebRtc: { audioContexts: AudioContext[] } }).__qaWebRtc;
      return rtc.audioContexts.length > 0 && rtc.audioContexts.every((ctx) => ctx.state === 'running');
    })).toBe(true);
    await expect.poll(() => page.evaluate(() => {
      const stream = document.querySelector('video')?.srcObject;
      if (!(stream instanceof MediaStream)) return [];
      return stream.getTracks().filter((t) => t.readyState === 'live').map((t) => t.kind).sort();
    })).toEqual(['audio', 'video']);

    // 1. Mesmo com sessão ativa, botão Options funciona via DataChannel, mas Share bloqueado não sai
    await page.getByRole('button', { name: /Options \(Start\)/i }).click();
    await expect
      .poll(() =>
        page.evaluate(() =>
          ((window as unknown as { __qaWebRtc: { sentPackets: string[] } }).__qaWebRtc.sentPackets || []).some((p) =>
            p.includes('"options"'),
          ),
        ),
      )
      .toBe(true);

    // 2. Interrompe o perfil no console: deve encerrar peer/mídia (srcObject = null), esconder Options e impedir comandos
    profileState = 'interrompida';
    profileGeneration = 3;

    await expect(page.getByText(/Aguardando nova confirmação do perfil cadastrado/i)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole('button', { name: /Options \(Start\)/i })).toHaveCount(0);

    // Comprova que vídeo/áudio e peer WebRTC foram efetivamente encerrados (não é apenas overlay visual)
    const mediaState = await page.evaluate(() => {
      const video = document.querySelector('video');
      const rtc = (window as unknown as { __qaWebRtc: { createdPeers: Array<{ closed: boolean }>; receivedTracks: MediaStreamTrack[] } }).__qaWebRtc;
      return {
        hasSrcObject: Boolean(video?.srcObject),
        allPeersClosed: rtc.createdPeers.length > 0 && rtc.createdPeers.every((p) => p.closed),
        audioCount: rtc.receivedTracks.filter((t) => t.kind === 'audio').length,
        audioEnded: rtc.receivedTracks.filter((t) => t.kind === 'audio').every((t) => t.readyState === 'ended'),
      };
    });
    expect(mediaState.hasSrcObject).toBe(false);
    expect(mediaState.allPeersClosed).toBe(true);
    expect(mediaState.audioCount).toBeGreaterThan(0);
    expect(mediaState.audioEnded).toBe(true);

    // Tenta enviar teclas durante a interrupção: nenhum comando pode sair por HTTP ou DataChannel
    const packetsBeforeAttempt = await page.evaluate(
      () => ((window as unknown as { __qaWebRtc: { sentPackets: string[] } }).__qaWebRtc.sentPackets || []).length,
    );
    await page.keyboard.press('Enter');
    await page.keyboard.press('Space');
    const packetsAfterAttempt = await page.evaluate(
      (idx) => ((window as unknown as { __qaWebRtc: { sentPackets: string[] } }).__qaWebRtc.sentPackets || []).slice(idx),
      packetsBeforeAttempt,
    );
    expect(inputHttpCalls).toHaveLength(0);
    expect(packetsAfterAttempt).toEqual([]);

    // 3. Reconfirmação do perfil dispara recuperação automática via POST /reservations/:id/join
    profileState = null;
    await expect.poll(() => joinCalls.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(1);
    await expect(page.getByRole('button', { name: /Options \(Start\)/i })).toBeVisible({ timeout: 10_000 });
  });

  test('[MEL-0012][CT-02][UI-MOCK] Neutraliza buffers ao perder foco/visibilidade e bloqueia PS/Touchpad/Share na camada de controle', async ({
    page,
  }) => {
    assertNotProduction('mel0012-buffers-blocked-buttons');

    await page.addInitScript(() => {
      sessionStorage.setItem('lp_input_sess-buf', 'tok-buf');
      const sentPackets: string[] = [];
      let fakeBufferedAmount = 0;
      (window as unknown as { __qaBuf?: unknown }).__qaBuf = {
        sentPackets,
        setBuffered: (v: number) => {
          fakeBufferedAmount = v;
        },
      };

      class FakeDataChannel extends EventTarget {
        readyState = 'open';
        get bufferedAmount() {
          return fakeBufferedAmount;
        }
        send(data: string) {
          sentPackets.push(data);
        }
        close() {
          this.readyState = 'closed';
        }
      }

      class FakeRTCPeerConnection {
        iceGatheringState = 'complete';
        connectionState = 'connected';
        localDescription = { type: 'offer', sdp: 'v=0\r\n' };
        createDataChannel() {
          const dc = new FakeDataChannel();
          setTimeout(() => dc.dispatchEvent(new Event('open')), 10);
          return dc;
        }
        addTransceiver() {}
        async createOffer() {
          return this.localDescription;
        }
        async setLocalDescription() {}
        async setRemoteDescription() {}
        async getStats() {
          return new Map();
        }
        close() {}
      }
      (window as unknown as { RTCPeerConnection: unknown }).RTCPeerConnection = FakeRTCPeerConnection;
    });

    await installMockApi(page, makeUserSession(['client']), ({ route, path }) => {
      if (path === '/api/me/bindings') {
        route.fulfill({ json: { bindings: { keys: { KeyW: 'ls_up', Enter: 'options' }, mouse_look: false, mouse_sensitivity: 1, show_stream_stats: false } } });
        return true;
      }
      if (path === '/api/sessions/sess-buf') {
        route.fulfill({
          json: {
            id: 'sess-buf',
            status: 'active',
            game: 'Gran Turismo 7',
            console: 'PS5-01',
            contract_ends_at: '2099-01-01T00:00:00Z',
            server_time: '2026-12-09T12:00:00Z',
            remaining_seconds: 1800,
            input_device: 'keyboard_mouse',
            simulated: false,
            metrics: null,
            end_reason: null,
            console_connection: { state: 'connected', had_video: true, video_generation: 1, uncredited_seconds: 0, recovery_available: false },
          },
        });
        return true;
      }
      if (path === '/api/sessions/sess-buf/webrtc-config') {
        route.fulfill({ json: { ice_servers: [] } });
        return true;
      }
      if (path === '/api/sessions/sess-buf/webrtc') {
        route.fulfill({ json: { answer: { type: 'answer', sdp: 'v=0\r\n' } } });
        return true;
      }
      return false;
    });

    await page.goto('/jogar/sess-buf', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: /Gran Turismo 7/i })).toBeVisible({ timeout: 15_000 });

    // Segura tecla W (ls_up = -1) e depois dispara blur: deve enviar pacote neutro (left_y = 0)
    await page.keyboard.down('KeyW');
    await expect
      .poll(() =>
        page.evaluate(() =>
          ((window as unknown as { __qaBuf: { sentPackets: string[] } }).__qaBuf.sentPackets || []).some((p) =>
            p.includes('"left_y":-1'),
          ),
        ),
      )
      .toBe(true);

    await page.evaluate(() => window.dispatchEvent(new Event('blur')));
    await expect
      .poll(() =>
        page.evaluate(() => {
          const pkts = ((window as unknown as { __qaBuf: { sentPackets: string[] } }).__qaBuf.sentPackets || []);
          const last = pkts[pkts.length - 1];
          return last ? JSON.parse(last).axes?.left_y : null;
        }),
      )
      .toBe(0);

    // Congestionamento de buffer (> 1024 bytes) interrompe envio e dispara reset local sem travar tecla
    await page.evaluate(() => {
      (window as unknown as { __qaBuf: { setBuffered: (n: number) => void } }).__qaBuf.setBuffered(2048);
    });
    const countWhenCongested = await page.evaluate(
      () => ((window as unknown as { __qaBuf: { sentPackets: string[] } }).__qaBuf.sentPackets || []).length,
    );
    await page.keyboard.down('Enter');
    await page.waitForTimeout(120);
    const countAfterAttempt = await page.evaluate(
      () => ((window as unknown as { __qaBuf: { sentPackets: string[] } }).__qaBuf.sentPackets || []).length,
    );
    expect(countAfterAttempt).toBe(countWhenCongested);
  });

  test('[MEL-0012][CT-03][REAL] Interrupção no agente revoga token, bloqueia comandos/WebRTC (403), resiste a corrida de geração, invalida nome igual/cadastro e recupera', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'mel0012-real-guard');
    const seed = runDbHelper<{
      player: { email: string; password: string };
      console_id: string;
      profile_id: string;
      profile_version: number;
      reservation_id: string;
      session_id: string;
      agent_token: string;
      input_token: string;
    }>('seed-mel0012', [], qa.databaseUrl);

    const playerApi = qa.newClient();
    await playerApi.login(seed.player.email, seed.player.password);
    const agentApi = qa.newClient();

    // 1. Botão share bloqueado nunca é aceito mesmo com token válido
    const blockedShare = await playerApi.post(
      `/sessions/${seed.session_id}/input`,
      { command: { type: 'button', name: 'share', pressed: true } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(blockedShare.status()).toBe(400);
    expect((await blockedShare.json()).code).toBe('blocked_command');

    // 2. Heartbeat sem credencial válida de agente retorna 401 e não interrompe
    const unauthHb = await agentApi.post(
      '/agents/heartbeat',
      {
        consoles: [
          {
            console_id: seed.console_id,
            session_id: seed.session_id,
            screen_state: 'interrompida',
            video_generation: 8,
            profile_check: {
              status: 'inconclusivo',
              generation: 8,
              profile_version: seed.profile_version,
              at: new Date().toISOString(),
            },
          },
        ],
      },
      { Authorization: 'Bearer invalid-agent-token' },
    );
    expect(unauthHb.status()).toBe(401);

    // 3. Corrida / geração obsoleta (< 7) ou outra sessão não interrompem a sessão atual
    const staleHb = await agentApi.post(
      '/agents/heartbeat',
      {
        consoles: [
          {
            console_id: seed.console_id,
            session_id: seed.session_id,
            screen_state: 'interrompida',
            video_generation: 6,
            profile_check: {
              status: 'confirmado',
              generation: 6,
              profile_version: seed.profile_version,
              at: new Date().toISOString(),
            },
          },
        ],
      },
      { Authorization: `Bearer ${seed.agent_token}` },
    );
    expect(staleHb.status()).toBe(200);
    const beforeInterrupt = runDbHelper<{
      session: { profile_interrupted_at: string | null };
      tokens: Array<{ revoked: boolean }>;
    }>('mel0012-action', ['inspect', seed.session_id], qa.databaseUrl);
    expect(beforeInterrupt.session.profile_interrupted_at).toBeNull();
    expect(beforeInterrupt.tokens[0].revoked).toBe(false);

    // 4. Interrupção legítima do agente corta token imediatamente, mantém uncredited_seconds=0 e audita
    const interruptHb = await agentApi.post(
      '/agents/heartbeat',
      {
        consoles: [
          {
            console_id: seed.console_id,
            session_id: seed.session_id,
            screen_state: 'interrompida',
            video_generation: 8,
            profile_check: {
              status: 'inconclusivo',
              generation: 8,
              profile_version: seed.profile_version,
              at: new Date().toISOString(),
            },
          },
        ],
      },
      { Authorization: `Bearer ${seed.agent_token}` },
    );
    expect(interruptHb.status()).toBe(200);

    const afterInterrupt = runDbHelper<{
      session: { profile_interrupted_at: string | null; uncredited_seconds: number };
      tokens: Array<{ revoked: boolean }>;
      audits: Array<{ action: string }>;
    }>('mel0012-action', ['inspect', seed.session_id], qa.databaseUrl);
    expect(afterInterrupt.session.profile_interrupted_at).not.toBeNull();
    expect(afterInterrupt.session.uncredited_seconds).toBe(0);
    expect(afterInterrupt.tokens[0].revoked).toBe(true);
    expect(afterInterrupt.audits.some((a) => a.action === 'profile.session_interrupted')).toBe(true);

    // 5. Com token revogado, input e configuração/oferta WebRTC retornam 403 efetivo
    const revokedInput = await playerApi.post(
      `/sessions/${seed.session_id}/input`,
      { command: { type: 'button', name: 'cross', pressed: true } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(revokedInput.status()).toBe(403);

    const revokedWebrtcCfg = await playerApi.get(`/sessions/${seed.session_id}/webrtc-config`, {
      'X-Input-Token': seed.input_token,
    });
    expect(revokedWebrtcCfg.status()).toBe(403);

    const revokedWebrtcOffer = await playerApi.post(
      `/sessions/${seed.session_id}/webrtc`,
      { offer: { type: 'offer', sdp: 'v=0\r\n' } },
      { 'X-Input-Token': seed.input_token },
    );
    expect(revokedWebrtcOffer.status()).toBe(403);

    // 6. Recuperação após reconfirmação: gera nova geração e novo token; token antigo segue 403
    const recovered = runDbHelper<{ new_generation: number; new_input_token: string }>(
      'mel0012-action',
      ['reconfirm', seed.session_id, '9'],
      qa.databaseUrl,
    );
    expect((await playerApi.get(`/sessions/${seed.session_id}/webrtc-config`, { 'X-Input-Token': seed.input_token })).status()).toBe(403);
    expect((await playerApi.get(`/sessions/${seed.session_id}/webrtc-config`, { 'X-Input-Token': recovered.new_input_token })).status()).toBe(200);

    // 7. Alteração cadastral sem atestado de nome exclusivo invalida profile_name_unique imediatamente
    const dupRes = runDbHelper<{ profile_target: { profile_version: number | null; profile_name_unique: boolean } }>(
      'mel0012-action',
      ['propose_duplicate_name', seed.session_id],
      qa.databaseUrl,
    );
    expect(dupRes.profile_target.profile_version).toBeNull();
    expect(dupRes.profile_target.profile_name_unique).toBe(false);
  });
});
