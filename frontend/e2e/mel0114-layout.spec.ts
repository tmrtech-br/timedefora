import { expect, test, type Page } from '@playwright/test';

async function openTouchSession(page: Page) {
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_sess-1', 'tok-e2e');
    // Card 514: o padrão no celular é o duplo toque; estes testes cobrem o modo A (botões L3/R3).
    localStorage.setItem('tg-l3r3-input', 'buttons');
  });

  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    const reply = (json: unknown) => route.fulfill({ json });
    if (url.pathname === '/api/me/session') {
      return reply({ authenticated: true, user: { id: 'u1', username: 'jogador', role: 'user' } });
    }
    if (url.pathname === '/api/features') {
      return reply({ share_button_enabled: false, controls_menu_enabled: true });
    }
    if (url.pathname === '/api/me/bindings') {
      return reply({ bindings: { keys: {}, mouse_look: false, mouse_sensitivity: 1, show_stream_stats: false } });
    }
    if (url.pathname === '/api/sessions/sess-1') {
      return reply({
        id: 'sess-1',
        status: 'active',
        game: 'Jogo Teste',
        slug: 'jogo-teste',
        console: 'PS5-01',
        contract_ends_at: '2099-01-01T00:00:00Z',
        server_time: '2026-12-07T18:00:00Z',
        remaining_seconds: 1800,
        input_device: 'gamepad',
        simulated: false,
        metrics: null,
        end_reason: null,
      });
    }
    return reply({});
  });

  await page.goto('/jogar/sess-1');
  await page.getByRole('button', { name: 'Tela cheia' }).first().click();
  await expect(page.getByLabel('Controle na tela')).toBeVisible();
}

const VIEWPORTS = [
  { name: 'retrato 320px', width: 320, height: 568 },
  { name: 'retrato 430px', width: 430, height: 932 },
  { name: 'paisagem 568px', width: 568, height: 320 },
  { name: 'paisagem 844px', width: 844, height: 390 },
];

for (const vp of VIEWPORTS) {
  test.describe(`TouchGamepad PS Remote Play (${vp.name})`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, hasTouch: true });

    test('layout sem rolagem horizontal, posicoes corretas e clique em todos os botoes', async ({ page }) => {
      await openTouchSession(page);

      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

      const pad = page.getByLabel('Controle na tela');
      await expect(pad.getByRole('button', { name: 'SHARE' })).toHaveCount(0);
      await expect(pad.getByRole('button', { name: 'OPTIONS' })).toHaveCount(1);   // BUG-0106: sem ele não dá para sair da partida
      await expect(pad.getByRole('button', { name: 'PS' })).toHaveCount(0);
      await expect(pad.getByRole('button', { name: /Configura/i })).toHaveCount(0);

      const l2 = pad.getByRole('button', { name: 'L2', exact: true });
      const l1 = pad.getByRole('button', { name: 'L1', exact: true });
      const r2 = pad.getByRole('button', { name: 'R2', exact: true });
      const r1 = pad.getByRole('button', { name: 'R1', exact: true });
      const dpadUp = pad.getByRole('button', { name: '▲', exact: true });
      const tri = pad.getByRole('button', { name: '△', exact: true });
      const sq = pad.getByRole('button', { name: '□', exact: true });
      const cir = pad.getByRole('button', { name: '○', exact: true });
      const cross = pad.getByRole('button', { name: '✕', exact: true });
      const l3 = pad.getByRole('button', { name: 'L3', exact: true });
      const r3 = pad.getByRole('button', { name: 'R3', exact: true });
      const stickL = pad.getByRole('slider', { name: 'Analógico esquerdo' });
      const stickR = pad.getByRole('slider', { name: 'Analógico direito' });
      const bar = pad.locator('.tg-bar');

      const [bL2, bL1, bR2, bR1, bUp, bTri, bSq, bCir, bCross, bL3, bR3, bStickL, bStickR, bBar] = await Promise.all([
        l2.boundingBox(), l1.boundingBox(), r2.boundingBox(), r1.boundingBox(),
        dpadUp.boundingBox(), tri.boundingBox(), sq.boundingBox(), cir.boundingBox(), cross.boundingBox(),
        l3.boundingBox(), r3.boundingBox(), stickL.boundingBox(), stickR.boundingBox(), bar.boundingBox(),
      ]);

      expect(bL2 && bL1 && bR2 && bR1 && bUp && bTri && bSq && bCir && bCross && bL3 && bR3 && bStickL && bStickR && bBar).toBeTruthy();

      expect(bL2!.x).toBeLessThan(vp.width / 2);
      expect(bL2!.y).toBeLessThan(bL1!.y);
      expect(bR2!.x).toBeGreaterThan(vp.width / 2);
      expect(bR2!.y).toBeLessThan(bR1!.y);

      expect(bUp!.x).toBeLessThan(vp.width / 2);
      expect(bTri!.x).toBeGreaterThan(vp.width / 2);
      expect(bTri!.y).toBeLessThan(bCross!.y);
      expect(bSq!.x).toBeLessThan(bCir!.x);

      expect(bL3!.width).toBeGreaterThanOrEqual(44);
      expect(bL3!.height).toBeGreaterThanOrEqual(44);
      expect(bR3!.width).toBeGreaterThanOrEqual(44);
      expect(bR3!.height).toBeGreaterThanOrEqual(44);
      expect(Math.abs(bL3!.x - bStickL!.x)).toBeLessThan(150);
      expect(Math.abs(bR3!.x - bStickR!.x)).toBeLessThan(150);

      expect(bBar!.y).toBeGreaterThan(vp.height / 2);

      for (const label of ['L2', 'L1', 'R2', 'R1', '▲', '◀', '▶', '▼', '△', '□', '○', '✕']) {
        await pad.getByRole('button', { name: label, exact: true }).click();
      }
      await pad.getByRole('button', { name: /microfone/i }).click();
      await pad.getByRole('button', { name: 'Fechar controle' }).click();
      await expect(pad).toBeHidden();
    });
  });
}

