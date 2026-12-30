import { expect, test, type Page } from '@playwright/test';

const BODY = 'Programa de aluguel.\n\n## 1. Objeto\nDisponibilizar o console.\n\n## 2. Exclusividade\nNão usar nem ligar manualmente durante o preparo e a reserva.';
const HASH = 'a'.repeat(64);

async function mock(page: Page, active: boolean, onAccept?: (body: Record<string, unknown>) => void) {
  let accepted = !active;
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true,
      user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/owner/program-terms') return reply({
      id: 'terms-21', version: active ? '2.1' : '2.0', title: 'Termos do Proprietário', body: BODY,
      published_at: '2027-02-01T12:00:00Z', sections: ['1. Objeto', '2. Exclusividade'], text_hash: HASH,
      is_owner: true, is_staff: false, accepted_at: accepted ? '2027-02-01T12:00:00Z' : null,
      notice: { version: '2.1', starts_at: '2027-02-01T12:00:00Z', active, title: 'Termos do Proprietário', body: BODY },
    });
    if (path === '/api/owner/terms/accept') {
      onAccept?.(route.request().postDataJSON());
      accepted = true;
      return reply({ ok: true });
    }
    if (path === '/api/owner/report') return reply({ date_from: '2027-02-01', date_to: '2027-02-01', consoles: [], rows: [] });
    return reply([]);
  });
}

for (const width of [320, 390]) {
  test(`aviso antecipado e íntegra acessíveis a ${width}px com texto ampliado`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await mock(page, false);
    await page.goto('/proprietario');
    const notice = page.getByRole('complementary', { name: 'Alteração dos termos do proprietário' });
    await expect(notice).toContainText('início em');
    await expect(notice).toContainText('novas reservas');
    await notice.getByText('Ler a íntegra da versão 2.1').click();
    await expect(notice).toContainText('Não usar nem ligar manualmente');
    // Dobrar o texto efetivo também cobre estilos existentes que usam px.
    await notice.evaluate((el) => {
      const nodes = Array.from(el.querySelectorAll<HTMLElement>('p, h3, summary, span'));
      const sizes = nodes.map((node) => parseFloat(getComputedStyle(node).fontSize));
      nodes.forEach((node, i) => { node.style.fontSize = `${sizes[i] * 2}px`; });
    });
    await expect(notice.getByRole('heading', { name: '2. Exclusividade' })).toBeVisible();
    const fits = await notice.evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
    expect(fits).toBe(true);
    await expect(page.getByRole('button', { name: 'Não aceitar agora' })).toHaveCount(0);
  });
}

test('recusa não envia aceite e mantém o portal disponível', async ({ page }) => {
  let posts = 0;
  await mock(page, true, () => posts++);
  await page.goto('/proprietario');
  await page.getByRole('link', { name: 'Ler e aceitar termos' }).click();
  await page.getByRole('button', { name: 'Não aceitar agora' }).click();
  await expect(page.getByRole('link', { name: 'Ler e aceitar termos' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Resumo aluguel', exact: true })).toBeVisible();
  expect(posts).toBe(0);
});

test('novo aceite envia hash, todas as cláusulas e senha', async ({ page }) => {
  let payload: Record<string, unknown> | undefined;
  await mock(page, true, (body) => { payload = body; });
  await page.goto('/proprietario');
  await expect(page.getByRole('status', { name: 'Os termos do proprietário foram atualizados' })).toBeVisible();
  await page.getByRole('link', { name: 'Ler e aceitar termos' }).click();
  await expect(page.getByRole('button', { name: 'Aceitar versão vigente e continuar' })).toBeDisabled();
  const switches = page.getByRole('switch');
  for (const control of await switches.all()) await control.click();
  await page.locator('input[autocomplete="current-password"]').fill('SenhaApenasDeTeste');
  await page.getByRole('button', { name: 'Aceitar versão vigente e continuar' }).click();
  await expect.poll(() => payload).toEqual({ policy_version_id: 'terms-21', text_hash: HASH,
    accepted_sections: [0, 1], password: 'SenhaApenasDeTeste', accepted: true });
  await expect(page).toHaveURL(/\/proprietario$/);
  await expect(page.getByRole('link', { name: 'Ler e aceitar termos' })).toHaveCount(0);
});

test('texto alterado durante a leitura recarrega e limpa senha e marcações', async ({ page }) => {
  await mock(page, true);
  let changed = false;
  await page.route('**/api/owner/program-terms', (route) => route.fulfill({ json: {
    id: 'terms-21', version: '2.1', title: 'Termos do Proprietário', body: changed ? BODY + '\nTexto revisado.' : BODY,
    published_at: '2027-02-01T12:00:00Z', sections: ['1. Objeto', '2. Exclusividade'],
    text_hash: changed ? 'b'.repeat(64) : HASH, is_owner: true, is_staff: false, accepted_at: null,
  } }));
  await page.route('**/api/owner/terms/accept', (route) => {
    changed = true;
    return route.fulfill({ status: 409, json: { code: 'outdated_terms', detail: 'Recarregue os termos.' } });
  });
  await page.goto('/proprietario/termos');
  await expect(page.getByRole('button', { name: 'Aceitar versão vigente e continuar' })).toBeVisible();
  for (const control of await page.getByRole('switch').all()) await control.click();
  await page.locator('input[autocomplete="current-password"]').fill('SenhaApenasDeTeste');
  await page.getByRole('button', { name: 'Aceitar versão vigente e continuar' }).click();
  await expect(page.getByText('Texto revisado.')).toBeVisible();
  for (const control of await page.getByRole('switch').all()) await expect(control).not.toBeChecked();
  await expect(page.locator('input[autocomplete="current-password"]')).toHaveValue('');
});

test('banner e tela de reaceite cabem em celular com foco acessível', async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 390, height: 844 });
  await mock(page, true);
  await page.goto('/proprietario');
  const banner = page.getByRole('status', { name: 'Os termos do proprietário foram atualizados' });
  await expect(banner).toBeVisible();
  expect(await banner.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('banner-mobile.png'), fullPage: true });
  const action = banner.getByRole('link', { name: 'Ler e aceitar termos' });
  await action.focus();
  await expect(action).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { level: 1, name: 'Termos do proprietário' })).toBeVisible();
  await expect(page.getByRole('switch')).toHaveCount(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('reaceite-mobile.png'), fullPage: true });
});
