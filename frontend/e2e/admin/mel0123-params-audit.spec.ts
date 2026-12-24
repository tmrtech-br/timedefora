import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  admin_only: { email: string };
  superadmin: { email: string };
};

function makeAdminSettingsPayload(psappEnabled: boolean) {
  return {
    values: {
      psapp_link_enabled: psappEnabled,
      sales_paused: false,
      queue_mode_enabled: true,
      scheduled_mode_enabled: true,
      coupons_enabled: true,
      signup_enabled: true,
      google_login_enabled: true,
      keyboard_mouse_enabled: true,
      controls_menu_enabled: true,
      public_streams_enabled: false,
      support_tickets_enabled: true,
      card_payments_enabled: false,
      ai_incident_analysis_enabled: true,
      share_button_enabled: false,
      console_standby_enabled: true,
      keep_awake_for_next_enabled: true,
      prewake_enabled: false,
      catalog_ratings_enabled: true,
      game_image_rights_enabled: false,
      owner_sale_email_enabled: true,
      disabled_platforms: [],
    },
    defaults: {},
    critical: ['psapp_link_enabled'],
    psapp_unlinked_ps5: 2,
    psapp_unlinked_reservations: 3,
  };
}

test.describe('[MEL-0123] Parâmetros críticos, permissão superadmin e auditoria @admin @prioridade', () => {
  test.skip(isProductionTarget(), 'Não executar mutações de parâmetros em produção.');

  test('[MEL-0123][CT-01][UI-MOCK] Admin comum não altera psapp_link_enabled; superadmin confirma impacto e envia razão', async ({
    page,
  }) => {
    assertNotProduction('mel0123-params-ui-admin');
    const adminPutCalls: string[] = [];

    await installMockApi(page, makeUserSession(['admin']), ({ route, path, method }) => {
      if (path === '/api/admin/settings' && method === 'GET') {
        route.fulfill({ json: makeAdminSettingsPayload(false) });
        return true;
      }
      if (path.startsWith('/api/admin/settings/') && method === 'PUT') {
        adminPutCalls.push(path);
        route.fulfill({ status: 403, json: { detail: 'Somente superadministrador.' } });
        return true;
      }
      if (path === '/api/admin/platforms') {
        route.fulfill({ json: [{ code: 'PS5', name: 'PlayStation 5', family: 'playstation' }] });
        return true;
      }
      if (path === '/api/admin/consoles') {
        route.fulfill({ json: [{ id: 'c1', platform_code: 'PS5' }] });
        return true;
      }
      return false;
    });

    await page.goto('/admin/parametros', { waitUntil: 'domcontentloaded' });
    await page.getByPlaceholder('Nome ou descrição').fill('PlayStation App');
    await expect(page.getByText('Vínculo do PlayStation App')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('crítico', { exact: true }).first()).toBeVisible();

    const adminToggle = page
      .getByRole('switch', { name: /Vínculo do PlayStation App/i })
      .first();
    await adminToggle.click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.getByRole('button', { name: /^Confirmar$/i }).click();
    await expect.poll(() => adminPutCalls.length).toBe(1);
    await expect(page.getByText(/Somente superadministrador/i).first()).toBeVisible();
  });

  test('[MEL-0123][CT-02][UI-MOCK] Superadmin vê impacto em consoles/reservas ao ativar vínculo PS App e verifica auditoria', async ({
    page,
  }) => {
    assertNotProduction('mel0123-params-audit-superadmin');

    const settingsPutPayloads: Array<Record<string, unknown>> = [];
    let psappEnabled = false;

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/settings' && method === 'GET') {
        route.fulfill({ json: makeAdminSettingsPayload(psappEnabled) });
        return true;
      }
      if (path === '/api/admin/settings/psapp_link_enabled' && method === 'PUT') {
        const body = route.request().postDataJSON() as { value?: unknown; reason?: string };
        settingsPutPayloads.push(body);
        if (typeof body.value === 'boolean') {
          psappEnabled = body.value;
        }
        route.fulfill({ json: { ok: true } });
        return true;
      }
      if (path === '/api/admin/platforms') {
        route.fulfill({ json: [{ code: 'PS5', name: 'PlayStation 5', family: 'playstation' }] });
        return true;
      }
      if (path === '/api/admin/consoles') {
        route.fulfill({ json: [{ id: 'c1', platform_code: 'PS5' }, { id: 'c2', platform_code: 'PS5' }] });
        return true;
      }
      if (path.startsWith('/api/admin/audit')) {
        route.fulfill({
          json: [
            {
              id: 'aud-1',
              occurred_at: '2026-12-09T12:05:00Z',
              source: 'app',
              action: 'UPDATE',
              table_name: 'global_settings',
              record_id: 'psapp_link_enabled',
              actor_username: 'usuario_qa',
              changed_fields: ['psapp_link_enabled'],
              reason: 'Ativacao QA',
              old_data: { psapp_link_enabled: false },
              new_data: { psapp_link_enabled: true },
              details: {},
            },
          ],
        });
        return true;
      }
      return false;
    });

    await page.goto('/admin/parametros', { waitUntil: 'domcontentloaded' });
    await page.getByPlaceholder('Nome ou descrição').fill('PlayStation App');
    await expect(page.getByText('Vínculo do PlayStation App')).toBeVisible({ timeout: 15_000 });

    const toggle = page
      .getByRole('switch', { name: /Vínculo do PlayStation App/i })
      .or(page.getByRole('checkbox', { name: /Vínculo do PlayStation App/i }))
      .first();
    await toggle.click();

    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('2 consoles PS5 publicados ainda não têm o vínculo');
    await expect(dialog).toContainText('3 reservas já feitas em consoles sem vínculo vão falhar');

    await dialog.getByRole('button', { name: /Confirmar|Salvar/i }).first().click();
    await expect.poll(() => settingsPutPayloads.length).toBe(1);
    expect(settingsPutPayloads[0]).toMatchObject({ value: true });

    await page.goto('/admin/auditoria', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 15_000 });
    // A auditoria mostra o rótulo amigável do campo alterado.
    await expect(page.getByText('psapp link enabled: não → sim')).toBeVisible();
  });

  test('[MEL-0123][CT-03][REAL] Backend bloqueia admin comum (403) e superadmin sem MFA (403), e audita alteração via superadmin+MFA', async ({
    request,
  }) => {
    test.skip(process.env.E2E_ALLOW_WRITE !== '1', 'Exige backend descartável real (E2E_ALLOW_WRITE=1).');
    const qa = await createQaBackendContext(request, 'mel0123-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const adminOnly = qa.newClient();
    await adminOnly.loginWithMfa(seed.admin_only.email, seed.password, qa.databaseUrl);
    const adminPut = await adminOnly.put('/admin/settings/psapp_link_enabled', { value: true, reason: 'Admin comum' });
    expect(adminPut.status()).toBe(403);

    const superNoMfa = qa.newClient();
    await superNoMfa.login(seed.superadmin.email, seed.password);
    const noMfaPut = await superNoMfa.put('/admin/settings/psapp_link_enabled', { value: true, reason: 'Sem MFA' });
    expect(noMfaPut.status()).toBe(403);

    const superMfa = qa.newClient();
    await superMfa.loginWithMfa(seed.superadmin.email, seed.password, qa.databaseUrl);
    const okPut = await superMfa.put('/admin/settings/psapp_link_enabled', {
      value: true,
      reason: 'Ativação controlada QA MEL-0123',
    });
    expect(okPut.status(), `Superadmin MFA falhou: ${await okPut.text()}`).toBe(200);

    const auditRes = await superMfa.get('/admin/audit');
    expect(auditRes.status()).toBe(200);
    const logs = (await auditRes.json()) as Array<{ record_id?: string; action?: string; reason?: string }>;
    expect(logs.some((l) => l.record_id === 'psapp_link_enabled' && l.reason?.includes('MEL-0123'))).toBe(true);
  });
});
