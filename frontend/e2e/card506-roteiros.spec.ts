import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 8.7: ações de reconhecimento e abertura dos jogos giram o botão clicado. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-roteiros'));

const game = (id: string, title: string, extra: object = {}) => ({ game_id: id, title, slug: id, steps: [] as string[], images: {}, updated_at: null,
  title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null, ...extra });
const detected = { title_id: 'CUSA05904', title_name: 'Jogo', detected_at: '2026-01-01T00:00:00Z', detection_submitted_at: '2026-01-01T00:00:00Z' };

// Segura a escrita até o teste liberar, para observar o botão ocupado.
async function mock(page: Page, games: object[], status = 200) {
  const writes: string[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method !== 'GET' && path.startsWith('/api/admin/')) {
      writes.push(`${method} ${path.slice(4)}`);
      await held;
      await route.fulfill({ status, json: status === 200 ? { ok: true, message: 'ok', state: 'done', data: {} } : { error: { code: 'x', message: 'Recusado' } } });
      return true;
    }
    const data: Record<string, unknown> = {
      '/api/admin/consoles': [{ id: 'c1', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null }],
      '/api/admin/consoles/c1/launch-scripts': { console: { id: 'c1', name: 'PS5 Sala', platform_code: 'PS5' }, games, agent_ready: true, buttons: ['cross'], psn_online_id: 'conta' },
      '/api/admin/owner-reviews': [],
    };
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  await page.goto('/admin/roteiros');
  await page.getByLabel('Console', { exact: true }).selectOption('c1');
  return { writes, release };
}

async function onlyBusy(page: Page, label: string) {
  const busy = page.locator('button[aria-busy="true"]');
  await expect(busy).toHaveCount(1);
  await expect(busy.getByText(label).first()).toBeAttached();
  await expect(busy.locator('[data-spinner]')).toBeVisible();
}

const root = '/admin/consoles/c1/launch-scripts/g1';
const cases = [
  { name: 'aprovar', game: game('g1', 'Jogo', detected), label: 'Aprovando…', write: `POST ${root}/review`,
    act: (page: Page) => page.getByRole('button', { name: 'Aprovar reconhecimento' }).dblclick() },
  { name: 'recusar', game: game('g1', 'Jogo', detected), label: 'Recusando…', write: `POST ${root}/review`,
    act: async (page: Page) => {
      await page.getByRole('button', { name: 'Recusar', exact: true }).click();
      await page.getByLabel('O que o proprietário precisa corrigir').fill('teste');
      await page.getByRole('button', { name: 'Confirmar recusa' }).dblclick();
    } },
  { name: 'reconhecer', game: game('g1', 'Jogo'), label: 'Reconhecendo…', write: `POST ${root}/detect`,
    act: (page: Page) => page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click() },
  { name: 'testar', game: game('g1', 'Jogo', { steps: ['cross'] }), label: 'Testando…', write: `POST ${root}/test`,
    act: (page: Page) => page.getByRole('button', { name: 'Testar abertura' }).click() },
  { name: 'publicar', game: game('g1', 'Jogo', { ...detected, detection_approved_at: '2026-01-02T00:00:00Z', game_status: 'draft' }), label: 'Publicando…', write: 'PATCH /admin/games/g1',
    act: (page: Page) => page.getByRole('button', { name: 'Publicar', exact: true }).dblclick() },
  { name: 'salvar código', game: game('g1', 'Jogo'), label: 'Salvando…', write: `PUT ${root}/title`,
    act: async (page: Page) => {
      await page.getByRole('switch', { name: 'Informar o código do jogo manualmente' }).check();
      await page.getByLabel('Código do jogo (CUSA/PPSA)').fill('CUSA05904');
      await page.getByRole('button', { name: 'Salvar código' }).dblclick();
    } },
];

for (const item of cases) {
  test(`${item.name}: só o botão clicado gira e envia uma vez`, async ({ page }) => {
    const { writes, release } = await mock(page, [item.game]);
    await item.act(page);
    await onlyBusy(page, item.label);
    expect(writes).toEqual([item.write]);
    release();
    await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
  });
}

for (const width of [390, 820, 1440]) {
  test(`erro ao aprovar em ${width}px: botão volta ao normal e a página não rola de lado`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const { release } = await mock(page, [game('g1', 'Jogo', detected)], 409);
    release();
    const button = page.getByRole('button', { name: 'Aprovar reconhecimento' });
    await button.click();
    await expect(page.getByRole('alert').filter({ hasText: 'Não foi possível' })).toBeVisible();
    await expect(button).toBeEnabled();
    await expect(button).not.toHaveAttribute('aria-busy', 'true');
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

// Pacote 8.8: roteiro avançado.
const script = { steps: ['cross'] };
const editor = [
  { name: 'capturar tela', label: 'Capturando…', button: 'Capturar tela do console', write: 'POST /admin/consoles/c1/screen' },
  { name: 'salvar roteiro', label: 'Salvando…', button: 'Salvar roteiro', write: `PUT ${root}` },
  { name: 'testar roteiro', label: 'Testando…', button: 'Testar no console', write: `POST ${root}/test` },
  { name: 'excluir roteiro', label: 'Excluindo…', button: 'Excluir roteiro', write: `DELETE ${root}` },
];

for (const item of editor) {
  test(`${item.name}: só o botão clicado gira e envia uma vez`, async ({ page }) => {
    const { writes, release } = await mock(page, [game('g1', 'Jogo', script)]);
    await page.getByRole('button', { name: 'Roteiro avançado' }).click();
    await page.getByRole('button', { name: item.button }).dblclick();
    await onlyBusy(page, item.label);
    expect(writes).toEqual([item.write]);
    release();
    await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
  });
}

for (const width of [390, 820, 1440]) {
  test(`erro ao salvar o roteiro em ${width}px: botão volta ao normal e a página não rola de lado`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const { release } = await mock(page, [game('g1', 'Jogo', script)], 409);
    release();
    await page.getByRole('button', { name: 'Roteiro avançado' }).click();
    const button = page.getByRole('button', { name: 'Salvar roteiro' });
    await button.click();
    await expect(page.getByRole('alert').filter({ hasText: 'Não foi possível' })).toBeVisible();
    await expect(button).toBeEnabled();
    await expect(button).not.toHaveAttribute('aria-busy', 'true');
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

// Roteiro antigo com "boot:": o editor precisa abrir e salvar o passo como estava.
for (const width of [390, 820, 1440]) {
  test(`roteiro com passo boot em ${width}px: abre, mostra o código e salva igual`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const { release } = await mock(page, [game('g1', 'Jogo', { steps: ['boot:CUSA05904', 'cross'] })]);
    release();
    await page.getByRole('button', { name: 'Roteiro avançado' }).click();
    await expect(page.getByLabel('Código do jogo', { exact: true })).toHaveValue('CUSA05904');
    await expect(page.getByLabel('Tipo do passo 1')).toHaveValue('boot');
    // Passo novo não oferece o tipo antigo.
    await expect(page.getByLabel('Tipo do passo 2').locator('option[value="boot"]')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const saved = page.waitForRequest((r) => r.method() === 'PUT' && r.url().endsWith('/launch-scripts/g1'));
    await page.getByRole('button', { name: 'Salvar roteiro' }).click();
    expect((await saved).postDataJSON().steps).toEqual(['boot:CUSA05904', 'cross']);
  });
}
