import { expect, test } from '@playwright/test';

const EXISTING_PS4 = {
  id: '00000000-0000-0000-0000-000000000004',
  code: 'PS4-ANTIGO',
  name: 'PS4 Existente',
  status: 'offline',
  is_published: false,
  platform_code: 'PS4',
  model: 'Slim',
  location: 'Sala',
  description: '',
  serial_number: null,
  agent_id: null,
  psn_account_id: null,
  owner_requested_psn_account_id: null,
  review_status: 'draft',
  review_notes: '',
  submitted_at: null,
  reviewed_at: null,
  approved_at: null,
  pending: {},
};

test('cadastro de console do proprietario aceita apenas PS5 e mantem PS4 existente listado', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });

  const consoles: Array<typeof EXISTING_PS4> = [{ ...EXISTING_PS4 }];
  let postedBody: Record<string, unknown> | null = null;

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api/, '');

    if (path === '/maintenance') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ state: 'off' }) });
      return;
    }

    if (path === '/me/session') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: true,
          user: {
            id: '00000000-0000-0000-0000-000000000001',
            username: 'locador',
            full_name: 'Locador Teste',
            email: 'locador@teste.com',
            email_verified: true,
            roles: ['client', 'owner'],
            mfa_enabled: false,
            mfa_verified: false,
            admin_mfa_required: false,
          },
        }),
      });
      return;
    }

    if (path === '/owner/program-terms') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: '00000000-0000-0000-0000-000000000010',
          version: '2.1',
          title: 'Termos',
          body: 'Clausula 1',
          sections: ['Clausula 1'],
          text_hash: 'a'.repeat(64),
          accepted_at: '2026-12-01T10:00:00Z',
          notice: null,
          is_owner: true,
          is_staff: false,
        }),
      });
      return;
    }

    if (path === '/features') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ps5_psn_enabled: true }) });
      return;
    }

    if (path === '/owner/psn-accounts') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
      return;
    }

    if (path === '/owner/payout-destination') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ kind: 'pix' }) });
      return;
    }

    if (path === '/me/stripe-account') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ enabled: false, status: null }) });
      return;
    }

    if (path === '/owner/consoles' && req.method() === 'GET') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(consoles) });
      return;
    }

    if (path === '/owner/consoles' && req.method() === 'POST') {
      const payload = req.postDataJSON() as Record<string, unknown>;
      if (payload.platform_code !== 'PS5') {
        await route.fulfill({
          status: 422,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'No momento aceitamos apenas PS5.', code: 'platform_not_accepted' }),
        });
        return;
      }
      postedBody = payload;
      const created = {
        ...EXISTING_PS4,
        id: '00000000-0000-0000-0000-000000000005',
        code: String(payload.code),
        name: String(payload.name),
        platform_code: 'PS5',
      };
      consoles.push(created);
      await route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify(created) });
      return;
    }

    if (path.endsWith('/review')) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'draft',
          missing: [],
          tests_validated: false,
          setup: { connection: false, psn: false, games: false, price: false, availability: false },
        }),
      });
      return;
    }

    if (path.endsWith('/connection-settings')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ current: null, pending: null }) });
      return;
    }

    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({}) });
  });

  await page.goto('/proprietario#cadastro');
  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();

  // Console PS4 existente continua listado
  await expect(page.getByText('PS4 Existente')).toBeVisible();
  await expect(page.getByText('PS4-ANTIGO')).toBeVisible();

  // Sem rolagem lateral em 360px
  const overflowList = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(overflowList).toBe(false);

  // Novo cadastro: plataforma fixa em PS5, sem seletor de PS4
  await page.getByRole('button', { name: /Novo cadastro/i }).click();
  const form = page.locator('#owner-console-form');
  await expect(form).toBeVisible();
  await expect(form.locator('select')).toHaveCount(0);

  const platformInput = form.getByLabel('Plataforma');
  await expect(platformInput).toHaveValue('PlayStation 5 (PS5)');
  await expect(platformInput).toHaveAttribute('readonly', '');
  await expect(form.getByText('PlayStation 4 (PS4)')).toHaveCount(0);

  const overflowForm = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(overflowForm).toBe(false);

  // PS4 novo recusado pela API com 422
  const ps4Response = await page.evaluate(async () => {
    const res = await fetch('/api/owner/consoles', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: 'PS4-NOVO', name: 'PS4 Novo', platform_code: 'PS4' }),
    });
    return { status: res.status, body: await res.json() };
  });
  expect(ps4Response.status).toBe(422);
  expect(ps4Response.body.detail).toBe('No momento aceitamos apenas PS5.');

  // Envia cadastro PS5
  await form.getByLabel('Código do console').fill('PS5-NOVO-01');
  await form.getByLabel('Nome').fill('PS5 da Sala');
  await form.getByRole('button', { name: /Salvar e continuar/i }).click();

  await expect.poll(() => postedBody?.platform_code).toBe('PS5');
  expect(postedBody?.code).toBe('PS5-NOVO-01');
  expect(postedBody?.name).toBe('PS5 da Sala');

  // Volta para a listagem e confere que PS4 existente e PS5 novo aparecem
  await page.getByRole('button', { name: /Cadastros/i }).click();
  await expect(page.getByText('PS4 Existente')).toBeVisible();
  await expect(page.getByText('PS5 da Sala')).toBeVisible();
});
