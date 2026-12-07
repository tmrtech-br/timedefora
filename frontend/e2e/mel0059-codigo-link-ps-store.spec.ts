import { expect, test, type Page, type Route } from '@playwright/test';

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: false,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: false,
  keyboard_mouse_enabled: false,
  controls_menu_enabled: false,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  share_button_enabled: false,
  disabled_platforms: [],
};

const ADMIN_USER = {
  id: 'admin-1',
  full_name: 'Admin Teste',
  username: 'adminteste',
  email: 'admin@example.com',
  status: 'active',
  avatar_url: null,
  email_verified: true,
  roles: ['admin'],
  mfa_enabled: true,
  mfa_verified: true,
  has_password: true,
  admin_mfa_required: false,
  permission_overrides: {},
  unread_notifications: 0,
  marketing_opt_in: false,
  created_at: '2026-01-01T00:00:00Z',
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });
}

function scriptList(id: string, name: string, platformCode: string) {
  return {
    console: { id, name, platform_code: platformCode },
    games: [
      {
        game_id: 'g-1',
        title: 'Jogo Teste',
        slug: 'jogo-teste',
        steps: [],
        images: {},
        updated_at: null,
        title_id: null,
        title_name: null,
        settle_seconds: null,
        evidence_png: null,
        detected_at: null,
      },
    ],
    agent_ready: true,
    buttons: ['cross', 'ps'],
    psn_online_id: 'conta_teste',
  };
}

async function mockApi(
  page: Page,
  handler: (path: string, method: string, route: Route) => Promise<boolean> | boolean,
) {
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method().toUpperCase();

    if (path === '/api/maintenance') return json(route, { state: 'off' });
    if (path === '/api/health') return json(route, { payment_provider: 'mercadopago', payments_simulated: true });
    if (path === '/api/features') return json(route, FEATURES);
    if (path === '/api/me/session') return json(route, { authenticated: true, user: ADMIN_USER });

    if (await handler(path, method, route)) return;
    return json(route, {});
  });
}

test.describe('MEL-0059: código do jogo aceita link da PlayStation Store', () => {
  test('extrai código de links/IDs, rejeita /concept/, preserva digitação manual e funciona em 390 px', async ({ page }) => {
    const savedTitles: unknown[] = [];

    await mockApi(page, async (path, method, route) => {
      if (path === '/api/admin/owner-reviews') {
        await json(route, []);
        return true;
      }
      if (path === '/api/admin/consoles') {
        await json(route, [{ id: 'c-ps5', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null }]);
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/launch-scripts' && method === 'GET') {
        await json(route, scriptList('c-ps5', 'PS5 Sala', 'PS5'));
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/launch-scripts/g-1/title' && method === 'PUT') {
        savedTitles.push(route.request().postDataJSON());
        await json(route, { ok: true });
        return true;
      }
      return false;
    });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/admin/roteiros');
    await page.getByLabel('Console', { exact: true }).selectOption('c-ps5');

    await page.getByRole('switch', { name: 'Informar o código do jogo manualmente' }).click();

    const codeInput = page.getByLabel('Código do jogo (CUSA/PPSA)');
    const saveButton = page.getByRole('button', { name: 'Salvar código' });

    await expect(saveButton).toBeDisabled();

    // 1. Link completo da PlayStation Store -> extrai PPSA01317
    await codeInput.fill('https://store.playstation.com/pt-br/product/UP9000-PPSA01317_00-GT7STD0000000PS5');
    await expect(codeInput).toHaveValue('PPSA01317');
    await expect(saveButton).toBeEnabled();

    // 2. ID de produto em minúsculas e outro prefixo de 4 letras + 5 números
    await codeInput.fill('ep0001-npub12345_00-jogoteste');
    await expect(codeInput).toHaveValue('NPUB12345');
    await expect(saveButton).toBeEnabled();

    // 3. Link sem código de produto (/concept/...) -> não preenche, mostra aviso e desabilita salvar
    await codeInput.fill('https://store.playstation.com/pt-br/concept/10000886');
    await expect(codeInput).toHaveValue('');
    await expect(page.getByText(/Link sem código de produto/i)).toBeVisible();
    await expect(saveButton).toBeDisabled();

    // 4. Digitação manual letra a letra (minúsculas + _00 opcional) e "."/"/" em código curto ignorados
    await codeInput.pressSequentially('cusa05904.');
    await expect(codeInput).toHaveValue('CUSA05904');
    await expect(page.getByText(/Link sem código de produto/i)).toBeHidden();
    await codeInput.pressSequentially('/_00');
    await expect(codeInput).toHaveValue('CUSA05904_00');
    await expect(page.getByText(/Link sem código de produto/i)).toBeHidden();
    await expect(saveButton).toBeEnabled();

    // 5. Layout em 390 px sem overflow horizontal
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(overflow).toBe(false);

    // 6. Salvar código envia o valor normalizado
    await saveButton.click();
    await expect.poll(() => savedTitles).toEqual([
      { title_id: 'CUSA05904_00', title_name: '', from_detection: false },
    ]);

    // 7. Ajuda menciona que dá para colar o link
    await page.getByRole('button', { name: 'Como descobrir o código do jogo' }).click();
    await expect(page.getByRole('dialog')).toContainText('colar o link');
  });
});
