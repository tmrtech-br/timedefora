import { expect, test } from '@playwright/test';

test('continuação preserva apenas diagnósticos e mostra vídeo local no celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path.endsWith('/reservations/next/join')) return route.fulfill({ json: { session_id: 'new', input_token: 'mock', connection_id: 'mock' } });
    if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: { roles: ['client'], username: 'Teste' } } });
    if (path.includes('/sessions/')) return route.fulfill({ json: { id: path.endsWith('/old') ? 'old' : 'new', status: path.endsWith('/old') ? 'expired' : 'active', game: 'Teste', console: 'PS5', reservation_id: 'next', remaining_seconds: 1800, server_time: new Date().toISOString(), contract_ends_at: new Date(Date.now() + 1800000).toISOString(), input_device: 'gamepad', simulated: true, metrics: null, end_reason: 'time_up', continued_by: path.endsWith('/old') ? { reservation_id: 'next', session_id: 'new' } : null } });
    return route.fulfill({ json: path.endsWith('/support/tickets') ? [] : {} });
  });
  await page.goto('/jogar/old?diag=1&diagvideo=1&outra=segredo');
  await expect(page).toHaveURL(/\/jogar\/new\?diag=1&diagvideo=1$/);
  await page.getByRole('button', { name: 'Suporte' }).click();
  await expect(page.getByText('Vídeo (local)')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});


test('sala de espera encaminha apenas parâmetros permitidos', async ({ page }) => {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: { roles: ['client'], username: 'Teste' } } });
    if (path.endsWith('/waiting-room')) return route.fulfill({ json: { id: 'res', code: 'RES', status: 'confirmed', mode: 'scheduled', minutes: 30, starts_at: new Date(now - 60000).toISOString(), ends_at: new Date(now + 1800000).toISOString(), server_time: new Date(now).toISOString(), game: { title: 'Teste', slug: 'teste' }, console_name: 'PS5', console_ready: true, can_join: true, total_cents: 0 } });
    if (path.endsWith('/reservations/res/join')) return route.fulfill({ json: { session_id: 'new', input_token: 'mock', connection_id: 'mock' } });
    return route.fulfill({ json: {} });
  });
  await page.goto('/sessoes/res?diagvideo=1&diag=0&extra=1');
  await page.getByRole('button', { name: 'Começar a jogar' }).click();
  await expect(page).toHaveURL(/\/jogar\/new\?diagvideo=1$/);
});

import { withDiagnosticQuery } from '../src/lib/diagnostic-query';
test('lista permitida não altera navegação sem flags válidas', () => {
  expect(withDiagnosticQuery('/jogar/x', '')).toBe('/jogar/x');
  expect(withDiagnosticQuery('/jogar/x', '?diag=0&diagvideo=true&outro=1')).toBe('/jogar/x');
  expect(withDiagnosticQuery('/jogar/x', '?diag=1&diagvideo=1&outro=1')).toBe('/jogar/x?diag=1&diagvideo=1');
});
