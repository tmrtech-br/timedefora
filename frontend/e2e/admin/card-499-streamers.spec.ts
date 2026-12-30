import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const fulana = {
  id: 's1', name: 'Fulana', platforms: ['twitch', 'kick'], commission_bps: 1000, status: 'active', pix_key_type: 'email', destination_masked: '••••om',
  contact: '', channel_url: '', notes: '', started_on: null, email: 'canal@exemplo.com', owner_user_id: null, email_sent: false, email_sent_at: null,
  has_active_coupon: true, coupon_code: 'FULANA10', coupon_state: 'active', coupons_used: 3, coupons_available: null,
  receivable_cents: 350, available_cents: 300, pending_cents: 50, blocked_cents: 0, held_cents: 100, paid_cents: 0,
};
const beltrano = { ...fulana, id: 's2', name: 'Beltrano', email: null, has_active_coupon: false, coupon_code: null, coupon_state: null, coupons_used: 0, coupons_available: 0,
  receivable_cents: 0, available_cents: 0, pending_cents: 0, held_cents: 0 };

type Call = { method: string; path: string; query: string; body: any };

async function open(page: Page, overrides: Record<string, unknown> = {}) {
  const calls: Call[] = [];
  const items = [{ ...fulana }, { ...beltrano }];
  const totals = { receivable_cents: 350, available_cents: 300, pending_cents: 50, blocked_cents: 0, held_cents: 100, paid_cents: 0, coupons_used: 3 };
  const session = makeUserSession(['admin']);
  Object.assign(session.user, overrides);
  await installMockApi(page, session, ({ route, path, method }) => {
    if (!path.startsWith('/api/admin/streamers') && !path.startsWith('/api/admin/coupons')) return false;
    const body = route.request().postDataJSON?.() ?? null;
    const query = new URL(route.request().url()).search;
    calls.push({ method, path, query, body });
    if (path.endsWith('/owner-accounts')) route.fulfill({ json: [{ id: 'u1', username: 'dono', email: 'dono@exemplo.com' }] });
    else if (path.endsWith('/commissions/review')) route.fulfill({ json: [{ id: 'h1', streamer_id: 's1', streamer_name: 'Fulana', reservation_code: 'LP-RETIDA', game: 'Jogo', amount_cents: 100, hold_reason: 'Contestação do pagamento', version: 2 }] });
    else if (path.endsWith('/release')) route.fulfill({ json: { ok: true } });
    else if (path.endsWith('/email')) { Object.assign(items[0], { email_sent: true, email_sent_at: '2026-12-22T15:00:00Z' }); route.fulfill({ json: { ok: true } }); }
    else if (path.endsWith('/payouts')) route.fulfill({ status: 201, json: { ok: true } });
    else if (path === '/api/admin/coupons') route.fulfill({ status: 201, json: { id: 'c9', ...body } });
    else if (method === 'GET' && path === '/api/admin/streamers') route.fulfill({ json: { items: query.includes('streamer_id=s2') ? [items[1]] : items, totals } });
    else if (method === 'GET') route.fulfill({ json: { ...items[0], pix_key: 'streamer@exemplo.com', email_sent_by_username: null,
      coupons: [{ id: 'c1', code: 'FULANA10', active: true, state: 'active', used: 3, max_redemptions: null }],
      redemptions: [{ id: 'r1', created_at: '2026-12-20T12:00:00Z', redemption_status: 'redeemed', coupon_code: 'FULANA10', reservation_code: 'LP-AAAAAA', game: 'Jogo',
        price_cents: 1000, total_cents: 900, commission_cents: 100, commission_status: 'eligible', hold_reason: null }],
      payouts: [] } });
    else if (method === 'POST') { items.push({ ...fulana, ...body, id: 's3' }); route.fulfill({ status: 201, json: items[2] }); }
    else if (method === 'DELETE') route.fulfill({ json: { ok: true, archived: true } });
    else route.fulfill({ json: { ...items[0], ...body } });
    return true;
  });
  await page.goto('/admin/streamers');
  return calls;
}

const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
const action = async (page: Page, name: string, item: string) => {
  await page.getByRole('button', { name: `Ações de ${name}` }).click();
  await page.getByRole('menuitem', { name: item, exact: true }).click();
};

