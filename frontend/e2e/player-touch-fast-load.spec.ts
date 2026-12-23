import { chromium, expect, test, type Browser, type Page } from '@playwright/test';

type ConnectionState = {
  state: string;
  since: string | null;
  deadline: string | null;
  video_generation: number;
  uncredited_seconds: number;
  recovery_available: boolean;
  reopening_game?: boolean;
  had_video?: boolean;
};

type ControlEvent = { name: string; pressed: boolean };

async function setupPlayerMocks(
  page: Page,
  getConnection: () => ConnectionState,
  opts: { webrtcConfigStatus?: number; onControl?: (e: ControlEvent) => void } = {},
) {
  let prevButtons = new Set<string>();
  await page.exposeFunction('__onWebRtcControl', (raw: string) => {
    const msg = JSON.parse(raw) as { type?: string; buttons?: string[] };
    if (msg.type !== 'state' || !Array.isArray(msg.buttons)) return;
    const next = new Set(msg.buttons);
    for (const name of next) if (!prevButtons.has(name)) opts.onControl?.({ name, pressed: true });
    for (const name of prevButtons) if (!next.has(name)) opts.onControl?.({ name, pressed: false });
    prevButtons = next;
  });

  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_fastload', 'fake-token');
    localStorage.setItem('tg-l3r3-input', 'buttons'); // card 514: botão L3 só existe no modo A
    Object.defineProperty(HTMLHtmlElement.prototype, 'requestFullscreen', { value: undefined, configurable: true });
    Object.defineProperty(window, 'RTCPeerConnection', {
      value: class {
        iceGatheringState = 'complete';
        connectionState = 'connected';
        localDescription = { sdp: 'v=0' };
        onconnectionstatechange?: () => void;
        createDataChannel() {
          return {
            readyState: 'open',
            bufferedAmount: 0,
            addEventListener() {},
            removeEventListener() {},
            send(data: string) {
              (window as unknown as { __onWebRtcControl?: (d: string) => void }).__onWebRtcControl?.(data);
            },
          };
        }
        addTransceiver() {}
        async createOffer() { return this.localDescription; }
        async setLocalDescription() {}
        async setRemoteDescription() { this.onconnectionstatechange?.(); }
        async getStats() { return new Map(); }
        close() {}
      },
    });
  });

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/webrtc-config') && opts.webrtcConfigStatus && opts.webrtcConfigStatus >= 400) {
      await route.fulfill({ status: opts.webrtcConfigStatus, json: { detail: 'Acesso encerrado' } });
      return;
    }
    const now = new Date();
    const json = path.endsWith('/me/session')
      ? { authenticated: true, user: { roles: ['client'], username: 'Teste', unread_notifications: 0 } }
      : path.endsWith('/sessions/fastload')
        ? {
            id: 'fastload',
            status: 'active',
            game: 'Jogo de Teste',
            console: 'PS5',
            remaining_seconds: 3600,
            server_time: now.toISOString(),
            contract_ends_at: new Date(+now + 3600000).toISOString(),
            input_device: 'gamepad',
            simulated: false,
            metrics: null,
            end_reason: null,
            console_connection: getConnection(),
          }
        : path.endsWith('/webrtc-config')
          ? { ice_servers: [] }
          : path.endsWith('/webrtc')
            ? { answer: { type: 'answer', sdp: 'v=0' } }
            : {};
    await route.fulfill({ json });
  });
}

async function dismissRotateHintIfVisible(page: Page) {
  const rotateDialog = page.getByRole('dialog', { name: 'Vire o aparelho para jogar' });
  // O aviso aparece depois da tela carregar: esperar por ele antes de decidir.
  if (await rotateDialog.waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
    await rotateDialog.getByRole('button', { name: 'Continuar assim mesmo' }).click();
  }
}

