import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const CONSOLE_ID = '11111111-1111-1111-1111-111111111111';
const NOTICE = 'Este console é só para aluguel nos horários vendidos. Não use o console nesses horários.';

async function mockOwnerPortal(page: Page) {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'owner-1',
            roles: ['owner'],
            username: 'DonoTeste',
            email: 'dono@example.test',
            email_verified: true,
            admin_mfa_required: false,
          },
        },
      });
    }
    if (path === '/api/owner/program-terms') {
      return route.fulfill({
        json: {
          id: 'terms-1',
          version: '1',
          title: 'Termos',
          body: 'Termos de uso',
          accepted_at: '2026-11-01T00:00:00Z',
          is_owner: true,
          is_staff: false,
        },
      });
    }
    if (path === '/api/owner/consoles') {
      return route.fulfill({
        json: [{
          id: CONSOLE_ID,
          code: 'PS4-DONO-01',
          name: 'PS4 Sala',
          status: 'unconfigured',
          is_published: false,
          platform_code: 'PS4',
          model: 'Slim',
          location: 'Sala',
          description: '',
          serial_number: null,
          agent_id: null,
          psn_account_id: null,
          owner_requested_psn_account_id: null,
          review_status: 'draft',
          review_notes: '',
          submitted_at: null,
          reviewed_at: null,
          approved_at: null,
          pending: {},
        }],
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/review`) {
      return route.fulfill({
        json: {
          status: 'draft',
          missing: [],
          setup: { connection: true, psn: true, games: true, price: true, availability: false },
        },
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/hours`) {
      return route.fulfill({ json: { hours: [], pending: null } });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/games`) {
      return route.fulfill({ json: { games: [], assignments: [], drafts: [], owned_games: [] } });
    }
    return route.fulfill({ status: 200, json: [] });
  });
}

async function expectNoticeVisibleWithoutOverflow(page: Page, viewportWidth: number) {
  const notice = page.getByText(NOTICE, { exact: true });
  await expect(notice).toBeVisible();

  const alert = page.locator('.alert', { hasText: NOTICE });
  await expect(alert).toHaveCount(1);
  await expect(alert.locator('a, button')).toHaveCount(0);

  const box = await alert.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.width).toBeGreaterThan(0);
  expect(box!.height).toBeGreaterThan(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(viewportWidth + 1);
}

for (const viewport of [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile', width: 390, height: 844 },
]) {
  test(`aviso de console exclusivo para aluguel aparece no cadastro e não na tela de horários (${viewport.name})`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await mockOwnerPortal(page);

    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await continueOwnerRegistration(page);

    const tabs = page.getByRole('navigation', { name: viewport.width < 901 ? 'Progresso do cadastro' : 'Etapas do cadastro' });

    await tabs.getByRole('button', { name: 'Dados do console' }).click();
    await expect(page.getByRole('heading', { name: '1. Dados do console' })).toBeVisible();
    await expectNoticeVisibleWithoutOverflow(page, viewport.width);

    await tabs.getByRole('button', { name: 'Disponibilidade' }).click();
    await expect(page.getByRole('heading', { name: 'Dias e horários disponíveis' })).toBeVisible();
    await expect(page.getByText(NOTICE)).toHaveCount(0);
  });
}

test('aviso não aparece fora do portal do proprietário', async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'cust-1',
            roles: ['customer'],
            username: 'ClienteTeste',
            email: 'cliente@example.test',
            email_verified: true,
          },
        },
      });
    }
    if (path === '/api/catalog/home') {
      return route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: null,
          featured_games: [],
          live_queue: null,
        },
      });
    }
    return route.fulfill({ status: 200, json: [] });
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Jogos em destaque' })).toBeVisible();
  await expect(page.getByText(NOTICE)).toHaveCount(0);
});

test('termos do proprietário exigem check de uso exclusivo para aluguel sem alterar cláusulas nem payload', async ({ page }) => {
  let enrollPayload: Record<string, unknown> | null = null;
  let enrolled = false;

  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'user-1',
            roles: enrolled ? ['owner'] : ['client'],
            username: 'CandidatoDono',
            email: 'candidato@example.test',
            email_verified: true,
            admin_mfa_required: false,
          },
        },
      });
    }
    if (path === '/api/owner/program-terms') {
      return route.fulfill({
        json: {
          id: 'terms-1',
          version: '1.0',
          title: 'Termos do Proprietário - Aluguel de Console',
          body: 'Introdução.\n\n## 1. Primeira cláusula\nTexto da primeira cláusula.\n\n## 2. Conta PSN\nRisco de banimento.',
          published_at: '2026-11-01T00:00:00Z',
          sections: ['1. Primeira cláusula', '2. Conta PSN'],
          accepted_at: enrolled ? '2026-12-03T10:00:00Z' : null,
          is_owner: enrolled,
          is_staff: false,
        },
      });
    }
    if (path === '/api/owner/self-enroll') {
      enrollPayload = route.request().postDataJSON() as Record<string, unknown>;
      enrolled = true;
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ status: 200, json: [] });
  });

  await payoutReady(page);
  await page.goto('/proprietario');
  await expect(page.getByRole('heading', { name: 'Termos do Proprietário - Aluguel de Console' })).toBeVisible();

  const clause1 = page.getByRole('switch', { name: 'Li e aceito esta cláusula' });
  const clause2 = page.getByRole('switch', { name: 'Li, entendi o risco de perder a conta PSN e aceito esta cláusula' });
  const noticeSwitch = page.getByRole('switch', { name: NOTICE });
  const passwordInput = page.locator('input[autocomplete="current-password"]');
  const submitButton = page.getByRole('button', { name: 'Aceitar e liberar o portal' });

  await expect(noticeSwitch).toBeVisible();
  await expect(noticeSwitch).not.toBeChecked();
  await expect(passwordInput).toBeDisabled();
  await expect(submitButton).toBeDisabled();
  await expect(page.getByText('Aceite as 2 cláusula(s) restante(s) e confirme o aviso de uso exclusivo para aluguel para continuar.')).toBeVisible();

  await clause1.click();
  await clause2.click();
  await expect(page.getByRole('status', { name: '2 de 2 cláusulas aceitas' })).toBeVisible();
  await expect(passwordInput).toBeDisabled();
  await expect(submitButton).toBeDisabled();
  await expect(page.getByText('Confirme o aviso de uso exclusivo para aluguel para continuar.')).toBeVisible();

  await noticeSwitch.click();
  await expect(noticeSwitch).toBeChecked();
  await expect(page.getByRole('status', { name: '2 de 2 cláusulas aceitas' })).toBeVisible();
  await expect(passwordInput).toBeEnabled();
  await expect(page.getByText('Digite a senha da sua conta para registrar o aceite eletrônico (data, hora e IP ficam guardados).')).toBeVisible();

  await passwordInput.fill('MinhaSenha123!');
  await expect(submitButton).toBeEnabled();
  await submitButton.click();

  await expect.poll(() => enrollPayload).toEqual({
    policy_version_id: 'terms-1',
    accepted_sections: [0, 1],
    password: 'MinhaSenha123!',
  });
});
