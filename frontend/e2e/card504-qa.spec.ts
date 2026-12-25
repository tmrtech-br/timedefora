/** Card 504, ajustes do QA do dono: comportamento do cadastro do console do proprietário. */
import { expect, test } from '@playwright/test';
import { CONSOLE, mock, open, tab } from './helpers/card504';

const approved = { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false };
const recognized = { missing: 0, submitted: 0, unsent: 1, approved: 0, total: 1 };

test('A1: coluna Console vem antes de Conta Sony', async ({ page }) => {
  await mock(page, { draftStep: 1 });
  await open(page);
  const headers = await page.getByRole('table').first().locator('th').allTextContents();
  expect(headers.indexOf('Console')).toBeGreaterThan(-1);
  expect(headers.indexOf('Console')).toBeLessThan(headers.indexOf('Conta Sony'));
});

test('A2/A3: rota, consulta e console em coluna; cartão Cloud ao lado, ativo ao escolher o console', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, { draftStep: 2, setup: { psn: true } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-options`, (route) =>
    route.fulfill({ json: { options: [{ name: 'PS5 Sala', platform: 'PS5', remoteplay_enabled: true, option_id: 'o1' }] } }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-options`, (route) =>
    route.fulfill({ json: { online_id: 'Online', options: [{ name: 'PS5 Sala', option_id: 'c1' }] } }));
  await open(page);
  await expect(page.getByText('Vincule a conta e conclua o login Sony antes de escolher')).toHaveCount(0);
  const card = page.getByRole('region', { name: 'Estado do vínculo Cloud do PS5' });
  // Card 525: o cartão fica sempre no layout, desabilitado até escolher o console.
  await expect(card).toBeVisible();
  await expect(page.locator('.owner-conn-cloud')).toHaveAttribute('aria-disabled', 'true');
  const query = page.getByRole('button', { name: 'Consultar consoles PS5' });
  await query.click();
  const select = page.getByRole('combobox', { name: /Console PS5 da conta/ });
  await select.selectOption('o1');
  await expect(card).toContainText('é o mesmo console escolhido acima');
  const [route, search, choice] = [await page.getByLabel('Rota de rede', { exact: false }).boundingBox(), await query.boundingBox(), await select.boundingBox()];
  expect(search!.y).toBeGreaterThan(route!.y);
  expect(choice!.y).toBeGreaterThan(search!.y);
  expect((await card.boundingBox())!.x).toBeGreaterThan(search!.x + search!.width);
  const keep = await page.getByRole('spinbutton', { name: /Manter ligado/ }).boundingBox();
  const standby = await page.getByRole('switch', { name: /Colocar o console em repouso/ }).boundingBox();
  expect(Math.abs((standby!.y + standby!.height / 2) - (keep!.y + keep!.height / 2))).toBeLessThan(16);
});

test('A4: o teste de conexão só libera depois de confirmar como deixar o console', async ({ page }) => {
  await mock(page, { draftStep: 7, review: { ...approved, network: { passed: true } } });
  await open(page);
  await tab(page, 'Teste de conexão com o console').click();
  const run = page.getByRole('button', { name: 'Aplicar configuração e testar' });
  await expect(run).toBeDisabled();
  await page.getByRole('button', { name: 'Como deixar seu console para o teste' }).click({ force: true });   // o botão pulsa até ser lido
  const dialog = page.getByRole('dialog', { name: 'Como o console deve ficar' });
  const confirm = dialog.getByRole('button', { name: 'Entendi, testar a conexão' });
  await expect(confirm).toBeDisabled();
  await dialog.getByRole('switch', { name: /Li e entendi/ }).check();
  await confirm.click();
  await expect(run).toBeEnabled();
});

for (const [name, pix, detections, enabled] of [
  ['sem Pix fica desabilitado', false, recognized, false],
  ['sem jogo reconhecido fica desabilitado', true, { ...recognized, missing: 1, unsent: 0 }, false],
  ['com 1 reconhecido e 1 não reconhecido habilita', true, { ...recognized, missing: 1, total: 2 }, true],
  ['com Pix e jogo reconhecido habilita', true, recognized, true],
] as const) {
  test(`A5: enviar reconhecimento ${name}`, async ({ page }) => {
    await mock(page, { draftStep: 8, pix, review: { ...approved, tests_validated: true, detections } });
    await open(page);
    await tab(page, 'Detectar jogo').click();
    const send = page.getByRole('button', { name: 'Enviar reconhecimento para aprovação' });
    await expect(send).toBeVisible();
    await expect(send).toBeEnabled({ enabled });
  });
}

test('A6: aviso da chave Pix fica embaixo do botão de envio', async ({ page }) => {
  await mock(page, { draftStep: 8, pix: false, review: { ...approved, tests_validated: true, detections: recognized } });
  await open(page);
  await tab(page, 'Detectar jogo').click();
  const send = await page.getByRole('button', { name: 'Enviar reconhecimento para aprovação' }).boundingBox();
  const warning = await page.getByText('Cadastre sua chave Pix para publicar.').boundingBox();
  expect(warning!.y).toBeGreaterThan(send!.y + send!.height - 1);
});

test('publicar pede só um jogo com reconhecimento aprovado', async ({ page }) => {
  await mock(page, { draftStep: 8, review: { ...approved, tests_validated: true, pending_windows: [],
    network: { download_mbps: 100, upload_mbps: 50, latency_ms: 10, tested_at: '2026-12-20T00:00:00Z', min_download_mbps: 50, min_upload_mbps: 15, passed: true },
    detections: { missing: 1, submitted: 0, unsent: 0, approved: 1, total: 2 },
    publication_games: { offered_count: 1, excluded_games: [{ game_id: 'g2', title: 'Outro jogo' }] } } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, (route) => route.fulfill({ json: { run: null,
    validation: { validated_at: '2026-12-20T00:00:00Z', connection_status: 'online', method: 'simulated' } } }));
  await open(page);
  await tab(page, 'Detectar jogo').click();
  // Com o PlayStation App exigido, o vínculo Cloud ativo faz parte da publicação.
  await expect(page.getByText('Ao menos um jogo com reconhecimento aprovado', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Publicar para aluguel' })).toBeEnabled();
});
