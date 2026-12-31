import { expect, test } from '@playwright/test';
import { payoutReady } from './helpers/payout';

function isoOffset(minutes: number) {
  return new Date(Date.now() + minutes * 60_000).toISOString();
}

function dateOffset(days: number) {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);
}

function makeOwnerUser() {
  return {
    id: 'owner-1',
    full_name: 'Proprietário Teste',
    username: 'proprietario',
    email: 'owner@teste.com',
    status: 'active',
    avatar_url: null,
    email_verified: true,
    roles: ['client'],
    mfa_enabled: false,
    mfa_verified: false,
    has_password: true,
    unread_notifications: 0,
    marketing_opt_in: false,
    created_at: isoOffset(-30 * 24 * 60),
  };
}

function makeAdminUser() {
  return {
    ...makeOwnerUser(),
    id: 'admin-1',
    full_name: 'Admin Teste',
    username: 'admin',
    email: 'admin@teste.com',
    roles: ['admin', 'superadmin'],
    mfa_enabled: true,
    mfa_verified: true,
    admin_mfa_required: true,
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
  support_attachments_enabled: true,
  share_button_enabled: false,
  card_payments_enabled: false,
  disabled_platforms: [],
};

function makeOwnerConsole() {
  return {
    id: 'con-1',
    code: 'PS4-01',
    name: 'PlayStation 4 Sala',
    platform_code: 'PS4',
    agent_id: 'ag-1',
    is_published: true,
    status: 'online',
    psn_account_id: 'psn-1',
    review_status: 'approved',
    approved_at: isoOffset(-10 * 24 * 60),
    model: 'Slim 1TB',
    location: 'Fortaleza/CE',
    description: 'Console principal',
    serial_number: 'SN-1234',
  };
}

test.describe('Resumo de console — RegistrationSummary e ConsoleSummary (proprietário e admin)', () => {
  test('portal do proprietário: estado vazio, resumo RegistrationSummary e mobile 390px sem overflow', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    let returnConsole = false;

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) return route.fulfill({ json: { authenticated: true, user: makeOwnerUser() } });
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/owner/program-terms')) {
        return route.fulfill({
          json: {
            id: 'term-1',
            version: '1.0',
            title: 'Termos do Programa',
            body: 'Intro\n## 1. Regras\nTexto',
            published_at: isoOffset(-30 * 24 * 60),
            sections: ['1. Regras'],
            accepted_at: isoOffset(-29 * 24 * 60),
            is_owner: true,
            is_staff: false,
          },
        });
      }
      if (path.endsWith('/owner/consoles')) {
        return route.fulfill({ json: returnConsole ? [makeOwnerConsole()] : [] });
      }
      if (path.endsWith('/owner/psn-accounts')) {
        return route.fulfill({
          json: [{ id: 'psn-1', label: 'Conta Principal', online_id: 'psn_owner', status: 'linked', agent_id: 'ag-1' }],
        });
      }
      if (path.endsWith('/owner/consoles/con-1/connection-settings')) {
        return route.fulfill({
          json: {
            current: { method: 'remote_play_native', network_route: 'internet_psn', resolution: '720p', fps: 60, bitrate_kbps: 6000, console_identifier: 'PS4-SALA' },
            pending: null,
          },
        });
      }
      if (path.endsWith('/owner/consoles/con-1/games')) {
        return route.fulfill({ json: { assignments: [] } });
      }
      if (path.endsWith('/owner/consoles/con-1/hours')) {
        return route.fulfill({ json: { hours: [], pending: null } });
      }
      if (path.endsWith('/owner/consoles/con-1/availability')) {
        return route.fulfill({ json: { rate_cents: 100, rate_unit: 'minute', min_minutes: 10, max_minutes: 120 } });
      }
      if (path.endsWith('/owner/consoles/con-1/history')) {
        return route.fulfill({ json: [] });
      }
      if (path.startsWith('/api/owner/report')) {
        return route.fulfill({ json: { date_from: dateOffset(-30), date_to: dateOffset(0), consoles: [], rows: [] } });
      }
      return route.fulfill({ json: [] });
    });

    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await expect(page.getByText('Nenhum console cadastrado.')).toBeVisible();

    returnConsole = true;
    await page.reload();
    await expect(page.getByText('PlayStation 4 Sala')).toBeVisible();

    await page.getByRole('button', { name: 'Ações de PlayStation 4 Sala' }).click();
    await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'PlayStation 4 Sala' });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText('Dados do console')).toBeVisible();
    await expect(dialog.getByText('Conexão e uso')).toBeVisible();
    await expect(dialog.getByText('Remote Play (PSN)')).toBeVisible();
    await expect(dialog.getByText('Conta Principal · PSN conectada')).toBeVisible();
    await dialog.getByText('Filas e sessões deste console').click();
    await expect(dialog.getByText('Este console ainda não teve reservas.')).toBeVisible();

    const pageNoOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
    expect(pageNoOverflow).toBe(true);
    const dialogNoOverflow = await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth);
    expect(dialogNoOverflow).toBe(true);
  });

  test('portal do proprietário: erro ao carregar consoles e bloqueio para conta da equipe', async ({ page }) => {
    let staffSession = false;

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) {
        const owner = makeOwnerUser();
        return route.fulfill({
          json: {
            authenticated: true,
            user: staffSession ? { ...owner, roles: ['admin'] } : owner,
          },
        });
      }
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/owner/program-terms')) {
        return route.fulfill({
          json: {
            id: 'term-1',
            version: '1.0',
            title: 'Termos',
            body: '## 1. Regras\nTexto',
            published_at: isoOffset(-30 * 24 * 60),
            sections: ['1. Regras'],
            accepted_at: isoOffset(-29 * 24 * 60),
            is_owner: true,
            is_staff: false,
          },
        });
      }
      if (path.endsWith('/owner/consoles')) {
        return route.fulfill({ status: 500, json: { detail: 'Falha ao consultar consoles.' } });
      }
      if (path.startsWith('/api/owner/report')) {
        return route.fulfill({ json: { date_from: dateOffset(-30), date_to: dateOffset(0), consoles: [], rows: [] } });
      }
      return route.fulfill({ json: [] });
    });

    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await expect(page.getByText('Falha ao consultar consoles.')).toBeVisible();

    staffSession = true;
    await page.reload();
    await expect(page.getByText('Contas da equipe não participam do programa de aluguel. Use uma conta pessoal.')).toBeVisible();
  });

  test('admin consoles: exibe resumo ConsoleSummary e bloqueia usuário sem permissão', async ({ page }) => {
    let denied = false;
    const makeAdminConsoleDetail = () => {
      const validatedAt = isoOffset(-60);
      return {
        id: 'con-1',
        code: 'PS5-01',
        name: 'PS5 Sala 01',
        platform_code: 'PS5',
        status: 'online',
        is_published: true,
        model: 'CFI-1214',
        serial_number: 'SN-99',
        location: 'Rack A',
        description: 'Principal',
        connection: {
          method: 'remote_play_native',
          method_label: 'Remote Play',
          network_route: 'lan',
          connection_status: 'validated',
          agent_id: 'ag-1',
          agent_name: 'Agente-01',
          console_identifier: 'PS5-01',
          internal_host: '192.168.1.50',
          psn_account_id: null,
          resolution: '1080p',
          fps: 60,
          codec: 'h264',
          bitrate_kbps: 8000,
          audio_enabled: true,
          low_latency: true,
          validated_at: validatedAt,
          video_validated_at: validatedAt,
          audio_validated_at: validatedAt,
          control_validated_at: validatedAt,
          heartbeat_validated_at: validatedAt,
        },
        tests: [],
        last_health: null,
        current_assignment: null,
        active_session: null,
        pairing: null,
      };
    };

    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
      if (path.endsWith('/me/session')) {
        const admin = makeAdminUser();
        return route.fulfill({
          json: {
            authenticated: true,
            user: denied
              ? { ...admin, roles: ['operator'], permission_overrides: { 'menu:consoles': false } }
              : admin,
          },
        });
      }
      if (path.endsWith('/features')) return route.fulfill({ json: FEATURES });
      if (path.endsWith('/admin/consoles')) return route.fulfill({ json: [makeAdminConsoleDetail()] });
      if (path.endsWith('/admin/consoles/con-1')) return route.fulfill({ json: makeAdminConsoleDetail() });
      if (path.endsWith('/admin/owner-reviews')) return route.fulfill({ json: [] });
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/consoles');
    await expect(page.getByText('PS5 Sala 01')).toBeVisible();
    await page.getByRole('button', { name: /^Ações de/ }).click(); await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();

    const modal = page.getByRole('dialog', { name: 'PS5 Sala 01' });
    await expect(modal).toBeVisible();
    await expect(modal.getByText('Conexão e transmissão')).toBeVisible();
    await expect(modal.getByText('Disponibilidade e diagnóstico')).toBeVisible();
    await expect(modal.getByText('192.168.1.50')).toBeVisible();
    await expect(modal.getByText('8000 kbps')).toBeVisible();

    denied = true;
    await page.reload();
    await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
  });
});