for (const width of [1440, 820, 390]) {
  test(`grade, ver e cadastro em ${width}px`, async ({ page }) => {
    assertNotProduction('card-499');
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const row = page.getByRole('row').filter({ hasText: 'Fulana' }).first();
    await expect(row.getByText('FULANA10')).toBeVisible();
    await expect(row.getByText('3 / ∞')).toBeVisible();
    await expect(row.getByText('Não', { exact: true })).toBeVisible();          // e-mail ainda não enviado
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `test-results/streamers-${width}.png`, fullPage: true });

    await action(page, 'Fulana', 'Ver');
    const see = page.getByRole('dialog', { name: 'Fulana' });
    await expect(see.getByText('LP-AAAAAA')).toBeVisible();
    await expect(see.getByRole('link', { name: 'Banner 2560×1440' })).toHaveAttribute('href', '/api/admin/streamers/s1/arts/banner-canal');
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `test-results/streamers-ver-${width}.png` });
    await see.getByRole('button', { name: 'Fechar', exact: true }).click();

    await page.getByRole('button', { name: 'Cadastrar novo' }).click();
    const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
    await expect(form.getByLabel('Nome')).toHaveAttribute('maxlength', '60');
    await expect(form.getByLabel('Observações')).toHaveAttribute('maxlength', '500');
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `test-results/streamers-cadastro-${width}.png` });
  });
}

test('e-mail pede confirmação e a coluna passa para Sim', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  const sends = () => calls.filter((c) => c.path.endsWith('/email')).length;
  await action(page, 'Fulana', 'E-mail');
  const confirm = page.getByRole('dialog', { name: 'Enviar e-mail para Fulana?' });
  await expect(confirm.getByText('canal@exemplo.com')).toBeVisible();
  await confirm.getByRole('button', { name: 'Voltar' }).click();
  expect(sends()).toBe(0);
  await action(page, 'Fulana', 'E-mail');
  await confirm.getByRole('button', { name: 'Enviar' }).click();
  await expect(page.getByText('E-mail enviado.')).toBeVisible();
  expect(sends()).toBe(1);
  await expect(page.getByRole('row').filter({ hasText: 'Fulana' }).first().getByTitle(/Enviado em/)).toHaveText('Sim');
  await page.getByRole('button', { name: 'Ações de Beltrano' }).click();
  await expect(page.getByRole('menuitem', { name: 'E-mail' })).toBeDisabled();
});

test('enquanto o e-mail é enviado o menu da linha fica ocupado, mesmo trocando o filtro', async ({ page }) => {
  assertNotProduction('card-499');
  await open(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  let sends = 0;
  await page.route('**/api/admin/streamers/s1/email', async (route) => { sends += 1; await held; await route.fulfill({ json: { ok: true } }); });
  await action(page, 'Fulana', 'E-mail');
  await page.getByRole('dialog', { name: 'Enviar e-mail para Fulana?' }).getByRole('button', { name: 'Enviar' }).click();
  const menu = page.getByRole('button', { name: 'Ações de Fulana' });
  await expect(menu).toBeDisabled();
  await expect(page.getByRole('status', { name: 'Enviando e-mail…' })).toBeVisible();
  await page.getByLabel('Streamer', { exact: true }).selectOption('s2');
  await expect(menu).toHaveCount(0);
  await page.getByLabel('Streamer', { exact: true }).selectOption('');
  await expect(menu).toBeDisabled();
  release();
  await expect(menu).toBeEnabled();
  expect(sends).toBe(1);
});

test('cadastro novo já abre o cupom ligado ao streamer', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  await page.getByRole('button', { name: 'Cadastrar novo' }).click();
  const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
  await form.getByLabel('Nome').fill('Ciclana');
  await form.getByRole('button', { name: 'Cadastrar novo cupom do streamer' }).click();
  await expect(page.getByText('Escolha ao menos uma plataforma.')).toBeVisible();
  await form.getByRole('button', { name: 'Plataformas' }).click();
  await form.getByRole('option', { name: 'YouTube' }).getByRole('checkbox').check();
  await form.getByLabel('Comissão (%)').fill('12,5');
  await form.getByLabel('Tipo da chave Pix').selectOption('email');
  await form.getByRole('textbox', { name: 'Chave Pix' }).fill('ciclana@exemplo.com');
  await form.getByLabel('Conta que já é dona de consoles (antifraude)').selectOption('u1');
  await form.getByRole('button', { name: 'Cadastrar novo cupom do streamer' }).click();
  const coupon = page.getByRole('dialog', { name: 'Novo cupom de Ciclana' });
  await coupon.getByLabel('Código').fill('CICLANA10');
  await coupon.getByRole('button', { name: 'Criar' }).click();
  await expect(coupon).toBeHidden();
  const posts = calls.filter((c) => c.method === 'POST');
  expect(posts[0].body).toMatchObject({ name: 'Ciclana', platforms: ['youtube'], commission_bps: 1250, owner_user_id: 'u1', pix_key: 'ciclana@exemplo.com', status: 'active' });
  expect(posts[1]).toMatchObject({ path: '/api/admin/coupons', body: { code: 'CICLANA10', streamer_id: 's3' } });
});

