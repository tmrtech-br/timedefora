import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const consoleId = '11111111-1111-1111-1111-111111111111';
const accountId = '22222222-2222-2222-2222-222222222222';
const profileId = '33333333-3333-3333-3333-333333333333';
const profile = { id: profileId, version: 3, display_name: 'Perfil Exclusivo', psn_online_id: 'OnlineTeste', state: 'proposto', is_current: true, warning_code: 'psn_online_id_mismatch', rejection_reason: null as string | null };
const consoleRecord = { id: consoleId, code: 'PS4-TESTE', name: 'Console Teste', platform_code: 'PS4', model: 'Slim', status: 'unconfigured', is_published: false,
  review_status: 'draft', pending: {}, agent_id: null, psn_account_id: accountId };

async function setup(page: Page, admin = false, initial: typeof profile | null = null) {
  const state = { profile: initial, version: initial?.version ?? 0, requirement_enabled: !admin, deadline: null as string | null, expired_at: null as string | null };
  const proposals: Record<string, unknown>[] = [];
  const reviews: Record<string, unknown>[] = [];
  let stale = false;
  let fail = false;
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: admin ? 'admin-test' : 'owner-test', username: 'Teste', email: 'teste@example.test', email_verified: true,
      roles: admin ? ['superadmin'] : ['owner'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false,
    } } });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/owner/program-terms') return route.fulfill({ json: { id: 'terms', version: '1', title: 'Termos', body: 'Termos', accepted_at: '2026-11-01T00:00:00Z', is_owner: true, is_staff: false } });
    if (path === '/api/owner/consoles' || path === '/api/admin/consoles') return route.fulfill({ json: [consoleRecord] });
    if (path === '/api/owner/psn-accounts') return route.fulfill({ json: [{ id: accountId, label: 'Conta Teste', online_id: 'OnlineTeste', status: 'linked', agent_id: null }] });
    if (path === `/api/owner/consoles/${consoleId}/review`) return route.fulfill({ json: { status: 'draft', missing: [], setup: { connection: true, psn: false, games: false, price: false, availability: false } } });
    if (path === `/api/${admin ? 'admin' : 'owner'}/consoles/${consoleId}/profile/review`) {
      const body = req.postDataJSON(); reviews.push(body);
      if (stale) return route.fulfill({ status: 409, json: { code: 'stale_profile', detail: 'Perfil mudou' } });
      if (fail) return route.fulfill({ status: 500, json: { detail: 'Falha interna' } });
      state.profile = { ...profile, version: state.version,
        state: body.action === 'recusar' ? 'recusado' : 'aprovado_para_teste',
        rejection_reason: body.action === 'recusar' ? body.reason : null };
      return route.fulfill({ json: state.profile });
    }
    if (path === `/api/${admin ? 'admin' : 'owner'}/consoles/${consoleId}/profile`) {
      if (req.method() === 'POST') {
        const body = req.postDataJSON(); proposals.push(body);
        if (stale) return route.fulfill({ status: 409, json: { code: 'stale_profile', detail: 'Perfil mudou' } });
        if (fail) return route.fulfill({ status: 500, json: { detail: 'Falha interna' } });
        state.version++;
        state.profile = { ...profile, version: state.version, display_name: body.display_name, psn_online_id: body.psn_online_id };
        return route.fulfill({ status: 201, json: state.profile });
      }
      return route.fulfill({ json: state });
    }
    return route.fulfill({ status: 200, json: [] });
  });
  if (admin) {
    await page.goto('/admin/aprovacoes');
    await page.getByRole('button', { name: 'Recarregar fila de perfis' }).click();
  } else {
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await continueOwnerRegistration(page);
  }
  return { state, proposals, reviews, setStale: (value: boolean) => { stale = value; }, setFail: (value: boolean) => { fail = value; } };
}

