import { expect, test } from '@playwright/test';

const ADMIN_USER = {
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
  created_at: '2026-11-01T00:00:00Z',
};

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

function makeReview(id: string, name: string, status: 'submitted' | 'changes_pending') {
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
    submitted_at: '2026-12-01T12:00:00Z',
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
    agent_id: null,
    agent_name: null,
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
        starts_at: '2026-12-02T12:00:00Z',
        ends_at: '2026-12-02T18:00:00Z',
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
      if (path.endsWith('/me/session')) {
        return route.fulfill({
          json: {
            authenticated: true,
            user: denyApprovals ? { ...ADMIN_USER, permission_overrides: { 'menu:aprovacoes': false } } : ADMIN_USER,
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

  test('OwnerReviews: vazio, filtros, abas da análise, não-superadmin e clique repetido em Atualizar alterações', async ({ page }) => {
    let emptyMode = true;
    let gameChangesCalls = 0;
    let holdGameChanges = false;
    let releaseGameChanges!: () => void;
    const gameChangesGate = new Promise<void>((r) => {
      releaseGameChanges = r;
    });

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/me/session')) {
        return route.fulfill({
          json: {
            authenticated: true,
            user: { ...ADMIN_USER, roles: ['admin'] },
          },
        });
      }
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/admin/owner-reviews')) {
        return route.fulfill({
          json: emptyMode
            ? []
            : [makeReview('1', 'PS4 Alpha', 'submitted'), makeReview('2', 'PS4 Beta', 'changes_pending')],
        });
      }
      if (path.endsWith('/admin/owner-reviews/game-changes')) {
        gameChangesCalls++;
        if (holdGameChanges) await gameChangesGate;
        return route.fulfill({ json: [] });
      }
      if (path.endsWith('/admin/owner-reviews/detections')) return route.fulfill({ json: [] });
      if (path.endsWith('/admin/agents')) return route.fulfill({ json: [{ id: 'ag-1', name: 'Agente-01' }] });
      if (path.endsWith('/agent-capacity')) {
        return route.fulfill({
          json: [{ id: 'ag-1', name: 'Agente-01', max_simultaneous_consoles: 4, peak: 1, projected_peak: 2, suggestions: [], conflicts: [] }],
        });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/aprovacoes');
    await expect(page.getByText('Nenhum console aguardando análise.')).toBeVisible();
    await expect(page.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();

    const callsBeforeRefresh = gameChangesCalls;
    holdGameChanges = true;
    const refreshChangesBtn = page.getByRole('button', { name: 'Atualizar alterações' });
    await refreshChangesBtn.click();
    await expect(page.getByRole('button', { name: 'Atualizando…' })).toBeDisabled();
    releaseGameChanges();
    await expect(page.getByText('Nenhuma alteração de jogo pendente.')).toBeVisible();
    expect(gameChangesCalls).toBe(callsBeforeRefresh + 1);

    emptyMode = false;
    await page.getByRole('button', { name: 'Atualizar status' }).click();
    await expect(page.getByText('PS4 Alpha')).toBeVisible();
    await expect(page.getByText('PS4 Beta')).toBeVisible();

    await page.getByLabel('Situação').selectOption('submitted');
    await expect(page.getByText('PS4 Alpha')).toBeVisible();
    await expect(page.getByText('PS4 Beta')).toHaveCount(0);
    await page.getByRole('button', { name: 'Limpar filtros' }).click();
    await expect(page.getByText('PS4 Beta')).toBeVisible();

    await page.getByRole('button', { name: 'Ver cadastro de PS4 Alpha' }).click();
    const modal = page.getByRole('dialog', { name: 'Análise do cadastro' });
    await expect(modal).toBeVisible();
    await modal.getByRole('tab', { name: /Jogos/ }).click();
    await expect(modal.getByText('FC 26')).toBeVisible();
    await modal.getByRole('tab', { name: 'Horários' }).click();
    await expect(modal.getByText(/Sem restrição de dia\/horário/)).toBeVisible();
    await modal.getByRole('tab', { name: 'Decisão' }).click();
    await expect(modal.getByText('Somente superadministradores aprovam e vinculam o agente.')).toBeVisible();
    await expect(modal.getByRole('button', { name: /Aprovar vínculo/ })).toBeDisabled();
    await expect(modal.getByRole('button', { name: 'Recusar com motivo' })).toBeDisabled();
  });
});
