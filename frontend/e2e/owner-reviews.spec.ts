import { expect, test } from '@playwright/test';

function isoOffset(minutes: number) {
  return new Date(Date.now() + minutes * 60_000).toISOString();
}

function makeAdminUser() {
  return {
    id: 'admin-1',
    full_name: 'Admin Teste',
    username: 'admin',
    email: 'admin@teste.com',
    status: 'active',
    avatar_url: null,
    email_verified: true,
    roles: ['admin', 'superadmin'],
    mfa_enabled: true,
    mfa_verified: true,
    admin_mfa_required: true,
    has_password: true,
    unread_notifications: 0,
    marketing_opt_in: false,
    created_at: isoOffset(-30 * 24 * 60),
  };
}

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: true,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: true,
  keyboard_mouse_enabled: true,
  controls_menu_enabled: true,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  share_button_enabled: false,
  card_payments_enabled: false,
  disabled_platforms: [],
};

function makeReview(
  id: string,
  name: string,
  status: 'submitted' | 'changes_pending',
  agent?: { id: string; name: string },
) {
  return {
    id,
    code: `C-${id}`,
    name,
    model: 'Slim',
    location: 'Fortaleza',
    description: '',
    is_published: false,
    platform_code: 'PS4',
    status,
    notes: '',
    submitted_at: isoOffset(-30),
    approved_at: null,
    pending: { rate: { min_minutes: 10, max_minutes: 60, rate_unit: 'minute', rate_cents: 100 } },
    owner_name: 'Proprietário Um',
    psn_status: 'linked',
    current_method: 'remote_play_native',
    current_route: 'internet_psn',
    current_resolution: '720p',
    current_fps: 60,
    current_bitrate: 6000,
    validated_at: null,
    hours: [],
    agent_id: agent?.id ?? null,
    agent_name: agent?.name ?? null,
    owner_username: 'owner1',
    owner_email: 'owner1@teste.com',
    psn_label: 'PSN-01',
    psn_online_id: 'owner1_psn',
    min_minutes: 10,
    max_minutes: 60,
    rate_unit: 'minute',
    rate_cents: 100,
    windows: [
      {
        id: 'w-1',
        game_id: 'g-1',
        status: 'pending_review',
        starts_at: isoOffset(60),
        ends_at: isoOffset(420),
        title: 'FC 26',
        game_status: 'published',
        slug: 'fc-26',
        cover_url: null,
        banner_url: null,
        short_description: '',
        age_rating: 'L',
        min_minutes: 10,
        max_minutes: 60,
      },
    ],
  };
}