test('proprietário: dois nomes obrigatórios, espaços, limite e controle sem enviar dados inválidos', async ({ page }) => {
  const { proposals } = await setup(page);
  const card = page.getByRole('region', { name: 'Perfil do console', exact: true });
  await card.getByRole('button', { name: 'Cadastrar perfil' }).click();
  const display = card.getByLabel('Nome na barra do console', { exact: false });
  const online = card.getByLabel('Nome na PSN (Online ID)', { exact: false });
  const send = card.getByRole('button', { name: 'Enviar perfil para aprovação' });
  await expect(display).toHaveAttribute('required', '');
  await expect(online).toHaveAttribute('required', '');
  // O Online ID já vem sugerido da conta PSN vinculada; limpamos para validar a obrigatoriedade dos dois campos.
  await expect(online).toHaveValue('OnlineTeste');
  await online.fill('');
  await send.click();
  await expect(card.getByText('Preencha este campo.', { exact: true })).toHaveCount(2);
  for (const input of [display, online]) {
    await display.fill('Perfil Exclusivo'); await online.fill('OnlineTeste');
    for (const [value, message] of [['   ', 'Preencha este campo.'], ['a'.repeat(81), 'Use até 80 caracteres.'], ['Nome\u0001Teste', 'Não use caracteres de controle.']]) {
      await input.fill(value); await send.click();
      await expect(card.getByText(message, { exact: true })).toBeVisible();
    }
  }
  expect(proposals).toHaveLength(0);
  await display.fill('  Perfil Exclusivo  '); await online.fill('  OnlineTeste  '); await send.click();
  await expect(card.getByText('Perfil enviado para aprovação da equipe.')).toBeVisible();
  expect(proposals).toEqual([{ display_name: 'Perfil Exclusivo', psn_online_id: 'OnlineTeste', psn_account_id: accountId, expected_version: 0 }]);
  await expect(card.getByText('Aguardando aprovação', { exact: true })).toBeVisible();
  await expect(card.getByText(/O nome na PSN difere/)).toBeVisible();
});

test('proprietário: conflito bloqueia reenvio até recarregar a versão', async ({ page }) => {
  const mock = await setup(page, false, profile);
  mock.setStale(true);
  const card = page.getByRole('region', { name: 'Perfil do console', exact: true });
  await card.getByRole('button', { name: 'Editar perfil' }).click();
  await card.getByRole('button', { name: 'Enviar perfil para aprovação' }).click();
  await expect(card.getByText(/O perfil mudou/)).toBeVisible();
  await expect(card.getByRole('button', { name: 'Enviar perfil para aprovação' })).toBeDisabled();
  mock.state.version = 4; mock.state.profile = { ...profile, version: 4 }; mock.setStale(false);
  await card.getByRole('button', { name: 'Recarregar perfil', exact: true }).click();
  await card.getByRole('button', { name: 'Editar perfil' }).click();
  await card.getByRole('button', { name: 'Enviar perfil para aprovação' }).click();
  await expect(card.getByText('Perfil enviado para aprovação da equipe.')).toBeVisible();
  expect(mock.proposals.map((p) => p.expected_version)).toEqual([3, 4]);
});

test('proprietário: estados, prazo, erro recuperável e exigência desligada', async ({ page }) => {
  const mock = await setup(page, false, { ...profile, state: 'aprovado_para_teste' });
  const card = page.getByRole('region', { name: 'Perfil do console', exact: true });
  await expect(card.getByText('Aprovado para teste', { exact: true })).toBeVisible();
  // Card 525: com a exigência desligada o card sai da tela.
  mock.state.requirement_enabled = false;
  await card.getByRole('button', { name: 'Recarregar perfil', exact: true }).click();
  await expect(card).toHaveCount(0);
  mock.state.requirement_enabled = true;
  await page.reload();
  await continueOwnerRegistration(page);
  await expect(card.getByText('Aprovado para teste', { exact: true })).toBeVisible();
  mock.state.deadline = '2026-12-09T12:00:00Z'; mock.state.expired_at = '2026-12-10T12:00:00Z';
  await card.getByRole('button', { name: 'Recarregar perfil', exact: true }).click();
  await expect(card.getByText('Expirado', { exact: true })).toBeVisible();
  await expect(card.getByText(/Prazo de adequação:/)).toBeVisible();
  mock.setFail(true);
  await card.getByRole('button', { name: 'Editar perfil' }).click();
  await card.getByRole('button', { name: 'Enviar perfil para aprovação' }).click();
  await expect(card.getByText(/Não foi possível enviar o perfil/)).toBeVisible();
  await expect(card.getByRole('button', { name: 'Enviar perfil para aprovação' })).toBeEnabled();
});

test('equipe: conferência explícita dos dois nomes, divergência e aprovação versionada', async ({ page }) => {
  const mock = await setup(page, true, profile);
  const card = page.getByRole('article', { name: 'Perfil de Console Teste' });
  await expect(card.getByText(profile.display_name, { exact: true })).toBeVisible();
  await expect(card.getByText(profile.psn_online_id, { exact: true })).toBeVisible();
  await expect(card.getByText(/O nome na PSN difere/)).toBeVisible();
  const approve = card.getByRole('button', { name: 'Aprovar perfil para teste' });
  await expect(approve).toBeDisabled();
  await card.getByRole('checkbox', { name: /Conferi na bancada/ }).check();
  await approve.click();
  await expect(page.getByText('Nenhum perfil aguardando aprovação.')).toBeVisible();
  expect(mock.reviews).toEqual([{ profile_id: profileId, version: 3, action: 'aprovar', name_unique_attested: true }]);
});

