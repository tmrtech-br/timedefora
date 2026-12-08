import { expect, test, type Locator, type Page } from '@playwright/test';

const ADMIN_USER = {
  id: 'e2e-admin-1',
  full_name: 'Admin E2E',
  username: 'admin_e2e',
  email: 'admin@teste.com',
  status: 'active',
  avatar_url: null,
  email_verified: true,
  roles: ['superadmin'],
  mfa_enabled: true,
  mfa_verified: true,
  has_password: true,
  maintenance_access: true,
  admin_mfa_required: false,
  permission_overrides: {},
  unread_notifications: 0,
  marketing_opt_in: false,
  created_at: '2026-01-01T00:00:00Z',
};

const CONSOLE_ID = 'e2e-console-pin-1';

const MOCK_CONSOLE = {
  id: CONSOLE_ID,
  code: 'PS5-PIN01',
  name: 'PS5 Teste PIN',
  platform_code: 'PS5',
  status: 'online',
  is_published: false,
  model: 'CFI-1214A',
  serial_number: null,
  location: 'Bancada 1',
  description: 'Console de teste para o campo de PIN',
  connection: {
    version: 1,
    method: 'remote_play_native',
    method_label: 'Remote Play nativo',
    network_route: 'lan',
    connection_status: 'unvalidated',
    agent_id: 'e2e-agent-1',
    agent_name: 'Agente LAN',
    internal_host: '192.168.0.50',
    console_identifier: 'PS5-PIN01',
    discovery_mode: 'manual',
    resolution: '1080p',
    fps: 60,
    codec: 'h264',
    bitrate_kbps: 6000,
    low_latency: true,
    audio_enabled: true,
    psn_account_id: null,
    validated_at: null,
    video_validated_at: null,
    audio_validated_at: null,
    control_validated_at: null,
    heartbeat_validated_at: null,
  },
  tests: [],
  last_health: null,
  current_assignment: null,
  active_session: null,
  pairing: { status: 'pending' },
  method_history: [],
  hours: [],
};

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: false,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: true,
  keyboard_mouse_enabled: true,
  controls_menu_enabled: false,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  share_button_enabled: false,
  disabled_platforms: [],
};

async function mockAdminConsolesApi(page: Page) {
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url());
    const json = (body: unknown) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

    if (pathname === '/api/me/session') return json({ authenticated: true, user: ADMIN_USER });
    if (pathname === '/api/maintenance') return json({ state: 'off' });
    if (pathname === '/api/features') return json(FEATURES);
    if (pathname === '/api/health') return json({ payment_provider: 'simulated', payments_simulated: true });
    if (pathname === '/api/admin/owner-reviews') return json([]);
    if (pathname === '/api/admin/consoles') return json([MOCK_CONSOLE]);
    if (pathname === `/api/admin/consoles/${CONSOLE_ID}`) return json(MOCK_CONSOLE);
    if (pathname === '/api/admin/connection-methods') {
      return json([
        {
          method: 'remote_play_native',
          label: 'Remote Play nativo',
          status: 'ready',
          applicable: true,
          operational: true,
          guide: 'Pareamento local via PIN de 8 dígitos.',
          needs: ['agent_id'],
        },
      ]);
    }
    if (pathname === '/api/admin/agents') return json([{ id: 'e2e-agent-1', name: 'Agente LAN', is_simulated: false }]);
    if (pathname === '/api/admin/psn-accounts') return json([]);
    if (pathname === '/api/admin/capture-devices') return json([]);
    if (pathname === '/api/admin/control-adapters') return json([]);
    if (pathname === '/api/admin/games') return json([]);
    if (pathname === '/api/admin/assignments') return json([]);
    return json([]);
  });
}

async function openDiagnosticsTab(page: Page) {
  await page.goto('/admin/consoles');
  const row = page.getByRole('row').filter({ hasText: MOCK_CONSOLE.name });
  await expect(row).toBeVisible();
  await row.getByRole('combobox', { name: /^Ações de/ }).selectOption({ label: 'Editar' });
  await row.getByRole('button', { name: 'Executar', exact: true }).click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: /Testes e diagnóstico/ }).click();

  const pin = dialog.getByLabel('PIN de registro (8 dígitos)');
  await expect(pin).toBeVisible();
  return { dialog, pin };
}

async function pasteText(input: Locator, text: string) {
  await input.evaluate((el, value) => {
    if (document.activeElement !== el) (el as HTMLElement).focus();
    const data = new DataTransfer();
    data.setData('text/plain', value);
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
  }, text);
}