test.describe('TouchGamepad L3/R3 Hold e Toggle', () => {
  test.use({ viewport: { width: 844, height: 390 }, hasTouch: true });

  test('L3 e R3 funcionam em Hold (padrao) e Toggle com persistencia em localStorage', async ({ page }) => {
    await openTouchSession(page);
    const pad = page.getByLabel('Controle na tela');

    const l3 = pad.getByRole('button', { name: 'L3', exact: true });
    const r3 = pad.getByRole('button', { name: 'R3', exact: true });
    const l3Mode = pad.getByRole('button', { name: /Modo L3:/ });
    const r3Mode = pad.getByRole('button', { name: /Modo R3:/ });

    // Hold padrão
    await expect(l3).toHaveAttribute('data-mode', 'hold');
    await l3.dispatchEvent('pointerdown', { pointerId: 1 });
    await expect(l3).toHaveAttribute('aria-pressed', 'true');
    await l3.dispatchEvent('pointerup', { pointerId: 1 });
    await expect(l3).toHaveAttribute('aria-pressed', 'false');

    // Alternar L3 e R3 para Toggle e verificar persistência
    await l3Mode.click();
    await r3Mode.click();
    await expect(l3).toHaveAttribute('data-mode', 'toggle');
    await expect(r3).toHaveAttribute('data-mode', 'toggle');
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('tg-l3r3-mode') || '{}'));
    expect(saved).toEqual({ l3: 'toggle', r3: 'toggle' });

    // Toggle liga no 1º toque e desliga no 2º toque
    await l3.dispatchEvent('pointerdown', { pointerId: 2 });
    await l3.dispatchEvent('pointerup', { pointerId: 2 });
    await expect(l3).toHaveAttribute('aria-pressed', 'true');

    await l3.dispatchEvent('pointerdown', { pointerId: 3 });
    await l3.dispatchEvent('pointerup', { pointerId: 3 });
    await expect(l3).toHaveAttribute('aria-pressed', 'false');

    // R3 toggle também
    await r3.dispatchEvent('pointerdown', { pointerId: 4 });
    await r3.dispatchEvent('pointerup', { pointerId: 4 });
    await expect(r3).toHaveAttribute('aria-pressed', 'true');
    await r3.dispatchEvent('pointerdown', { pointerId: 5 });
    await r3.dispatchEvent('pointerup', { pointerId: 5 });
    await expect(r3).toHaveAttribute('aria-pressed', 'false');
  });
});
