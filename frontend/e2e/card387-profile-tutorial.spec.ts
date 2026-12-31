import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const consoleId = '11111111-1111-1111-1111-111111111111';
const accountId = '22222222-2222-2222-2222-222222222222';
const SHOTS = process.env.CARD387_SHOTS || '';

async function setup(page: Page, platform: 'PS5' | 'PS4') {
  const record = { id: consoleId, code: `${platform}-TESTE`, name: 'Console Teste', platform_code: platform, model: 'Slim', status: 'unconfigured',
    is_published: false, review_status: 'draft', pending: {}, agent_id: null, psn_account_id: accountId };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'owner-test', username: 'Teste', email: 'teste@example.test', email_verified: true, roles: ['owner'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false } } });
    if (path === '/api/owner/program-terms') return route.fulfill({ json: { id: 'terms', version: '1', title: 'Termos', body: 'Termos', accepted_at: '2026-11-01T00:00:00Z', is_owner: true, is_staff: false } });
    if (path === '/api/owner/consoles') return route.fulfill({ json: [record] });
    if (path === '/api/owner/psn-accounts') return route.fulfill({ json: [{ id: accountId, label: 'Conta Teste', online_id: 'OnlineTeste', status: 'linked', agent_id: null }] });
    if (path === `/api/owner/consoles/${consoleId}/review`) return route.fulfill({ json: { status: 'draft', missing: [], setup: { connection: true, psn: false, games: false, price: false, availability: false }, step2: { sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: false, account_selected: true, can_continue: false } } });
    if (path === `/api/owner/consoles/${consoleId}/profile`) return route.fulfill({ json: { profile: null, version: 0, requirement_enabled: true, deadline: null, expired_at: null } });
    return route.fulfill({ status: 200, json: [] });
  });
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
}

test('etapa de uso anuncia os estados concluído e pendente', async ({ page }) => {
  await setup(page, 'PS5');
  const items = page.getByRole('list', { name: 'Pendências da etapa' });
  await expect(items.getByRole('listitem').filter({ hasText: 'Login Sony feito' })).toContainText('Concluído');
  await expect(items.getByRole('listitem').filter({ hasText: 'Login Sony testado' })).toContainText('Concluído');
  await expect(items.getByRole('listitem').filter({ hasText: 'PlayStation App vinculado' })).toContainText('Concluído');
  await expect(items.getByRole('listitem').filter({ hasText: 'PS5 consultado' })).toContainText('Pendente');
  await expect(items.getByRole('listitem').filter({ hasText: 'Conta PSN escolhida para o console' })).toContainText('Concluído');
});

for (const [label, size] of [['desktop', { width: 1280, height: 900 }], ['mobile-360', { width: 360, height: 800 }]] as const) {
  test(`PS5 (${label}): tutorial com ilustração, caminho do Online ID e marcas 1/2 ligadas aos campos`, async ({ page }) => {
    await page.setViewportSize(size);
    await setup(page, 'PS5');
    const card = page.getByRole('region', { name: 'Perfil do console', exact: true });
    await card.getByRole('button', { name: 'Cadastrar perfil' }).click();
    const tutorial = card.getByText('Onde encontrar os dois nomes no PS5');
    await expect(tutorial).toBeVisible();
    await expect(card.getByRole('img', { name: 'Ilustração da tela de Perfil do PS5' })).toBeHidden();
    await tutorial.click();
    await expect(card.getByRole('img', { name: 'Ilustração da tela de Perfil do PS5' })).toBeVisible();
    await expect(card.getByText('É o nome que aparece ao lado do seu avatar, no canto superior da tela inicial do PS5. Copie exatamente igual, com maiúsculas, acentos e símbolos.')).toBeVisible();
    const path = card.getByText(/Menu inicial do PS5\s*>\s*navegue até a foto do seu perfil\s*>\s*selecione a foto do perfil\s*>\s*Perfil\./);
    await expect(path).toBeVisible();
    await expect(card.getByText('Insira o nome exatamente igual ao que aparece no perfil.')).toBeVisible();
    // campos continuam acessíveis pelo rótulo; o selo numérico é decorativo (aria-hidden)
    await expect(card.getByLabel('Nome na barra do console', { exact: false })).toBeVisible();
    await expect(card.getByLabel('Nome na PSN (Online ID)', { exact: false })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await expect(card.getByRole('heading', { name: 'Nome na barra do console' })).toBeVisible();
    // selos não cobrem os nomes e, no celular, todo texto da ilustração fica legível (>= 11px)
    const drawing = await card.getByRole('img', { name: 'Ilustração da tela de Perfil do PS5' }).evaluate((svg: SVGSVGElement) => {
      const hit = (a: DOMRect, b: DOMRect) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
      const scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
      const names = [...svg.querySelectorAll('[data-name]')].map((n) => n.getBoundingClientRect());
      return {
        covered: [...svg.querySelectorAll('[data-badge]')].flatMap((b) => names.map((n, i) => hit(b.getBoundingClientRect(), n)
          ? `selo ${b.getAttribute('data-badge')} sobre o nome ${i + 1}: ${JSON.stringify([b.getBoundingClientRect(), n])}` : '')).filter(Boolean),
        smallest: Math.min(...[...svg.querySelectorAll('text')].map((t) => Number(t.getAttribute('font-size')) * scale)),
      };
    });
    expect(drawing.covered).toEqual([]);
    if (size.width < 600) expect(drawing.smallest).toBeGreaterThanOrEqual(11);
    // expansor: recolhe e reabre pelo teclado
    await tutorial.focus(); await page.keyboard.press('Enter');
    await expect(card.getByRole('img', { name: 'Ilustração da tela de Perfil do PS5' })).toBeHidden();
    await page.keyboard.press('Enter');
    await expect(card.getByRole('img', { name: 'Ilustração da tela de Perfil do PS5' })).toBeVisible();
    if (SHOTS) {
      await page.addStyleTag({ content: '*{position:static !important} nextjs-portal{display:none !important}' });   // barra fixa não cobre a captura
      await card.screenshot({ path: `${SHOTS}/card387-tutorial-${label}.png` });
    }
  });
}

test('PS4: tutorial só em texto, sem ilustração do PS5', async ({ page }) => {
  await setup(page, 'PS4');
  const card = page.getByRole('region', { name: 'Perfil do console', exact: true });
  await card.getByRole('button', { name: 'Cadastrar perfil' }).click();
  await expect(card.getByText('Onde encontrar os dois nomes no PS4')).toBeVisible();
  await expect(card.getByRole('img', { name: /Ilustração/ })).toHaveCount(0);
});