test('MEL-0055: campo de PIN compacto, centralizado, somente números, contador N/8 e colagem sanitizada', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockAdminConsolesApi(page);

  const { dialog, pin } = await openDiagnosticsTab(page);

  // Teclado numérico e sem maxLength truncando o texto colado antes do filtro
  await expect(pin).toHaveAttribute('type', 'text');
  await expect(pin).toHaveAttribute('inputmode', 'numeric');
  await expect(pin).toHaveAttribute('pattern', '[0-9]*');
  expect(await pin.getAttribute('maxlength')).toBeNull();

  // Acessibilidade: contador N/8 visível e associado via aria-describedby
  const describedBy = ((await pin.getAttribute('aria-describedby')) || '').split(/\s+/).filter(Boolean);
  expect(describedBy.length).toBeGreaterThanOrEqual(2);
  const counter = dialog.locator('.console-pin-counter');
  await expect(counter).toBeVisible();
  await expect(counter).toHaveText('0/8');
  const counterId = await counter.getAttribute('id');
  expect(counterId).toBeTruthy();
  expect(describedBy).toContain(counterId);

  // Visual: campo menor que o contêiner e centralizado (caixa e texto)
  const fieldBox = await dialog.locator('.console-pin-field').boundingBox();
  const pinBox = await pin.boundingBox();
  expect(fieldBox).toBeTruthy();
  expect(pinBox).toBeTruthy();
  expect(pinBox!.width).toBeLessThanOrEqual(230);
  expect(pinBox!.width).toBeLessThan(fieldBox!.width * 0.6);
  const fieldCenterX = fieldBox!.x + fieldBox!.width / 2;
  const pinCenterX = pinBox!.x + pinBox!.width / 2;
  expect(Math.abs(pinCenterX - fieldCenterX)).toBeLessThanOrEqual(2);
  await expect(pin).toHaveCSS('text-align', 'center');

  // Apenas números ao digitar e limite máximo de 8 dígitos
  const runAll = dialog.getByRole('button', { name: 'Executar todos os testes' });
  await expect(runAll).toBeDisabled();

  await pin.pressSequentially('ab!@# -');
  await expect(pin).toHaveValue('');
  await expect(counter).toHaveText('0/8');

  await pin.pressSequentially('01a23-45 6789');
  await expect(pin).toHaveValue('01234567');
  await expect(counter).toHaveText('8/8');
  await expect(runAll).toBeEnabled();

  // Limpar volta o contador para 0/8 e desabilita testes
  await pin.fill('');
  await expect(pin).toHaveValue('');
  await expect(counter).toHaveText('0/8');
  await expect(runAll).toBeDisabled();

  // Colar texto formatado/maior que 8 caracteres deve filtrar antes de cortar em 8 dígitos
  await pasteText(pin, '12 34-56 78 9');
  await expect(pin).toHaveValue('12345678');
  await expect(counter).toHaveText('8/8');
  await expect(runAll).toBeEnabled();

  // Selecionar tudo e colar outro texto com separadores substitui corretamente
  await pin.selectText();
  await pasteText(pin, '98-76 54-32 10');
  await expect(pin).toHaveValue('98765432');
  await expect(counter).toHaveText('8/8');

  // Preenchimento direto (ex.: preenchimento automático / fill) também sanitiza para 8 dígitos
  await pin.fill('12 34-56 78 9');
  await expect(pin).toHaveValue('12345678');
  await expect(counter).toHaveText('8/8');
});

test('MEL-0055: campo de PIN utilizável, centralizado e sem estouro no celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockAdminConsolesApi(page);

  const { dialog, pin } = await openDiagnosticsTab(page);
  const counter = dialog.locator('.console-pin-counter');

  await expect(counter).toBeVisible();
  await expect(counter).toHaveText('0/8');

  const fieldBox = await dialog.locator('.console-pin-field').boundingBox();
  const pinBox = await pin.boundingBox();
  expect(fieldBox).toBeTruthy();
  expect(pinBox).toBeTruthy();
  expect(pinBox!.height).toBeGreaterThanOrEqual(44);
  expect(pinBox!.x).toBeGreaterThanOrEqual(0);
  expect(pinBox!.x + pinBox!.width).toBeLessThanOrEqual(390);
  const fieldCenterX = fieldBox!.x + fieldBox!.width / 2;
  const pinCenterX = pinBox!.x + pinBox!.width / 2;
  expect(Math.abs(pinCenterX - fieldCenterX)).toBeLessThanOrEqual(2);

  await pasteText(pin, '12 34-56 78 9');
  await expect(pin).toHaveValue('12345678');
  await expect(counter).toHaveText('8/8');
});
