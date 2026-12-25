// Card 503 — A2 (decisão do dono, 23/12): operador comum não vê dinheiro na prévia de manutenção nem nos preços
// dos proprietários. A API deixa de enviar; a tela também esconde enquanto a API antiga ainda envia. API mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

function makeConsole(overrides: Record<string, unknown> = {}) {
  return {
    id: 'con-1',
    code: 'PS5-01',
    name: 'PS5 Sala 01',
    platform_code: 'PS5',
    model: 'Slim',
    serial_number: 'SN-001',
    location: 'Sala 01',
    description: 'Console principal',
    status: 'online',
    is_published: true,
    active_session: false,
    owner_user_id: null,
    owner_onboarding_agent_id: null,
    owner_requested_psn_account_id: null,
    operating_starts_at: null,
    operating_ends_at: null,
    hours: [],
    current_assignments: [],
    current_assignment: null,
    pairing: { status: 'paired', updated_at: '2026-12-01T12:00:00Z' },
    connection: {
      method: 'remote_play_direct',
      method_label: 'Remote Play direto',
      network_route: 'lan',
      discovery_mode: 'manual',
      internal_host: '192.168.1.50',
      public_host: null,
      public_port: null,
      console_identifier: 'PS5-01',
      agent_id: 'agent-1',
      agent_name: 'Agente Sala 01',
      psn_account_id: null,
      psn_device_uid: null,
      resolution: '1080p',
      fps: 60,
      codec: 'h264',
      bitrate_kbps: 8000,
      audio_enabled: true,
      low_latency: true,
      capture_device_id: null,
      control_adapter_id: null,
      video_encoder: null,
      capture_color_space: null,
      connection_status: 'online',
      validated_at: '2026-12-01T12:00:00Z',
      video_validated_at: '2026-12-01T12:00:00Z',
      audio_validated_at: '2026-12-01T12:00:00Z',
      control_validated_at: '2026-12-01T12:00:00Z',
      heartbeat_validated_at: '2026-12-01T12:00:00Z',
      version: 1,
    },
    tests: [],
    method_history: [],
    last_health: null,
    ...overrides,
  };
}

const preview = [{ code: 'TDF-777', starts_at: '2026-12-30T15:00:00-03:00', refund_cents: 3600 }];
const hiddenPreview = [{ code: 'TDF-777', starts_at: '2026-12-30T15:00:00-03:00' }];
const rate = { console_id: 'c1', console_name: 'Sala do parceiro', owner_username: 'parceiro', paused: false, min_minutes: 10, max_minutes: 60 };
const full = { per_minute_cents: 50, general_active: true, rates: [{ ...rate, rate_unit: 'minute', rate_cents: 123 }] };
const hidden = { general_active: true, rates: [rate] };

async function open(page: Page, url: string, roles: string[], data: Record<string, unknown>) {
  await installMockApi(page, makeUserSession(roles), async ({ route, path }) => {
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key] });
    return true;
  });
  await page.goto(url);
}

const cases = [
  ['operador, API nova', ['operator'], hiddenPreview, hidden, false],
  ['operador, API antiga', ['operator'], preview, full, false],
  ['administrador', ['admin'], preview, full, true],
] as const;

for (const [who, roles, affected, rates, sees] of cases) {
  test(`A2 preços (${who})`, async ({ page }) => {
    await open(page, '/admin/precos', [...roles], { '/admin/packages/owner-rates': rates, '/admin/packages': [], '/admin/coupons': [] });
    const card = page.getByRole('region', { name: 'Qual preço vale' });
    await expect(card).toContainText('vale o preço geral');
    await expect(card.getByRole('cell', { name: 'Sala do parceiro' })).toBeVisible();
    await expect(card.getByText(/R\$/)).toHaveCount(sees ? 2 : 0);
    await expect(card.getByText(/Sem preço/)).toHaveCount(0);
  });

  test(`A2 manutenção (${who})`, async ({ page }) => {
    await open(page, '/admin/consoles', [...roles], { '/maintenance-preview': affected, '/admin/consoles/con-1': makeConsole(), '/admin/consoles': [makeConsole()] });
    await page.getByRole('button', { name: 'Ações de PS5 Sala 01' }).click();
    await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
    await page.getByRole('button', { name: /Manutenção \/ status/ }).click();
    await page.getByLabel('Justificativa').fill('troca de cabo');
    await page.getByRole('button', { name: 'Manutenção + reembolsar afetados' }).click();
    const dialog = page.getByRole('dialog', { name: 'Manutenção com reembolso?' });
    await expect(dialog).toContainText('TDF-777');
    await expect(dialog.getByText(/R\$\s36,00/)).toHaveCount(sees ? 1 : 0);
    await expect(dialog).not.toContainText('Sem pagamento aprovado');
  });
}

