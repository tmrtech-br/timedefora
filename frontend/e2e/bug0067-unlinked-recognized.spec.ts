import { expect, test } from '@playwright/test';

const CONSOLE = {
  id: 'c1',
  code: 'PS5-0001',
  name: 'PS5 0001',
  platform_code: 'PS5',
  status: 'online',
  is_published: true,
  model: 'CFI-1214A',
  serial_number: null,
  location: 'Sala 1',
  description: '',
  connection: {
    method: 'remote_play_native',
    method_label: 'Remote Play Nativo',
    connection_status: 'online',
    agent_id: 'ag1',
    psn_account_id: null,
    validated_at: '2026-12-01T10:00:00Z',
    video_validated_at: '2026-12-01T10:00:00Z',
    audio_validated_at: '2026-12-01T10:00:00Z',
    control_validated_at: '2026-12-01T10:00:00Z',
    heartbeat_validated_at: '2026-12-01T10:00:00Z',
    version: 1,
  },
  tests: [],
  last_health: null,
  current_assignment: { title: 'Astro Bot', ends_at: '2099-01-01T12:00:00Z' },
  current_assignments: [
    { title: 'Astro Bot', ends_at: '2099-01-01T12:00:00Z' },
    { title: 'God of War', ends_at: '2099-01-01T12:00:00Z' },
  ],
  active_session: null,
  pairing: { status: 'paired' },
  method_history: [],
  hours: [],
};

test('aba 3 mostra jogos reconhecidos na aba 6 que estao sem vinculo ativo/futuro', async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api/, '');
    if (path === '/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'u1',
            full_name: 'Admin Teste',
            username: 'admin',
            email: 'admin@test.local',
            status: 'active',
            avatar_url: null,
            email_verified: true,
            roles: ['admin'],
            mfa_enabled: true,
            mfa_verified: true,
            has_password: true,
            unread_notifications: 0,
            marketing_opt_in: false,
            created_at: '2026-01-01T00:00:00Z',
          },
        },
      });
    }
    if (path === '/admin/consoles') return route.fulfill({ json: [CONSOLE] });
    if (path === '/admin/consoles/c1') return route.fulfill({ json: CONSOLE });
    if (path === '/admin/games') {
      return route.fulfill({
        json: [
          { id: 'g1', title: 'Astro Bot', platform_codes: ['PS5'] },
          { id: 'g2', title: 'God of War', platform_codes: ['PS5'] },
          { id: 'g3', title: 'Gran Turismo 7', platform_codes: ['PS5'] },
        ],
      });
    }
    if (path === '/admin/assignments') {
      return route.fulfill({
        json: [
          { id: 'a1', console_id: 'c1', game_id: 'g1', game_title: 'Astro Bot', starts_at: '2026-12-01T10:00:00Z', ends_at: '2099-01-01T12:00:00Z' },
          { id: 'a2', console_id: 'c1', game_id: 'g2', game_title: 'God of War', starts_at: '2026-12-01T10:00:00Z', ends_at: '2099-01-01T12:00:00Z' },
        ],
      });
    }
    if (path === '/admin/consoles/c1/launch-scripts') {
      return route.fulfill({
        json: {
          console: { id: 'c1', name: 'PS5 0001', platform_code: 'PS5' },
          agent_ready: true,
          buttons: ['cross'],
          psn_online_id: null,
          games: [
            { game_id: 'g1', title: 'Astro Bot', slug: 'astro-bot', steps: [], images: {}, updated_at: null, title_id: 'PPSA00001', title_name: 'Astro Bot', settle_seconds: null, evidence_png: null, detected_at: null },
            { game_id: 'g2', title: 'God of War', slug: 'god-of-war', steps: [], images: {}, updated_at: null, title_id: 'PPSA00002', title_name: 'God of War', settle_seconds: null, evidence_png: null, detected_at: null },
            { game_id: 'g3', title: 'Gran Turismo 7', slug: 'gran-turismo-7', steps: [], images: {}, updated_at: null, title_id: 'PPSA01234', title_name: 'Gran Turismo 7', settle_seconds: null, evidence_png: null, detected_at: null },
          ],
        },
      });
    }
    if (path.startsWith('/admin/connection-methods') || path === '/admin/agents' || path === '/admin/psn-accounts'
      || path === '/admin/capture-devices' || path === '/admin/control-adapters') {
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: {} });
  });

  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: 'Editar' }).first().click();
  await page.getByRole('button', { name: /Vínculo de jogos/ }).first().click();

  const panel = page.getByRole('tabpanel', { name: 'Vínculo de jogos' });
  await expect(panel.getByText('2 vínculo(s)')).toBeVisible();
  await expect(panel.getByText(/Jogos reconhecidos sem vínculo ativo\/futuro:/)).toBeVisible();
  await expect(panel.getByText(/Gran Turismo 7 \(PPSA01234\)/)).toBeVisible();
});
