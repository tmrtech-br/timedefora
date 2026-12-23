import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';
import { mock, open, tab } from './helpers/card504';

/** Card 504: textos, ajudas e visual do cadastro de console do proprietário. */
const withoutHelp = (page: Page) => page.locator('.owner-wizard .field:visible').evaluateAll((fields) => fields
  .filter((field) => !field.querySelector('.field-help')).map((field) => field.textContent));

test('Dados do console: sem Modelo e Série, com ajuda em todos os campos', async ({ page }) => {
  await mock(page);
  await open(page);
  await tab(page, 'Dados do console').click();
  await expect(page.getByLabel('Código do console')).toBeVisible();
  await expect(page.getByLabel('Modelo', { exact: true })).toHaveCount(0);
  await expect(page.getByLabel('Série / identificador')).toHaveCount(0);
  expect(await withoutHelp(page)).toEqual([]);
});

for (const [step, ready] of [[1, 'Conta PSN que o console vai usar'], [2, 'Rota de rede'], [3, 'Disponível de'], [4, 'Preço (R$)'], [5, 'Dia']] as const) {
  test(`etapa ${step + 1}: todos os campos têm ajuda`, async ({ page }) => {
    await mock(page, { draftStep: step, setup: { connection: true, psn: true, games: true, price: true, availability: true } });
    await open(page);
    await expect(page.locator('.owner-wizard').getByText(ready).first()).toBeVisible();
    expect(await withoutHelp(page)).toEqual([]);
  });
}

test('Conexão e transmissão: sem o quadro Qualidade de vídeo', async ({ page }) => {
  await mock(page, { draftStep: 2, setup: { psn: true } });
  await open(page);
  await expect(page.getByRole('button', { name: 'Consultar consoles PS5' })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Qualidade de vídeo do PS5' })).toHaveCount(0);
});

test('Jogos vinculados: Meus jogos vem antes do período e as datas são obrigatórias', async ({ page }) => {
  await mock(page, { draftStep: 3, setup: { connection: true, psn: true } });
  await open(page);
  const owned = await page.getByRole('separator').filter({ hasText: 'Meus jogos' }).boundingBox();
  const window = await page.getByRole('button', { name: 'Adicionar período do jogo' }).boundingBox();
  expect(owned!.y).toBeLessThan(window!.y);
  for (const label of ['Disponível de', 'Até']) {
    await expect(page.getByRole('group', { name: label, exact: true }).locator('.date-filter .req')).toBeVisible();
  }
});

test('Confirme que é você cita a conta do Time de Fora; aviso justificado; item 2 sem "autorize o acesso"', async ({ page }) => {
  await mock(page, { app: 'incomplete' });
  await page.route('**/app-link/notice', (route) => route.fulfill({ json: { version: 'ps-app-v1', hash: 'a'.repeat(64), text: 'Aviso de autorização.' } }));
  await open(page);
  await page.getByRole('button', { name: 'Ações da conta Conta Teste' }).click();
  await page.getByRole('menuitem', { name: /vínculo|Vincular conta/ }).click();
  await expect(page.getByRole('dialog')).not.toContainText('autorize o acesso.');
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await expect(page.locator('blockquote')).toHaveCSS('text-align', 'justify');
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await page.getByRole('button', { name: 'Continuar', exact: true }).click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await page.getByRole('button', { name: 'Continuar', exact: true }).click();
  await expect(page.getByText('digite a senha da sua conta criada no Time de Fora.', { exact: false })).toBeVisible();
});

test('Como o console deve ficar: texto justificado', async ({ page }) => {
  await mock(page, { draftStep: 8, review: { status: 'approved', is_published: false, tests_validated: true,
    detections: { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 } } });
  await page.route('**/launch-scripts', (route) => route.fulfill({ json: { console: { id: 'c', name: 'Console Teste', platform_code: 'PS5' }, agent_ready: true, buttons: [], psn_online_id: null,
    games: [{ game_id: 'g1', title: 'Jogo', slug: 'jogo', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null }] } }));
  await open(page);
  await page.getByRole('button', { name: 'Como deixar o console' }).dispatchEvent('click');   // o botão pulsa e o rodapé fixo pode cobri-lo
  await expect(page.getByRole('dialog', { name: 'Como o console deve ficar' }).locator('.csg-steps p').first()).toHaveCSS('text-align', 'justify');
});

test('MFA: QR Code centralizado', async ({ page }) => {
  await installMockApi(page, { authenticated: true, user: { id: 'o', username: 'dono', email: 'dono@example.test', email_verified: true,
    roles: ['owner'], mfa_enabled: false, mfa_verified: false, admin_mfa_required: false } }, async ({ route, path }) => {
    if (path !== '/api/me/mfa/setup') return false;
    await route.fulfill({ json: { secret: 'ABC', otpauth_uri: 'otpauth://totp/x?secret=ABC' } });
    return true;
  });
  await page.goto('/mfa?proximo=%2Fproprietario');
  await page.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
  const qr = await page.getByRole('img', { name: /QR code/ }).boundingBox();
  const form = await page.locator('form').boundingBox();
  expect(Math.abs((qr!.x + qr!.width / 2) - (form!.x + form!.width / 2))).toBeLessThan(2);
});