test('filtro, pausar, excluir, repasse e decisão de comissão retida', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  await page.getByLabel('Streamer', { exact: true }).selectOption('s2');
  await expect(page.getByRole('button', { name: 'Ações de Fulana' })).toHaveCount(0);
  await page.getByLabel('Streamer', { exact: true }).selectOption('');

  await action(page, 'Fulana', 'Pausar');
  await expect.poll(() => calls.find((c) => c.method === 'PATCH')?.body).toEqual({ status: 'paused' });

  await action(page, 'Fulana', 'Excluir');
  const del = page.getByRole('dialog', { name: 'Excluir Fulana?' });
  await del.getByLabel('Motivo da exclusão').fill('fim da parceria');
  await del.getByRole('button', { name: 'Excluir' }).click();
  await expect.poll(() => calls.find((c) => c.method === 'DELETE')?.body).toEqual({ reason: 'fim da parceria' });

  await action(page, 'Fulana', 'Ver');
  await page.getByRole('button', { name: 'Registrar repasse Pix' }).click();
  const pay = page.getByRole('dialog', { name: 'Repasse Pix para Fulana' });
  await expect(pay.getByText('streamer@exemplo.com')).toBeVisible();
  // a data vem preenchida com hoje, no componente do sistema (dd/mm/aaaa)
  const date = pay.getByRole('textbox', { name: 'Data do Pix' });
  await expect(date).toHaveValue(/^\d{2}\/\d{2}\/\d{4}$/);
  await date.fill('01/01/2999');
  await expect(pay.getByRole('alert').filter({ hasText: 'Até ' })).toBeVisible();
  await date.fill('');
  await pay.getByRole('button', { name: 'Marcar como pago' }).click();
  await expect(page.getByText('Informe a data do Pix, que não pode ser futura.')).toBeVisible();
  expect(calls.filter((c) => c.path.endsWith('/payouts'))).toHaveLength(0);
  await date.fill('15/01/2026');
  await pay.getByRole('button', { name: 'Marcar como pago' }).click();
  await expect(pay).toBeHidden();
  expect(calls.find((c) => c.path.endsWith('/payouts'))!.body).toMatchObject({ expected_amount_cents: 300, paid_on: '2026-01-15' });
  await page.getByRole('dialog', { name: 'Fulana' }).getByRole('button', { name: 'Fechar', exact: true }).click();

  await page.getByRole('button', { name: 'Decidir comissão LP-RETIDA' }).click();
  await page.getByRole('menuitem', { name: 'Liberar' }).click();
  const why = page.getByRole('dialog', { name: /Liberar comissão/ });
  await why.getByLabel('Motivo').fill('conferido no provedor');
  await why.getByRole('button', { name: 'Liberar' }).click();
  await expect.poll(() => calls.find((c) => c.path.endsWith('/release'))?.body).toMatchObject({ reason: 'conferido no provedor', expected_version: 2 });
});

test('sem a permissão do Financeiro a tela não aparece', async ({ page }) => {
  assertNotProduction('card-499');
  await open(page, { permission_overrides: { 'menu:financeiro': false } });
  await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
});

// ---------------------------------------------------------------- correções pedidas pelo dono
test('botão de cadastrar fica abaixo do cartão de título e status do cupom tem coluna própria', async ({ page }) => {
  assertNotProduction('card-499');
  await open(page);
  await expect(page.locator('header.viz-hero').getByRole('button')).toHaveCount(0);
  const section = page.getByRole('region', { name: 'Parceiros' });
  await expect(section.getByRole('button', { name: 'Cadastrar novo' })).toBeVisible();
  for (const name of ['Status', 'Cupom ativo', 'Status do cupom']) await expect(section.getByRole('columnheader', { name, exact: true })).toBeVisible();
  const cells = section.getByRole('row').filter({ hasText: 'Fulana' }).getByRole('cell');
  await expect(cells.nth(2)).toHaveText('Ativo');
  await expect(cells.nth(3)).toHaveText('Sim');
  await expect(cells.nth(4)).toHaveText('Ativado');
  await expect(section.getByRole('row').filter({ hasText: 'Beltrano' }).getByRole('cell').nth(4)).toHaveText('Sem cupom');
});

