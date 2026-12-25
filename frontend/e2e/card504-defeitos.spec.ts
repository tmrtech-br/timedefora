import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';
import { mock, open, tab } from './helpers/card504';

test('cadastro: Cadastrar só com os termos obrigatórios e volta a desabilitar ao desmarcar', async ({ page }) => {
  await installMockApi(page, { authenticated: false });
  await page.goto('/cadastrar');
  const submit = page.getByRole('button', { name: 'Cadastrar', exact: true });
  await page.getByRole('textbox', { name: 'Senha', exact: true }).fill('Senha-forte-123!');
  await page.getByRole('textbox', { name: 'Confirmar senha' }).fill('Senha-forte-123!');
  await expect(submit).toBeDisabled();
  const required = [/18 anos ou mais/, /termos de uso/, /política de privacidade/];
  for (const name of required) await page.getByRole('switch', { name }).check();
  await expect(submit).toBeEnabled();
  for (const name of required) {
    await page.getByRole('switch', { name }).uncheck();
    await expect(submit).toBeDisabled();
    await page.getByRole('switch', { name }).check();
  }
});

test('Sugerir jogo traz os dados do jogo e envia junto', async ({ page }) => {
  const posted = await mock(page, { setup: { connection: true, psn: true } });
  await open(page);
  await page.getByRole('button', { name: 'Sugerir jogo' }).click();
  const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
  await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
  await expect(dialog.getByLabel('Capa', { exact: false })).toHaveValue('https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg');
  await dialog.getByRole('button', { name: 'Sugerir jogo' }).click();
  await expect.poll(() => posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toMatchObject({
    title: 'Astro Bot', installed_code: 'PPSA01234_00', cover_url: 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg',
    description: 'Um robozinho no espaço.', genres: ['Plataforma'], age_rating: 'L' });
});

// O nome digitado à mão não pode levar os dados do jogo que estava antes na tela.
for (const [title, expected] of [
  ['Outro Jogo Qualquer', {}],
  ['Jogo de Corrida', { description: 'Corrida de carros.', genres: ['Corrida'] }],
] as const) {
  test(`Sugerir jogo com o nome digitado "${title}" envia só os dados desse nome`, async ({ page }) => {
    const posted = await mock(page, { setup: { connection: true, psn: true } });
    await open(page);
    await page.getByRole('button', { name: 'Sugerir jogo' }).click();
    const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
    await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
    await dialog.getByRole('combobox', { name: /Nome do jogo/ }).fill(title);
    await dialog.getByRole('button', { name: 'Sugerir jogo' }).click();
    await expect.poll(() => posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toBeTruthy();
    expect(posted.find((p) => p.path.endsWith('/game-drafts'))?.body).toEqual({ ...expected, title, cover_url: null, installed_code: 'PPSA01234_00' });
  });
}

test('configuração de uso: cartões e aba Conexão só liberam depois do vínculo concluído', async ({ page }) => {
  await mock(page, { app: 'incomplete', profileRequired: true });
  await open(page);
  await expect(page.getByLabel('Conta PSN que o console vai usar')).toBeDisabled();
  await expect(page.getByRole('region', { name: 'Perfil do console', exact: true }).getByRole('button', { name: 'Recarregar perfil' })).toBeDisabled();
  await expect(tab(page, 'Conexão e transmissão')).toBeDisabled();
});

test('configuração de uso concluída libera os cartões e a aba Conexão', async ({ page }) => {
  await mock(page, { draftStep: 1, profileRequired: true });
  await open(page);
  await expect(page.getByLabel('Conta PSN que o console vai usar')).toBeEnabled();
  await expect(page.getByRole('region', { name: 'Perfil do console', exact: true }).getByRole('button', { name: 'Cadastrar perfil' })).toBeEnabled();
  await expect(tab(page, 'Conexão e transmissão')).toBeEnabled();
});

for (const [name, detections, enabled] of [
  ['sem jogo reconhecido fica desabilitado', { missing: 1, submitted: 0, unsent: 0, approved: 0, total: 1 }, false],
  ['com o jogo reconhecido habilita', { missing: 0, submitted: 0, unsent: 1, approved: 0, total: 1 }, true],
] as const) {
  test(`Enviar reconhecimento para aprovação ${name}`, async ({ page }) => {
    await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, tests_validated: true, detections } });
    await open(page);
    await tab(page, 'Detectar jogo').click();
    const send = page.getByRole('button', { name: 'Enviar reconhecimento para aprovação' });
    await expect(send).toBeVisible();
    await expect(send).toBeEnabled({ enabled });
  });
}