test.describe('OwnerReviews e contador de aprovações', () => {
  test('contador de aprovações sincroniza, oculta em erro, respeita permissão e funciona em 390px', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    let failReviews = false;
    let denyApprovals = false;

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) {
        const admin = makeAdminUser();
        return route.fulfill({
          json: {
            authenticated: true,
            user: denyApprovals
              ? { ...admin, roles: ['admin'], permission_overrides: { 'menu:aprovacoes': false } }
              : admin,
          },
        });
      }
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/admin/owner-reviews')) {
        if (failReviews) return route.fulfill({ status: 500, json: { detail: 'Erro ao carregar aprovações.' } });
        return route.fulfill({
          json: [
            makeReview('1', 'PS4 Alpha', 'submitted'),
            makeReview('2', 'PS4 Beta', 'changes_pending'),
          ],
        });
      }
      if (path.endsWith('/admin/owner-reviews/agent-pending')) return route.fulfill({ json: { consoles: [], released_agents: 0 } });
      if (path.endsWith('/admin/owner-reviews/game-changes')) return route.fulfill({ json: [] });
      if (path.endsWith('/admin/owner-reviews/detections')) return route.fulfill({ json: [] });
      if (path.endsWith('/admin/agents')) return route.fulfill({ json: [] });
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/aprovacoes');
    const menuBtn = page.getByRole('button', { name: /Menu:/ });
    await menuBtn.click();
    await expect(page.getByRole('link', { name: 'Aprovação de consoles (1 console aguardando aprovação)' })).toBeVisible();

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
    expect(overflow).toBe(true);

    failReviews = true;
    await page.reload();
    await expect(page.getByText('Erro ao carregar aprovações.')).toBeVisible();
    await page.getByRole('button', { name: /Menu:/ }).click();
    await expect(page.getByRole('link', { name: 'Aprovação de consoles', exact: true })).toBeVisible();

    denyApprovals = true;
    await page.reload();
    await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
  });

  test('OwnerReviews: vazio, filtros, abas da análise e regras de não-superadmin na decisão', async ({ page }) => {
    let emptyMode = true;
    let rejectPayload: Record<string, unknown> | null = null;

    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) {
        return route.fulfill({
          json: {
            authenticated: true,
            user: { ...makeAdminUser(), roles: ['admin'] },
          },
        });
      }
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/admin/owner-reviews')) {
        return route.fulfill({
          json: emptyMode
            ? []
            : [
                makeReview('1', 'PS4 Alpha', 'submitted', { id: 'ag-1', name: 'Agente-01' }),
                makeReview('2', 'PS4 Beta', 'changes_pending'),
              ],
        });
      }
      if (path.endsWith('/admin/owner-reviews/agent-pending')) return route.fulfill({ json: { consoles: [], released_agents: 0 } });
      if (path.endsWith('/admin/owner-reviews/game-changes')) return route.fulfill({ json: [] });
      if (path.endsWith('/admin/owner-reviews/detections')) return route.fulfill({ json: [] });
      if (path.endsWith('/admin/agents')) return route.fulfill({ json: [{ id: 'ag-1', name: 'Agente-01' }] });
      if (path.endsWith('/agent-capacity')) {
        return route.fulfill({
          json: [{ id: 'ag-1', name: 'Agente-01', max_simultaneous_consoles: 4, peak: 1, projected_peak: 2, suggestions: [], conflicts: [] }],
        });
      }
      if (path.endsWith('/admin/owner-reviews/1/reject') && req.method() === 'POST') {
        rejectPayload = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({ json: { ok: true } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/aprovacoes');
    await expect(page.getByText('Nenhum console aguardando análise.')).toBeVisible();
    await expect(page.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Atualizar alterações' })).toHaveCount(0);

    emptyMode = false;
    await page.getByRole('button', { name: 'Atualizar status' }).click();
    await expect(page.getByText('PS4 Alpha')).toBeVisible();
    await expect(page.getByText('PS4 Beta')).toBeVisible();

    await page.getByLabel('Situação').selectOption('submitted');
    await expect(page.getByText('PS4 Alpha')).toBeVisible();
    await expect(page.getByText('PS4 Beta')).toHaveCount(0);
    await page.getByRole('button', { name: 'Limpar filtros' }).click();
    await expect(page.getByText('PS4 Beta')).toBeVisible();

    await page.getByRole('button', { name: 'Ações de PS4 Alpha' }).click();
    await page.getByRole('menuitem', { name: 'Ver cadastro' }).click();
    const modal = page.getByRole('dialog', { name: 'Análise do cadastro' });
    await expect(modal).toBeVisible();
    await modal.getByRole('tab', { name: /Jogos/ }).click();
    await expect(modal.getByText('FC 26')).toBeVisible();
    await modal.getByRole('tab', { name: 'Horários' }).click();
    await expect(modal.getByText(/Sem restrição de dia\/horário/)).toBeVisible();
    await modal.getByRole('tab', { name: 'Decisão' }).click();

    // Agente já selecionado e sem conflito: aprovação fica bloqueada somente por não ser superadmin.
    const agentSelect = modal.getByLabel('Agente que vai controlar o console');
    await expect(agentSelect).toBeDisabled();
    await expect(agentSelect.locator('option[value="ag-1"]')).toContainText('Agente-01');
    await expect(agentSelect).toHaveValue('ag-1');
    await expect(modal.getByText('Somente superadministradores aprovam e vinculam o agente.')).toBeVisible();
    await expect(modal.getByRole('button', { name: /Aprovar vínculo/ })).toBeDisabled();

    // Recusa exige 5+ caracteres e é permitida para admin não-superadmin.
    const rejectBtn = modal.getByRole('button', { name: 'Recusar com motivo' });
    const notesField = modal.getByLabel('Motivo da recusa / observações');
    await expect(rejectBtn).toBeDisabled();
    await notesField.fill('1234');
    await expect(rejectBtn).toBeDisabled();
    await notesField.fill('Falta confirmar a conta PSN.');
    await expect(rejectBtn).toBeEnabled();
    await rejectBtn.click();
    await expect.poll(() => rejectPayload).toEqual({ notes: 'Falta confirmar a conta PSN.' });
    await expect(page.getByText('Ajustes solicitados ao proprietário.')).toBeVisible();
  });
});

test('card 506: aprovar o vínculo bloqueia a tela até a resposta e envia uma vez só', async ({ page }) => {
  let approved = 0;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/features') return route.fulfill({ json: FEATURES });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: makeAdminUser() } });
    if (path === '/api/admin/owner-reviews/1/approve') {
      approved += 1;
      await new Promise((resolve) => setTimeout(resolve, 3000));
      return route.fulfill({ json: { ok: true } });
    }
    if (path === '/api/admin/owner-reviews') return route.fulfill({ json: [makeReview('1', 'PS4 Alpha', 'submitted', { id: 'ag-1', name: 'Agente-01' })] });
    if (path.endsWith('/agent-pending')) return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'ag-1', name: 'Agente-01' }] });
    if (path.endsWith('/agent-capacity')) return route.fulfill({ json: [{ id: 'ag-1', name: 'Agente-01', max_simultaneous_consoles: 4, peak: 1, projected_peak: 2, suggestions: [], conflicts: [] }] });
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/aprovacoes');
  await page.getByRole('button', { name: 'Ações de PS4 Alpha' }).click();
  await page.getByRole('menuitem', { name: 'Ver cadastro' }).click();
  const modal = page.getByRole('dialog', { name: 'Análise do cadastro' });
  await modal.getByRole('tab', { name: 'Decisão' }).click();
  await modal.getByRole('button', { name: /Aprovar vínculo/ }).click();
  const busy = page.getByRole('dialog', { name: 'Vinculando console' });
  await expect(busy).toBeVisible();
  await expect(busy).toBeHidden({ timeout: 15_000 });
  expect(approved).toBe(1);
});