test('números não aceitam sinal nem letra, no streamer e no cupom', async ({ page }) => {
  assertNotProduction('card-499');
  await open(page);
  await page.getByRole('button', { name: 'Cadastrar novo' }).click();
  const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
  const commission = form.getByLabel('Comissão (%)');
  await commission.fill('');
  await commission.pressSequentially('-1a2,5x');
  await expect(commission).toHaveValue('12,5');
  await expect(commission).toHaveAttribute('inputmode', 'decimal');
  await form.getByRole('button', { name: 'Fechar', exact: true }).click();

  await action(page, 'Fulana', 'Ver');
  await page.getByRole('button', { name: 'Cadastrar novo cupom do streamer' }).click();
  const coupon = page.getByRole('dialog', { name: 'Novo cupom de Fulana' });
  for (const label of ['Valor', 'Limite total', 'Limite por usuário']) {
    // Campo obrigatório renderiza o rótulo com asterisco.
    const field = coupon.getByLabel(new RegExp(`^${label}( \\*)?$`));
    await field.fill('');
    await field.pressSequentially('-1e+2.3a');
    await expect(field, label).toHaveValue('123');
    await expect(field, label).toHaveAttribute('inputmode', 'numeric');
  }
});

test('chave Pix é mascarada e validada conforme o tipo', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  await page.getByRole('button', { name: 'Cadastrar novo' }).click();
  const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
  await form.getByLabel('Nome').fill('Ciclana');
  await form.getByRole('button', { name: 'Plataformas' }).click();
  await form.getByRole('option', { name: 'Kick' }).getByRole('checkbox').check();
  const type = form.getByLabel('Tipo da chave Pix');
  const key = form.getByRole('textbox', { name: 'Chave Pix' });
  const save = form.getByRole('button', { name: 'Salvar', exact: true });
  for (const [kind, typed, masked, message] of [
    ['cpf', '123abc45678900', '123.456.789-00', 'CPF inválido'],
    ['cnpj', '11222333000100', '11.222.333/0001-00', 'CNPJ inválido'],
    ['email', 'sem arroba', 'semarroba', 'Chave Pix de e-mail inválida'],
    ['phone', '00912345678', '(00) 91234-5678', 'Telefone inválido'],
    ['random', '1234zz', '1234', 'Chave aleatória inválida'],
  ]) {
    await type.selectOption(kind);
    await key.pressSequentially(typed);
    await expect(key, kind).toHaveValue(masked);
    await save.click();
    await expect(page.getByText(message).first(), kind).toBeVisible();
  }
  expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);
  await type.selectOption('phone');
  await key.pressSequentially('11912345678');
  await expect(key).toHaveValue('(11) 91234-5678');
  await save.click();
  await expect.poll(() => calls.find((c) => c.method === 'POST')?.body).toMatchObject({ pix_key_type: 'phone', pix_key: '+5511912345678' });
});

test('editar mostra o Pix salvo, mantém sem alterar e troca só quando pedido', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  const patches = () => calls.filter((c) => c.method === 'PATCH');
  const form = page.getByRole('dialog', { name: 'Editar Fulana' });
  const key = form.getByRole('textbox', { name: 'Chave Pix' });
  await action(page, 'Fulana', 'Editar');
  await expect(form.getByLabel('Tipo da chave Pix')).toHaveValue('email');
  await expect(key).toHaveValue('••••om');
  await expect(key).not.toBeEditable();
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect.poll(() => patches().length).toBe(1);
  expect(patches()[0].body).not.toHaveProperty('pix_key');
  expect(patches()[0].body).not.toHaveProperty('pix_key_type');
  // a chave inteira não foi buscada para editar
  expect(calls.filter((c) => c.path === '/api/admin/streamers/s1' && c.method === 'GET')).toHaveLength(0);

  await action(page, 'Fulana', 'Editar');
  await form.getByRole('button', { name: 'Alterar chave' }).click();
  await expect(key).toHaveValue('');
  await form.getByRole('button', { name: 'Manter a atual' }).click();
  await expect(key).toHaveValue('••••om');
  await form.getByRole('button', { name: 'Alterar chave' }).click();
  await form.getByLabel('Tipo da chave Pix').selectOption('cpf');
  await key.pressSequentially('52998224725');
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect.poll(() => patches().length).toBe(2);
  expect(patches()[1].body).toMatchObject({ pix_key_type: 'cpf', pix_key: '529.982.247-25' });
});

