import { expect, test, type Page } from '@playwright/test';

const protocol = '12345678-1234-1234-1234-123456789012';
const user = { id: '12345678-1234-1234-1234-123456789099', username: 'jogador', full_name: 'Pessoa Teste',
  email: 'pessoa@example.invalid', status: 'active', email_verified: true, has_password: true,
  roles: ['client'], mfa_enabled: true, unread_notifications: 0, created_at: '2026-12-01T00:00:00Z' };

async function setup(page: Page, options: { google?: boolean; blocked?: boolean } = {}) {
  const requests: Record<string, unknown>[] = [];
  let deleted = false;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = {};
    let status = 200;
    if (path === '/api/me/session') json = { authenticated: !deleted, user: { ...user, has_password: !options.google } };
    else if (path === '/api/me/deletion-eligibility') json = { eligible: true, impediments: [], has_password: !options.google,
      mfa_required: true, protocol: null, retention_notice: 'Reservas, pagamentos, aceites e auditoria são preservados com acesso restrito. O e-mail não poderá ser reutilizado.' };
    else if (path === '/api/me/deletion') {
      requests.push(route.request().postDataJSON());
      if (options.blocked) {
        status = 409;
        json = { code: 'deletion_blocked', detail: 'Pedido registrado para acompanhamento.', protocol,
          impediments: [{ code: 'reservations', message: 'Há reserva em andamento.' }] };
      } else { status = 202; deleted = true; json = { protocol, execution_state: 'cleanup_pending' }; }
    } else if (path === '/api/me/linked-accounts') json = [];
    else if (path === '/api/me/stats') json = { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] };
    else if (path === '/api/maintenance') json = { state: 'off', enabled: false };
    await route.fulfill({ status, json });
  });
  await page.goto('/perfil');
  await page.getByRole('button', { name: 'Excluir minha conta', exact: true }).click();
  return requests;
}

test('perfil exige senha, MFA e aceite; exibe protocolo após encerrar acesso', async ({ page }) => {
  const requests = await setup(page);
  const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
  await expect(dialog.getByRole('button', { name: 'Confirmar exclusão e sair' })).toBeDisabled();
  await dialog.getByLabel(/^Senha atual/).fill('SenhaForte123');
  await dialog.getByLabel(/^Código MFA novo ou código de recuperação/).fill('RECOVERY12');
  await dialog.getByRole('checkbox').check();
  await dialog.getByRole('button', { name: 'Confirmar exclusão e sair' }).click();
  await expect(page).toHaveURL(`/conta-excluida?protocolo=${protocol}`);
  await expect(page.getByText(protocol, { exact: true })).toBeVisible();
  await expect(page.getByText('Pessoa Teste', { exact: true })).toHaveCount(0);
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ current_password: 'SenhaForte123', mfa_code: 'RECOVERY12', confirmed: true });
  expect(requests[0].idempotency_key).toMatch(/^[0-9a-f-]{36}$/);
  expect(requests[0]).not.toHaveProperty('user_id');
});

test('409 mostra impedimentos e protocolo; limpa senha/MFA e mantém chave no retry', async ({ page }) => {
  const requests = await setup(page, { blocked: true });
  const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
  for (let attempt = 0; attempt < 2; attempt++) {
    await dialog.getByLabel(/^Senha atual/).fill('SenhaForte123');
    await dialog.getByLabel(/^Código MFA novo ou código de recuperação/).fill(`NEWCODE${attempt}`);
    await dialog.getByRole('checkbox').check();
    await dialog.getByRole('button', { name: attempt ? 'Registrar pedido para acompanhamento' : 'Confirmar exclusão e sair' }).click();
    await expect(dialog.getByText('Há reserva em andamento.', { exact: true })).toBeVisible();
    await expect(dialog.getByText(protocol, { exact: true })).toBeVisible();
    await expect(dialog.getByLabel(/^Senha atual/)).toHaveValue('');
    await expect(dialog.getByLabel(/^Código MFA novo ou código de recuperação/)).toHaveValue('');
  }
  expect(requests[0].idempotency_key).toBe(requests[1].idempotency_key);
  expect(requests[0].mfa_code).not.toBe(requests[1].mfa_code);
});

test('Google sem senha direciona para definição e não envia exclusão', async ({ page }) => {
  const requests = await setup(page, { google: true });
  const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
  await expect(dialog.getByText('Contas que usam somente Google precisam definir uma senha', { exact: false })).toBeVisible();
  await dialog.getByRole('button', { name: 'Definir senha', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Definir senha', exact: true })).toBeVisible();
  expect(requests).toHaveLength(0);
});

test('aviso e confirmação utilizáveis no celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setup(page);
  const dialog = page.getByRole('dialog', { name: 'Excluir minha conta' });
  await expect(dialog.getByText('Reservas, pagamentos, aceites e auditoria', { exact: false })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await dialog.getByRole('button', { name: 'Voltar ao perfil' }).click();
  await expect(dialog).toHaveCount(0);
});