// Admin com o Financeiro desabilitado: a tela esconde o que é dinheiro, mesmo enquanto a API antiga ainda envia.
const coupon = { id: 'cp-1', code: 'DEZ', description: '', discount_type: 'fixed', discount_value: 500, max_redemptions: null, per_user_limit: 1, min_minutes: null, game_id: null, valid_from: null, valid_until: null, active: true, used: 0, pending: 0, state: 'active' };
const pack = { id: 'pk-1', name: 'Meia hora', minutes: 30, price_cents: 1500, active: true };
const session = (overrides: Record<string, boolean>, roles: string[] = ['admin']) => makeUserSession(roles, { permission_overrides: overrides });

for (const [who, roles, overrides, sees] of [
  ['admin com Financeiro', ['admin'], {}, true],
  ['admin sem Financeiro', ['admin'], { 'menu:financeiro': false }, false],
  ['superadmin sem Financeiro', ['superadmin'], { 'menu:financeiro': false }, true],
] as const) {
  test(`A2 pacotes, cupons e menu (${who})`, async ({ page }) => {
    await installMockApi(page, session(overrides, [...roles]), async ({ route, path }) => {
      const data: Record<string, unknown> = { '/admin/packages/owner-rates': sees ? full : hidden, '/admin/packages': [pack], '/admin/coupons': [coupon] };
      const key = Object.keys(data).find((k) => path.endsWith(k));
      if (!key) return false;
      await route.fulfill({ json: data[key] });
      return true;
    });
    await page.goto('/admin/precos');
    await expect(page.getByRole('cell', { name: 'Meia hora', exact: true })).toBeVisible();
    await expect(page.getByRole('cell', { name: 'DEZ', exact: true })).toBeVisible();
    await expect(page.getByRole('columnheader', { name: 'Preço', exact: true })).toHaveCount(sees ? 1 : 0);
    await expect(page.getByRole('columnheader', { name: 'Desconto' })).toHaveCount(sees ? 1 : 0);
    await expect(page.getByRole('button', { name: 'Financeiro', exact: true })).toHaveCount(sees ? 1 : 0);
    await page.goto('/admin/repasses');
    if (!sees) await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
    else {
      await expect(page.getByRole('heading', { name: 'Repasses a proprietários' })).toBeVisible();
      await expect(page.getByText('Você não tem acesso a esta seção.')).toHaveCount(0);
    }
  });
}

// Aprovação: sem o Financeiro a tarifa existe, mas o valor fica oculto (nunca "Sem tarifa").
const review = { id: 'rev-1', code: 'PS5-09', name: 'Sala do parceiro', model: null, location: null, description: null, is_published: true, platform_code: 'PS5', status: 'submitted', notes: null, submitted_at: '2026-12-20T10:00:00Z', approved_at: '2026-12-01T10:00:00Z', pending: {}, agent_id: null, agent_name: null, owner_username: 'parceiro', owner_email: 'parceiro@teste.local', owner_name: 'Parceiro', psn_label: null, psn_online_id: null, psn_status: null, current_method: null, current_route: null, current_resolution: null, current_fps: null, current_bitrate: null, validated_at: null, hours: [], windows: [], cloud_binding: null, min_minutes: 10, max_minutes: 60, paused: false };

test('A2 aprovação (admin sem Financeiro): valor oculto', async ({ page }) => {
  await installMockApi(page, session({ 'menu:financeiro': false }), async ({ route, path }) => {
    const data: Record<string, unknown> = { '/admin/owner-reviews': [review], '/admin/owner-reviews/detections': [], '/admin/owner-reviews/game-changes': [], '/admin/owner-reviews/agent-pending': { consoles: [], released_agents: 0 }, '/admin/agents': [] };
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key] });
    return true;
  });
  await page.goto('/admin/aprovacoes?console=rev-1');
  await expect(page.getByText(/Valor oculto · 10 a 60 min/).first()).toBeVisible();
  await expect(page.getByText('Sem tarifa')).toHaveCount(0);
});