for (const [typed, problem] of [['01012999', 'Até '], ['31022026', 'Data inválida'], ['0512', 'Data incompleta'], ['', '']]) {
  test(`repasse não é enviado com a data do Pix "${typed || 'vazia'}"`, async ({ page }) => {
    assertNotProduction('card-499');
    const calls = await open(page);
    await action(page, 'Fulana', 'Ver');
    await page.getByRole('button', { name: 'Registrar repasse Pix' }).click();
    const pay = page.getByRole('dialog', { name: 'Repasse Pix para Fulana' });
    const date = pay.getByRole('textbox', { name: 'Data do Pix' });
    const shown = typed.replace(/^(\d{2})(\d{2})/, '$1/$2/').replace(/\/$/, '');
    await date.fill('');
    await date.pressSequentially(typed);
    // clica direto, sem sair do campo antes: foi assim que a data voltava para hoje
    const send = pay.getByRole('button', { name: 'Marcar como pago' });
    await send.click();
    await send.click();
    await expect(page.getByText('Informe a data do Pix, que não pode ser futura.')).toBeVisible();
    await expect(date).toHaveValue(shown);
    if (problem) await expect(pay.getByRole('alert').filter({ hasText: problem })).toBeVisible();
    expect(calls.filter((c) => c.path.endsWith('/payouts'))).toHaveLength(0);
    // corrigida a data, o envio volta a valer com a data digitada
    await date.fill('15/01/2026');
    await send.click();
    await expect(pay).toBeHidden();
    expect(calls.find((c) => c.path.endsWith('/payouts'))!.body).toMatchObject({ paid_on: '2026-01-15' });
  });
}

test('data de início usa o campo de data do sistema', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  await action(page, 'Fulana', 'Editar');
  const form = page.getByRole('dialog', { name: 'Editar Fulana' });
  await expect(form.locator('input[type="date"]')).toHaveCount(0);
  const date = form.getByRole('textbox', { name: 'Data de início' });
  await expect(date).toHaveAttribute('placeholder', 'dd/mm/aaaa');
  await date.pressSequentially('05032099');
  await expect(date).toHaveValue('05/03/2099');
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect.poll(() => calls.find((c) => c.method === 'PATCH')?.body).toMatchObject({ started_on: '2099-03-05' });
});

// ---------------------------------------------------------------- segunda rodada do QA do dono
test('grade mostra o cupom, sem a coluna de plataforma, com título e dado alinhados', async ({ page }) => {
  assertNotProduction('card-499');
  await open(page);
  await expect(page.getByRole('button', { name: 'Cadastrar novo' })).toHaveClass(/primary/);
  const section = page.getByRole('region', { name: 'Parceiros' });
  await expect(section.getByRole('columnheader', { name: 'Plataformas' })).toHaveCount(0);
  await expect(section.getByRole('columnheader', { name: 'Cupom', exact: true })).toBeVisible();
  const fulanaRow = section.getByRole('row').filter({ hasText: 'Fulana' }).getByRole('cell');
  await expect(fulanaRow.nth(1)).toHaveText('FULANA10');
  await expect(section.getByRole('row').filter({ hasText: 'Beltrano' }).getByRole('cell').nth(1)).toHaveText('—');
  // o centro do conteúdo de cada célula fica sob o centro do título
  const off = await section.locator('table').evaluate((table) => {
    const center = (node: Element) => { const range = document.createRange(); range.selectNodeContents(node); const r = range.getBoundingClientRect(); return r.left + r.width / 2; };
    const heads = Array.from(table.querySelectorAll('thead th'));
    return Array.from(table.querySelectorAll('tbody tr')).flatMap((row) => Array.from(row.children)
      .slice(1, -1).map((cell, i) => Math.abs(center(cell) - center(heads[i + 1]))));
  });
  expect(Math.max(...off)).toBeLessThanOrEqual(2);
});

