import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const RES_ID = '51051051-0510-0510-0510-510510510510';
const NOW = '2026-12-01T15:00:00Z';
const TITLE = 'Para a melhor experiência, use um controle';

const room = (over: Record<string, unknown> = {}) => ({
  id: RES_ID, code: 'RES-510', status: 'confirmed', mode: 'scheduled', minutes: 30,
  starts_at: '2026-12-01T15:10:00Z', ends_at: '2026-12-01T15:40:00Z', price_cents: 1500, discount_cents: 0, total_cents: 1500,
  hold_expires_at: null, created_at: NOW, cancel_reason: null, resolution_notes: null, server_time: NOW,
  game: { title: 'GTA VI', slug: 'gta-vi', cover_url: null }, console_name: 'PS5-01', queue: null, session: null, payment: null,
  cancellation_request: null, seconds_to_start: 600, can_join: false, allocation_policy: 'Intervalo exclusivo.',
  console_ready: false, preparation: { status: 'waiting', message: '' }, recovery: null, ...over,
});

// Horário já chegou e o console ficou pronto: o tempo contratado está contando.
const ready = { starts_at: NOW, seconds_to_start: 0, console_ready: true, can_join: true, contract_ends_at: '2026-12-01T15:30:00Z', preparation: { status: 'ready', message: '' } };

async function open(page: Page, current: () => Record<string, unknown> = () => room()) {
  const writes: string[] = [];
  page.on('request', (request) => { if (request.method() !== 'GET') writes.push(new URL(request.url()).pathname); });
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== `/api/reservations/${RES_ID}/waiting-room`) return false;
    await route.fulfill({ json: current() }); return true;
  });
  await page.goto(`/sessoes/${RES_ID}`);
  await expect(page.getByRole('heading', { name: 'Sala de espera' })).toBeAttached();
  return writes;
}

const notice = (page: Page) => page.getByRole('dialog', { name: TITLE });
const joins = (writes: string[]) => writes.filter((path) => path.endsWith('/join'));

async function shot(page: Page, name: string) {
  const dir = process.env.CARD510_CAPTURAS;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png` });
}

test('aparece antes do horário, com o foco no título e sem iniciar nada', async ({ page }) => {
  const writes = await open(page);
  await expect(notice(page)).toBeVisible();
  await expect(notice(page)).toHaveAttribute('aria-modal', 'true');
  await expect(notice(page).getByText('RECOMENDADO')).toBeVisible();
  await expect(notice(page).getByText('Plug & Play')).toBeVisible();
  await expect(notice(page).getByRole('link', { name: /Teclado e mouse/ })).toHaveAttribute('href', '/controles');
  await expect(notice(page).getByRole('heading', { name: TITLE })).toBeFocused();
  expect(joins(writes)).toEqual([]);
});

test('aparece também com o console em preparo, antes de o tempo contar', async ({ page }) => {
  await open(page, () => room({ starts_at: NOW, seconds_to_start: 0, preparation: { status: 'pending', message: '', deadline_at: '2026-12-01T15:05:00Z' } }));
  await expect(notice(page)).toBeVisible();
});

test('não aparece quando o console já está pronto e o tempo está contando', async ({ page }) => {
  await open(page, () => room(ready));
  await expect(page.getByRole('button', { name: 'Começar a jogar' })).toBeEnabled();
  await expect(page.locator('dialog')).toHaveCount(0);
});

test('fecha sozinho se o console ficar pronto com o aviso aberto', async ({ page }) => {
  let isReady = false;
  await open(page, () => room(isReady ? ready : { starts_at: NOW, seconds_to_start: 0 }));
  await expect(notice(page)).toBeVisible();
  isReady = true;
  await expect(page.locator('dialog')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Começar a jogar' })).toBeEnabled();
});

for (const action of ['Voltar', 'Escape', 'Pular'] as const) {
  test(`${action} fecha, fica na sala, não inicia a sessão e o aviso volta na próxima visita`, async ({ page }) => {
    const writes = await open(page);
    await expect(notice(page)).toBeVisible();
    if (action === 'Escape') await page.keyboard.press('Escape');
    else await notice(page).getByRole('button', { name: action }).click();
    await expect(page.locator('dialog')).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/sessoes/${RES_ID}$`));
    expect(joins(writes)).toEqual([]);
    await page.reload();
    await expect(notice(page)).toBeVisible();
  });
}

