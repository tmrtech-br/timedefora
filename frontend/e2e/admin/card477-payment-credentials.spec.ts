import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

type PaymentAccountPayload = {
  account: { nickname: string | null; email_masked: string | null } | null;
  provider: string;
  environment: 'test' | 'live' | null;
  token_configured: boolean;
  webhook_secret_configured: boolean;
  token_source: 'tela' | 'env' | 'nenhuma';
  webhook_source: 'tela' | 'env' | 'nenhuma';
  master_key_configured: boolean;
  updated_at: string | null;
  webhook_url: string;
  last_webhook: string | null;
  payments_live: boolean;
};

const EMPTY_ACCOUNT: PaymentAccountPayload = {
  account: null,
  provider: 'mercadopago',
  environment: 'test',
  token_configured: false,
  webhook_secret_configured: false,
  token_source: 'nenhuma',
  webhook_source: 'nenhuma',
  master_key_configured: true,
  updated_at: null,
  webhook_url: 'https://api.exemplo.com/webhooks/mercadopago',
  last_webhook: null,
  payments_live: false,
};

const CONFIGURED_ACCOUNT: PaymentAccountPayload = {
  account: { nickname: 'Loja Exemplo', email_masked: 'l•••@•••' },
  provider: 'mercadopago',
  environment: 'test',
  token_configured: true,
  webhook_secret_configured: true,
  token_source: 'tela',
  webhook_source: 'tela',
  master_key_configured: true,
  updated_at: '2026-12-18T17:10:00Z',
  webhook_url: 'https://api.exemplo.com/webhooks/mercadopago',
  last_webhook: '2026-12-18T17:32:00Z',
  payments_live: false,
};

async function openPaymentSection(page: Page) {
  await page.goto('/admin/parametros', { waitUntil: 'domcontentloaded' });
  const heading = page.getByRole('button', { name: /Conta de pagamentos e recebimentos/ });
  await expect(heading).toBeVisible({ timeout: 15_000 });
  if ((await heading.getAttribute('aria-expanded')) !== 'true') {
    await heading.click();
  }
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
}

