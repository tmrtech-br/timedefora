// Card 503 — O1 (mesmo critério de origem e "—" explicado), O2 (retidos) e O3 (efeito no ganho).
// Só exibição; API sempre mockada.
import { readFile } from 'node:fs/promises';
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const row = (code: string, extra: Record<string, unknown>) => ({ code, status: 'completed', minutes: 60, total_cents: 1000, starts_at: '2026-12-10T15:00:00Z', game: 'Jogo', console: 'Sala', day: '2026-12-10',
  seconds_used: 3600, end_reason: 'time_up', owner_cents: null, settlement_status: null, payout_status: null, test_only: false, ...extra });
const report = { date_from: '2026-11-11', date_to: '2026-12-10', consoles: [], rows: [
  row('TESTE', { test_only: true, total_cents: 87000 }),
  row('PAGA', { owner_cents: 700, settlement_status: 'eligible' }),
  row('RETIDA', { status: 'no_show', end_reason: 'no_show', owner_cents: 500, settlement_status: 'held', settlement_notice: 'Em análise pela equipe.' }),
  row('FUTURA', { status: 'confirmed', end_reason: null }),
] };

async function open(page: Page) {
  await installMockApi(page, makeUserSession(['owner', 'client']), async ({ route, path }) => {
    if (path.endsWith('/owner/program-terms')) await route.fulfill({ json: { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' } });
    else if (path.endsWith('/owner/report')) await route.fulfill({ json: report });
    else if (path.endsWith('/owner/consoles')) await route.fulfill({ json: [] });
    else return false;
    return true;
  });
  await page.goto('/proprietario');
}

test('O1: faturamento ignora teste como o ganho, e cada "—" é explicado', async ({ page }) => {
  await open(page);
  await expect(page.getByText('Faturamento das sessões').locator('..').locator('..')).toContainText(/R\$\s30/);
  await expect(page.getByText('Sem 1 reserva de teste, que não gera ganho')).toBeVisible();
  await expect(page.getByRole('row', { name: /TESTE/ })).toContainText('Pagamento de teste: não gera ganho.');
  await expect(page.getByRole('row', { name: /FUTURA/ })).toContainText('apurado depois da sessão');
});

test('O2: retidos aparecem com valor e só a frase genérica', async ({ page }) => {
  await open(page);
  const held = page.getByRole('region', { name: 'Valores retidos no período' });
  await expect(held).toContainText(/RETIDA · Jogo · R\$\s5 · Em análise pela equipe\./);
  await expect(held).not.toContainText(/Sobre a sessão|não apareceu|falha|encerrada pela/);
  await expect(page.getByText(/Fora daqui: 1 retido/)).toBeVisible();
});

test('O3: ausência e "Em resolução" dizem o efeito no ganho', async ({ page }) => {
  await open(page);
  const effects = page.getByRole('list', { name: 'Efeito de cada situação no ganho' });
  await expect(effects.getByRole('listitem')).toHaveCount(2);
  await expect(effects).toContainText('Ausência:');
  await expect(effects).toContainText('Em resolução:');
});

test('O1: o PDF marca as reservas de teste, para a soma bater com o resumo', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('row', { name: /TESTE/ })).toBeVisible();
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Exportar PDF' }).click();
  const pdf = (await readFile((await (await download).path())!)).toString('latin1');
  // o gerador grava cada linha em hexadecimal; o rótulo pode quebrar entre linhas
  const text = [...pdf.matchAll(/<([0-9a-f]+)> Tj/g)].map((m) => Buffer.from(m[1], 'hex').toString('latin1')).join(' ');
  expect(text).toMatch(/\(sem\s+testes\)/);
  expect(text).toContain('(teste)');
});
