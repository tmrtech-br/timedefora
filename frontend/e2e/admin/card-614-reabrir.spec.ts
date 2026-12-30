import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const CAPTURE_DIR = process.env.CARD614_CAPTURE_DIR || '';
const BASE = '/api/admin/streamers/applications';

const row = (id: string, name: string, extra: Record<string, unknown>) => ({
  id, name, email: `${id}@exemplo.com`, channel_url: `https://twitch.tv/${id}`, platforms: ['twitch'], audience: '2k_10k',
  whatsapp: '', message: '', status: 'duplicate', created_at: '2026-12-28T15:00:00Z', terms_version: '1.0',
  terms_accepted_at: '2026-12-28T14:59:00Z', rejection_reason: null, rejection_email_at: null, streamer_id: null,
  owner_interest_at: null, owner_match_labels: [], duplicate_auto: true, duplicate_streamer_id: null, duplicates: 0,
  email_confirmed_at: '2026-12-28T15:02:00Z', conflict: null, reopen_expired: false, ...extra,
});

const PARTNER = {
  id: 'st-1', name: 'Canal Exemplo', platforms: ['twitch'], commission_bps: 1000, status: 'active', pix_key_type: null,
  pix_updated_at: null, destination_masked: null, contact: '', channel_url: 'https://twitch.tv/bruno', notes: '',
  started_on: null, email: 'bruno@exemplo.com', owner_user_id: null, email_sent: false, email_sent_at: null,
  has_active_coupon: false, coupon_code: null, coupon_state: null, coupons_used: 0, coupons_available: null,
  receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0,
};

async function setup(page: Page) {
  const conflict = { kind: 'streamer', id: PARTNER.id, name: PARTNER.name, by: 'e-mail e canal' };
  const rows = [
    row('bruno', 'Bruno Exemplo', { conflict, duplicate_streamer_id: PARTNER.id }),
    row('carla', 'Carla Fictícia', {}),
    row('davi', 'Davi Inventado', { reopen_expired: true, created_at: '2026-11-15T13:00:00Z' }),
    row('elisa', 'Elisa Modelo', { status: 'approved', duplicate_auto: false }),
  ];
  const events: Record<string, { at: string; note: string; by_username: string | null }[]> = Object.fromEntries(rows.map((r) => [r.id, [
    { at: '2026-12-28T15:02:00Z', note: 'E-mail confirmado pelo link', by_username: null },
    { at: '2026-12-28T15:02:00Z', note: 'Marcada como duplicada automaticamente: mesmo e-mail ou canal de um streamer já cadastrado', by_username: null },
  ]]));
  await installMockApi(page, makeUserSession(['admin']), ({ route, path: apiPath, method }) => {
    if (apiPath === '/api/admin/streamers' && method === 'GET') {
      route.fulfill({ json: { items: [PARTNER], totals: { receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0, coupons_used: 0 } } });
    } else if (apiPath === BASE && method === 'GET') {
      route.fulfill({ json: rows });
    } else if (apiPath.startsWith(`${BASE}/`)) {
      const [id, action] = apiPath.slice(BASE.length + 1).split('/');
      const found = rows.find((r) => r.id === id)!;
      if (action === 'restore') {
        if (found.conflict) {
          route.fulfill({ status: 409, json: { code: 'still_duplicate', detail: 'Não dá para reabrir: o streamer Canal Exemplo usa o mesmo e-mail e canal.' } });
          return true;
        }
        Object.assign(found, { status: 'new', duplicate_auto: false });
        events[id].push({ at: '2026-12-30T19:00:00Z', note: 'Reaberta após reavaliação: nenhum conflito', by_username: 'admin.exemplo' });
        route.fulfill({ json: { ok: true } });
      } else {
        route.fulfill({ json: { ...found, duplicates: [], events: events[id], original: null, original_streamer: null } });
      }
    } else if (apiPath === '/api/admin/streamers/commissions/review' || apiPath === '/api/admin/streamers/owner-accounts') {
      route.fulfill({ json: [] });
    } else return false;
    return true;
  });
}

for (const [label, width, height] of [['pc', 1440, 900], ['celular', 390, 844]] as const) {
  test(`Card 614 (${label}): conflito, reabertura, prazo, cadastro excluído e aviso na exclusão`, async ({ page }) => {
    assertNotProduction('card-614');
    await page.setViewportSize({ width, height });
    await setup(page);
    const snap = async (name: string) => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      if (!CAPTURE_DIR) return;
      fs.mkdirSync(CAPTURE_DIR, { recursive: true });
      await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}-${label}.jpg`), type: 'jpeg', quality: 55, scale: 'css' });
    };
    const open = async (name: string) => {
      await page.getByRole('button', { name: `Ações de ${name}` }).click();
      await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
      return page.getByRole('dialog', { name });
    };
    const close = async () => {
      await page.getByRole('dialog').getByRole('button', { name: 'Fechar', exact: true }).click();
      await expect(page.getByRole('dialog')).toHaveCount(0);
    };

    await page.goto('/admin/streamers');
    await page.getByRole('button', { name: /Candidaturas/ }).click();
    await page.getByLabel('Situação').selectOption('duplicate');
    await expect(page.getByText('Sem conflito: pode reabrir')).toBeVisible();
    await page.getByRole('region', { name: 'Candidaturas' }).scrollIntoViewIfNeeded();
    await snap('1-lista-duplicadas');

    let dialog = await open('Bruno Exemplo');
    await expect(dialog.getByText('Não dá para reabrir ainda.')).toBeVisible();
    await dialog.getByRole('button', { name: 'Reavaliar e reabrir' }).click();
    await expect(dialog.getByText('usa o mesmo e-mail e canal').first()).toBeVisible();
    await snap('2-com-conflito');
    await close();

    dialog = await open('Carla Fictícia');
    await expect(dialog.getByText('Sem conflito: o motivo da duplicidade não existe mais.')).toBeVisible();
    await dialog.getByRole('button', { name: 'Reavaliar e reabrir' }).click();
    await expect(dialog.getByRole('button', { name: 'Aprovar' })).toBeVisible();
    await expect(dialog.getByRole('listitem')).toHaveCount(3);      // um evento por linha
    await dialog.getByRole('listitem').last().scrollIntoViewIfNeeded();
    await snap('3-reaberta-historico');
    await close();

    await page.getByLabel('Situação').selectOption('duplicate');
    dialog = await open('Davi Inventado');
    await expect(dialog.getByText(/Enviada há mais de 30 dias/)).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Reavaliar e reabrir' })).toHaveCount(0);
    await snap('4-prazo-vencido');
    await close();

    await page.getByLabel('Situação').selectOption('approved');
    dialog = await open('Elisa Modelo');
    await expect(dialog.getByRole('button', { name: 'Criar novo cadastro' })).toBeVisible();
    await snap('5-cadastro-excluido');
    await close();

    await page.getByRole('button', { name: 'Parceiros' }).click();
    await page.getByRole('button', { name: 'Ações de Canal Exemplo' }).click();
    await page.getByRole('menuitem', { name: 'Excluir', exact: true }).click();
    await expect(page.getByRole('dialog').getByText(/1 candidatura está marcada como duplicada deste streamer/)).toBeVisible();
    await snap('6-excluir-streamer');
  });
}
