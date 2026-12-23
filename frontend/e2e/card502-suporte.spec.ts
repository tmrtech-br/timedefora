import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const ticket = { id: 't1', subject: 'Controle não respondeu', category: 'sessao', status: 'open', updated_at: '2026-12-20T15:00:00Z' };

async function mock(page: Page, fail = false, roles = ['client']) {
  const state = { fail };
  await installMockApi(page, makeUserSession(roles), async ({ route, path }) => {
    if (path === '/api/support/tickets') {
      await route.fulfill(state.fail ? { status: 500, json: { detail: 'Falha' } } : { json: [ticket] });
      return true;
    }
    if (path === '/api/support/tickets/t1') {
      await route.fulfill({ json: { ...ticket, technical_context: { console: 'PS5-01' }, attachments: [],
        messages: [{ id: 'm1', body: 'Travou no meio.', is_staff: false, author: 'usuario_qa', created_at: ticket.updated_at }] } });
      return true;
    }
    return false;
  });
  await page.goto('/suporte');
  return state;
}

for (const width of [390, 820, 1440]) {
  test(`${width}px: R8, R26 e R27 na conversa`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    await page.getByRole('button', { name: /^Controle não respondeu/ }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText('Travou no meio.')).toBeVisible();
    await expect(dialog.getByText('Dados técnicos da sessão')).toHaveCount(0);
    const remove = dialog.getByRole('button', { name: 'Remover da lista' });
    const send = dialog.getByRole('button', { name: 'Enviar', exact: true });
    expect((await remove.boundingBox())!.y).toBeLessThan((await dialog.getByText('Travou no meio.').boundingBox())!.y);
    await expect(send).toBeVisible();
    await page.screenshot({ path: `test-results/card502-suporte-${width}.png` });
    await remove.click();
    await expect(dialog.getByRole('button', { name: 'Remover da lista' })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Excluir' })).toHaveCount(0);
  });
}

test('R18 e R21: erro dentro do cartão e botão que explica o mínimo', async ({ page }) => {
  const state = await mock(page, true);
  const card = page.getByRole('region', { name: 'Meus chamados' }).first();
  await expect(card.getByText(/Não foi possível carregar os seus chamados/)).toBeVisible();
  state.fail = false;
  await card.getByRole('button', { name: 'Tentar novamente' }).click();
  await expect(card.getByText('Controle não respondeu')).toBeVisible();

  await expect(page.getByText(/pelo menos 3 caracteres cada/)).toBeVisible();
  await page.getByLabel(/^Assunto/).fill('Ajuda');
  await page.getByLabel(/^Mensagem/).fill('Não abriu');
  await expect(page.getByText(/pelo menos 3 caracteres cada/)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Enviar chamado' })).toBeEnabled();
});

test('R8: a equipe vê os dados técnicos pelo link normal do chamado', async ({ page }) => {
  await mock(page, false, ['superadmin']);
  await page.goto('/suporte/t1');
  await expect(page.getByText('Travou no meio.')).toBeVisible();
  await page.getByText('Dados técnicos da sessão').click();
  await expect(page.getByText('PS5-01')).toBeVisible();
});
