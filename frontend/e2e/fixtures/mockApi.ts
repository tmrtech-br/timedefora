import type { Page, Route } from '@playwright/test';
import { installExternalNetworkGuard } from '../helpers/env';

export const DEFAULT_FEATURES = {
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
  psapp_link_enabled: false,
  ai_incident_analysis_enabled: true,
  disabled_platforms: [],
  min_download_mbps: 50,
  max_rtt_ms: 100,
  max_jitter_ms: 30,
  max_packet_loss_pct: 2,
};

export function makeUserSession(roles: string[] = ['client'], overrides: Record<string, unknown> = {}) {
  return {
    authenticated: true,
    user: {
      id: 'qa-user-1',
      full_name: 'Usuário QA',
      username: 'usuario_qa',
      email: 'qa@teste.local',
      status: 'active',
      avatar_url: null,
      email_verified: true,
      roles,
      mfa_enabled: roles.some((r) => ['admin', 'superadmin', 'operator'].includes(r)),
      mfa_verified: roles.some((r) => ['admin', 'superadmin', 'operator'].includes(r)),
      has_password: true,
      unread_notifications: 0,
      marketing_opt_in: false,
      created_at: '2026-11-01T00:00:00Z',
      ...overrides,
    },
  };
}

export type ApiHandler = (ctx: {
  route: Route;
  path: string;
  method: string;
  url: URL;
}) => Promise<boolean> | boolean;

export async function installMockApi(
  page: Page,
  session: Record<string, unknown>,
  customHandler?: ApiHandler,
  features: Record<string, unknown> = DEFAULT_FEATURES,
): Promise<{ blockedRequests: string[] }> {
  const networkGuard = await installExternalNetworkGuard(page);
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method().toUpperCase();

    if (customHandler) {
      const handled = await customHandler({ route, path, method, url });
      if (handled) return;
    }

    if (path === '/api/me/session') return route.fulfill({ json: session });
    if (path === '/api/features') return route.fulfill({ json: features });
    if (path === '/api/health') {
      return route.fulfill({
        json: {
          status: 'ok',
          database: true,
          env: 'test',
          payment_provider: 'simulated',
          payments_simulated: true,
          email_provider: 'dev',
          real_consoles_validated: false,
        },
      });
    }
    if (path === '/api/me/notifications') return route.fulfill({ json: { items: [], unread: 0 } });
    return route.fulfill({ json: [] });
  });
  return networkGuard;
}
