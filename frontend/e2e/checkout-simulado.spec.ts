import { expect, test, type Page } from '@playwright/test';
import QRCode from 'qrcode';
import { installMockApi } from './fixtures/mockApi';

const PAYMENT_ID = 'pay-mel-0110';
const CODE = '00020126SIMULADO-NAO-PAGAVEL0014BR.GOV.BCB.PIX5204000053039865802BR5909TIMEDEFORA6009SAO PAULO62LP-01106304SIM0';
const USER = {
  id: 'user-mel-0110', full_name: 'Jogador Teste', username: 'jogador_teste', email: 'jogador@example.com', status: 'active', avatar_url: null,
  email_verified: true, roles: ['player'], mfa_enabled: false, mfa_verified: false, has_password: true, unread_notifications: 0,
  marketing_opt_in: false, created_at: '2026-01-01T00:00:00.000Z',
};

async function mock(page: Page, method: 'pix' | 'card', status = 'pending') {
  await installMockApi(page, { authenticated: true, user: USER }, async ({ route, path }) => {
    if (path !== `/api/payments/${PAYMENT_ID}`) return false;
    await route.fulfill({ json: { id: PAYMENT_ID, status, method, amount_cents: 2500,
      reservation_id: 'res-1', code: 'LP-0110', title: 'God of War Ragnarök', simulated: true } });
    return true;
  });
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 820, height: 1180 }, { width: 390, height: 844 }]) {
  test.describe(`checkout simulado ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('Pix: QR, chave copia e cola marcada como simulada, copiar com confirmação, sem rolagem lateral', async ({ page, context }, testInfo) => {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      await mock(page, 'pix');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await expect(page.getByText('Código de exemplo · simulado')).toBeVisible();
      await expect(page.getByRole('img', { name: 'QR code do Pix simulado' })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath('pix-layout.png'), fullPage: true });
      const summary = page.getByRole('region', { name: 'God of War Ragnarök' });
      await expect(summary.locator('dt')).toHaveText(['Reserva', 'Meio', 'Status', 'Valor']);
      await expect(summary.locator('dt svg')).toHaveCount(4);
      await expect(summary.locator('dd')).toHaveText(['LP-0110', 'Pix', 'Pendente', 'R$ 25,00']);
      await expect(summary.locator('.pill.amber')).toHaveText('Pendente');
      for (const row of (await summary.locator('dt').all()).slice(0, 3)) await expect(row).toHaveCSS('border-bottom-width', '1px');
      const expectedSvg = await QRCode.toString(CODE, { type: 'svg', errorCorrectionLevel: 'M', margin: 2, color: { dark: '#000000', light: '#ffffff' } });
      const expectedPaths = await page.evaluate(svg => [...new DOMParser().parseFromString(svg, 'image/svg+xml').querySelectorAll('path')].map(path => path.getAttribute('d')), expectedSvg);
      expect(await page.getByRole('img', { name: 'QR code do Pix simulado' }).locator('path').evaluateAll(paths => paths.map(path => path.getAttribute('d')))).toEqual(expectedPaths);
      const key = page.getByLabel('Pix copia e cola');
      await expect(key).toHaveValue(CODE);
      if (viewport.width === 1280) {
        const pixPanel = page.getByRole('region', { name: 'Pague com Pix' });
        const summaryBox = (await summary.boundingBox())!;
        const pixBox = (await pixPanel.boundingBox())!;
        expect(summaryBox.y).toBeCloseTo(pixBox.y, 0);
        expect(summaryBox.height).toBeLessThan(pixBox.height - 50);
        expect((await key.boundingBox())!.height).toBeLessThan(100);
      }
      await expect(page.getByText('Ambiente de desenvolvimento — nenhuma cobrança real.')).toBeVisible();
      await expect(page.getByText(/Este código não é pagável/)).toBeVisible();
      await key.focus();
      expect(await key.evaluate(el => { const input = el as HTMLTextAreaElement; return input.selectionEnd - input.selectionStart; })).toBe(CODE.length);
      await page.getByRole('button', { name: 'Copiar' }).click();
      await expect(page.getByRole('button', { name: 'Copiado' })).toBeVisible();
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(CODE);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    });

    test('falha da cópia preserva código integral e orienta seleção manual', async ({ page }) => {
      await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: { writeText: async () => { throw new Error('indisponível'); } } }));
      await mock(page, 'pix');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await page.getByRole('button', { name: 'Copiar', exact: true }).click();
      await expect(page.getByText('Não foi possível copiar. Selecione o texto da chave e copie manualmente.')).toBeVisible();
      await expect(page.getByLabel('Pix copia e cola')).toHaveValue(CODE);
    });

    for (const outcome of ['approved', 'rejected'] as const) {
      test(`simular ${outcome} mantém API e redirecionamento`, async ({ page }) => {
        await mock(page, 'pix');
        const payloads: unknown[] = [];
        await page.route(`**/api/payments/simulated/${PAYMENT_ID}/notify`, async route => {
          payloads.push(route.request().postDataJSON()); await route.fulfill({ json: { ok: true } });
        });
        await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
        await page.getByRole('button', { name: outcome === 'approved' ? 'Simular pagamento aprovado' : 'Simular recusa', exact: true }).click();
        await expect(page).toHaveURL(/\/checkout\/retorno\?reserva=res-1$/);
        expect(payloads).toEqual([{ outcome }]);
      });
      test(`processamento ${outcome} impede duplo envio e recupera após erro`, async ({ page }) => {
        await mock(page, 'pix');
        let release: (() => void) | undefined;
        const payloads: unknown[] = [];
        await page.route(`**/api/payments/simulated/${PAYMENT_ID}/notify`, async route => {
          payloads.push(route.request().postDataJSON());
          await new Promise<void>(resolve => { release = resolve; });
          await route.fulfill({ status: 400, json: { detail: 'Falha ao simular pagamento.' } });
        });
        await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
        const approved = page.getByRole('button', { name: 'Simular pagamento aprovado', exact: true });
        const rejected = page.getByRole('button', { name: 'Simular recusa', exact: true });
        await (outcome === 'approved' ? approved : rejected).click();
        await expect(page.getByRole('status').filter({ hasText: 'Processando pagamento' })).toBeVisible();
        await expect(approved).toBeDisabled();
        await expect(rejected).toBeDisabled();
        expect(payloads).toEqual([{ outcome }]);
        release!();
        await expect(page.getByText('Falha ao simular pagamento.')).toBeVisible();
        await expect(approved).toBeEnabled();
        await expect(rejected).toBeEnabled();
      });
      test(`status ${outcome} reflete estado real no resumo`, async ({ page }) => {
        await mock(page, 'pix', outcome);
        await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
        await expect(page.locator(outcome === 'approved' ? '.pill.green' : '.pill.red')).toHaveText(outcome === 'approved' ? 'Aprovado' : 'Recusado');
        if (outcome === 'approved') {
          await expect(page.getByRole('button', { name: 'Simular pagamento aprovado' })).toBeDisabled();
          await expect(page.getByRole('button', { name: 'Simular recusa' })).toBeDisabled();
        }
      });
    }

    test('WhatsApp leva jogo, reserva, valor e chave na mensagem', async ({ page }) => {
      await mock(page, 'pix');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      const link = page.getByRole('link', { name: 'Enviar chave pelo WhatsApp' });
      const href = new URL((await link.getAttribute('href'))!);
      expect(href.origin).toBe('https://wa.me');
      const text = href.searchParams.get('text')!;
      for (const part of ['God of War Ragnarök', 'LP-0110', '25,00', 'SIMULADO']) expect(text).toContain(part);
    });

    test('Cartão não mostra a área do Pix', async ({ page }) => {
      await mock(page, 'card');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await expect(page.getByRole('button', { name: 'Simular pagamento aprovado' })).toBeVisible();
      await expect(page.getByLabel('Pix copia e cola')).toHaveCount(0);
    });
  });
}
