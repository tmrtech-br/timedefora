import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const WARNING_TEXT = 'O texto vai ao candidato; não cite terceiros, suspeitas, antifraude nem características pessoais.';
const CAPTURE_DIR = process.env.CARD606_CAPTURE_DIR || '';

type Reason = { id: string; title: string; text: string; active: boolean; position: number };

const INITIAL_REASONS: Reason[] = [
  {
    id: 'r1',
    title: 'Perfil ainda inicial',
    text: 'No momento buscamos canais com programação recorrente. Você pode se candidatar novamente no futuro.',
    active: true,
    position: 1,
  },
  {
    id: 'r2',
    title: 'Vagas do ciclo preenchidas',
    text: 'Encerramos as vagas deste ciclo de parcerias. Acompanhe nossos canais para próximas aberturas.',
    active: true,
    position: 2,
  },
  {
    id: 'r3',
    title: 'Motivo pausado',
    text: 'Texto desativado apenas para histórico interno.',
    active: false,
    position: 3,
  },
];

const SAMPLE_APPLICATION = {
  id: 'app-1',
  name: 'Marina Gameplay',
  email: 'marina@exemplo.com',
  channel_url: 'https://twitch.tv/marinagameplay',
  platforms: ['twitch'],
  audience: '2k_10k',
  whatsapp: '85999990000',
  message: 'Faço lives de jogos de console todos os dias.',
  status: 'new',
  created_at: '2026-12-28T15:00:00Z',
  terms_version: '1.0',
  terms_accepted_at: '2026-12-28T14:59:00Z',
  rejection_reason: null,
  rejection_email_at: null,
  streamer_id: null,
  owner_interest_at: null,
  owner_match_labels: [],
  duplicate_auto: false,
  duplicates: 0,
  email_confirmed_at: '2026-12-28T15:02:00Z',
};

async function snap(page: Page, name: string, fullPage = true) {
  if (!CAPTURE_DIR) return;
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, `${name}.png`), fullPage });
}

async function setupAdmin(
  page: Page,
  roles: string[] = ['admin'],
  permissionOverrides: Record<string, boolean> = {},
) {
  const reasons: Reason[] = INITIAL_REASONS.map((r) => ({ ...r }));
  const session = makeUserSession(roles, { permission_overrides: permissionOverrides });
  await installMockApi(page, session, ({ route, path: apiPath, method }) => {
    if (apiPath === '/api/admin/streamers/rejection-reasons' && method === 'GET') {
      route.fulfill({ json: reasons });
      return true;
    }
    if (apiPath === '/api/admin/streamers/rejection-reasons' && method === 'POST') {
      const body = route.request().postDataJSON?.() ?? {};
      const created: Reason = {
        id: `r-${reasons.length + 1}`,
        title: String(body.title ?? ''),
        text: String(body.text ?? ''),
        active: body.active !== false,
        position: typeof body.position === 'number' ? body.position : reasons.length + 1,
      };
      reasons.push(created);
      route.fulfill({ status: 201, json: created });
      return true;
    }
    if (apiPath.startsWith('/api/admin/streamers/rejection-reasons/') && method === 'PATCH') {
      const id = apiPath.split('/').pop();
      const body = route.request().postDataJSON?.() ?? {};
      const found = reasons.find((r) => r.id === id);
      if (found) Object.assign(found, body);
      route.fulfill({ json: found ?? {} });
      return true;
    }
    if (apiPath === '/api/admin/streamers' && method === 'GET') {
      route.fulfill({
        json: {
          items: [],
          totals: {
            receivable_cents: 0,
            available_cents: 0,
            pending_cents: 0,
            blocked_cents: 0,
            held_cents: 0,
            paid_cents: 0,
            coupons_used: 0,
          },
        },
      });
      return true;
    }
    if (apiPath === '/api/admin/streamers/applications' && method === 'GET') {
      route.fulfill({ json: [SAMPLE_APPLICATION] });
      return true;
    }
    if (apiPath === `/api/admin/streamers/applications/${SAMPLE_APPLICATION.id}` && method === 'GET') {
      route.fulfill({
        json: {
          ...SAMPLE_APPLICATION,
          duplicates: [],
          events: [{ at: '2026-12-28T15:02:00Z', note: 'E-mail confirmado.', by_username: null }],
          original: null,
          original_streamer: null,
        },
      });
      return true;
    }
    if (apiPath === '/api/admin/streamers/commissions/review' || apiPath === '/api/admin/streamers/owner-accounts') {
      route.fulfill({ json: [] });
      return true;
    }
    return false;
  });
}

const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