test('equipe: stale_profile exige recarregar e conferir outra vez', async ({ page }) => {
  const mock = await setup(page, true, profile); mock.setStale(true);
  const card = page.getByRole('article', { name: 'Perfil de Console Teste' });
  await card.getByRole('checkbox').check();
  await card.getByRole('button', { name: 'Aprovar perfil para teste' }).click();
  await expect(card.getByText(/O perfil mudou/)).toBeVisible();
  await expect(card.getByRole('button', { name: 'Aprovar perfil para teste' })).toBeDisabled();
  mock.setStale(false); mock.state.version = 4; mock.state.profile = { ...profile, version: 4 };
  await page.getByRole('button', { name: 'Recarregar fila de perfis' }).click();
  await expect(card.getByRole('checkbox')).not.toBeChecked();
  await card.getByRole('checkbox').check();
  await card.getByRole('button', { name: 'Aprovar perfil para teste' }).click();
  await expect(page.getByText('Nenhum perfil aguardando aprovação.')).toBeVisible();
  expect(mock.reviews.map((r) => r.version)).toEqual([3, 4]);
});

test('equipe recusa com motivo; proprietário vê a recusa e reenvia nova versão', async ({ page }) => {
  const mock = await setup(page, true, profile);
  const card = page.getByRole('article', { name: 'Perfil de Console Teste' });
  await expect(card.getByRole('button', { name: 'Aprovar perfil para teste' })).toBeDisabled();
  await card.getByRole('button', { name: 'Recusar perfil', exact: true }).click();
  const reason = card.getByLabel('Motivo da recusa', { exact: false });
  await card.getByRole('button', { name: 'Confirmar recusa' }).click();
  await expect(card.getByText('Informe o motivo da recusa (10 a 1000 caracteres).', { exact: true })).toBeVisible();
  await reason.fill('curto');
  await card.getByRole('button', { name: 'Confirmar recusa' }).click();
  expect(mock.reviews).toHaveLength(0);
  const message = 'Corrija o nome na barra do console antes de reenviar.';
  await reason.fill(`  ${message}  `);
  await card.getByRole('button', { name: 'Confirmar recusa' }).click();
  await expect(page.getByText('Nenhum perfil aguardando aprovação.')).toBeVisible();
  expect(mock.reviews).toEqual([{ profile_id: profileId, version: 3, action: 'recusar', reason: message }]);
  const owner = await setup(page, false, mock.state.profile);
  const ownerCard = page.getByRole('region', { name: 'Perfil do console', exact: true });
  await expect(ownerCard.getByText('Recusado', { exact: true })).toBeVisible();
  await expect(ownerCard.getByText(message, { exact: true })).toBeVisible();
  await ownerCard.getByRole('button', { name: 'Editar perfil' }).click();
  await ownerCard.getByLabel('Nome na barra do console', { exact: false }).fill('Perfil Corrigido');
  await ownerCard.getByRole('button', { name: 'Enviar perfil para aprovação' }).click();
  await expect(ownerCard.getByText('Perfil enviado para aprovação da equipe.')).toBeVisible();
  await expect(ownerCard.getByText('Aguardando aprovação', { exact: true })).toBeVisible();
  await expect(ownerCard.getByText(message, { exact: true })).toHaveCount(0);
  expect(owner.proposals[0]).toMatchObject({ display_name: 'Perfil Corrigido', expected_version: 3 });
  expect(owner.state.version).toBe(4);
});

test('recusa com versão antiga bloqueia nova tentativa até recarregar', async ({ page }) => {
  const mock = await setup(page, true, profile); mock.setStale(true);
  const card = page.getByRole('article', { name: 'Perfil de Console Teste' });
  await card.getByRole('button', { name: 'Recusar perfil', exact: true }).click();
  await card.getByLabel('Motivo da recusa', { exact: false }).fill('Ajuste o nome do perfil.');
  await card.getByRole('button', { name: 'Confirmar recusa' }).click();
  await expect(card.getByText(/O perfil mudou/)).toBeVisible();
  await expect(card.getByRole('button', { name: 'Confirmar recusa' })).toBeDisabled();
  expect(mock.reviews).toHaveLength(1);
});

for (const width of [320, 390]) {
  for (const admin of [false, true]) {
    test(`${admin ? 'equipe' : 'proprietário'}: celular ${width}px sem overflow`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await setup(page, admin, { ...profile, display_name: 'N'.repeat(80), psn_online_id: 'P'.repeat(80) });
      if (!admin) await page.getByRole('button', { name: 'Editar perfil' }).click();
      else {
        await page.getByRole('button', { name: 'Recusar perfil', exact: true }).click();
        await page.getByLabel('Motivo da recusa', { exact: false }).fill('Corrija o nome na barra do console.');
      }
      await expect(page.getByText(/O nome na PSN difere/)).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    });
  }
}
