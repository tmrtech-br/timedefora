import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const CONSOLE_ID = '11111111-1111-1111-1111-111111111111';
const GAME_ID = '22222222-2222-2222-2222-222222222222';

function makeEditable(featuredRank: number | null) {
  return {
    id: GAME_ID,
    slug: 'jogo-teste',
    title: 'Jogo Teste',
    short_description: null,
    description: '',
    cover_url: null,
    banner_url: null,
    trailer_url: null,
    trailer_licensed: false,
    age_rating: null,
    release_date: null,
    requirements: '',
    status: 'draft',
    min_minutes: 10,
    max_minutes: 120,
    featured_manual: false,
    featured_rank: featuredRank,
    image_rights_notes: '',
    stream_rights_allowed: false,
    is_coming_soon: false,
    platform_codes: ['PS4'],
    genres: ['Ação'],
  };
}

async function setupOwnerEdit(page: Page, featuredRank: number | null) {
  let patchBody: Record<string, unknown> | null = null;
  const editable = makeEditable(featuredRank);

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;

    if (path.endsWith('/me/session')) {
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
          setup: { connection: true, psn: true, games: false, price: false, availability: false },
        },
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/games`) {
      return route.fulfill({
        json: {
          games: [],
          assignments: [],
          drafts: [{ id: GAME_ID, title: 'Jogo Teste', status: 'draft' }],
          owned_games: [{ id: GAME_ID, title: 'Jogo Teste', status: 'draft' }],
        },
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/game-drafts/${GAME_ID}`) {
      if (req.method() === 'PATCH') {
        patchBody = req.postDataJSON() as Record<string, unknown>;
        return route.fulfill({ json: { status: 'draft' } });
      }
      return route.fulfill({
        json: { current: editable, editable, revision: null },
      });
    }
    return route.fulfill({ json: [] });
  });

  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Jogos vinculados' }).click();
  await page.getByRole('button', { name: /^Ações do jogo / }).first().click();
  await page.getByRole('menuitem', { name: 'Editar jogo' }).click();

  const dialog = page.getByRole('dialog', { name: 'Editar jogo' });
  await expect(dialog).toBeVisible();
  return { dialog, getPatchBody: () => patchBody };
}

test('editar duração mínima com featured_rank null envia featured_rank null', async ({ page }) => {
  const { dialog, getPatchBody } = await setupOwnerEdit(page, null);
  await dialog.getByLabel('Duração mínima (min)').fill('25');
  await dialog.getByRole('button', { name: 'Salvar jogo para revisão' }).click();

  await expect(dialog).toHaveCount(0);
  const body = getPatchBody();
  expect(body).not.toBeNull();
  expect(body!.featured_rank).toBeNull();
  expect(body!.featured_rank).not.toBe('');
  expect(body!.min_minutes).toBe(25);
});

test('editar duração mínima com featured_rank numérico preserva o número', async ({ page }) => {
  const { dialog, getPatchBody } = await setupOwnerEdit(page, 3);
  await dialog.getByLabel('Duração mínima (min)').fill('30');
  await dialog.getByRole('button', { name: 'Salvar jogo para revisão' }).click();

  await expect(dialog).toHaveCount(0);
  const body = getPatchBody();
  expect(body).not.toBeNull();
  expect(body!.featured_rank).toBe(3);
  expect(body!.min_minutes).toBe(30);
});
