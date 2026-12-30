// Card 612: sino da equipe, atalho para a fila e (com CARD612_CAPTURE_DIR) prints com dados fictícios.
import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const DIR = process.env.CARD612_CAPTURE_DIR || '';

async function snap(page: Page, name: string) {
  if (DIR) await page.screenshot({ path: path.join(DIR, `${name}.png`), fullPage: true });
}

for (const [label, width, height] of [['celular', 390, 844], ['pc', 1440, 900]] as const) {
  test(`Card 612 (${label}): o aviso do sino abre a fila de candidaturas`, async ({ page }) => {
    assertNotProduction('card-612');
    await page.setViewportSize({ width, height });
    await installMockApi(page, makeUserSession(['admin'], { unread_notifications: 1 }), ({ route, path: api }) => {
      if (api === '/api/me/notifications') {
        route.fulfill({ json: [{ id: 'n1', title: 'Nova candidatura de streamer', read_at: null,
          body: 'Há uma candidatura confirmada aguardando análise.', link: '/admin/streamers?aba=candidaturas',
          created_at: '2026-12-30T12:00:00Z' }] });
        return true;
      }
      if (api === '/api/admin/streamers') {
        route.fulfill({ json: { items: [], totals: { receivable_cents: 0, available_cents: 0, pending_cents: 0,
          blocked_cents: 0, held_cents: 0, paid_cents: 0, coupons_used: 0 } } });
        return true;
      }
      return false;
    });
    await page.goto('/notificacoes');
    await expect(page.getByText('Nova candidatura de streamer')).toBeVisible();
    await snap(page, `sino-${label}`);
    await page.getByRole('link', { name: 'Abrir', exact: true }).click();
    await expect(page.getByRole('button', { name: /Candidaturas/ })).toHaveAttribute('aria-pressed', 'true');

    const email = DIR && path.join(DIR, 'email.html');
    if (email && fs.existsSync(email)) {
      await page.setContent(fs.readFileSync(email, 'utf8'));
      await snap(page, `email-${label}`);
    }
  });
}
