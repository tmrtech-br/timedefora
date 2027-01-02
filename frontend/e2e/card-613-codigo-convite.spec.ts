import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const captureDir = process.env.CARD613_CAPTURE_DIR ? path.resolve(process.env.CARD613_CAPTURE_DIR) : '';
const INVALID = 'Código inválido ou vencido. Peça um novo código à equipe Time de Fora.';

async function snap(page: Page, name: string) {
  if (!captureDir) return;
  fs.mkdirSync(captureDir, { recursive: true });
  await page.screenshot({ path: path.join(captureDir, `${name}.jpg`), type: 'jpeg', quality: 60, fullPage: true, animations: 'disabled' });
}

const noOverflow = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

for (const { width, height } of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`cartão do código centralizado e termos em largura de leitura (${width}px)`, async ({ page }) => {
    assertNotProduction('card-613');
    await page.setViewportSize({ width, height });
    let isLinked = false;
    const sent: string[] = [];
    const terms = { id: 't1', version: '1.0', title: 'Termos do Streamer', text_hash: 'a'.repeat(64), accepted_at: null,
      body: 'Introdução à parceria.\n\n## 1. Comissão\nO parceiro recebe um cupom vinculado à conta pessoal e a comissão prevista no painel para as reservas elegíveis.\n\n## 2. Prazo\nAs comissões passam pelo prazo de conferência antes de ficarem disponíveis para repasse.' };
    await installMockApi(page, makeUserSession(['client']), ({ route, path: url }) => {
      if (!url.startsWith('/api/streamer')) return false;
      if (url.endsWith('/redeem')) {
        sent.push(route.request().postDataJSON().code);
        if (sent.length === 1) route.fulfill({ status: 422, json: { code: 'invalid_invite', detail: INVALID } });
        else { isLinked = true; route.fulfill({ json: { ok: true } }); }
      } else route.fulfill({ json: isLinked ? { linked: true, name: 'Fulana', owner_authorized: true, is_owner: false, terms } : { linked: false } });
      return true;
    });
    await page.goto('/streamer');

    const input = page.getByLabel('Código de convite');
    const card = page.locator('form.redeem-card');
    const submit = page.getByRole('button', { name: 'Vincular minha conta' });
    await expect(input).toBeVisible();
    await expect(page.getByText('Preencha este campo.')).toHaveCount(0);
    await expect(input).toHaveCSS('text-align', 'center');
    await expect(submit).toBeDisabled();
    const box = (await card.boundingBox())!;
    const main = (await page.locator('.redeem-shell').evaluate((el) => {
      const p = el.parentElement!.getBoundingClientRect();
      return { x: p.x, width: p.width };
    }));
    expect(box.width).toBeLessThanOrEqual(520);
    expect(Math.abs((box.x - main.x) - (main.x + main.width - box.x - box.width))).toBeLessThanOrEqual(1);
    await noOverflow(page);
    await snap(page, `1-vazio-${width}`);

    await input.focus();
    await input.blur();
    await expect(page.getByText('Preencha este campo.')).toBeVisible();
    await snap(page, `2-campo-vazio-${width}`);

    // Colar com espaços não perde o fim do código.
    await input.evaluate((el) => {
      const data = new DataTransfer();
      data.setData('text', '  abcd efgh-jklm npqr \n');
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
    });
    await expect(input).toHaveValue('ABCD-EFGH-JKLM-NPQR');
    await input.fill('');
    await input.pressSequentially('abcdefghjklmnpqr');
    await expect(input).toHaveValue('ABCD-EFGH-JKLM-NPQR');
    await submit.click();
    await expect(page.getByText(INVALID)).toBeVisible();
    await noOverflow(page);
    await snap(page, `3-codigo-invalido-${width}`);

    await submit.click();
    await expect(page.getByRole('button', { name: 'Aceitar os termos' })).toBeVisible();
    expect(sent).toEqual(['ABCD-EFGH-JKLM-NPQR', 'ABCD-EFGH-JKLM-NPQR']);
    expect((await page.locator('form.enroll').boundingBox())!.width).toBeLessThanOrEqual(920);
    await noOverflow(page);
    await snap(page, `4-termos-${width}`);
  });
}