for (const [label, width, height] of [['celular', 390, 844], ['pc', 1440, 900]] as const) {
  test(`Card 606 (${label} ${width}px): menu Sistema, tela Motivos de recusa e atalho em Candidaturas`, async ({ page }) => {
    assertNotProduction('card-606');
    await page.setViewportSize({ width, height });
    await setupAdmin(page, ['admin']);

    // 1) Abre direto /admin/motivos-recusa: grupo Sistema mostra o item e a tela renderiza aviso + lista
    await page.goto('/admin/motivos-recusa');
    await expect(page.getByRole('heading', { level: 1, name: 'Motivos de recusa' })).toBeVisible();
    await expect(page.getByText(WARNING_TEXT)).toBeVisible();
    await expect(page.getByText('Perfil ainda inicial')).toBeVisible();
    await expect(page.getByText('Vagas do ciclo preenchidas')).toBeVisible();
    expect(await fits(page)).toBe(true);

    if (width <= 600) {
      // No celular, abre o menu para comprovar o item dentro do grupo Sistema e depois fecha para capturar a tela
      await page.getByRole('button', { name: /Menu:/ }).click();
      await expect(page.locator('#admin-sections').getByRole('link', { name: 'Motivos de recusa' })).toBeVisible();
      await snap(page, `menu-sistema-${label}`, false);
      await page.getByRole('button', { name: /Menu:/ }).click();
    } else {
      await expect(page.locator('#admin-sections').getByRole('link', { name: 'Motivos de recusa' })).toHaveAttribute('aria-current', 'page');
    }
    await snap(page, `tela-motivos-${label}`, true);

    // 2) Modal "Novo motivo de recusa" mostra aviso fixo e cria motivo na lista
    await page.getByRole('button', { name: 'Novo motivo' }).click();
    const createModal = page.getByRole('dialog', { name: 'Novo motivo de recusa' });
    await expect(createModal.getByText(WARNING_TEXT)).toBeVisible();
    expect(await fits(page)).toBe(true);
    await snap(page, `modal-novo-motivo-${label}`, false);

    await createModal.getByLabel(/Título/).fill('Canal sem áudio de voz');
    await createModal.getByLabel(/Texto ao candidato/).fill('Para a parceria pedimos transmissões com apresentação em áudio ou vídeo.');
    await createModal.getByRole('button', { name: 'Salvar motivo' }).click();
    await expect(createModal).toBeHidden();
    await expect(page.getByText('Canal sem áudio de voz')).toBeVisible();

    // 3) Streamers não tem mais aba "Motivos de recusa" e janela Recusar traz atalho "Gerenciar motivos"
    await page.goto('/admin/streamers');
    await expect(page.getByRole('button', { name: 'Parceiros' })).toBeVisible();
    await expect(page.getByRole('button', { name: /Candidaturas/ })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Motivos de recusa' })).toHaveCount(0);

    await page.getByRole('button', { name: /Candidaturas/ }).click();
    await page.getByRole('button', { name: 'Ações de Marina Gameplay' }).click();
    await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
    const detail = page.getByRole('dialog', { name: 'Marina Gameplay' });
    await expect(detail.getByRole('button', { name: 'Recusar' })).toBeVisible();
    await detail.getByRole('button', { name: 'Recusar' }).click();

    const rejectModal = page.getByRole('dialog', { name: 'Recusar Marina Gameplay?' });
    await expect(rejectModal.locator('select')).toBeVisible();
    await expect(rejectModal.locator('textarea')).toHaveCount(0);
    const manageLink = rejectModal.getByRole('link', { name: 'Gerenciar motivos' });
    await expect(manageLink).toBeVisible();
    await expect(manageLink).toHaveAttribute('href', '/admin/motivos-recusa');
    expect(await fits(page)).toBe(true);
    await snap(page, `modal-recusar-atalho-${label}`, false);

    // 4) Clicar no atalho leva para Sistema > Motivos de recusa
    await manageLink.click();
    await expect(page).toHaveURL(/\/admin\/motivos-recusa$/);
    await expect(page.getByRole('heading', { level: 1, name: 'Motivos de recusa' })).toBeVisible();
  });
}

test('Card 606: permissões — superadmin acessa; admin sem Financeiro e operador são bloqueados', async ({ page }) => {
  assertNotProduction('card-606');
  await page.setViewportSize({ width: 1440, height: 900 });

  // Superadmin mesmo com menu:financeiro false ainda tem acesso (mesma regra de Streamers)
  await setupAdmin(page, ['superadmin'], { 'menu:financeiro': false });
  await page.goto('/admin/motivos-recusa');
  await expect(page.getByRole('heading', { level: 1, name: 'Motivos de recusa' })).toBeVisible();

  // Admin sem menu:financeiro não vê item nem acessa a tela
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await setupAdmin(page, ['admin'], { 'menu:financeiro': false });
  await page.goto('/admin/motivos-recusa');
  await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
  await expect(page.locator('#admin-sections').getByRole('link', { name: 'Motivos de recusa' })).toHaveCount(0);

  // Operador não vê item nem acessa a tela
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await setupAdmin(page, ['operator']);
  await page.goto('/admin/motivos-recusa');
  await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();
  await expect(page.locator('#admin-sections').getByRole('link', { name: 'Motivos de recusa' })).toHaveCount(0);
});