test.describe('MEL-0127: conexão inicial sem aviso amarelo e controle rápido em celular/tablet', () => {
  let browser: Browser | undefined;

  test.afterEach(async () => {
    await browser?.close();
    browser = undefined;
  });

  const touchViewports = [
    { label: 'celular retrato 390x844', width: 390, height: 844 },
    { label: 'celular paisagem 844x390', width: 844, height: 390 },
    { label: 'tablet retrato 820x1180', width: 820, height: 1180 },
    { label: 'tablet paisagem 1180x820', width: 1180, height: 820 },
  ] as const;

  for (const vp of touchViewports) {
    test(`controle visível logo ao abrir e sem aviso amarelo (${vp.label})`, async ({ baseURL }) => {
      browser = await chromium.launch();
      const context = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        hasTouch: true,
        isMobile: true,
        baseURL,
      });
      const page = await context.newPage();

      let conn: ConnectionState = {
        state: 'player_connecting',
        since: new Date().toISOString(),
        deadline: new Date(Date.now() + 90_000).toISOString(),
        video_generation: 0,
        uncredited_seconds: 0,
        recovery_available: false,
        had_video: false,
      };
      const controls: ControlEvent[] = [];
      await setupPlayerMocks(page, () => conn, { onControl: (e) => controls.push(e) });

      await page.goto('/jogar/fastload');
      await dismissRotateHintIfVisible(page);

      // 1) Sem aviso amarelo "Conectando ao console" durante a conexão inicial
      await expect(page.locator('.alert.warn', { hasText: 'Conectando ao console' })).toHaveCount(0);

      // 2) Controle na tela visível logo ao abrir (ou ao entrar em Tela cheia em celular paisagem baixo), desabilitado e sem rolagem lateral
      const gamepad = page.locator('.touch-gamepad');
      if (vp.width > vp.height && vp.height <= 500) {
        await expect(gamepad).toBeHidden();
        await page.getByRole('button', { name: 'Tela cheia', exact: true }).first().click();
      }
      await expect(gamepad).toBeVisible();
      await expect(gamepad).toHaveAttribute('data-disabled', 'true');

      // Em retrato, texto de espera no overlay fica legível sem sobreposição de botões
      if (vp.height > vp.width) {
        const titleBox = await page.locator('.cv-overlay .cv-title').boundingBox();
        const bodyBox = await page.locator('.cv-overlay .small').first().boundingBox();
        const padBoxes = await Promise.all(
          (await gamepad.locator('.tg-shoulders, .tg-dpad, .tg-face').all()).map((el) => el.boundingBox()),
        );
        for (const textBox of [titleBox, bodyBox]) {
          expect(textBox).not.toBeNull();
          for (const padBox of padBoxes) {
            expect(padBox).not.toBeNull();
            const overlaps =
              Math.min(textBox!.x + textBox!.width, padBox!.x + padBox!.width) - Math.max(textBox!.x, padBox!.x) > 1 &&
              Math.min(textBox!.y + textBox!.height, padBox!.y + padBox!.height) - Math.max(textBox!.y, padBox!.y) > 1;
            expect(overlaps).toBe(false);
          }
        }
      }

      const l2 = gamepad.getByRole('button', { name: 'L2', exact: true });
      const l3 = gamepad.getByRole('button', { name: 'L3', exact: true });
      const options = gamepad.getByRole('button', { name: 'Options (menu do jogo)', exact: true });
      await expect(l2).toBeDisabled();
      await expect(l3).toBeDisabled();
      await expect(options).toBeDisabled();

      const hasHorizontalOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth,
      );
      expect(hasHorizontalOverflow).toBe(false);

      // Tentar acionar botões enquanto desabilitado não envia comando nem prende botão
      await l2.dispatchEvent('pointerdown', { pointerId: 1 });
      await l3.dispatchEvent('pointerdown', { pointerId: 2 });
      expect(controls).toEqual([]);
      await expect(l3).toHaveAttribute('aria-pressed', 'false');

      // Ao conectar (polling de /sessions), o controle habilita e envia comandos normalmente sem ficar preso
      conn = {
        ...conn,
        state: 'connected',
        since: null,
        deadline: null,
        had_video: true,
      };
      await expect(l2).toBeEnabled({ timeout: 8000 });
      await expect(gamepad).not.toHaveAttribute('data-disabled', 'true');

      await dismissRotateHintIfVisible(page);
      await l2.tap();
      await expect.poll(() => controls.some((c) => c.name === 'l2' && c.pressed)).toBe(true);
      await expect.poll(() => controls.some((c) => c.name === 'l2' && !c.pressed)).toBe(true);
    });
  }

  test('mantém aviso amarelo em reconexão após queda e exibe mensagem de erro em falha', async ({ baseURL }) => {
    browser = await chromium.launch();
    const context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
      hasTouch: false,
      isMobile: false,
      baseURL,
    });
    const page = await context.newPage();

    const conn: ConnectionState = {
      state: 'reconnecting',
      since: new Date().toISOString(),
      deadline: new Date(Date.now() + 60_000).toISOString(),
      video_generation: 1,
      uncredited_seconds: 0,
      recovery_available: false,
      had_video: true,
    };
    await setupPlayerMocks(page, () => conn);

    await page.goto('/jogar/fastload');

    // Reconexão após queda continua mostrando aviso amarelo
    await expect(page.locator('.alert.warn', { hasText: 'Reconectando ao console' })).toBeVisible();
    // Computador não abre controle na tela sozinho
    await expect(page.locator('.touch-gamepad')).toHaveCount(0);

    // Mensagem de falha continua visível quando a conexão de vídeo falha (403)
    const errorPage = await context.newPage();
    const initialConn: ConnectionState = {
      state: 'player_connecting',
      since: new Date().toISOString(),
      deadline: new Date(Date.now() + 60_000).toISOString(),
      video_generation: 0,
      uncredited_seconds: 0,
      recovery_available: false,
      had_video: false,
    };
    await setupPlayerMocks(errorPage, () => initialConn, { webrtcConfigStatus: 403 });
    await errorPage.goto('/jogar/fastload');

    await expect(errorPage.locator('.alert.warn', { hasText: 'Conectando ao console' })).toHaveCount(0);
    await expect(errorPage.getByText('Não foi possível mostrar a imagem agora')).toBeVisible();
    await expect(errorPage.locator('.touch-gamepad')).toHaveCount(0);
  });
});