for (const width of [1440, 390]) {
  test(`ver é compacto e histórico e repasses mostram 3 linhas com rolagem em ${width}px`, async ({ page }) => {
    assertNotProduction('card-499');
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    const use = { created_at: '2026-12-20T12:00:00Z', redemption_status: 'redeemed', coupon_code: 'FULANA10', game: 'Jogo', price_cents: 1000, total_cents: 900, commission_cents: 100, commission_status: 'paid', hold_reason: null };
    const paid = { amount_cents: 100, paid_on: '2026-12-21', destination_masked: '••••om', proof_url: null, notes: '', paid_by_username: 'admin', created_at: '2026-12-21T12:00:00Z' };
    await page.route(/\/api\/admin\/streamers\/s1\?/, (route) => route.fulfill({ json: { ...fulana, pix_key: 'streamer@exemplo.com', email_sent_by_username: null, coupons: [],
      redemptions: Array.from({ length: 6 }, (_, i) => ({ ...use, id: `r${i}`, reservation_code: `LP-${i}` })),
      payouts: Array.from({ length: 5 }, (_, i) => ({ ...paid, id: `p${i}` })) } }));
    await action(page, 'Fulana', 'Ver');
    const see = page.getByRole('dialog', { name: 'Fulana' });
    await expect(see.getByText('LP-0')).toBeVisible();
    const grids = see.locator('.table-wrap[data-limited="true"]');
    await expect(grids).toHaveCount(2);
    for (const grid of await grids.all()) {
      await expect.poll(() => grid.evaluate((box) => {
        const frame = box.getBoundingClientRect();
        const rows = Array.from(box.querySelectorAll('tbody tr')).map((r) => r.getBoundingClientRect());
        return { whole: rows.filter((r) => r.bottom <= frame.bottom + 1).length, scrolls: box.scrollHeight > box.clientHeight };
      })).toEqual({ whole: 3, scrolls: true });
    }
    const gaps = await see.locator('.streamer-detail > p').evaluateAll((ps) => ps.slice(1).map((p, i) => p.getBoundingClientRect().top - ps[i].getBoundingClientRect().bottom));
    expect(Math.max(...gaps)).toBeLessThanOrEqual(10);
    expect(await fits(page)).toBe(true);
    await page.screenshot({ path: `test-results/streamers-ver-rolagem-${width}.png` });
  });
}

const br = (days: number) => new Intl.DateTimeFormat('pt-BR', { timeZone: 'America/Fortaleza', day: '2-digit', month: '2-digit', year: 'numeric' }).format(new Date(Date.now() + days * 86400000));

test('data de início só aceita de hoje em diante no cadastro novo', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  await page.getByRole('button', { name: 'Cadastrar novo' }).click();
  const form = page.getByRole('dialog', { name: 'Cadastrar streamer' });
  await form.getByLabel('Nome').fill('Ciclana');
  await form.getByRole('button', { name: 'Plataformas' }).click();
  await form.getByRole('option', { name: 'Kick' }).getByRole('checkbox').check();
  const date = form.getByRole('textbox', { name: 'Data de início' });
  await date.pressSequentially(br(-1).replace(/\D/g, ''));
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect(page.getByText('Data de início: informe hoje ou uma data futura')).toBeVisible();
  await expect(date).toHaveValue(br(-1));
  expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);
  await date.fill(br(0));
  await form.getByRole('button', { name: 'Salvar', exact: true }).click();
  await expect.poll(() => calls.find((c) => c.method === 'POST')?.body.started_on).toBe(br(0).split('/').reverse().join('-'));
});

test('editar parceria já iniciada mantém a data gravada e recusa outra data passada', async ({ page }) => {
  assertNotProduction('card-499');
  const calls = await open(page);
  const started = { ...fulana, started_on: '2026-03-05' };
  await page.route(/\/api\/admin\/streamers(\?.*)?$/, (route) => route.request().method() === 'GET'
    ? route.fulfill({ json: { items: [started], totals: { receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0, coupons_used: 0 } } })
    : route.fallback());
  await page.reload();
  await action(page, 'Fulana', 'Editar');
  const form = page.getByRole('dialog', { name: 'Editar Fulana' });
  const date = form.getByRole('textbox', { name: 'Data de início' });
  const save = form.getByRole('button', { name: 'Salvar', exact: true });
  await expect(date).toHaveValue('05/03/2026');
  await date.fill('04/03/2026');
  await save.click();
  await expect(page.getByText('Data de início: informe hoje ou uma data futura')).toBeVisible();
  expect(calls.filter((c) => c.method === 'PATCH')).toHaveLength(0);
  await date.fill('05/03/2026');
  await save.click();
  await expect.poll(() => calls.find((c) => c.method === 'PATCH')?.body).toMatchObject({ started_on: '2026-03-05' });
});
