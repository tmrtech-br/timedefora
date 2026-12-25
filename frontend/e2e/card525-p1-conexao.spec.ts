/** Card 525 (P1): aba 2 sem o card de perfil desligado e aba 3 em duas colunas. Servidor simulado. */
import { expect, test, type Page } from '@playwright/test';
import { CONSOLE, mock, open, tab } from './helpers/card504';

async function connection(page: Page) {
  const posted = await mock(page, { draftStep: 2, setup: { psn: true } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-options`, async (route) => {
    posted.push({ path: 'ps5-options', body: {} });
    await new Promise((resolve) => setTimeout(resolve, 400));
    await route.fulfill({ json: { options: [{ name: 'PS5-481', platform: 'PS5', remoteplay_enabled: true, option_id: 'o1' }] } });
  });
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-options`, (route) =>
    route.fulfill({ json: { online_id: 'contapsapp', options: [{ name: 'PS5-481', option_id: 'c1' }] } }));
  await open(page);
  await expect(page.getByRole('button', { name: 'Consultar consoles PS5' })).toBeVisible();
  return posted;
}

const parts = (page: Page) => ({
  route: page.getByLabel('Rota de rede', { exact: false }),
  query: page.getByRole('button', { name: 'Consultar consoles PS5' }),
  select: page.getByRole('combobox', { name: /Console PS5 da conta/ }),
  keep: page.getByRole('spinbutton', { name: /Manter ligado/ }),
  more: page.getByRole('button', { name: 'Aumentar minutos' }),
  less: page.getByRole('button', { name: 'Diminuir minutos' }),
  standby: page.getByRole('switch', { name: /Colocar o console em repouso/ }),
  card: page.getByRole('region', { name: 'Estado do vínculo Cloud do PS5' }),
  save: page.getByRole('button', { name: 'Salvar e continuar' }),
});

test('P1: controles da direita e o console só habilitam depois de consultar e selecionar', async ({ page }) => {
  await connection(page);
  const p = parts(page);
  await expect(p.route).toBeDisabled();
  await expect(p.route).toHaveValue('Outra rede (PSN)');
  await expect(page.getByText('Única opção / Somente leitura')).toBeVisible();
  await expect(page.getByText('Clique para buscar os consoles na conta')).toBeVisible();
  for (const control of [p.select, p.keep, p.more, p.less, p.standby, p.save]) await expect(control).toBeDisabled();
  await expect(p.card).toBeVisible();
  await expect(page.locator('.owner-conn-cloud')).toHaveAttribute('aria-disabled', 'true');
  await p.query.click();
  await expect(p.select).toBeEnabled();
  for (const control of [p.keep, p.standby]) await expect(control).toBeDisabled();
  await p.select.selectOption('o1');
  for (const control of [p.keep, p.more, p.less, p.standby, p.save]) await expect(control).toBeEnabled();
  await expect(page.locator('.owner-conn-cloud')).not.toHaveAttribute('aria-disabled', 'true');
  await expect(p.card).toContainText('Conta PS App: contapsapp');
  await expect(p.card).toContainText('é o mesmo console escolhido acima');
  await p.more.click();
  await expect(p.keep).toHaveValue('16');
  await p.less.click();
  await p.less.click();
  await expect(p.keep).toHaveValue('14');
});

test('P1: clique duplo em Consultar faz um pedido só', async ({ page }) => {
  const posted = await connection(page);
  await parts(page).query.dblclick();
  await expect(parts(page).select).toBeEnabled();
  expect(posted.filter((item) => item.path === 'ps5-options')).toHaveLength(1);
});

for (const [width, height, columns] of [[390, 844, 1], [844, 390, 2], [820, 1180, 2], [1440, 900, 2]] as const) {
  test(`P1: ordem e grid em ${width}x${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await connection(page);
    const p = parts(page);
    await p.query.click();
    await p.select.selectOption('o1');
    const box = async (item: ReturnType<typeof parts>['route']) => (await item.boundingBox())!;
    const [route, query, select, save, keep, standby, card] = await Promise.all(
      [p.route, p.query, p.select, p.save, p.keep, p.standby, p.card].map(box));
    expect(query.y).toBeGreaterThan(route.y);
    expect(select.y).toBeGreaterThan(query.y);
    expect(save.y).toBeGreaterThan(select.y);
    expect(card.y).toBeGreaterThan(keep.y);
    if (columns === 2) {
      expect(keep.x).toBeGreaterThan(route.x + route.width);
      expect(card.x).toBeGreaterThan(query.x + query.width);
      // Ao lado do contador quando cabe; senão logo abaixo dele (achado da revisão do PR 786).
      // Em 1440 cabe ao lado, como na imagem do pedido.
      if (width === 1440) expect(Math.abs(standby.y + standby.height / 2 - (keep.y + keep.height / 2))).toBeLessThan(16);
      else expect(standby.y).toBeGreaterThan(keep.y - 16);
    } else expect(keep.y).toBeGreaterThan(save.y);
    if (width === 390) for (const item of [p.query, p.save, p.more, p.less]) expect((await box(item)).height).toBeGreaterThanOrEqual(43.5);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

/** Largura e número de linhas do texto ao lado da chave de repouso. */
const standbyText = (page: Page) => page.getByRole('switch', { name: /Colocar o console em repouso/ }).evaluate((input) => {
  const text = [...input.parentElement!.childNodes].find((node) => node.nodeType === Node.TEXT_NODE && node.textContent!.trim())!;
  const range = document.createRange();
  range.selectNodeContents(text);
  const rects = [...range.getClientRects()].filter((rect) => rect.width > 1);
  const box = range.getBoundingClientRect();
  return { width: box.width, lines: new Set(rects.map((rect) => Math.round(rect.top))).size, right: box.right };
});

for (const [width, height] of [[320, 700], [390, 844], [844, 390], [820, 1180], [1024, 768], [1280, 720], [1440, 900]]) {
  test(`P1: texto do repouso legível em ${width}x${height}`, async ({ page }) => {
    await connection(page);
    await page.setViewportSize({ width, height });
    await expect(page.getByRole('switch', { name: /Colocar o console em repouso/ })).toBeVisible();
    const text = await standbyText(page);
    expect(text.width).toBeGreaterThanOrEqual(140);
    expect(text.lines).toBeLessThanOrEqual(3);
    expect(text.right).toBeLessThanOrEqual(width);
  });
}

for (const required of [false, true]) {
  test(`P1: aba 2 ${required ? 'mantém o Perfil do console quando a exigência está ligada' : 'não mostra o card Perfil do console'}`, async ({ page }) => {
    await mock(page, { draftStep: 1 });
    await page.route(`**/api/owner/consoles/${CONSOLE}/profile`, (route) =>
      route.fulfill({ json: { profile: null, version: 0, requirement_enabled: required, deadline: null, expired_at: null } }));
    const answered = page.waitForResponse((response) => response.url().endsWith('/profile'));
    await open(page);
    await tab(page, 'Configurações de uso').click();
    await answered;
    await expect(page.getByRole('button', { name: 'Salvar e continuar' })).toBeVisible();
    await expect(page.getByRole('region', { name: 'Perfil do console', exact: true })).toHaveCount(required ? 1 : 0);
  });
}
