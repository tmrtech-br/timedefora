import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const base = {
  platforms: ['twitch'], commission_bps: 1000, status: 'active', pix_key_type: 'email', destination_masked: '••••om',
  contact: '', channel_url: '', notes: '', started_on: null, owner_user_id: null, owner_authorized: false, email_sent: false,
  email_sent_at: null, has_active_coupon: false, coupon_code: null, coupon_state: null, coupons_used: 0, coupons_available: 0,
  receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0,
};
const linked = { ...base, id: 's1', name: 'Fulana', email: 'fulana@exemplo.com', access: 'linked', linked_username: 'fulana_tv' };
const invited = { ...base, id: 's2', name: 'Beltrano', email: 'beltrano@exemplo.com', access: 'invited', linked_username: null };
const totals = { receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0, coupons_used: 0 };

type Call = { method: string; path: string; body: any };

async function openAdmin(page: Page) {
  const calls: Call[] = [];
  await installMockApi(page, makeUserSession(['admin']), ({ route, path, method }) => {
    if (!path.startsWith('/api/admin/streamers')) return false;
    const body = route.request().postDataJSON?.() ?? null;
    calls.push({ method, path, body });
    if (path.endsWith('/owner-accounts') || path.endsWith('/commissions/review') || path.endsWith('/applications')) route.fulfill({ json: [] });
    else if (path.endsWith('/sales-summary')) route.fulfill({ json: { items: [], totals: {}, formula: '', note: '' } });
    else if (method === 'GET') route.fulfill({ json: { items: [linked, invited], totals } });
    else if (method === 'POST' && path === '/api/admin/streamers') route.fulfill({ status: 201, json: { ...invited, ...body, id: 's3' } });
    else route.fulfill({ json: { ok: true } });
    return true;
  });
  await page.goto('/admin/streamers');
  return calls;
}

const action = async (page: Page, name: string, item: string) => {
  await page.getByRole('button', { name: `Ações de ${name}` }).click();
  await page.getByRole('menuitem', { name: item, exact: true }).click();
};

test('mostra a situação do acesso, gera código e desvincula com motivo', async ({ page }) => {
  assertNotProduction('card-597-s1');
  const calls = await openAdmin(page);
  await expect(page.getByText('Vinculado a @fulana_tv')).toBeVisible();
  await expect(page.getByText('Convidado', { exact: true })).toBeVisible();

  await action(page, 'Beltrano', 'Gerar novo código');
  await page.getByRole('dialog', { name: 'Gerar novo código para Beltrano?' }).getByRole('button', { name: 'Gerar e enviar' }).click();
  await expect.poll(() => calls.some((c) => c.path === '/api/admin/streamers/s2/invite')).toBe(true);

  await action(page, 'Fulana', 'Desvincular');
  const dialog = page.getByRole('dialog', { name: 'Desvincular Fulana?' });
  await dialog.getByLabel('Motivo do desvínculo').fill('Conta errada');
  await dialog.getByRole('button', { name: 'Desvincular' }).click();
  await expect.poll(() => calls.find((c) => c.path === '/api/admin/streamers/s1/unlink')?.body).toEqual({ reason: 'Conta errada' });
});

test('cadastro tem "Autorizar a cadastrar consoles" desligado por padrão e envia a escolha', async ({ page }) => {
  assertNotProduction('card-597-s1');
  const calls = await openAdmin(page);
  await page.getByRole('button', { name: 'Cadastrar novo' }).click();
  const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
  const owner = form.getByRole('switch', { name: 'Autorizar a cadastrar consoles' });
  await expect(owner).not.toBeChecked();
  await owner.check();
  await form.getByLabel('Nome').fill('Sicrana');
  await form.getByRole('button', { name: 'Plataformas' }).click();
  await page.getByRole('checkbox', { name: 'Twitch' }).check();
  await page.keyboard.press('Escape');
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect.poll(() => calls.find((c) => c.method === 'POST' && c.path === '/api/admin/streamers')?.body?.owner_authorized).toBe(true);
});

for (const width of [1280, 390]) {
  test(`streamer insere o código e aceita os termos em ${width}px`, async ({ page }) => {
    assertNotProduction('card-597-s1');
    await page.setViewportSize({ width, height: 900 });
    const calls: Call[] = [];
    const terms = { id: 't1', version: '1.0', title: 'Termos do Streamer', text_hash: 'a'.repeat(64),
      body: 'Introdução.\n\n## 1. Comissão\nTexto um.\n\n## 2. Prazo\nTexto dois.', accepted_at: null as string | null };
    let isLinked = false;
    await installMockApi(page, makeUserSession(['client']), ({ route, path, method }) => {
      if (!path.startsWith('/api/streamer')) return false;
      calls.push({ method, path, body: route.request().postDataJSON?.() ?? null });
      if (path.endsWith('/redeem')) { isLinked = true; route.fulfill({ json: { ok: true } }); }
      else if (path.endsWith('/terms/accept')) { terms.accepted_at = '2026-12-29T12:00:00Z'; route.fulfill({ json: { ok: true } }); }
      else route.fulfill({ json: isLinked ? { linked: true, name: 'Fulana', owner_authorized: true, is_owner: false, terms } : { linked: false } });
      return true;
    });
    await page.goto('/streamer');
    await page.getByLabel('Código de convite').fill('abcd-efgh-jklm-npqr');
    await page.getByRole('button', { name: 'Vincular minha conta' }).click();
    const accept = page.getByRole('button', { name: 'Aceitar os termos' });
    await expect(accept).toBeDisabled();
    // Termos compactos: coluna de leitura (~75 caracteres) e aceite de cada cláusula com área de toque visível.
    expect((await page.locator('.streamer-terms').boundingBox())!.width).toBeLessThanOrEqual(600);
    expect((await page.locator('.enroll-accept > label').first().boundingBox())!.height).toBeGreaterThanOrEqual(42);
    for (const clause of await page.getByRole('switch', { name: 'Li e aceito esta cláusula' }).all()) await clause.check();
    await page.locator('input[autocomplete="current-password"]').fill('SenhaForte123');
    await page.screenshot({ path: `test-results/streamer-termos-${width}.png`, fullPage: true });
    await accept.click();
    await expect(page.getByRole('link', { name: 'Cadastro de proprietário' })).toHaveAttribute('href', '/proprietario');
    expect(calls.find((c) => c.path.endsWith('/terms/accept'))?.body.accepted_sections).toEqual([0, 1]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

test('cadastro arquivado ainda deixa inserir um código novo', async ({ page }) => {
  assertNotProduction('card-597-s1');
  await installMockApi(page, makeUserSession(['client']), ({ route, path }) => {
    if (path !== '/api/streamer/access') return false;
    route.fulfill({ json: { linked: true, status: 'archived', name: 'Antigo', owner_authorized: false, is_owner: false,
      terms: { id: 't1', version: '1.1', title: 'Termos do Streamer', text_hash: 'a'.repeat(64), body: 'Introdução.\n\n## 1. Comissão\nTexto.', accepted_at: '2026-12-01T00:00:00Z' } } });
    return true;
  });
  await page.goto('/streamer');
  await expect(page.getByLabel('Código de convite')).toBeVisible();
});
