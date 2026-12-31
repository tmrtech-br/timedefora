// Card 503 — O4 (regra de repasse em tópicos), O6 (um botão principal na etapa Preço), O7 (aviso ao sair sem
// salvar), O8 (Excluir fora do menu) e O12 (alvos de 44 px no celular). API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { continueOwnerRegistration } from './helpers/ownerActions';
import { payoutReady } from './helpers/payout';

const consoleRow = { id: 'c1', code: 'PS5-1', name: 'PS5 da sala', platform_code: 'PS5', status: 'offline', review_status: 'draft', is_published: false, model: '', serial_number: null, owner_notes: '', pending: {} };

async function open(page: Page, hash: string, consoles: unknown[] = [consoleRow]) {
  let price = false;
  const data: Record<string, () => unknown> = {
    '/owner/program-terms': () => ({ is_owner: true, accepted_at: '2026-11-01T00:00:00Z' }),
    '/owner/consoles': () => consoles,
    '/owner/payouts': () => [], '/owner/psn-accounts': () => [], '/owner/payout-destination': () => ({}),
    '/owner/consoles/c1/review': () => ({ status: 'draft', setup: { connection: true, psn: true, games: true, price, availability: false }, pending: {}, pending_windows: [], missing: [],
      step2: { account_selected: true, sony_linked: true, sony_tested: true, psapp_linked: true, ps5_queried: true, profile_filled: true, can_continue: true } }),
  };
  await installMockApi(page, makeUserSession(['owner', 'client']), async ({ route, path, method }) => {
    if (path.endsWith('/owner/consoles/c1/availability')) {
      if (method === 'PUT') price = true;
      await route.fulfill({ body: price ? JSON.stringify({ min_minutes: 10, max_minutes: 120, rate_unit: 'minute', rate_cents: 200 }) : 'null', contentType: 'application/json' });
      return true;
    }
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key]() });
    return true;
  });
  await payoutReady(page);
  await page.goto(`/proprietario#${hash}`);
}

test('O4: regra de repasse em três tópicos', async ({ page }) => {
  await open(page, 'recebimento');
  await page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ }).click();
  const rules = page.getByRole('list', { name: 'Regra de repasse' });
  await expect(rules.getByRole('listitem')).toHaveCount(3);
  await expect(rules).toContainText('Quando:');
  await expect(rules).toContainText('Como:');
  await expect(rules).toContainText('O que trava:');
});

test('O6: na etapa Preço há um botão principal por vez', async ({ page }) => {
  await open(page, 'cadastro');
  await continueOwnerRegistration(page);
  await page.getByLabel('Preço (R$)').fill('2,00');
  const primary = page.locator('.owner-wizard .btn.primary:visible');
  await expect(primary).toHaveText(['Salvar preço']);
  await page.getByRole('button', { name: 'Salvar preço' }).click();
  await expect(primary).toHaveText([/Salvar e continuar/]);
});

test('O7: sair com alteração não salva pede confirmação', async ({ page }) => {
  await open(page, 'cadastro');
  await continueOwnerRegistration(page);
  await page.getByLabel('Preço (R$)').fill('3,50');
  await page.getByRole('button', { name: 'Cadastros' }).click();
  const dialog = page.getByRole('dialog', { name: 'Sair sem salvar?' });
  await dialog.getByRole('button', { name: 'Continuar editando' }).click();
  await expect(page.getByLabel('Preço (R$)')).toHaveValue('3,50');
  await page.getByRole('button', { name: 'Cadastros' }).click();
  await dialog.getByRole('button', { name: 'Sair sem salvar' }).click();
  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();
});

test('O7: sem alteração sai direto', async ({ page }) => {
  await open(page, 'cadastro');
  await continueOwnerRegistration(page);
  await expect(page.getByLabel('Preço (R$)')).toBeVisible();
  await page.getByRole('button', { name: 'Cadastros' }).click();
  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();
});

test('O8: Excluir fica fora do menu e explica as reservas; O12: alvo de 44 px no celular', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await open(page, 'cadastro');
  const remove = page.getByRole('button', { name: 'Excluir o console PS5 da sala' });
  expect((await remove.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await page.getByRole('button', { name: 'Ações de PS5 da sala' }).click();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await remove.click();
  await expect(page.getByRole('dialog', { name: 'Excluir o console PS5 da sala?' })).toContainText('Com reservas futuras a exclusão é recusada');
});