test.describe('Card 477: Credenciais do Mercado Pago em Parâmetros', () => {
  test('Superadmin cadastra e troca credenciais em 2 etapas com motivo e 2FA sem expor segredos', async ({ page }) => {
    assertNotProduction('card477-superadmin-flow');
    const consoleLines: string[] = [];
    page.on('console', (msg) => consoleLines.push(msg.text()));

    let current: PaymentAccountPayload = { ...EMPTY_ACCOUNT };
    const putPayloads: Array<Record<string, unknown>> = [];

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/settings' && method === 'GET') {
        route.fulfill({ json: { values: { payments_live: false, disabled_platforms: [] }, defaults: {}, critical: ['payments_live'] } });
        return true;
      }
      if (path === '/api/admin/platforms' || path === '/api/admin/consoles') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/admin/settings/payment-account/pendencies') {
        route.fulfill({ json: { items: [] } });
        return true;
      }
      if (path === '/api/admin/settings/payment-account' && method === 'GET') {
        route.fulfill({ json: current });
        return true;
      }
      if (path === '/api/admin/settings/payment-account' && method === 'PUT') {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        putPayloads.push(body);
        current = {
          ...CONFIGURED_ACCOUNT,
          environment: body.environment === 'live' ? 'live' : 'test',
          webhook_secret_configured: Boolean(body.webhook_secret) || current.webhook_secret_configured,
          webhook_source: body.webhook_secret ? 'tela' : current.webhook_source,
        };
        route.fulfill({ json: { ok: true } });
        return true;
      }
      return false;
    });

    await openPaymentSection(page);

    // Estado 1: vazio
    await expect(page.getByText('Nenhuma credencial do Mercado Pago está configurada.')).toBeVisible();
    const tokenInput = page.getByLabel(/^Access Token/i);
    const webhookInput = page.getByLabel(/^Assinatura do webhook/i);
    await expect(tokenInput).toHaveAttribute('type', 'password');
    await expect(tokenInput).toHaveAttribute('autocomplete', 'new-password');
    await expect(webhookInput).toHaveAttribute('type', 'password');
    await expect(webhookInput).toHaveAttribute('autocomplete', 'new-password');

    const fakeToken = 'FAKE-LIVE-TOKEN-CARD477-DO-NOT-LEAK';
    const fakeWebhook = 'FAKE-WEBHOOK-SECRET-CARD477-DO-NOT-LEAK';
    const fakeTotp = '482 915';

    // Seleciona ambiente Real e preenche credenciais fictícias
    await page.getByRole('radio', { name: /Real \(produção\)/i }).check();
    await tokenInput.fill(fakeToken);
    await webhookInput.fill(fakeWebhook);
    await page.getByRole('button', { name: /etapa 2 de 2/i }).click();

    // Etapa 2: resumo sem segredos + motivo + 2FA + checkbox
    const confirmBox = page.getByLabel('Etapa 2: Confirmação em duas etapas e motivo');
    await expect(confirmBox).toBeVisible();
    await expect(confirmBox).toContainText('Substituir por novo valor informado (não exibido)');
    await expect(confirmBox).toContainText('Permanece DESLIGADO ao salvar');

    await page.getByLabel(/Motivo da alteração/i).fill('Troca programada das chaves do Mercado Pago para pré-lançamento');
    await page.getByRole('textbox', { name: 'Dígito 1 de 6' }).fill(fakeTotp);
    await confirmBox.getByRole('checkbox').check();
    await page.getByRole('button', { name: 'Confirmar e salvar chaves' }).click();

    await expect.poll(() => putPayloads.length).toBe(1);
    expect(putPayloads[0]).toEqual({
      confirm_pending: false,
      environment: 'live',
      access_token: fakeToken,
      webhook_secret: fakeWebhook,
      totp_code: '482915',
      reason: 'Troca programada das chaves do Mercado Pago para pré-lançamento',
    });

    // Após salvar: mensagem de sucesso, campos limpos, status atualizado e nenhum segredo no DOM/console/storage
    await expect(page.getByRole('status')).toContainText('Credenciais do Mercado Pago salvas com segurança');
    await expect(page.getByText('Loja Exemplo')).toBeVisible();
    await expect(tokenInput).toHaveValue('');
    await expect(webhookInput).toHaveValue('');

    const bodyText = await page.locator('body').innerText();
    expect(bodyText).not.toContain(fakeToken);
    expect(bodyText).not.toContain(fakeWebhook);
    expect(consoleLines.join('\n')).not.toContain(fakeToken);
    expect(consoleLines.join('\n')).not.toContain(fakeWebhook);
    const storageDump = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage } }));
    expect(storageDump).not.toContain(fakeToken);
    expect(storageDump).not.toContain(fakeWebhook);

    // Responsivo sem overflow horizontal no celular
    await page.setViewportSize({ width: 390, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });

  test('Erro de validação e recusa do servidor mantêm credenciais anteriores e não expõem segredos', async ({ page }) => {
    assertNotProduction('card477-error-flow');
    const consoleLines: string[] = [];
    page.on('console', (msg) => consoleLines.push(msg.text()));

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), ({ route, path, method }) => {
      if (path === '/api/admin/settings' && method === 'GET') {
        route.fulfill({ json: { values: { payments_live: false, disabled_platforms: [] }, defaults: {}, critical: ['payments_live'] } });
        return true;
      }
      if (path === '/api/admin/platforms' || path === '/api/admin/consoles') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/admin/settings/payment-account/pendencies') {
        route.fulfill({ json: { items: [] } });
        return true;
      }
      if (path === '/api/admin/settings/payment-account' && method === 'GET') {
        route.fulfill({ json: CONFIGURED_ACCOUNT });
        return true;
      }
      if (path === '/api/admin/settings/payment-account' && method === 'PUT') {
        route.fulfill({
          status: 422,
          json: { code: 'mp_token_invalid', detail: 'Não foi possível validar a credencial no Mercado Pago.' },
        });
        return true;
      }
      return false;
    });

    await openPaymentSection(page);
    const badToken = 'FAKE-BAD-TOKEN-477';
    await page.getByRole('radio', { name: /Real \(produção\)/i }).check();
    await page.getByLabel(/^Access Token/i).fill(badToken);
    await page.getByRole('button', { name: /etapa 2 de 2/i }).click();

    // Validação local (motivo curto + 2FA incompleto + checkbox desmarcado)
    await page.getByLabel(/Motivo da alteração/i).fill('ok');
    await page.getByRole('textbox', { name: 'Dígito 1 de 6' }).fill('110');
    await page.getByRole('button', { name: 'Confirmar e salvar chaves' }).click();
    await expect(page.getByText('Informe um motivo com pelo menos 5 caracteres para a auditoria.')).toBeVisible();
    await expect(page.getByText('Informe o código de 6 dígitos do aplicativo autenticador.')).toBeVisible();
    await expect(page.getByText('Marque a confirmação antes de salvar as chaves.')).toBeVisible();

    // Envia válido localmente e recebe erro 422 do servidor
    await page.getByLabel(/Motivo da alteração/i).fill('Troca autorizada para validação de erro');
    await page.getByRole('textbox', { name: 'Dígito 1 de 6' }).fill('110 204');
    await page.getByLabel('Etapa 2: Confirmação em duas etapas e motivo').getByRole('checkbox').check();
    await page.getByRole('button', { name: 'Confirmar e salvar chaves' }).click();

    await expect(page.getByText('Não foi possível salvar as novas credenciais.')).toBeVisible();
    await expect(page.getByText(/Token recusado na validação com o Mercado Pago/i)).toBeVisible();
    const bodyText = await page.locator('body').innerText();
    expect(bodyText).not.toContain(badToken);
    expect(consoleLines.join('\n')).not.toContain(badToken);
  });

  test('Admin comum vê apenas leitura sem formulário de credenciais', async ({ page }) => {
    assertNotProduction('card477-admin-readonly');
    await installMockApi(page, makeUserSession(['admin']), ({ route, path, method }) => {
      if (path === '/api/admin/settings' && method === 'GET') {
        route.fulfill({ json: { values: { payments_live: false, disabled_platforms: [] }, defaults: {}, critical: ['payments_live'] } });
        return true;
      }
      if (path === '/api/admin/platforms' || path === '/api/admin/consoles') {
        route.fulfill({ json: [] });
        return true;
      }
      if (path === '/api/admin/settings/payment-account/pendencies') {
        route.fulfill({ json: { items: [] } });
        return true;
      }
      if (path === '/api/admin/settings/payment-account' && method === 'GET') {
        route.fulfill({ json: CONFIGURED_ACCOUNT });
        return true;
      }
      return false;
    });

    await openPaymentSection(page);
    await expect(page.getByText('Loja Exemplo')).toBeVisible();
    await expect(page.getByRole('note')).toContainText('Visualização somente leitura');
    await expect(page.getByText('Sem permissão de edição')).toBeVisible();
    await expect(page.locator('input[type="password"]')).toHaveCount(0);
    await expect(page.getByRole('button', { name: /etapa 2 de 2/i })).toHaveCount(0);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
});