test('"Não mostrar este aviso de novo" com Pular dispensa o aviso nas próximas visitas', async ({ page }) => {
  await open(page);
  await notice(page).getByRole('switch', { name: 'Não mostrar este aviso de novo' }).check();
  await notice(page).getByRole('button', { name: 'Pular' }).click();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Sala de espera' })).toBeVisible();
  await expect(page.locator('dialog')).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem('lp_controller_notice_v1'))).toBe('hidden');
});

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
  for (const pad of [false, true]) {
    test(`${width}px: aviso ${pad ? 'com controle detectado' : 'sem controle'}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      if (pad) await page.addInitScript(() => { Object.defineProperty(navigator, 'getGamepads', { value: () => [{ id: 'pad', index: 0, buttons: [], axes: [] }] }); });
      await open(page);
      const dialog = page.getByRole('dialog', { name: pad ? 'Controle detectado' : TITLE });
      await expect(dialog).toBeVisible();
      if (pad) {
        await expect(dialog.getByText('CONTROLE CONECTADO')).toBeVisible();
        await expect(dialog.getByRole('status')).toHaveText('Controle detectado. Tudo certo para jogar.');
        await expect(dialog.getByText('Plug & Play')).toHaveCount(0);
      }
      const art = dialog.locator('img');
      if (width <= 700) await expect(art).toBeHidden();
      else {
        await expect(art).toBeVisible();
        expect(await art.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth)).toBe(640);
      }
      for (const name of ['Voltar', 'Pular', 'Próximo']) {
        const box = (await dialog.getByRole('button', { name }).boundingBox())!;
        // 44 px é o alvo de toque do celular; no computador os botões têm a altura normal do sistema.
        if (width <= 700) expect(box.height).toBeGreaterThanOrEqual(44);
        else expect(box.height).toBeLessThan(44);
        expect(box.y + box.height).toBeLessThanOrEqual(height);
      }
      expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      await shot(page, `aviso-${pad ? 'controle' : 'sem-controle'}-${width}`);
    });
  }
}

// Tela baixa: o aviso tem de abrir no começo, sem rolar até o botão e esconder o título.
for (const [width, height] of [[844, 390], [320, 568]] as const) {
  test(`${width}x${height}: abre com o selo e o título visíveis`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    await expect(notice(page)).toBeVisible();
    await expect(notice(page).getByRole('heading', { name: TITLE })).toBeInViewport({ ratio: 1 });
    await expect(notice(page).getByText('RECOMENDADO')).toBeInViewport({ ratio: 1 });
    expect(await notice(page).evaluate((el) => el.scrollTop)).toBe(0);
    for (const name of ['Voltar', 'Pular', 'Próximo']) {
      const button = notice(page).getByRole('button', { name });
      expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await button.scrollIntoViewIfNeeded();
      await expect(button).toBeInViewport({ ratio: 1 });
    }
    await notice(page).evaluate((el) => { el.scrollTop = 0; });
    await shot(page, `aviso-baixo-${width}x${height}`);
  });
}

// Card 517: celular deitado não pode exigir rolagem para os botões; o interruptor tem 44 px de toque no celular.
for (const [width, height] of [[390, 844], [844, 390], [820, 1180]] as const) {
  test(`card 517 ${width}x${height}: botões à vista sem rolar e interruptor tocável`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    await expect(notice(page)).toBeVisible();
    for (const name of ['Voltar', 'Pular', 'Próximo']) await expect(notice(page).getByRole('button', { name })).toBeInViewport({ ratio: 1 });
    await expect(notice(page).getByRole('heading', { name: TITLE })).toBeInViewport({ ratio: 1 });
    const toggle = (await notice(page).getByText('Não mostrar este aviso de novo').locator('xpath=..').boundingBox())!;
    if (width === 820) expect(toggle.height).toBeLessThan(44);   // fora do celular o tamanho não muda
    else expect(toggle.height).toBeGreaterThanOrEqual(44);
    // Rolando até o fim nada fica escondido atrás do rodapé.
    await notice(page).evaluate((el) => { el.scrollTop = el.scrollHeight; });
    const last = (await notice(page).getByRole('switch', { name: 'Não mostrar este aviso de novo' }).boundingBox())!;
    const actions = (await notice(page).getByRole('button', { name: 'Voltar' }).boundingBox())!;
    expect(last.y + last.height).toBeLessThanOrEqual(actions.y);
    await notice(page).evaluate((el) => { el.scrollTop = 0; });
    await shot(page, `card517-${width}x${height}`);
  });
}
