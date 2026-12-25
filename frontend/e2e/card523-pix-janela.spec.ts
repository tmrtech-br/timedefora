// Card 523: a chave Pix é cadastrada numa janela, sem sair do cadastro do console. API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { mock, open } from './helpers/card504';

const SHOTS = process.env.SHOTS_DIR;

async function setup(page: Page, { hold }: { hold?: Promise<void> } = {}) {
  const state = { pix: false, puts: 0 };
  await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, tests_validated: true,
    pending_windows: [], network: { passed: true }, detections: { total: 1, approved: 1, missing: 0, submitted: 0, unsent: 0 },
    publication_games: { offered_count: 1, excluded_games: [] } } });
  await page.route('**/api/owner/consoles/*/diagnostics', (route) => route.fulfill({ json: { run: null, validation: { validated_at: new Date().toISOString() } } }));
  await page.route('**/api/owner/payout-destination', async (route) => {
    if (route.request().method() !== 'PUT') return route.fulfill({ json: state.pix ? { kind: 'pix', masked: '***', updated_at: new Date().toISOString() } : null });
    state.puts += 1;
    await hold;
    state.pix = true;
    return route.fulfill({ json: { ok: true } });
  });
  await open(page);
  await expect(page.getByText('Etapa 10 de 10')).toBeVisible(); // o rascunho já abre em Detectar jogo
  const dialog = page.getByRole('dialog', { name: 'Cadastrar chave Pix' });
  return {
    state, dialog,
    opener: page.getByRole('button', { name: 'Cadastrar Pix' }).first(),
    key: dialog.getByRole('textbox', { name: /^Chave Pix/ }),
    password: dialog.getByLabel(/^Senha atual/),
    save: dialog.getByRole('button', { name: /Salvar chave Pix/ }),
  };
}

for (const [name, size] of [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const) {
  test(`Pix em janela, ${name}: salva, fecha e continua na mesma etapa`, async ({ page }) => {
    await page.setViewportSize(size);
    const { state, dialog, opener, key, password, save } = await setup(page);
    await opener.click();
    await expect(dialog).toBeVisible();
    await expect(page).toHaveURL(/#cadastro/);
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/card523-pix-${name}.png` });
    await key.fill('123.456.789-09');
    await password.fill('Senha-de-teste-1');
    await save.dblclick(); // clique duplo = 1 pedido
    await expect(dialog).toHaveCount(0);
    expect(state.puts).toBe(1);
    await expect(opener).toHaveCount(0);
    await expect(page.getByText('Etapa 10 de 10')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Publicar para aluguel' })).toBeEnabled();
  });
}

test('o foco fica preso na janela e Esc fecha sem salvar', async ({ page }) => {
  const { state, dialog, opener, key } = await setup(page);
  await opener.click();
  await key.fill('123');
  for (let i = 0; i < 12; i += 1) {
    await page.keyboard.press('Tab');
    // Depois do último controle o navegador pode passar pela própria interface (body), nunca pela página de baixo.
    expect(await dialog.evaluate((node) => node.contains(document.activeElement) || document.activeElement === document.body)).toBe(true);
  }
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(state.puts).toBe(0);
  await expect(opener).toBeFocused();
});

test('enquanto salva, Esc e Fechar não fecham a janela', async ({ page }) => {
  let release = () => {};
  const hold = new Promise<void>((resolve) => { release = resolve; });
  const { state, dialog, opener, key, password, save } = await setup(page, { hold });
  await opener.click();
  await key.fill('123.456.789-09');
  await password.fill('Senha-de-teste-1');
  await save.click();
  await expect(dialog.locator('button[aria-busy="true"]')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await dialog.getByRole('button', { name: 'Fechar' }).click();
  await expect(dialog).toBeVisible();
  release();
  await expect(dialog).toHaveCount(0);
  expect(state.puts).toBe(1);
});
