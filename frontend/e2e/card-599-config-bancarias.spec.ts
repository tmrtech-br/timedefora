import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const CAPTURES_DIR = process.env.CARD599_CAPTURES_DIR || '';

async function maybeShot(page: Page, name: string) {
  if (!CAPTURES_DIR) return;
  fs.mkdirSync(CAPTURES_DIR, { recursive: true });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(CAPTURES_DIR, name), fullPage: true, animations: 'disabled' });
}

const TERMS_ACCEPTED = {
  id: 't1',
  version: '1.0',
  title: 'Termos do Streamer',
  text_hash: 'a'.repeat(64),
  body: 'Texto.',
  accepted_at: '2026-12-20T12:00:00Z',
};

const STRIPE_DETAILS = {
  has_account: true,
  status: 'active',
  name: 'Maria Souza',
  email: 'ma***@exemplo.com',
  created_at: '2026-12-10T14:30:00Z',
  activated_at: '2026-12-12T16:00:00Z',
  bank: { name: 'Banco de Teste', last4: '6789' },
  next_payout_at: '2027-01-04T13:00:00Z',
  stripe_failed: false,
};

test('Card 599: proprietário puro vê só cartão de aluguel com chave mascarada fechada e sem cartão streamer', async ({ page }) => {
  await installMockApi(
    page,
    makeUserSession(['client', 'owner'], { is_streamer: false, mfa_enabled: true, mfa_verified: true }),
    async ({ route, path: api }) => {
      if (api === '/api/owner/program-terms') {
        await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
        return true;
      }
      if (api === '/api/owner/consoles' || api === '/api/owner/psn-accounts' || api === '/api/owner/payouts') {
        await route.fulfill({ json: [] });
        return true;
      }
      if (api === '/api/owner/payout-destination') {
        await route.fulfill({ json: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' } });
        return true;
      }
      if (api === '/api/me/stripe-account') {
        await route.fulfill({ json: { enabled: true, status: 'pending' } });
        return true;
      }
      return false;
    },
  );

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario#recebimento');

  const ownerBtn = page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ });
  await expect(ownerBtn).toBeVisible();
  await expect(ownerBtn).toHaveAttribute('aria-expanded', 'false');
  await expect(ownerBtn).toContainText('Chave: ••••09');

  await expect(page.getByRole('button', { name: /^Pix para receber comissões de cupons/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Usar a mesma chave Pix para os dois' })).toHaveCount(0);

  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await maybeShot(page, 'proprietario-puro-1280.png');

  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await maybeShot(page, 'proprietario-puro-390.png');
});

test('Card 599: dual (chaves diferentes, aviso informativo, mesma chave respeitando MFA e 7 linhas com ícone no Stripe)', async ({ page }) => {
  let ownerRawKey = '12345678909';
  let streamerRawKey = '98765432145';
  let ownerPix = { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' };
  let streamerPix = {
    has_pix: true,
    pix_masked: '••••45',
    pix_key_type: 'cpf',
    updated_at: '2026-12-25T12:00:00Z',
    same_as_owner_pix: false as boolean | null,
  };
  const putOrder: string[] = [];

  await installMockApi(
    page,
    makeUserSession(['client', 'owner'], { is_streamer: true, has_password: true, mfa_enabled: true, mfa_verified: true }),
    async ({ route, path: api, method }) => {
      if (api === '/api/owner/program-terms') {
        await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
        return true;
      }
      if (api === '/api/owner/consoles' || api === '/api/owner/psn-accounts' || api === '/api/owner/payouts') {
        await route.fulfill({ json: [] });
        return true;
      }
      if (api === '/api/streamer/access') {
        await route.fulfill({
          json: {
            linked: true,
            name: 'Maria Souza',
            status: 'active',
            owner_authorized: true,
            is_owner: true,
            has_pix: streamerPix.has_pix,
            pix_masked: streamerPix.pix_masked,
            pix_key_type: streamerPix.pix_key_type,
            same_as_owner_pix: streamerPix.same_as_owner_pix,
            terms: TERMS_ACCEPTED,
          },
        });
        return true;
      }
      if (api === '/api/owner/payout-destination') {
        if (method === 'PUT') {
          putOrder.push('owner');
          const body = route.request().postDataJSON() as { pix_key: string };
          ownerRawKey = body.pix_key;
          ownerPix = { kind: 'pix', masked: `••••${body.pix_key.slice(-2)}`, updated_at: '2026-12-30T05:00:00Z' };
          streamerPix = { ...streamerPix, same_as_owner_pix: streamerRawKey === ownerRawKey };
          await route.fulfill({ json: ownerPix });
          return true;
        }
        await route.fulfill({ json: ownerPix });
        return true;
      }
      if (api === '/api/streamer/pix') {
        if (method === 'PUT') {
          putOrder.push('streamer');
          const body = route.request().postDataJSON() as { pix_key: string; pix_key_type: string };
          streamerRawKey = body.pix_key;
          streamerPix = {
            has_pix: true,
            pix_masked: `••••${body.pix_key.slice(-2)}`,
            pix_key_type: body.pix_key_type,
            updated_at: '2026-12-30T05:00:00Z',
            same_as_owner_pix: streamerRawKey === ownerRawKey,
          };
          await route.fulfill({ json: streamerPix });
          return true;
        }
        await route.fulfill({ json: streamerPix });
        return true;
      }
      if (api === '/api/me/stripe-account') {
        await route.fulfill({ json: { enabled: true, status: 'active' } });
        return true;
      }
      if (api === '/api/me/stripe-account/details') {
        await route.fulfill({ json: STRIPE_DETAILS });
        return true;
      }
      return false;
    },
  );

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario#recebimento');

  // 1) Cartões fechados com nomes novos e chaves mascaradas diferentes + aviso informativo.
  const ownerBtn = page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ });
  const streamerBtn = page.getByRole('button', { name: /^Pix para receber comissões de cupons \(streamer\)/ });
  const stripeBtn = page.getByRole('button', { name: /^Conta Stripe de teste/ });
  const sameBtn = page.getByRole('button', { name: 'Usar a mesma chave Pix para os dois' });

  await expect(ownerBtn).toContainText('Chave: ••••09');
  await expect(streamerBtn).toContainText('Chave: ••••45 (CPF)');
  await expect(streamerBtn).not.toContainText('Mesma chave do aluguel');
  await expect(page.getByText(/Tudo pronto: chave Pix ativa/)).toHaveCount(0);
  await expect(page.getByText(/Para publicar, mantenha uma chave Pix válida/)).toHaveCount(0);
  await expect(page.getByText(/Seus repasses ficam no fim do Resumo/)).toHaveCount(0);
  const diffNotice = page.getByText(/Você usa destinos diferentes: Pix do aluguel \(••••09\), Pix de cupons \(••••45\)/);
  await expect(diffNotice).toBeVisible();
  await expect(page.getByText(/cada recebimento usa o seu próprio destino/i)).toBeVisible();
  await expect(sameBtn).toBeVisible();
  const extratoBtn = page.getByRole('button', { name: /^Extrato Stripe de teste/ });
  const [sameBox, ownerBox, extratoBox, noticeBox] = [
    (await sameBtn.boundingBox())!,
    (await ownerBtn.boundingBox())!,
    (await extratoBtn.boundingBox())!,
    (await diffNotice.boundingBox())!,
  ];
  expect(sameBox.y + sameBox.height).toBeLessThanOrEqual(ownerBox.y + 1);
  expect(noticeBox.y).toBeGreaterThanOrEqual(extratoBox.y + extratoBox.height - 1);

  // 1b) Os dois cartões Pix compartilham o mesmo layout (bloco de metadados com ícones + Segurança da chave Pix + Alterar chave Pix).
  await ownerBtn.click();
  const ownerPanel = page.locator('#pix-painel');
  await expect(ownerPanel).toContainText('Segurança da chave Pix');
  await expect(ownerPanel).toContainText('Repasse por Pix');
  await expect(ownerPanel).toContainText('Chave Pix sempre obrigatória');
  await expect(ownerPanel.locator('dt svg')).toHaveCount(3);
  await expect(ownerPanel.getByRole('button', { name: 'Alterar chave Pix' })).toBeVisible();
  await streamerBtn.click();
  const streamerPanel = page.locator('#streamer-pix-painel');
  await expect(streamerPanel).toContainText('Segurança da chave Pix');
  await expect(streamerPanel.locator('dt svg')).toHaveCount(3);
  await expect(streamerPanel.getByRole('button', { name: 'Alterar chave Pix' })).toBeVisible();
  await streamerBtn.click();

  for (const [width, height] of [[1440, 900], [1280, 900], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `dual-fechado-diferentes-${width}.png`);
  }

  // 2) Abrir Conta Stripe de teste > Dados do cadastro no Stripe: 7 linhas próprias com ícone em cada linha.
  await page.setViewportSize({ width: 1280, height: 900 });
  await stripeBtn.click();
  const detailsList = page.getByLabel('Dados do cadastro no Stripe');
  await expect(detailsList).toBeVisible();

  const expectedLabels = [
    'Nome',
    'E-mail',
    'Situação',
    'Conta criada em',
    'Conta ativa desde',
    'Banco',
    'Próximo repasse previsto',
  ];
  const rows = detailsList.locator('> div');
  await expect(rows).toHaveCount(7);

  let prevY = -1;
  for (let i = 0; i < expectedLabels.length; i += 1) {
    const row = rows.nth(i);
    await expect(row.locator('dt')).toContainText(expectedLabels[i]);
    const iconBox = await row.locator('dt svg').boundingBox();
    const labelBox = await row.locator('dt span').boundingBox();
    const rowBox = await row.boundingBox();
    expect(iconBox, `ícone ausente em ${expectedLabels[i]}`).not.toBeNull();
    expect(labelBox, `rótulo ausente em ${expectedLabels[i]}`).not.toBeNull();
    expect(rowBox, `linha ausente em ${expectedLabels[i]}`).not.toBeNull();
    expect(iconBox!.x).toBeLessThan(labelBox!.x);
    expect(rowBox!.y).toBeGreaterThan(prevY);
    prevY = rowBox!.y;
  }

  // Aviso informativo incorpora o banco carregado do Stripe.
  await expect(page.getByText(/Banco de Teste, final \*\*\*\*6789/).first()).toBeVisible();

  for (const [width, height] of [[1440, 900], [1280, 900], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `stripe-dados-${width}.png`);
  }

  // Fecha Stripe antes de testar o botão "Usar a mesma chave para os dois".
  await page.setViewportSize({ width: 1280, height: 900 });
  await stripeBtn.click();

  // 3) Botão "Usar a mesma chave Pix para os dois" -> abre modal, preenche e salva nos dois cadastros.
  await sameBtn.click();
  const dialog = page.getByRole('dialog', { name: 'Usar a mesma chave Pix para os dois' });
  await expect(dialog).toBeVisible();
  await maybeShot(page, 'same-pix-modal-1280.png');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await maybeShot(page, 'same-pix-modal-390.png');

  await page.setViewportSize({ width: 1280, height: 900 });
  await dialog.getByLabel(/^Tipo de chave Pix/).selectOption('email');
  await dialog.getByLabel(/^Chave Pix/).fill('maria@exemplo.com');
  await dialog.getByLabel(/^Senha atual/).fill('SenhaForte123');
  await dialog.getByRole('button', { name: 'Salvar nos dois cadastros' }).click();

  await expect(dialog).toHaveCount(0);
  expect(putOrder).toEqual(['streamer', 'owner']);

  // Depois de salvar a mesma chave: cartão streamer fechado mostra "Mesma chave do aluguel".
  await expect(ownerBtn).toContainText('Chave: ••••om');
  await expect(streamerBtn).toContainText('••••om (E-mail) · Mesma chave do aluguel');

  for (const [width, height] of [[1440, 900], [1280, 900], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `dual-fechado-mesma-chave-${width}.png`);
  }
});

test('Card 599: "Usar a mesma chave para os dois" respeita MFA não confirmado', async ({ page }) => {
  await installMockApi(
    page,
    makeUserSession(['client', 'owner'], { is_streamer: true, has_password: true, mfa_enabled: true, mfa_verified: false }),
    async ({ route, path: api }) => {
      if (api === '/api/owner/program-terms') {
        await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
        return true;
      }
      if (api === '/api/owner/consoles' || api === '/api/owner/psn-accounts' || api === '/api/owner/payouts') {
        await route.fulfill({ json: [] });
        return true;
      }
      if (api === '/api/streamer/access') {
        await route.fulfill({
          json: {
            linked: true,
            name: 'Maria MFA',
            status: 'active',
            owner_authorized: true,
            is_owner: true,
            has_pix: true,
            pix_masked: '••••45',
            pix_key_type: 'cpf',
            terms: TERMS_ACCEPTED,
          },
        });
        return true;
      }
      if (api === '/api/owner/payout-destination') {
        await route.fulfill({ json: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' } });
        return true;
      }
      if (api === '/api/streamer/pix') {
        await route.fulfill({ json: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: '2026-12-25T12:00:00Z' } });
        return true;
      }
      if (api === '/api/me/stripe-account') {
        await route.fulfill({ json: { enabled: false, status: null } });
        return true;
      }
      return false;
    },
  );

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario#recebimento');
  await page.getByRole('button', { name: 'Usar a mesma chave Pix para os dois' }).click();
  const dialog = page.getByRole('dialog', { name: 'Usar a mesma chave Pix para os dois' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Confirmar segundo fator' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Salvar nos dois cadastros' })).toHaveCount(0);
});

test('Card 599: falha parcial com recarga 5xx/rede mantém diálogo aberto, preserva mensagem e permite tentar de novo', async ({ page }) => {
  let ownerRawKey = '12345678909';
  let streamerRawKey = '98765432145';
  let ownerPix = { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' };
  let streamerPix = {
    has_pix: true,
    pix_masked: '••••45',
    pix_key_type: 'cpf',
    updated_at: '2026-12-25T12:00:00Z',
    same_as_owner_pix: false as boolean | null,
  };
  let outage = false;
  const putOrder: string[] = [];

  await installMockApi(
    page,
    makeUserSession(['client', 'owner'], { is_streamer: true, has_password: true, mfa_enabled: true, mfa_verified: true }),
    async ({ route, path: api, method }) => {
      if (api === '/api/owner/program-terms') {
        await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
        return true;
      }
      if (api === '/api/owner/consoles' || api === '/api/owner/psn-accounts' || api === '/api/owner/payouts') {
        await route.fulfill({ json: [] });
        return true;
      }
      if (api === '/api/streamer/access') {
        await route.fulfill({
          json: {
            linked: true,
            name: 'Maria Souza',
            status: 'active',
            owner_authorized: true,
            is_owner: true,
            has_pix: streamerPix.has_pix,
            pix_masked: streamerPix.pix_masked,
            pix_key_type: streamerPix.pix_key_type,
            same_as_owner_pix: streamerPix.same_as_owner_pix,
            terms: TERMS_ACCEPTED,
          },
        });
        return true;
      }
      if (api === '/api/owner/payout-destination') {
        if (method === 'PUT') {
          putOrder.push('owner');
          if (outage) {
            await route.fulfill({ status: 502, json: { detail: 'Bad Gateway' } });
            return true;
          }
          const body = route.request().postDataJSON() as { pix_key: string };
          ownerRawKey = body.pix_key;
          ownerPix = { kind: 'pix', masked: `••••${body.pix_key.slice(-2)}`, updated_at: '2026-12-30T06:00:00Z' };
          streamerPix = { ...streamerPix, same_as_owner_pix: streamerRawKey === ownerRawKey };
          await route.fulfill({ json: ownerPix });
          return true;
        }
        if (outage) {
          await route.fulfill({ status: 502, json: { detail: 'Bad Gateway' } });
          return true;
        }
        await route.fulfill({ json: ownerPix });
        return true;
      }
      if (api === '/api/streamer/pix') {
        if (method === 'PUT') {
          putOrder.push('streamer');
          const body = route.request().postDataJSON() as { pix_key: string; pix_key_type: string };
          streamerRawKey = body.pix_key;
          streamerPix = {
            has_pix: true,
            pix_masked: `••••${body.pix_key.slice(-2)}`,
            pix_key_type: body.pix_key_type,
            updated_at: '2026-12-30T06:00:00Z',
            same_as_owner_pix: streamerRawKey === ownerRawKey,
          };
          // Logo após salvar o streamer, simula queda 502 para o PUT do proprietário e para as recargas GET!
          outage = true;
          await route.fulfill({ json: streamerPix });
          return true;
        }
        if (outage) {
          await route.fulfill({ status: 502, json: { detail: 'Bad Gateway' } });
          return true;
        }
        await route.fulfill({ json: streamerPix });
        return true;
      }
      if (api === '/api/me/stripe-account') {
        await route.fulfill({ json: { enabled: false, status: null } });
        return true;
      }
      return false;
    },
  );

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/proprietario#recebimento');

  await page.getByRole('button', { name: 'Usar a mesma chave Pix para os dois' }).click();
  const dialog = page.getByRole('dialog', { name: 'Usar a mesma chave Pix para os dois' });
  await expect(dialog).toBeVisible();

  await dialog.getByLabel(/^Tipo de chave Pix/).selectOption('email');
  await dialog.getByLabel(/^Chave Pix/).fill('maria@exemplo.com');
  await dialog.getByLabel(/^Senha atual/).fill('SenhaForte123');
  await dialog.getByRole('button', { name: 'Salvar nos dois cadastros' }).click();

  // Mesmo com falha 502 no PUT do proprietário E nos reloads GET dos dois cartões, o diálogo permanece aberto com o aviso parcial e botão de retry.
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Salvo em Pix de cupons (streamer). Não foi salvo em Pix do aluguel (proprietário):');
  const retryBtn = dialog.getByRole('button', { name: 'Tentar novamente no aluguel' });
  await expect(retryBtn).toBeVisible();
  await expect(retryBtn).toBeEnabled();

  for (const [width, height] of [[1280, 900], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await maybeShot(page, `falha-parcial-recarga-${width}.png`);
  }

  // Rede volta: clicar em "Tentar novamente no aluguel" envia APENAS o PUT do proprietário e conclui.
  await page.setViewportSize({ width: 1280, height: 900 });
  outage = false;
  await retryBtn.click();
  await expect(dialog).toHaveCount(0);
  expect(putOrder).toEqual(['streamer', 'owner', 'owner']);
  await expect(page.getByRole('button', { name: /^Pix para receber comissões de cupons \(streamer\)/ })).toContainText(
    '••••om (E-mail) · Mesma chave do aluguel',
  );
});
