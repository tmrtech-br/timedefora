import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const RETAINED = {
  situacao: 'valor', hoje: '2027-01-12T12:00:00Z', totais: { credito: 1250, analise: 0, liberado: 0 },
  mais_antigo: { dias: 2, garantido_ate: '2028-01-10T12:00:00Z', valor_centavos: 1250 }, proximo_repasse: '2027-01-18T13:00:00Z',
  itens: [{ codigo: 'LP-AB12CD', sessao: '2027-01-02T11:00:00Z', jogo: 'Gran Turismo 7', referencia: 'FULANA10', valor_centavos: 1250,
    situacao: 'credito', desde: '2027-01-10T12:00:00Z', garantido_ate: '2028-01-10T12:00:00Z' }],
};

/** `retained: null` imita a API atual, sem a rota. */
async function openPortal(page: Page, area: 'streamer' | 'owner', retained: typeof RETAINED | null) {
  assertNotProduction('card-656');
  const owner = area === 'owner';
  await installMockApi(page, makeUserSession(owner ? ['client', 'owner'] : ['client'], { is_streamer: !owner }), async ({ route, path }) => {
    if (path === `/api/${area}/retained`) {
      await route.fulfill(retained ? { json: retained } : { status: 404, json: { detail: 'Not Found' } });
      return true;
    }
    if (path === '/api/streamer/access') {
      await route.fulfill({ json: { linked: !owner, name: 'Fulana', status: 'active', has_pix: false, owner_authorized: false, is_owner: false,
        terms: { id: 't1', version: '1.6', title: 'Termos', text_hash: 'a'.repeat(64), body: 'x', accepted_at: '2026-12-01T00:00:00Z' } } });
      return true;
    }
    if (path === '/api/owner/report') {
      await route.fulfill({ json: { date_from: '2026-12-13', date_to: '2027-01-12', consoles: [], rows: [] } });
      return true;
    }
    if (['/api/owner/consoles', '/api/owner/psn-accounts', '/api/owner/payouts'].includes(path)) {
      await route.fulfill({ json: [] });
      return true;
    }
    if (path === '/api/owner/program-terms') {
      await route.fulfill({ json: { is_owner: true, accepted_at: '2026-12-01T10:00:00Z', previously_accepted: true, notice: null } });
      return true;
    }
    return false;
  });
  const answered = page.waitForResponse((r) => r.url().includes(`/api/${area}/retained`));
  await page.goto(`${owner ? '/proprietario' : '/streamer'}#retido`);
  await answered;
}

for (const area of ['streamer', 'owner'] as const) {
  const menuName = area === 'owner' ? 'Menu do proprietário' : 'Menu do portal do streamer';

  test(`${area}: API sem o recurso (404): sem item, sem faixa e sem erro`, async ({ page }) => {
    await openPortal(page, area, null);
    const nav = page.getByRole('navigation', { name: menuName });
    await expect(nav.getByRole('link', { name: 'Configurações de recebimento' })).toBeVisible();
    await expect(nav.getByRole('link', { name: 'Valor retido' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Ver valor retido' })).toHaveCount(0);
    await expect(page.getByText('Not Found')).toHaveCount(0);
    await expect(page.getByText('Algo deu errado nesta página')).toHaveCount(0);
  });

  test(`${area}: API com o recurso: item, tela pelo link e faixa no Resumo`, async ({ page }) => {
    await openPortal(page, area, RETAINED);
    const nav = page.getByRole('navigation', { name: menuName });
    await expect(page.getByText('Extrato do valor retido')).toBeVisible();
    await nav.getByRole('link', { name: /Resumo/ }).click();
    await expect(page.getByRole('button', { name: 'Ver valor retido' })).toBeVisible();
    await expect(page.getByText('Algo deu errado nesta página')).toHaveCount(0);
  });
}
