import { expect, test } from '@playwright/test';

test('perfil bloqueado pausa o saldo e nova prova renova o acesso uma vez', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T12:25:00Z') });
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_f4', 'old-token');
    sessionStorage.setItem('lp_conn_f4', 'old-connection');
  });
  let recovered = false;
  let joined = false;
  let joinCount = 0;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = {};
    if (path === '/api/me/session') {
      json = { authenticated: true, user: { id: 'player', username: 'jogador', full_name: 'Jogador Teste',
        status: 'active', email_verified: true, roles: ['client'], mfa_enabled: false, unread_notifications: 0 } };
    } else if (path === '/api/features') {
      json = { keyboard_mouse_enabled: true, support_tickets_enabled: true };
    } else if (path === '/api/sessions/f4') {
      json = { id: 'f4', reservation_id: 'reservation-f4', status: 'active', game: 'Jogo QA', console: 'Console QA',
        contract_ends_at: recovered ? '2026-12-02T13:08:00Z' : '2026-12-02T13:00:00Z',
        server_time: recovered ? '2026-12-02T12:33:00Z' : '2026-12-02T12:25:00Z', remaining_seconds: 2100,
        input_device: 'gamepad', simulated: true, metrics: null, end_reason: null,
        profile_guard_enabled: true, profile_generation: recovered ? 9 : 7,
        profile_state: recovered ? null : 'interrompida', profile_unavailable_since: recovered ? null : '2026-12-02T12:25:00Z',
        connection_id: joined ? 'new-connection' : 'old-connection',
        console_connection: { state: recovered ? 'connected' : 'reconnecting', since: recovered ? null : '2026-12-02T12:25:00Z',
          deadline: '2026-12-02T12:40:00Z', video_generation: recovered ? 1 : 0,
          uncredited_seconds: 0, recovery_available: false } };
    } else if (path === '/api/reservations/reservation-f4/join') {
      expect(recovered).toBe(true);
      joined = true;
      joinCount++;
      json = { session_id: 'f4', input_token: 'new-token', connection_id: 'new-connection' };
    }
    await route.fulfill({ status: 200, json });
  });
  await page.goto('/jogar/f4');
  await expect(page.getByText('Aguardando nova confirmação do perfil cadastrado.', { exact: false })).toBeVisible();
  await expect(page.locator('.countdown')).toHaveText('35:00');
  await page.clock.runFor(60_000);
  await expect(page.locator('.countdown')).toHaveText('35:00');
  expect(joinCount).toBe(0);
  recovered = true;
  await page.clock.runFor(6_000);
  await expect.poll(() => joinCount).toBe(1);
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('lp_input_f4'))).toBe('new-token');
  await expect(page.getByText('Aguardando nova confirmação do perfil cadastrado.', { exact: false })).not.toBeVisible();
  await page.clock.runFor(10_000);
  expect(joinCount).toBe(1);
});
