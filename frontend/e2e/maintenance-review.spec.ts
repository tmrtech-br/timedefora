import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';

// Usa os nomes reais do build (hashes), para não dar falso positivo na checagem de lazy load.
const manifest = JSON.parse(readFileSync(path.join(__dirname, '../.next/react-loadable-manifest.json'), 'utf8'));
const gameFiles: string[] = Object.entries(manifest).filter(([key]) => key.includes('MaintenanceGame'))
  .flatMap(([, value]) => (value as { files: string[] }).files);

for (const viewport of [{ width: 1400, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`revisão manutenção ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: viewport.width === 390 });

    test('jogo preserva todo o campo visível', async ({ page }) => {
      await page.route('**/api/**', route => route.fulfill({ json:
        new URL(route.request().url()).pathname === '/api/maintenance'
          ? { state: 'active' } : { authenticated: false },
      }));
      await page.goto('/');
      await page.getByRole('button', { name: /Jogar enquanto espera/ }).click();
      const canvas = page.locator('canvas');
      await expect(canvas).toBeVisible();
      const bounds = (await canvas.boundingBox())!;
      expect(bounds.width / bounds.height).toBeCloseTo(600 / 190, 1);
      // O contador muda várias vezes por segundo: não pode inundar a fila do leitor de tela.
      await expect(page.getByText(/CONTADOR/).locator('xpath=ancestor::*[@aria-live="polite" or @aria-live="assertive"]')).toHaveCount(0);
    });

    test('bloqueio inicial, rotas públicas, jogo local, entradas, pausa e recorde', async ({ page }, testInfo) => {
      const errors: string[] = [], calls: string[] = [];
      let active = true;
      page.on('pageerror', error => errors.push(error.message));
      let release!: () => void;
      const pending = new Promise<void>(resolve => { release = resolve; });
      await page.route('**/api/**', async route => {
        const path = new URL(route.request().url()).pathname;
        calls.push(path);
        if (path === '/api/maintenance') {
          await pending;
          return route.fulfill({ json: { state: active ? 'active' : 'off', message: 'A locadora volta em breve.' } });
        }
        return route.fulfill({ json: path === '/api/me/session' ? { authenticated: false } : [] });
      });
      await page.addInitScript(() => {
        // Conta desenhos para detectar CPU desperdiçada em pausa/derrota/desmontagem.
        const original = CanvasRenderingContext2D.prototype.setTransform;
        Object.assign(window, { gameDraws: 0 });
        CanvasRenderingContext2D.prototype.setTransform = function (...args: Parameters<typeof original>) {
          (window as unknown as { gameDraws: number }).gameDraws++;
          return original.apply(this, args);
        };
        Math.random = () => 0; // pilhas e menor intervalo: derrota determinística sem pular
      });
      await page.goto('/');
      await expect(page.getByRole('status')).toHaveText('Verificando disponibilidade…');
      await expect(page.getByRole('link')).toHaveCount(0);
      expect(calls.filter(path => !['/api/maintenance', '/api/me/session'].includes(path))).toEqual([]);
      release();
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath('manutencao.png'), fullPage: true });
      await expect(page.getByRole('link')).toHaveCount(0);
      // O módulo do jogo não pode ser baixado antes do clique.
      expect(gameFiles.length).toBeGreaterThan(0);
      expect(gameFiles.reduce((bytes, file) => bytes + readFileSync(path.join(__dirname, '../.next', file)).length, 0)).toBeLessThan(100_000);
      const loadedGame = () => page.evaluate(files => performance.getEntriesByType('resource')
        .some(entry => files.some(file => entry.name.includes(`/_next/${file}`))), gameFiles);
      expect(await loadedGame()).toBe(false);
      await expect(page.locator('canvas')).toHaveCount(0);
      await page.getByRole('button', { name: /Jogar enquanto espera/ }).click();
      const stage = page.getByRole('button', { name: /Corrida da fita/ });
      await expect(stage).toBeFocused();
      expect(await loadedGame()).toBe(true);
      const canvas = page.locator('canvas');
      const bounds = await canvas.boundingBox();
      expect(bounds).not.toBeNull();
      expect(bounds!.width / bounds!.height).toBeCloseTo(600 / 190, 1);
      await page.screenshot({ path: testInfo.outputPath('jogo-pronto.png'), fullPage: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

      // Click sem pointer: ativação de leitor de tela.
      await stage.evaluate(element => (element as HTMLButtonElement).click());
      await expect(page.getByText('▶ PLAY', { exact: true })).toBeVisible();
      await expect.poll(() => page.getByText(/CONTADOR/).textContent()).not.toBe('CONTADOR 00000');
      await stage.press('ArrowUp');
      await page.evaluate(() => {
        Object.defineProperty(document, 'hidden', { configurable: true, value: true });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await expect(page.getByText('FITA PAUSADA', { exact: true })).toBeVisible();
      const draws = () => page.evaluate(() => (window as unknown as { gameDraws: number }).gameDraws);
      const count = await draws();
      const pausedScore = await page.getByText(/CONTADOR/).textContent();
      await page.waitForTimeout(300); // janela de observação do loop, sem avanço em pausa
      expect(await draws()).toBe(count);
      await expect(page.getByText(/CONTADOR/)).toHaveText(pausedScore!);
      await page.evaluate(() => {
        Object.defineProperty(document, 'hidden', { configurable: true, value: false });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await expect(page.getByText('FITA PAUSADA', { exact: true })).toBeVisible();
      if (viewport.width === 390) await stage.tap();
      else await stage.press('Space');
      await expect(page.getByText('▶ PLAY', { exact: true })).toBeVisible();
      await expect(page.getByText('FIM DA FITA', { exact: true })).toBeVisible({ timeout: 15_000 });
      const saved = await page.evaluate(() => Number(localStorage.getItem('tdf-locadora-best')));
      expect(saved).toBeGreaterThan(0);
      const overCount = await draws();
      await page.waitForTimeout(250);
      expect(await draws()).toBe(overCount);
      await page.screenshot({ path: testInfo.outputPath('jogo-fim.png'), fullPage: true });
      await stage.press('Enter');
      await expect(page.getByText('▶ PLAY', { exact: true })).toBeVisible();
      await page.goto('/jogos');
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
      const afterUnmount = await draws();
      await page.waitForTimeout(250);
      expect(await draws()).toBe(afterUnmount);
      for (const path of ['/cadastrar', '/recuperar-senha', '/redefinir-senha', '/verificar-email', '/configuracoes', '/admin']) {
        await page.goto(path);
        await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
        await expect(page.getByRole('link')).toHaveCount(0);
      }
      await page.getByRole('button', { name: /Jogar enquanto espera/ }).click();
      await expect(page.getByText(`RECORDE ${String(saved).padStart(5, '0')}`)).toBeVisible();
      expect(calls.filter(path => !['/api/maintenance', '/api/me/session'].includes(path))).toEqual([]);
      await page.getByRole('button', { name: /Corrida da fita/ }).press('Space');
      // Desmontagem React no mesmo documento, ao sair da manutenção; não um reload.
      active = false;
      await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeHidden({ timeout: 12_000 });
      const unmounted = await draws();
      await page.waitForTimeout(300);
      expect(await draws()).toBe(unmounted);
      expect(errors).toEqual([]);
    });

    for (const enroll of [false, true]) {
      test(`superadmin entra pelo endereço e ${enroll ? 'cadastra' : 'confirma'} MFA`, async ({ page }, testInfo) => {
        let logged = false, verified = false;
        await page.context().route('**/api/**', async route => {
          const path = new URL(route.request().url()).pathname;
          if (path === '/api/auth/login') logged = true;
          if (['/api/auth/mfa/verify', '/api/me/mfa/confirm'].includes(path)) verified = true;
          const json = path === '/api/maintenance' ? { state: 'active' }
            : path === '/api/auth/login' ? { mfa_required: !enroll, email_verified: true }
            : path === '/api/me/session' ? { authenticated: logged, user: logged ? {
              roles: ['superadmin'], username: 'Revisor', email_verified: true, mfa_enabled: !enroll || verified,
              mfa_verified: verified, maintenance_access: verified,
            } : undefined }
            : path === '/api/me/mfa/setup' ? { secret: 'TESTE', otpauth_uri: 'otpauth://totp/teste?secret=TESTE' }
            : path === '/api/me/mfa/confirm' ? { recovery_codes: ['CODIGO-FICTICIO'] } : [];
          return route.fulfill({ json });
        });
        await page.goto('/entrar');
        await page.getByLabel('E-mail', { exact: false }).fill('revisor@example.test');
        await page.getByLabel(/^Senha/).fill('senha-ficticia');
        await page.getByRole('button', { name: 'Entrar', exact: true }).click();
        if (enroll) {
          await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
          await page.getByRole('link', { name: 'Ativar autenticação em dois fatores' }).click();
          await page.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
        }
        await expect(page.getByRole('heading', { name: 'Verificação em duas etapas' })).toBeVisible();
        // Painel continua bloqueado antes de concluir MFA.
        const other = await page.context().newPage();
        await other.goto('/admin');
        await expect(other.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
        await other.close();
        await page.screenshot({ path: testInfo.outputPath('mfa.png'), fullPage: true });
        for (const [i, digit] of [...'123456'].entries()) await page.getByLabel(`Dígito ${i + 1} de 6`).fill(digit);
        await page.getByRole('button', { name: 'Confirmar', exact: true }).click();
        if (enroll) {
          await expect(page.getByText('CODIGO-FICTICIO')).toBeVisible();
          await page.getByRole('button', { name: 'Continuar', exact: true }).click();
        }
        await expect(page.getByRole('link', { name: 'Perfil de Revisor' })).toBeVisible();
        await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toHaveCount(0);
      });
    }
  });
}
